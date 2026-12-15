"""Scenario-aware ``world/handler.py`` scaffold and context-block sync."""
from __future__ import annotations

import ast
import hashlib
import json
import keyword
import os
from pathlib import Path
import re
import stat
from typing import Any, Iterable

from trulab.protocol.agents import collect_and_expand_agents
from trulab.protocol.errors import RegistryError
from trulab.world.store import WORLD_DIR, check_under, safe_world_rel
from trulab.world.tooling.introspect import inspect_database


CONTEXT_START_PREFIX = "# === TRULAB SCENARIO CONTEXT"
CONTEXT_END = "# === END TRULAB SCENARIO CONTEXT ==="
_CONTEXT_RE = re.compile(
    r"# === TRULAB SCENARIO CONTEXT[^\n]* ===\n.*?# === END TRULAB SCENARIO CONTEXT ===",
    re.DOTALL,
)
_EXTERNAL_PREFIXES = frozenset({"db", "file", "ws"})


def to_const_name(name: str) -> str:
    """Turn an arbitrary label into a safe uppercase Python constant name."""
    text = re.sub(r"[^A-Za-z0-9]+", "_", str(name)).strip("_")
    if not text:
        text = "ITEM"
    if text[0].isdigit() or keyword.iskeyword(text):
        text = "_" + text
    return text.upper()


def _assign_const_names(names: Iterable[str]) -> list[tuple[str, str]]:
    """Pair each raw name with a unique constant identifier (``_2``, ``_3``, ...)."""
    used: set[str] = set()
    assigned: list[tuple[str, str]] = []
    for name in names:
        base = to_const_name(name)
        candidate = base
        suffix = 2
        while candidate in used:
            candidate = f"{base}_{suffix}"
            suffix += 1
        used.add(candidate)
        assigned.append((candidate, name))
    return assigned


