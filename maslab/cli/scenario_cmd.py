from __future__ import annotations

"""Offline scenario validate and import commands."""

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


def add_scenario(sub: argparse._SubParsersAction) -> None:
    packages = sub.add_parser("scenario", help="Validate/import declarative public scenario packages")
    package_actions = packages.add_subparsers(dest="scenario_action", required=True)
    check = package_actions.add_parser("validate")
    check.add_argument("path", type=Path)
    check.add_argument("--db", type=Path, default=None, help="Companion SQLite (.sqlite/.db/.sqlite3) or SQL (.sql) file for a scenario.json")
    check.add_argument("--resolved", action="store_true", help="Print canonical resolved v3 CoreIR JSON")
    upload = package_actions.add_parser("import")
    upload.add_argument("path", type=Path)
    upload.add_argument("--destination", type=Path, default=Path("scenarios"))
    upload.add_argument("--db", type=Path, default=None, help="Companion SQLite (.sqlite/.db/.sqlite3) or SQL (.sql) file for a scenario.json")


def add_validate(sub: argparse._SubParsersAction) -> None:
    validate = sub.add_parser("validate", help="Validate a scenario directory, ZIP, or scenario.json (+ --db) offline")
    validate.add_argument("path", type=Path)
    validate.add_argument("--db", type=Path, default=None, help="Companion SQLite (.sqlite/.db/.sqlite3) or SQL (.sql) file for a scenario.json")
    validate.add_argument("--resolved", action="store_true", help="Print canonical resolved v3 CoreIR JSON")


def handle(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    from maslab.protocol.errors import RegistryError
    from maslab.scenario import catalog_key, import_files, import_zip, load_template

    try:
        if args.db is not None and _contains_user_symlink(args.db):
            raise RegistryError("数据库文件路径不能是符号链接")
        if args.command == "scenario" and args.scenario_action == "import":
            if not args.path.is_dir() and args.path.suffix.lower() == ".json":
                if _contains_user_symlink(args.path):
                    raise RegistryError("场景包路径不能是符号链接")
                print("IMPORTED " + str(import_files(args.path, args.destination, db_path=args.db)))
            else:
                if args.db is not None:
                    raise RegistryError("ZIP 场景包不支持与 --db 同用")
                print("IMPORTED " + str(import_zip(args.path, args.destination)))
            return
        path = args.path
        if _contains_user_symlink(path):
            raise RegistryError("场景包路径不能是符号链接")
        if not path.is_dir() and path.suffix.lower() == ".json":
            with tempfile.TemporaryDirectory(prefix="maslab-validate-") as temp:
                config, fingerprint, manifest = load_template(import_files(path, Path(temp), db_path=args.db))
        elif path.is_file():
            if args.db is not None:
                raise RegistryError("ZIP 场景包不支持与 --db 同用")
            with tempfile.TemporaryDirectory(prefix="maslab-validate-") as temp:
                config, fingerprint, manifest = load_template(import_zip(path, Path(temp)))
        else:
            if args.db is not None:
                raise RegistryError("目录场景包不支持与 --db 同用")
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
        documents = world.get("documents") or {}
        tables = database.get("tables") if isinstance(database, dict) else {}
        doc_items = documents.get("items") if isinstance(documents, dict) else {}
        doc_collections = documents.get("collections") if isinstance(documents, dict) else {}
        workspaces = world.get("workspaces") if isinstance(world, dict) else {}
        mounts = world.get("mounts") if isinstance(world, dict) else {}
        table_count = len(tables) if isinstance(tables, dict) else 0
        doc_count = (len(doc_items) if isinstance(doc_items, dict) else 0) + (
            len(doc_collections) if isinstance(doc_collections, dict) else 0
        )
        print(
            f"database={int(isinstance(world, dict) and world.get('database') is not None)} "
            f"tables={table_count} "
            f"docs={doc_count} "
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
                raise RegistryError("resolved CoreIR 缺失")
            print(json.dumps(ir.to_dict(), ensure_ascii=False, indent=2))
    except (RegistryError, OSError, ValueError, zipfile.BadZipFile) as exc:
        parser.error(str(exc))
