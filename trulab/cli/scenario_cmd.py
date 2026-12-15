from __future__ import annotations

"""Offline scenario validate, import, save, and case-management commands."""

import argparse
import json
import sys
import tempfile
import zipfile
from pathlib import Path


def _contains_user_symlink(path: Path) -> bool:
    """Return True when ``path`` or a parent is a symlink below the filesystem root.

    On macOS, direct OS directory aliases under ``/`` (``/var``, ``/tmp``, ``/etc``)
    are not treated as user-controlled symlinks.
    """
    absolute = path if path.is_absolute() else path.absolute()
    anchor = Path(absolute.anchor)
    cursor = absolute
    while cursor != anchor:
        if cursor.is_symlink():
            if not (sys.platform == "darwin" and cursor.parent == anchor and cursor.name in {"var", "tmp", "etc"}):
                return True
        parent = cursor.parent
        if parent == cursor:
            break
        cursor = parent
    return False


def _print_save_warnings(warnings) -> None:
    for warning in warnings:
        print(f"WARNING [{warning.get('code')}]: {warning.get('message')}")


def add_scenario(sub: argparse._SubParsersAction) -> None:
    packages = sub.add_parser(
        "scenario",
        help="Init, inspect, validate, import, save, extend (Custom Code), and manage scenarios & cases",
        epilog="Tip: run 'trulab guide scenario' or 'trulab guide custom-code' for detailed examples.",
    )
    package_actions = packages.add_subparsers(dest="scenario_action", required=True)

    init_p = package_actions.add_parser(
        "init",
        help="Create a minimal Scenario from explicit agents, tasks, optional files, and optional Custom Code escape hatch",
        epilog=(
            "Examples:\n"
            "  trulab scenario init my_lab --with-agent Editor --with-agent Reviewer \\\n"
            "    --with-task \"Review and update the draft\" --with-file ./notes.md --custom_code\n"
            "Run 'trulab guide scenario' or 'trulab guide custom-code' for details."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    init_p.add_argument("name", help="Scenario ID/slug (1-40 lowercase letters, digits, _ or -, starting with a letter)")
    init_p.add_argument("--with-agent", action="append", default=[], help="Agent name (repeatable; at least one required)")
    init_p.add_argument("--with-task", action="append", default=[], help="Short task description (repeatable; at least one required)")
    init_p.add_argument("--with-file", action="append", default=[], help="Local file path to copy into the Scenario world (repeatable)")
    init_p.add_argument(
        "--custom_code",
        "--custom-code",
        dest="custom_code",
        action="store_true",
        help="Generate the Custom Code escape-hatch template (scenario_custom_code.py)",
    )
    init_p.add_argument("--overwrite", action="store_true", help="Replace an existing Scenario with the same name")

    show_p = package_actions.add_parser("show", help="Inspect a Scenario or Case (agents, channels, world, tasks, handler, cases)")
    show_p.add_argument("ref", help="<scenario> or <scenario>/<case>")

    code_p = package_actions.add_parser("code", help="Code Escape Hatch: export or statically apply Custom Code (.py) with OVERRIDES and/or WorldHandler")
    code_actions = code_p.add_subparsers(dest="code_action", required=True)
    code_export = code_actions.add_parser("export", help="Export scenario_custom_code.py (L1 OVERRIDES template + existing L2 WorldHandler)")
    code_export.add_argument("ref", help="<scenario> or <scenario>/<case>")
    code_export.add_argument("--out", type=Path, default=None, help="Output .py path (default: ./<ref>_custom_code.py)")
    code_apply = code_actions.add_parser("apply", help="Statically parse Custom Code (.py), merge L1 OVERRIDES, attach L2 WorldHandler, and validate")
    code_apply.add_argument("ref", help="<scenario> or <scenario>/<case>")
    code_apply.add_argument("file", type=Path, help="Path to Custom Code .py file")

    check = package_actions.add_parser("validate")
    check.add_argument("path", type=Path)
    check.add_argument("--db", type=Path, default=None, help="Companion SQLite (.sqlite/.db/.sqlite3) or SQL (.sql) file for a scenario.json")
    check.add_argument("--resolved", action="store_true", help="Print canonical resolved v3 CoreIR JSON")
    upload = package_actions.add_parser("import")
    upload.add_argument("path", type=Path)
    upload.add_argument("--db", type=Path, default=None, help="Companion SQLite (.sqlite/.db/.sqlite3) or SQL (.sql) file for a scenario.json")
    package_actions.add_parser("list", help="List scenarios and their cases")
    save = package_actions.add_parser("save", help="Save a scenario directory or ZIP as <name>")
    save.add_argument("path", type=Path)
    save.add_argument("--name", required=True, help="Scenario name (also written to manifest.id)")
    save.add_argument("--overwrite", action="store_true", help="Replace an existing scenario while preserving its cases/ directory")
    cases = package_actions.add_parser("case", help="List, clone, save, or delete cases under a scenario")
    case_actions = cases.add_subparsers(dest="case_action", required=True)
    case_list = case_actions.add_parser("list")
    case_list.add_argument("scenario")
    case_clone = case_actions.add_parser("clone", help="Copy a scenario or case into a work directory for editing")
    case_clone.add_argument("ref")
    case_clone.add_argument("--out", type=Path, required=True)
    case_save = case_actions.add_parser("save", help="Save a case directory or ZIP as <scenario>/<case>")
    case_save.add_argument("path", type=Path)
    case_save.add_argument("--as", dest="as_ref", required=True, help="Destination reference <scenario>/<case>")
    case_save.add_argument("--overwrite", action="store_true")
    case_delete = case_actions.add_parser("delete", help="Delete a case from its parent scenario")
    case_delete.add_argument("ref")
    case_delete.add_argument("--yes", action="store_true", help="Confirm deletion")


def add_validate(sub: argparse._SubParsersAction) -> None:
    validate = sub.add_parser("validate", help="Validate a scenario directory, ZIP, or scenario.json (+ --db) offline")
    validate.add_argument("path", type=Path)
    validate.add_argument("--db", type=Path, default=None, help="Companion SQLite (.sqlite/.db/.sqlite3) or SQL (.sql) file for a scenario.json")
    validate.add_argument("--resolved", action="store_true", help="Print canonical resolved v3 CoreIR JSON")


def _resolve_validate_target(value: Path) -> tuple[Path, str | None]:
    """Resolve a filesystem path, falling back to a ``<scenario>[/<case>]`` catalog ref."""
    from trulab.protocol.errors import RegistryError
    from trulab.scenario import parse_scenario_ref, scenario_path

    path = Path(value)
    if path.exists() or path.is_symlink():
        return path, None
    try:
        _scenario_name, case_name = parse_scenario_ref(str(path))
    except RegistryError:
        return path, None
    return scenario_path(str(path)), case_name


def _handle_catalog(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    from trulab.protocol.errors import RegistryError
    from trulab.scenario import (
        clone_to_workdir,
        delete_case,
        list_cases,
        list_catalog,
        parse_scenario_ref,
        save_case,
        save_scenario,
    )

    try:
        if args.scenario_action == "init":
            from trulab.cli.scenario_authoring import init_scenario

            result = init_scenario(args)
            print(
                f"CREATED {result['name']} at {result['path'].resolve()} "
                f"(agents={','.join(result['agents'])}; tasks={result['tasks']}; "
                f"files={len(result['files'])}; fingerprint={result['fingerprint']})"
            )
            _print_save_warnings(result["warnings"])
            if result["custom_code_path"]:
                print(f"Custom Code escape hatch: {result['custom_code_path'].resolve()}")
                print(f"Apply Custom Code:        trulab scenario code apply {result['name']} {result['custom_code_path']}")
            else:
                print(f"Extend via escape hatch:  trulab scenario code export {result['name']} --out ./custom_code.py")
            print("Next steps:")
            print(f"  trulab scenario show {result['name']}")
            print(f"  trulab run DemoRun --scenario {result['name']} --non-interactive --idle-timeout 30 --duration 600")
            return
        if args.scenario_action == "show":
            from trulab.cli.scenario_authoring import format_scenario_overview

            print(format_scenario_overview(args.ref))
            return
        if args.scenario_action == "code":
            from trulab.cli.scenario_authoring import apply_custom_code, export_custom_code

            if args.code_action == "export":
                out_path = export_custom_code(args.ref, out=args.out)
                print(f"EXPORTED Custom Code template -> {out_path.resolve()}")
                print(f"Edit OVERRIDES and/or WorldHandler, then run: trulab scenario code apply {args.ref} {out_path}")
                return
            if args.code_action == "apply":
                result = apply_custom_code(args.ref, args.file)
                keys = ", ".join(result["override_keys"]) or "(none)"
                handler_info = result["handler_class"] if result["has_handler"] else "(none)"
                print(
                    f"APPLIED Custom Code to {result['ref']} "
                    f"(overrides: {keys}; handler: {handler_info}; fingerprint={result['fingerprint']})"
                )
                _print_save_warnings(result["warnings"])
                if result["has_handler"]:
                    print(f"Validate L2 handler: trulab world validate-handler {result['path']}")
                return
            parser.error("Unknown scenario code subcommand")
        if args.scenario_action == "list":
            scenarios = list_catalog()
            if not scenarios:
                from trulab.paths import missing_scenarios_guidance

                print(missing_scenarios_guidance())
                return
            for scenario in scenarios:
                print(
                    f"SCENARIO {scenario['name']} id={scenario['id']} "
                    f"version={scenario['version']} agents={scenario['agents_count']} "
                    f"tasks={scenario['tasks_count']} handler={int(scenario['has_handler'])} "
                    f"cases={len(scenario['cases'])}"
                )
                for case in scenario["cases"]:
                    print(
                        f"  CASE {case['ref']} id={case['id']} version={case['version']} "
                        f"agents={case['agents_count']} tasks={case['tasks_count']} "
                        f"handler={int(case['has_handler'])}"
                    )
            return
        if args.scenario_action == "save":
            result = save_scenario(args.path, args.name, overwrite=args.overwrite)
            print("SAVED " + result["ref"])
            _print_save_warnings(result["warnings"])
            return
        if args.case_action == "list":
            for case in list_cases(args.scenario):
                print(
                    f"CASE {case['ref']} id={case['id']} version={case['version']} "
                    f"agents={case['agents_count']} tasks={case['tasks_count']} "
                    f"handler={int(case['has_handler'])}"
                )
            return
        if args.case_action == "clone":
            destination = clone_to_workdir(args.ref, args.out)
            print(f"CLONED {args.ref} -> {destination}")
            return
        if args.case_action == "save":
            scenario_name, case_name = parse_scenario_ref(args.as_ref)
            if case_name is None:
                raise RegistryError("--as must be <scenario>/<case>")
            result = save_case(
                args.path,
                scenario_name,
                case_name,
                overwrite=args.overwrite,
            )
            print("SAVED " + result["ref"])
            _print_save_warnings(result["warnings"])
            return
        if args.case_action == "delete":
            scenario_name, case_name = parse_scenario_ref(args.ref)
            if case_name is None:
                raise RegistryError("Case reference must be <scenario>/<case>")
            if not args.yes:
                raise RegistryError("Deleting a Case requires --yes")
            delete_case(scenario_name, case_name)
            print(f"DELETED {scenario_name}/{case_name}")
            return
        parser.error("Unknown scenario subcommand")
    except (RegistryError, OSError, ValueError, zipfile.BadZipFile) as exc:
        parser.error(str(exc))


def handle(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    from trulab.protocol.errors import RegistryError
    from trulab.scenario import catalog_key, import_files, import_zip, load_template

    if args.command == "scenario" and args.scenario_action in {"init", "show", "code", "list", "save", "case"}:
        _handle_catalog(args, parser)
        return
    try:
        if args.command == "scenario" and args.scenario_action == "import":
            from trulab.paths import scenarios_root

            destination = scenarios_root()
            if not args.path.is_dir() and args.path.suffix.lower() == ".json":
                if _contains_user_symlink(args.path):
                    raise RegistryError("Scenario package path cannot be a symlink")
                print("IMPORTED " + str(import_files(args.path, destination, db_path=args.db)))
            else:
                if args.db is not None:
                    raise RegistryError("ZIP scenario packages cannot be used with --db")
                print("IMPORTED " + str(import_zip(args.path, destination)))
            return
        path, case_name = _resolve_validate_target(args.path)
        if _contains_user_symlink(path):
            raise RegistryError("Scenario package path cannot be a symlink")
        if case_name is not None:
            if args.db is not None:
                raise RegistryError("Case scenario packages cannot be used with --db")
            config, fingerprint, manifest = load_template(path, allow_cases_dir=False)
        elif not path.is_dir() and path.suffix.lower() == ".json":
            with tempfile.TemporaryDirectory(prefix="trulab-validate-") as temp:
                config, fingerprint, manifest = load_template(import_files(path, Path(temp), db_path=args.db))
        elif path.is_file():
            if args.db is not None:
                raise RegistryError("ZIP scenario packages cannot be used with --db")
            with tempfile.TemporaryDirectory(prefix="trulab-validate-") as temp:
                config, fingerprint, manifest = load_template(import_zip(path, Path(temp)))
        else:
            if args.db is not None:
                raise RegistryError("Directory scenario packages cannot be used with --db")
            config, fingerprint, manifest = load_template(path)
        print(f"VALID {catalog_key(manifest)}; fingerprint={fingerprint}")
        world = config.get("world") or {}
        agents = config.get("expanded_agents") or config.get("agents") or []
        adhoc = config.get("adhoc_channels", "off")
        print(
            f"groups={len(config.get('groups', []))} agents={len(agents)} "
            f"channels={len(config.get('channels', []))} tasks={len(config.get('tasks', []))} "
            f"task_templates={len(config.get('task_templates', {}))} events={len(config.get('events', []))} "
            f"adhoc_channels={adhoc}"
        )
        database = world.get("database") or {}
        files = world.get("files") or {}
        tables = database.get("tables") if isinstance(database, dict) else {}
        file_items = files.get("items") if isinstance(files, dict) else {}
        file_collections = files.get("collections") if isinstance(files, dict) else {}
        workspaces = world.get("workspaces") if isinstance(world, dict) else {}
        mounts = world.get("mounts") if isinstance(world, dict) else {}
        table_count = len(tables) if isinstance(tables, dict) else 0
        file_count = (len(file_items) if isinstance(file_items, dict) else 0) + (
            len(file_collections) if isinstance(file_collections, dict) else 0
        )
        print(
            f"database={int(isinstance(world, dict) and world.get('database') is not None)} "
            f"tables={table_count} "
            f"files={file_count} "
            f"workspaces={len(workspaces) if isinstance(workspaces, dict) else 0} "
            f"handler={int(bool(isinstance(world, dict) and world.get('handler')))} "
            f"mounts={len(mounts) if isinstance(mounts, dict) else 0}"
        )
        for warning in config.get("warnings") or []:
            if isinstance(warning, dict):
                print(f"WARNING [{warning.get('code')}]: {warning.get('message')}")
        if getattr(args, "resolved", False):
            ir = config.get("ir")
            if ir is None or not hasattr(ir, "to_dict"):
                raise RegistryError("resolved Core IR is missing")
            print(json.dumps(ir.to_dict(), ensure_ascii=False, indent=2))
    except (RegistryError, OSError, ValueError, zipfile.BadZipFile) as exc:
        parser.error(str(exc))
