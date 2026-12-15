"""CLI scenario authoring (`scenario init`), inspection (`scenario show`), and Code Escape Hatch (`scenario code`)."""
from __future__ import annotations

import copy
import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from trulab.paths import scenarios_root, validate_external_scenarios_dir
from trulab.protocol.errors import RegistryError
from trulab.scenario.catalog import SLUG_RE, list_cases
from trulab.scenario.escape_hatch import (
    apply_escape_hatch_overrides,
    parse_escape_hatch,
    render_escape_hatch_template,
)
from trulab.scenario.loader import load_template, parse_scenario_ref, scenario_path
from trulab.scenario.package import load_manifest

_AGENT_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")


def _task_title_from_description(description: str, index: int) -> str:
    """Derive a concise task title from a user-provided short description."""
    first_line = description.strip().splitlines()[0].strip() if description.strip() else ""
    if not first_line:
        return f"Task {index}"
    if len(first_line) <= 72:
        return first_line
    return first_line[:69].rstrip() + "..."


def init_scenario(args) -> dict[str, Any]:
    """Create and validate a minimal v3.0 Scenario from explicit user-supplied agents, tasks, and optional files."""
    name = args.name
    if not SLUG_RE.fullmatch(name):
        raise RegistryError(
            f"Invalid Scenario name {name!r}: must be 1-40 lowercase letters, digits, underscores, or hyphens, starting with a letter."
        )

    raw_agents = [a.strip() for a in (args.with_agent or []) if isinstance(a, str) and a.strip()]
    raw_tasks = [t.strip() for t in (args.with_task or []) if isinstance(t, str) and t.strip()]
    if not raw_agents or not raw_tasks:
        missing = []
        if not raw_agents:
            missing.append("--with-agent <Name>")
        if not raw_tasks:
            missing.append("--with-task <Description>")
        raise RegistryError(
            f"Creating a Scenario requires {' and '.join(missing)}.\n"
            "Example:\n"
            f"  trulab scenario init {name} --with-agent Editor --with-task \"Verify and update the target record\"\n"
            "Optional flags: --with-file <path> (repeatable), --custom_code (attach escape-hatch template), --overwrite.\n"
            "Run 'trulab guide scenario' for full details."
        )

    seen_agents: set[str] = set()
    agents: list[dict[str, Any]] = []
    for agent_name in raw_agents:
        if not _AGENT_NAME_RE.fullmatch(agent_name):
            raise RegistryError(
                f"Invalid agent name {agent_name!r}: must start with a letter and use only letters, digits, underscores, or hyphens."
            )
        if agent_name in seen_agents:
            raise RegistryError(f"Duplicate agent name: {agent_name!r}")
        seen_agents.add(agent_name)
        agents.append({"name": agent_name})

    tasks: list[dict[str, Any]] = [
        {"title": _task_title_from_description(desc, idx), "instruction": desc}
        for idx, desc in enumerate(raw_tasks, 1)
    ]

    files_to_copy: list[tuple[Path, str]] = []
    seen_filenames: set[str] = set()
    for raw_file in args.with_file or []:
        source_path = Path(raw_file).expanduser().resolve()
        if not source_path.is_file() or source_path.is_symlink():
            raise RegistryError(f"File not found (or is a symbolic link): {raw_file}")
        filename = source_path.name
        if filename.startswith("."):
            raise RegistryError(f"Hidden files are not allowed in scenario packages: {filename}")
        if filename in seen_filenames:
            raise RegistryError(f"Duplicate filename in --with-file: {filename}")
        seen_filenames.add(filename)
        files_to_copy.append((source_path, filename))

    root = validate_external_scenarios_dir(args.root) if getattr(args, "root", None) is not None else scenarios_root()
    dest = root / name
    if dest.exists() or dest.is_symlink():
        if not args.overwrite:
            raise RegistryError(f"Scenario '{name}' already exists at {dest}. Pass --overwrite to replace it.")
        if dest.is_symlink():
            raise RegistryError(f"Refusing to overwrite symbolic link: {dest}")

    title = name.replace("_", " ").replace("-", " ").title()
    manifest: dict[str, Any] = {
        "schema_version": "3.0",
        "id": name,
        "version": "1.0.0",
        "title": title,
        "description": f"Scenario {name} ({len(agents)} agent(s), {len(tasks)} task(s)).",
        "license": "MIT",
        "config": {
            "agents": agents,
            "tasks": tasks,
        },
    }

    with tempfile.TemporaryDirectory(prefix="trulab-init-") as tmp:
        stage = Path(tmp) / name
        stage.mkdir(parents=True)
        if files_to_copy:
            public_dir = stage / "world" / "public"
            public_dir.mkdir(parents=True)
            for source_path, filename in files_to_copy:
                shutil.copy2(source_path, public_dir / filename)
        (stage / "scenario.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        validated_cfg, fingerprint, _ = load_template(stage)
        warnings = validated_cfg.get("warnings") or []

        root.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(stage, dest)

    custom_code_path: Path | None = None
    if args.custom_code:
        examples_dir = dest / "examples"
        examples_dir.mkdir(parents=True, exist_ok=True)
        custom_code_path = examples_dir / "scenario_custom_code.py"
        custom_code_path.write_text(render_escape_hatch_template(title), encoding="utf-8")

    return {
        "name": name,
        "path": dest,
        "agents": [a["name"] for a in agents],
        "tasks": len(tasks),
        "files": [f"public/{fn}" for _, fn in files_to_copy],
        "fingerprint": fingerprint,
        "warnings": warnings,
        "custom_code_path": custom_code_path,
    }


def format_scenario_overview(ref: str, *, root: Path | None = None) -> str:
    """Render a crisp terminal overview of a Scenario or Case (CLI equivalent of catalog detail)."""
    resolved_root = validate_external_scenarios_dir(root) if root is not None else scenarios_root()
    scenario_name, case_name = parse_scenario_ref(ref)
    target = scenario_path(ref, resolved_root)
    manifest = load_manifest(target)
    cfg = manifest.get("config") or {}
    world = cfg.get("world") if isinstance(cfg.get("world"), dict) else {}

    lines = [
        f"{'CASE' if case_name else 'SCENARIO'} {ref}",
        f"Title: {manifest.get('title')}  (id={manifest.get('id')} v{manifest.get('version')})",
        f"Path:  {target.resolve()}",
        f"About: {manifest.get('description')}",
    ]
    briefing = cfg.get("briefing")
    if isinstance(briefing, str) and briefing.strip():
        preview = briefing.strip().splitlines()[0]
        if len(preview) > 120:
            preview = preview[:117] + "..."
        lines.append(f"Briefing: {preview}")

    agents = cfg.get("agents") or []
    lines.append(f"\nAgents ({len(agents)}):")
    for agent in agents:
        groups = ", ".join(agent.get("groups") or []) or "-"
        count = f" x{agent['count']}" if agent.get("count", 1) != 1 else ""
        status = " [disabled]" if agent.get("enabled") is False else ""
        role = f" — {agent['role']}" if agent.get("role") else ""
        lines.append(f"  - {agent['name']}{count} (groups: {groups}){status}{role}")

    channels = cfg.get("channels") or []
    default_ch = cfg.get("default_channel", True)
    adhoc = cfg.get("adhoc_channels", "off")
    lines.append(f"\nChannels ({len(channels)} declared · default_channel={default_ch} · adhoc={adhoc}):")
    for ch in channels:
        members = ", ".join(ch.get("members") or ch.get("groups") or ch.get("agents") or [])
        lines.append(f"  - #{ch['name']} (members: {members}, wake={ch.get('wake_mode', 'all')})")

    public_dir = target / "world" / "public"
    public_files = (
        sorted(p.relative_to(public_dir).as_posix() for p in public_dir.rglob("*") if p.is_file() and not p.is_symlink())
        if public_dir.is_dir()
        else []
    )
    lines.append("\nWorld:")
    if not world and not public_files:
        lines.append("  (none)")
    else:
        db = world.get("database")
        if isinstance(db, dict):
            seed = db.get("db") or db.get("seed_sql") or "-"
            tables = ", ".join(sorted((db.get("tables") or {}).keys())) or "(introspected via defaults)"
            lines.append(f"  - Database: seed={seed} · tables={tables}")
        files = world.get("files")
        if isinstance(files, dict):
            items = sorted((files.get("items") or {}).keys())
            colls = sorted((files.get("collections") or {}).keys())
            lines.append(f"  - Files: items={items or '[]'} · collections={colls or '[]'}")
        if public_files:
            lines.append(f"  - Public files (auto read-only): {', '.join(f'public/{f}' for f in public_files)}")
        workspaces = world.get("workspaces")
        if isinstance(workspaces, dict) and workspaces:
            ws_desc = ", ".join(f"{k}({v.get('mode')})" for k, v in workspaces.items())
            lines.append(f"  - Workspaces: {ws_desc}")
        mounts = world.get("mounts")
        if isinstance(mounts, dict) and mounts:
            m_desc = ", ".join(f"{k}({v.get('preset') or v.get('type')})" for k, v in mounts.items())
            lines.append(f"  - Mounts: {m_desc}")
        handler_rel = world.get("handler")
        if handler_rel:
            handler_file = target / handler_rel
            detail = handler_rel
            if handler_file.is_file():
                try:
                    summary = parse_escape_hatch(handler_file.read_text(encoding="utf-8")).get("handler_summary")
                    if summary:
                        detail = (
                            f"{handler_rel} ({summary['class_name']}: "
                            f"actions={len(summary.get('actions') or [])}, "
                            f"queries={len(summary.get('queries') or [])}, "
                            f"guards={len(summary.get('guards') or [])}, "
                            f"invariants={len(summary.get('invariants') or [])})"
                        )
                except Exception:
                    pass
            lines.append(f"  - L2 Handler: {detail}")

    tasks = cfg.get("tasks") or []
    events = cfg.get("events") or []
    lines.append(f"\nTasks ({len(tasks)}) & Events ({len(events)}):")
    for idx, task in enumerate(tasks[:8], 1):
        who = task.get("assignee") or (", ".join(task.get("eligible") or []) or "default")
        lines.append(f"  {idx}. {task.get('title') or task.get('template')} (target: {who})")
    if len(tasks) > 8:
        lines.append(f"  ... and {len(tasks) - 8} more task(s)")
    for ev in events[:5]:
        trig = ev.get("trigger") or {}
        lines.append(f"  - event {ev.get('id')}: trigger={trig.get('type')} blocking={bool(ev.get('blocking', False))}")

    if case_name is None:
        cases = list_cases(scenario_name, root=resolved_root)
        lines.append(f"\nSaved Cases ({len(cases)}):")
        if cases:
            for item in cases:
                lines.append(f"  - {item['ref']} ({item['title']})")
        else:
            lines.append("  (none — clone one with: trulab scenario case clone " + scenario_name + " --out ./work_case)")

    lines.append("\nCode Escape Hatch:")
    lines.append(f"  Export template: trulab scenario code export {ref} --out ./custom_code.py")
    lines.append(f"  Apply changes:   trulab scenario code apply {ref} ./custom_code.py")
    return "\n".join(lines)


def export_custom_code(ref: str, *, out: Path | None = None, root: Path | None = None) -> Path:
    """Export a single Custom Code (.py) escape-hatch file (L1 OVERRIDES template + existing L2 WorldHandler)."""
    resolved_root = validate_external_scenarios_dir(root) if root is not None else scenarios_root()
    target = scenario_path(ref, resolved_root)
    manifest = load_manifest(target)
    title = manifest.get("title") or ref
    source = render_escape_hatch_template(title)
    handler_rel = (manifest.get("config") or {}).get("world", {}).get("handler")
    if isinstance(handler_rel, str) and handler_rel.strip():
        handler_path = target / handler_rel
        if handler_path.is_file():
            existing = handler_path.read_text(encoding="utf-8")
            if "OVERRIDES" in existing:
                source = existing
            else:
                source = source.rstrip() + "\n\n# --- Existing L2 WorldHandler ---\n" + existing
    destination = Path(out) if out is not None else Path(f"{ref.replace('/', '_')}_custom_code.py")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(source, encoding="utf-8")
    return destination


def apply_custom_code(ref: str, code_file: Path, *, root: Path | None = None) -> dict[str, Any]:
    """Statically parse Custom Code (.py), merge L1 OVERRIDES, attach any L2 WorldHandler, and validate."""
    resolved_root = validate_external_scenarios_dir(root) if root is not None else scenarios_root()
    target = scenario_path(ref, resolved_root)
    source_path = Path(code_file)
    if not source_path.is_file() or source_path.is_symlink():
        raise RegistryError(f"Custom Code file not found: {source_path}")
    raw_source = source_path.read_text(encoding="utf-8")
    try:
        parsed = parse_escape_hatch(raw_source)
    except ValueError as exc:
        raise RegistryError(f"Invalid Custom Code: {exc}") from exc

    manifest = load_manifest(target)
    updated_manifest = copy.deepcopy(manifest)
    overrides = parsed.get("overrides") or {}
    if overrides:
        updated_manifest["config"] = apply_escape_hatch_overrides(updated_manifest.get("config") or {}, overrides)

    if parsed.get("has_handler"):
        world = updated_manifest.setdefault("config", {}).setdefault("world", {})
        if not isinstance(world, dict):
            raise RegistryError("config.world must be an object when attaching a WorldHandler")
        world["handler"] = "world/handler.py"

    _, case_name = parse_scenario_ref(ref)
    with tempfile.TemporaryDirectory(prefix="trulab-apply-code-") as tmp:
        stage = Path(tmp) / "pkg"
        shutil.copytree(
            target,
            stage,
            ignore=shutil.ignore_patterns("cases", "__pycache__", "*.pyc"),
        )
        (stage / "scenario.json").write_text(
            json.dumps(updated_manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        if parsed.get("has_handler"):
            (stage / "world").mkdir(parents=True, exist_ok=True)
            (stage / "world" / "handler.py").write_text(raw_source, encoding="utf-8")
        validated_cfg, fingerprint, _ = load_template(stage, allow_cases_dir=(case_name is None))

    (target / "scenario.json").write_text(
        json.dumps(updated_manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if parsed.get("has_handler"):
        (target / "world").mkdir(parents=True, exist_ok=True)
        (target / "world" / "handler.py").write_text(raw_source, encoding="utf-8")

    return {
        "ref": ref,
        "path": target,
        "override_keys": parsed.get("override_keys") or [],
        "has_handler": bool(parsed.get("has_handler")),
        "handler_class": parsed.get("handler_class"),
        "handler_summary": parsed.get("handler_summary"),
        "fingerprint": fingerprint,
        "warnings": validated_cfg.get("warnings") or [],
    }