def _unique_strs(values: Iterable[Any]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if not isinstance(value, str) or value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out


def _py_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _emit_class(class_name: str, pairs: list[tuple[str, str]], *, prefix: str = "") -> str:
    lines = [f"class {class_name}:"]
    if not pairs:
        lines.append("    pass")
        return "\n".join(lines)
    for const, raw in pairs:
        lines.append(f"    {const} = {_py_string(prefix + raw)}")
    return "\n".join(lines)


def _emit_value_class(class_name: str, pairs: list[tuple[str, str]]) -> str:
    return _emit_class(class_name, pairs)


def _emit_columns(table_pairs: list[tuple[str, str]], columns_by_table: dict[str, list[str]]) -> str:
    lines = ["class Columns:"]
    if not table_pairs:
        lines.append("    pass")
        return "\n".join(lines)
    for const, table in table_pairs:
        lines.append(f"    class {const}:")
        col_pairs = _assign_const_names(columns_by_table.get(table) or [])
        if not col_pairs:
            lines.append("        pass")
            continue
        for col_const, col_name in col_pairs:
            lines.append(f"        {col_const} = {_py_string(col_name)}")
    return "\n".join(lines)


def _public_files(template: Path) -> list[str]:
    root = template / WORLD_DIR / "public"
    if not root.exists():
        return []
    if root.is_symlink() or not root.is_dir():
        raise RegistryError("world/public must be a directory and must not be a symbolic link")
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        kept: list[str] = []
        for dirname in list(dirnames):
            path = current / dirname
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                raise RegistryError(f"world/public must not contain symbolic links: {rel}")
            if dirname.startswith("."):
                continue
            kept.append(dirname)
        dirnames[:] = kept
        for filename in filenames:
            path = current / filename
            rel = path.relative_to(root).as_posix()
            if filename.startswith(".") or any(part.startswith(".") for part in Path(rel).parts):
                continue
            if path.is_symlink():
                raise RegistryError(f"world/public must not contain symbolic links: {rel}")
            try:
                info = path.lstat()
            except OSError as exc:
                raise RegistryError(f"Cannot read world/public file: {rel}") from exc
            if stat.S_ISREG(info.st_mode):
                found.append("public/" + rel)
    found.sort()
    return found[:50]


def _expanded_agents_and_groups(config: dict[str, Any]) -> tuple[list[str], list[str]]:
    raw_agents = config.get("agents") or []
    if not isinstance(raw_agents, list):
        raise RegistryError("agents must be a list")
    expanded, _agent_names, _pool_names, all_groups = collect_and_expand_agents(raw_agents)
    return [agent["name"] for agent in expanded], sorted(all_groups)


def _channel_names(config: dict[str, Any]) -> list[str]:
    channels = config.get("channels") or []
    if not isinstance(channels, list):
        return []
    names: list[str] = []
    for channel in channels:
        if isinstance(channel, dict) and isinstance(channel.get("name"), str):
            names.append(channel["name"])
    return _unique_strs(names)


def _output_paths(manifest: dict[str, Any]) -> list[str]:
    outputs = manifest.get("outputs") or []
    if not isinstance(outputs, list):
        return []
    paths: list[str] = []
    for item in outputs:
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            paths.append(item["path"])
    return paths


def _database_tables(template: Path, world: dict[str, Any]) -> list[dict[str, Any]]:
    database = world.get("database")
    if not isinstance(database, dict):
        return []
    source_rel = database.get("seed_sql") or database.get("db")
    if not isinstance(source_rel, str) or not source_rel:
        return []
    rel = safe_world_rel(source_rel, "world.database")
    path = template / rel
    check_under(path, template / WORLD_DIR)
    info = inspect_database(path)
    tables = info.get("tables") or []
    return [table for table in tables if isinstance(table, dict) and isinstance(table.get("name"), str)]


def _file_ids(world: dict[str, Any]) -> tuple[list[str], list[str]]:
    files = world.get("files")
    if not isinstance(files, dict):
        return [], []
    items = files.get("items") if isinstance(files.get("items"), dict) else {}
    collections = files.get("collections") if isinstance(files.get("collections"), dict) else {}
    file_ids = [key for key in items.keys() if isinstance(key, str)]
    col_ids = [key for key in collections.keys() if isinstance(key, str)]
    return file_ids, col_ids


def _workspace_ids(world: dict[str, Any]) -> list[str]:
    raw = world.get("workspaces")
    if not isinstance(raw, dict):
        return []
    return [key for key in raw if isinstance(key, str)]


def _mount_names(world: dict[str, Any]) -> set[str]:
    mounts = world.get("mounts")
    if not isinstance(mounts, dict):
        return set()
    return {key for key in mounts.keys() if isinstance(key, str)}


def _is_ignored_op(op_name: str, *, mounts: set[str]) -> bool:
    head, sep, _rest = op_name.partition(".")
    if sep and head in _EXTERNAL_PREFIXES | mounts:
        return True
    return False


def _task_state_names(config: dict[str, Any]) -> list[str]:
    """State names from ``task_machine.states``, or the built-in open/claimed/done set."""
    task_machine = config.get("task_machine")
    states = task_machine.get("states") if isinstance(task_machine, dict) else None
    if isinstance(states, dict) and states:
        names = [name for name in states if isinstance(name, str) and name]
        if names:
            return names
    return ["open", "claimed", "done"]


def _iter_transition_guards(task_machine: Any) -> Iterable[str]:
    if not isinstance(task_machine, dict):
        return
    transitions = task_machine.get("transitions") or {}
    if not isinstance(transitions, dict):
        return
    for transition in transitions.values():
        if not isinstance(transition, dict):
            continue
        guard = transition.get("guard")
        if isinstance(guard, str):
            op_name = guard.strip()
            if op_name:
                yield op_name
            continue
        if not isinstance(guard, dict) or guard.get("type") == "file":
            continue
        if guard.get("type") == "world" and isinstance(guard.get("op"), str):
            op_name = guard["op"].strip()
            if op_name:
                yield op_name


def _custom_ops(config: dict[str, Any], *, mounts: set[str]) -> tuple[list[str], list[str]]:
    guards: list[str] = []
    actions: list[str] = []
    seen: set[str] = set()

    def add_guard(op_name: str) -> None:
        if not op_name or op_name in seen or _is_ignored_op(op_name, mounts=mounts):
            return
        seen.add(op_name)
        guards.append(op_name)

    def add_action(op_name: str) -> None:
        if not op_name or op_name in seen or _is_ignored_op(op_name, mounts=mounts):
            return
        seen.add(op_name)
        actions.append(op_name)

    for op_name in _iter_transition_guards(config.get("task_machine")):
        add_guard(op_name)
    events = config.get("events") or []
    if isinstance(events, list):
        for event in events:
            if not isinstance(event, dict):
                continue
            trigger = event.get("trigger")
            if isinstance(trigger, dict) and trigger.get("type") == "world" and isinstance(trigger.get("op"), str):
                add_guard(trigger["op"].strip())
            event_actions = event.get("actions") or []
            if not isinstance(event_actions, list):
                continue
            for action in event_actions:
                if isinstance(action, dict) and action.get("type") == "world_call" and isinstance(action.get("op"), str):
                    add_action(action["op"].strip())
    return guards, actions


def _handler_class_name(manifest: dict[str, Any], template: Path) -> str:
    raw = manifest.get("id") if isinstance(manifest.get("id"), str) and manifest.get("id") else template.name
    parts = re.findall(r"[A-Za-z0-9]+", str(raw))
    if not parts:
        parts = ["Scenario"]
    name = "".join(part[:1].upper() + part[1:] for part in parts)
    if not name or name[0].isdigit():
        name = "Scenario" + name
    if not name.endswith("Handler"):
        name += "Handler"
    if keyword.iskeyword(name) or not name.isidentifier():
        name = "Scenario" + name
    return name


def _method_name(op_name: str, used: set[str]) -> tuple[str, str | None]:
    explicit: str | None = None
    ident = op_name
    if not ident.isidentifier() or keyword.iskeyword(ident):
        explicit = op_name
        ident = "op_" + re.sub(r"[^0-9A-Za-z_]", "_", op_name)
        if not ident.isidentifier() or keyword.iskeyword(ident) or ident[0].isdigit():
            ident = "op_" + ident
    base = ident
    suffix = 2
    while ident in used:
        ident = f"{base}_{suffix}"
        suffix += 1
    used.add(ident)
    return ident, explicit


def _emit_stub(kind: str, op_name: str, used: set[str]) -> str:
    def_name, explicit = _method_name(op_name, used)
    name_arg = f"name={explicit!r}, " if explicit is not None else ""
    if kind == "guard":
        return (
            f"    @guard({name_arg}summary=\"TODO: implement world guard\")\n"
            f"    def {def_name}(self) -> bool:\n"
            f"        return False\n"
        )
    return (
        f"    @action({name_arg}roles=[\"system\"], summary=\"TODO: implement event world action\")\n"
        f"    def {def_name}(self, actor: Actor) -> dict[str, Any]:\n"
        f"        return {{\"ok\": True}}\n"
    )


def _emit_handler_class(class_name: str, guards: list[str], actions: list[str]) -> str:
    used = {class_name}
    methods: list[str] = []
    for op_name in guards:
        methods.append(_emit_stub("guard", op_name, used))
    for op_name in actions:
        methods.append(_emit_stub("action", op_name, used))
    if not methods:
        status_name, _explicit = _method_name("world_status", used)
        methods.append(
            "    @query(summary=\"Describe world state\")\n"
            f"    def {status_name}(self) -> dict[str, Any]:\n"
            "        return {\"ok\": True}\n"
        )
    body = "\n".join(methods).rstrip() + "\n"
    return (
        f"class {class_name}(WorldHandler):\n"
        "    \"\"\"L2 world handler scaffold generated from the scenario manifest.\"\"\"\n"
        "\n"
        f"{body}"
    )


def _read_scenario_manifest(template: Path) -> dict[str, Any]:
    """Read ``scenario.json`` with a JSON load and a dict check."""
    path = Path(template) / "scenario.json"
    if not path.is_file():
        raise RegistryError("Scenario package root is missing scenario.json")
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise RegistryError("Scenario manifest is not valid UTF-8 JSON") from exc
    if not isinstance(loaded, dict):
        raise RegistryError("Scenario manifest must be an object")
    return loaded


def _load_config(template: Path, manifest: dict[str, Any] | None) -> tuple[dict[str, Any], dict[str, Any]]:
    if manifest is None:
        manifest = _read_scenario_manifest(template)
    if not isinstance(manifest, dict):
        raise RegistryError("Scenario manifest must be an object")
    config = manifest.get("config")
    if not isinstance(config, dict):
        raise RegistryError("config must be an object")
    return manifest, config


def build_context_block(template: Path, *, manifest: dict[str, Any] | None = None) -> tuple[str, str]:
    """Build the delimited scenario constant block and its 12-hex context hash."""
    template = Path(template)
    manifest, config = _load_config(template, manifest)
    world = config.get("world") if isinstance(config.get("world"), dict) else {}
    agent_names, group_names = _expanded_agents_and_groups(config)
    channel_names = _channel_names(config)
    output_paths = _output_paths(manifest)
    public_files = _public_files(template)
    tables = _database_tables(template, world)
    file_ids, collection_ids = _file_ids(world)
    workspace_ids = _workspace_ids(world)
    table_pairs = _assign_const_names([table["name"] for table in tables])
    columns_by_table = {
        table["name"]: [col["name"] for col in table.get("columns") or [] if isinstance(col, dict) and isinstance(col.get("name"), str)]
        for table in tables
    }
    chunks = [
        _emit_class("Groups", _assign_const_names(group_names), prefix="group:"),
        _emit_class("Agents", _assign_const_names(agent_names), prefix="agent:"),
        _emit_value_class("Channels", _assign_const_names(channel_names)),
        _emit_value_class("Tables", table_pairs),
        _emit_columns(table_pairs, columns_by_table),
        _emit_value_class("Files", _assign_const_names(file_ids)),
        _emit_value_class("FileCollections", _assign_const_names(collection_ids)),
        _emit_value_class("Workspaces", _assign_const_names(workspace_ids)),
        _emit_value_class("WorkspaceOutputs", _assign_const_names(output_paths)),
        _emit_value_class("WorkspaceFiles", _assign_const_names(public_files)),
    ]
    inner = "\n\n".join(chunks) + "\n"
    context_hash = hashlib.sha256(inner.encode("utf-8")).hexdigest()[:12]
    block = (
        f"{CONTEXT_START_PREFIX} (auto-generated; context_hash={context_hash}) ===\n"
        f"{inner}"
        f"{CONTEXT_END}"
    )
    return block, context_hash


def _insert_context_block(source: str, block_text: str) -> str:
    """Insert ``block_text`` after a leading docstring and future import, or at the top."""
    block = block_text if block_text.endswith("\n") else block_text + "\n"
    try:
        tree = ast.parse(source)
    except SyntaxError:
        sep = "\n" if source and not source.startswith("\n") else ""
        return block + sep + source
    index = 0
    body = list(tree.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(getattr(body[0], "value", None), ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        index = 1
    if index < len(body):
        node = body[index]
        if isinstance(node, ast.ImportFrom) and node.module == "__future__" and int(getattr(node, "level", 0) or 0) == 0:
            if any(alias.name == "annotations" for alias in node.names):
                index += 1
    if index == 0:
        sep = "\n" if source and not source.startswith("\n") else ""
        return block + sep + source
    last = body[index - 1]
    end_line = int(getattr(last, "end_lineno", None) or last.lineno)
    lines = source.splitlines(keepends=True)
    head = "".join(lines[:end_line])
    tail = "".join(lines[end_line:])
    if head and not head.endswith("\n"):
        head += "\n"
    if not head.endswith("\n\n"):
        head += "\n"
    glue = "" if tail.startswith("\n") or not tail else "\n"
    return head + block + glue + tail


def _merge_existing(existing: str, block_text: str) -> str:
    match = _CONTEXT_RE.search(existing)
    if match is not None:
        return existing[: match.start()] + block_text + existing[match.end() :]
    return _insert_context_block(existing, block_text)


def _fresh_source(block_text: str, class_name: str, guards: list[str], actions: list[str]) -> str:
    class_src = _emit_handler_class(class_name, guards, actions)
    return (
        "from __future__ import annotations\n"
        "\n"
        "from typing import Any\n"
        "\n"
        "from trulab.world_sdk import Actor, WorldHandler, WorldError, action, guard, invariant, query\n"
        "\n"
        f"{block_text}\n"
        "\n"
        f"{class_src}"
    )


def generate_handler_scaffold(
    template: Path,
    *,
    existing_code: str | None = None,
    manifest: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Return ``(source, context_hash)`` for a new handler or a context-only sync."""
    template = Path(template)
    manifest, config = _load_config(template, manifest)
    block_text, context_hash = build_context_block(template, manifest=manifest)
    if existing_code is not None:
        return _merge_existing(existing_code, block_text), context_hash
    world = config.get("world") if isinstance(config.get("world"), dict) else {}
    mounts = _mount_names(world)
    guards, actions = _custom_ops(config, mounts=mounts)
    class_name = _handler_class_name(manifest, template)
    return _fresh_source(block_text, class_name, guards, actions), context_hash
