"""Four-stage upload checks for scenario ``world/handler.py`` files."""
from __future__ import annotations

import ast
import json
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from trulab.world.gateway import stage_world
from trulab.world.l1.mounts import _validate_allowed_by
from trulab.world.store import (
    check_under,
    offline_schema_connection,
    quote_ident,
    world_import_allowed,
)
from trulab.protocol.errors import RegistryError


MAX_HANDLER_BYTES = 256 * 1024
OP_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SDK_MODULES = frozenset({"trulab.world_sdk", "trulab.world.l2", "trulab.world.l2.handler", "trulab.world.l2.types"})
_DECORATOR_KINDS = ("action", "query", "guard", "invariant")
# Builtin names that must not be loaded or called inside world/handler.py.
_FORBIDDEN_BUILTINS = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "__import__",
        "open",
        "breakpoint",
        "input",
        "globals",
        "locals",
        "vars",
        "getattr",
        "setattr",
        "delattr",
        "__builtins__",
        "memoryview",
    }
)
_FORBIDDEN_ATTRS = frozenset(
    {
        "__subclasses__",
        "__bases__",
        "__mro__",
        "__globals__",
        "__builtins__",
        "__code__",
        "__closure__",
        "__class__",
        "__dict__",
        "__loader__",
        "__spec__",
        "__import__",
        "__getattribute__",
        "__setattr__",
        "__delattr__",
        "__traceback__",
        "__context__",
        "__cause__",
        "tb_frame",
        "tb_next",
        "f_back",
        "f_builtins",
        "f_globals",
        "f_locals",
        "f_code",
        "f_trace",
        "gi_frame",
        "gi_code",
        "cr_frame",
        "cr_code",
        "ag_frame",
        "ag_code",
        "__func__",
        "__self__",
        "__wrapped__",
        "__reduce__",
        "__reduce_ex__",
        "__getstate__",
        "__setstate__",
        "__init_subclass__",
        "_open",
        "_store",
        "_file_store",
        "_workspace_store",
        "_connect",
        "set_authorizer",
    }
)
_CONSTANT_CLASSES = (
    "Groups",
    "Agents",
    "Channels",
    "Tables",
    "Columns",
    "Files",
    "FileCollections",
    "Workspaces",
)
_TASK_ANNOTATIONS = {"TaskView", "trulab.world_sdk.TaskView", "trulab.world.l2.types.TaskView", "trulab.world.l2.TaskView"}
_ACTOR_ANNOTATIONS = {"Actor", "trulab.world_sdk.Actor", "trulab.world.l2.types.Actor", "trulab.world.l2.Actor"}
_CONTEXT_HASH_RE = re.compile(r"context_hash=([0-9a-fA-F]{12})")

_SMOKE_RUNNER = r"""
import json
import sys

def main():
    payload = json.loads(sys.argv[1])
    sys.path.insert(0, payload["repo_root"])
    from pathlib import Path
    from trulab.world.gateway import WorldGateway
    from trulab.world.l2.provider import fit_world_response
    from trulab.world.l2.handler import WorldHandler
    gw = None
    checked_guards = []
    invariants_checked = 0
    try:
        gw = WorldGateway.from_run(Path(payload["run_dir"]), payload["world_cfg"])
        gw.initialize()
        if gw.store is not None and gw.store._py_invariants:
            with gw.store.read_tx() as conn:
                gw.store.check_invariants(conn)
            invariants_checked = len(gw.store._py_invariants)
        for actor in payload["actors"]:
            env, _audit = gw.call(actor, "help")
            fit_world_response(env)
        system = {"agent_id": None, "name": "system", "group_names": [], "is_system": True}
        for provider in gw.providers:
            handler = getattr(provider, "handler", None)
            if not isinstance(handler, WorldHandler):
                continue
            for op_name, spec in handler._ops.items():
                if spec.kind != "guard":
                    continue
                if any(param.required for param in spec.params):
                    continue
                result = gw.check(system, op_name, {})
                if not isinstance(result, bool):
                    raise RuntimeError("guard %s did not return bool" % op_name)
                checked_guards.append(op_name)
        checked_guards.sort()
        sys.stdout.write(json.dumps({
            "ok": True,
            "checked_actors": len(payload["actors"]),
            "checked_guards": checked_guards,
            "invariants_checked": invariants_checked,
        }, ensure_ascii=False) + "\n")
    finally:
        if gw is not None:
            gw.close()

try:
    main()
except Exception as exc:
    sys.stdout.write(json.dumps({
        "ok": False,
        "error": "%s: %s" % (type(exc).__name__, exc),
    }, ensure_ascii=False) + "\n")
    sys.exit(1)
"""


def _fail(message: str) -> None:
    raise RegistryError(message)


def _const_str(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _dotted_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted_name(node.value)
        if base:
            return base + "." + node.attr
    return None


class _SdkSymbols:
    def __init__(self) -> None:
        self.sdk_import = False
        self.module_aliases: set[str] = set()
        self.handler_aliases: set[str] = set()
        self.decorators: dict[str, set[str]] = {kind: set() for kind in _DECORATOR_KINDS}

    def note_module(self, module: str, alias: str | None) -> None:
        if module not in _SDK_MODULES:
            return
        self.sdk_import = True
        self.module_aliases.add(alias or module)

    def note_imported_name(self, module: str, original: str, alias: str | None) -> None:
        if module not in _SDK_MODULES:
            return
        self.sdk_import = True
        local = alias or original
        if original == "WorldHandler":
            self.handler_aliases.add(local)
        if original in self.decorators:
            self.decorators[original].add(local)
        if original == "*":
            self.handler_aliases.add("WorldHandler")
            for kind in _DECORATOR_KINDS:
                self.decorators[kind].add(kind)


def _collect_sdk_symbols(tree: ast.AST) -> _SdkSymbols:
    symbols = _SdkSymbols()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                symbols.note_module(alias.name, alias.asname)
        elif isinstance(node, ast.ImportFrom) and int(node.level or 0) == 0 and node.module in _SDK_MODULES:
            for alias in node.names:
                symbols.note_imported_name(node.module, alias.name, alias.asname)
    return symbols


def _is_sdk_base(base: ast.AST, symbols: _SdkSymbols, sdk_classes: set[str]) -> bool:
    if isinstance(base, ast.Name):
        return base.id in symbols.handler_aliases or base.id in sdk_classes
    dotted = _dotted_name(base)
    if not dotted or not dotted.endswith(".WorldHandler"):
        return False
    prefix = dotted[: -len(".WorldHandler")]
    return prefix in symbols.module_aliases or prefix in _SDK_MODULES


def _sdk_subclasses(tree: ast.AST, symbols: _SdkSymbols) -> list[ast.ClassDef]:
    found: list[ast.ClassDef] = []
    known: set[str] = set()
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        if any(_is_sdk_base(base, symbols, known) for base in node.bases):
            known.add(node.name)
            found.append(node)
    return found


def _check_imports(tree: ast.AST) -> None:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and int(node.level or 0) > 0:
            _fail(f"world/handler.py must not use relative imports (line {node.lineno})")
        if isinstance(node, ast.Import):
            for alias in node.names:
                if not world_import_allowed(alias.name):
                    _fail(f"world/handler.py must not import {alias.name} (line {node.lineno})")
        elif isinstance(node, ast.ImportFrom) and int(node.level or 0) == 0:
            module = node.module or ""
            if not module or not world_import_allowed(module):
                _fail(f"world/handler.py must not import {module or '(empty)'} (line {node.lineno})")


def _check_forbidden_nodes(tree: ast.AST, symbols: _SdkSymbols | None = None) -> None:
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in _FORBIDDEN_BUILTINS:
            _fail(f"world/handler.py must not use {node.id} (line {node.lineno})")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in _FORBIDDEN_BUILTINS:
                _fail(f"world/handler.py must not call {node.func.id} (line {node.lineno})")
            if node.func.id == "type" and len(node.args) >= 3:
                _fail(f"world/handler.py must not create classes dynamically with three-argument type() (line {node.lineno})")
        if isinstance(node, ast.Attribute) and node.attr in _FORBIDDEN_ATTRS:
            _fail(f"world/handler.py must not access {node.attr} (line {node.lineno})")
        if isinstance(node, ast.AsyncFunctionDef) and symbols is not None:
            for dec in node.decorator_list:
                parsed = _decorator_kind(dec, symbols)
                if parsed is None:
                    continue
                kind, _call = parsed
                _fail(f"world/handler.py must not declare @{kind} operation {node.name} as async def (line {node.lineno})")


def _decorator_kind(dec: ast.AST, symbols: _SdkSymbols) -> tuple[str, ast.Call | None] | None:
    call = dec if isinstance(dec, ast.Call) else None
    func = call.func if call is not None else dec
    if isinstance(func, ast.Name):
        for kind, names in symbols.decorators.items():
            if func.id in names:
                return kind, call
        return None
    if isinstance(func, ast.Attribute):
        base = _dotted_name(func.value)
        if base in symbols.module_aliases and func.attr in symbols.decorators:
            return func.attr, call
    return None


def _kw_str(call: ast.Call | None, name: str, *, strict_literal: bool = False) -> str | None:
    if call is None:
        return None
    for kw in call.keywords:
        if kw.arg == name:
            if isinstance(kw.value, ast.Constant) and kw.value.value is None:
                return None
            value = _const_str(kw.value)
            if value is None and strict_literal:
                _fail(f"world/handler.py decorator argument {name} must be a string literal (line {kw.value.lineno})")
            return value
    return None


def _class_index(tree: ast.AST) -> dict[str, ast.ClassDef]:
    return {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}


def _lineage(class_name: str, classes: dict[str, ast.ClassDef]) -> list[ast.ClassDef]:
    order: list[ast.ClassDef] = []
    seen: set[str] = set()

    def walk(name: str) -> None:
        if name in seen or name not in classes:
            return
        seen.add(name)
        node = classes[name]
        for base in node.bases:
            if isinstance(base, ast.Name):
                walk(base.id)
        order.append(node)

    walk(class_name)
    return order


def _annotation_dotted(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _annotation_dotted(node.value)
        if base:
            return base + "." + node.attr
    return None


def _annotation_is_none(node: ast.AST | None) -> bool:
    if isinstance(node, ast.Constant) and node.value is None:
        return True
    return isinstance(node, ast.Name) and node.id in {"None", "NoneType"}


def _annotation_slice_args(node: ast.AST) -> list[ast.AST]:
    index = getattr(ast, "Index", None)
    if index is not None and isinstance(node, index):
        node = node.value  # type: ignore[attr-defined]
    if isinstance(node, ast.Tuple):
        return list(node.elts)
    return [node]


def _annotation_task_info(node: ast.AST | None, *, _depth: int = 0) -> tuple[bool, bool]:
    """Return ``(is_task_view, nullable)`` for a guard parameter annotation."""
    if node is None or _depth > 4:
        return False, False
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            parsed = ast.parse(node.value, mode="eval").body
        except SyntaxError:
            return False, False
        return _annotation_task_info(parsed, _depth=_depth + 1)
    if isinstance(node, (ast.Name, ast.Attribute)):
        return _annotation_dotted(node) in _TASK_ANNOTATIONS, False
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        if _annotation_is_none(node.left):
            is_task, _nullable = _annotation_task_info(node.right, _depth=_depth + 1)
            return (True, True) if is_task else (False, False)
        if _annotation_is_none(node.right):
            is_task, _nullable = _annotation_task_info(node.left, _depth=_depth + 1)
            return (True, True) if is_task else (False, False)
        return False, False
    if isinstance(node, ast.Subscript):
        base = _annotation_dotted(node.value) or ""
        if base not in {"Optional", "Union", "typing.Optional", "typing.Union"}:
            return False, False
        args = _annotation_slice_args(node.slice)
        if base.endswith("Optional"):
            if len(args) != 1:
                return False, False
            is_task, _nullable = _annotation_task_info(args[0], _depth=_depth + 1)
            return (True, True) if is_task else (False, False)
        taskish = False
        other = False
        has_none = False
        for arg in args:
            if _annotation_is_none(arg):
                has_none = True
                continue
            is_task, _nullable = _annotation_task_info(arg, _depth=_depth + 1)
            if is_task:
                taskish = True
            else:
                other = True
        if taskish and not other:
            return True, has_none
    return False, False


def _annotation_is_actor(node: ast.AST | None) -> bool:
    return _annotation_dotted(node) in _ACTOR_ANNOTATIONS


def _default_is_none(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _injected_task_requires(arg: ast.arg, default: ast.AST | None, *, seen_regular: bool) -> tuple[bool, bool]:
    """Return ``(requires_non_null_task, seen_regular)`` for one parameter."""
    annotation = arg.annotation
    has_none_default = _default_is_none(default)
    is_task, ann_nullable = _annotation_task_info(annotation)
    is_actor = (not is_task) and (arg.arg == "actor" or _annotation_is_actor(annotation))
    named_bare_task = arg.arg == "task" and annotation is None
    if not seen_regular and is_actor:
        return False, seen_regular
    if is_task or named_bare_task:
        if seen_regular:
            return False, True
        nullable = (ann_nullable or has_none_default) if is_task else has_none_default
        return (not nullable), seen_regular
    return False, True


def _check_op_task_params(func: ast.FunctionDef, *, kind: str, op_name: str) -> None:
    """Match ``_build_op_spec`` task placement even when smoke loading is disabled."""
    positional = list(func.args.posonlyargs) + list(func.args.args)
    defaults = list(func.args.defaults)
    offset = len(positional) - len(defaults)
    params: list[tuple[ast.arg, ast.AST | None]] = []
    for index, arg in enumerate(positional):
        default = defaults[index - offset] if index >= offset else None
        params.append((arg, default))
    for arg, default in zip(func.args.kwonlyargs, func.args.kw_defaults):
        params.append((arg, default))
    seen_regular = False
    skipped_self = False
    for arg, _default in params:
        if not skipped_self and arg.arg == "self":
            skipped_self = True
            continue
        is_task, _nullable = _annotation_task_info(arg.annotation)
        if is_task:
            _fail(f"world/handler.py operation {op_name} must not use TaskView (line {arg.lineno})")
        is_actor = arg.arg == "actor" or _annotation_is_actor(arg.annotation)
        if kind == "action" and arg.arg == "dry_run":
            continue
        if not seen_regular and is_actor:
            continue
        seen_regular = True


def _guard_requires_task(func: ast.FunctionDef, *, op_name: str | None = None) -> bool:
    """TaskView injection is gone. Still reject a leftover TaskView annotation."""
    if op_name is not None:
        _check_op_task_params(func, kind="guard", op_name=op_name)
    return False


def _check_removed_apis(tree: ast.AST) -> None:
    """Fail handlers that still call the removed channel/task facades."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self":
            if node.attr in {"docs", "tasks"}:
                _fail(
                    f"world/handler.py must not use self.{node.attr} (line {node.lineno}); use self.files or self.workspaces instead"
                )
        if isinstance(node, ast.Name) and node.id == "TaskView":
            _fail(f"world/handler.py must not use TaskView (line {node.lineno})")
        if isinstance(node, ast.Attribute) and node.attr == "TaskView":
            _fail(f"world/handler.py must not use TaskView (line {node.lineno})")
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name == "TaskView" or alias.asname == "TaskView" or alias.name.endswith(".TaskView"):
                    _fail(f"world/handler.py must not import TaskView (line {node.lineno})")


def _collect_members(
    handler: ast.ClassDef,
    classes: dict[str, ast.ClassDef],
    symbols: _SdkSymbols,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    ops: dict[str, dict[str, Any]] = {}
    invariants: list[dict[str, Any]] = []
    for klass in _lineage(handler.name, classes):
        for stmt in klass.body:
            if not isinstance(stmt, ast.FunctionDef):
                continue
            found: list[tuple[str, ast.Call | None, int]] = []
            for dec in stmt.decorator_list:
                parsed = _decorator_kind(dec, symbols)
                if parsed is not None:
                    kind, call = parsed
                    found.append((kind, call, dec.lineno))
            if not found:
                continue
            op_kinds = [item for item in found if item[0] != "invariant"]
            if len(op_kinds) > 1:
                _fail(f"world/handler.py method {stmt.name} must not be marked with multiple operation decorators (line {stmt.lineno})")
            if op_kinds:
                kind, call, lineno = op_kinds[0]
                op_name = _kw_str(call, "name", strict_literal=True) or stmt.name
                if op_name == "help" or not OP_NAME_RE.fullmatch(op_name):
                    _fail(f"world/handler.py has an invalid operation name: {op_name} (line {lineno})")
                if op_name in ops:
                    _fail(f"world/handler.py has a duplicate operation name: {op_name} (line {lineno})")
                roles_node = None
                roles_explicit = False
                if call is not None:
                    for kw in call.keywords:
                        if kw.arg == "roles":
                            roles_node = kw.value
                            roles_explicit = True
                if kind == "guard":
                    requires_task = _guard_requires_task(stmt, op_name=op_name)
                else:
                    _check_op_task_params(stmt, kind=kind, op_name=op_name)
                    requires_task = False
                ops[op_name] = {
                    "kind": kind,
                    "roles": None,
                    "roles_node": roles_node,
                    "roles_explicit": roles_explicit,
                    "lineno": lineno,
                    "requires_task": requires_task,
                }
            for kind, call, lineno in found:
                if kind != "invariant":
                    continue
                inv_id = _kw_str(call, "id", strict_literal=True) or stmt.name
                invariants.append(
                    {
                        "id": inv_id,
                        "lineno": lineno,
                        "message": _kw_str(call, "message", strict_literal=True) or "",
                    }
                )
    return ops, invariants


def _assignment(stmt: ast.stmt) -> tuple[str, str, int] | None:
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
        value = _const_str(stmt.value)
        if value is None:
            _fail(f"world/handler.py context constants must be strings (line {stmt.lineno})")
        return stmt.targets[0].id, value, stmt.lineno
    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
        value = _const_str(stmt.value)
        if value is None:
            _fail(f"world/handler.py context constants must be strings (line {stmt.lineno})")
        return stmt.target.id, value, stmt.lineno
    return None


def _parse_constant_classes(tree: ast.AST) -> dict[str, Any]:
    parsed: dict[str, Any] = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name not in _CONSTANT_CLASSES:
            continue
        if node.name in parsed:
            _fail(f"world/handler.py has a duplicate context class {node.name} (line {node.lineno})")
        if node.name == "Columns":
            nested: dict[str, dict[str, tuple[str, int]]] = {}
            for stmt in node.body:
                if isinstance(stmt, (ast.Pass, ast.Expr)):
                    continue
                if isinstance(stmt, ast.ClassDef):
                    columns: dict[str, tuple[str, int]] = {}
                    for inner in stmt.body:
                        if isinstance(inner, (ast.Pass, ast.Expr, ast.FunctionDef, ast.AsyncFunctionDef)):
                            continue
                        assigned = _assignment(inner)
                        if assigned is None:
                            continue
                        const, value, lineno = assigned
                        columns[const] = (value, lineno)
                    nested[stmt.name] = columns
                    continue
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                    _fail(f"world/handler.py Columns must declare column constants in nested classes (line {stmt.lineno})")
            parsed[node.name] = nested
            continue
        values: dict[str, tuple[str, int]] = {}
        for stmt in node.body:
            if isinstance(stmt, (ast.Pass, ast.Expr, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            assigned = _assignment(stmt)
            if assigned is None:
                continue
            const, value, lineno = assigned
            values[const] = (value, lineno)
        parsed[node.name] = values
    return parsed


def _selector_parts(value: str, *, expect: str, label: str, lineno: int) -> str:
    kind, sep, name = value.partition(":")
    if not sep or kind != expect or not name:
        _fail(f"world/handler.py {label} has an invalid selector format: {value!r} (line {lineno})")
    return name


def _schema(world_cfg: dict[str, Any], template: Path) -> dict[str, set[str]] | None:
    database = world_cfg.get("database")
    if not isinstance(database, dict):
        return None
    if not database.get("seed_sql") and not database.get("db"):
        return None
    schema: dict[str, set[str]] = {}
    with offline_schema_connection(database, template) as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        for row in rows:
            name = row["name"]
            cols = conn.execute(f"PRAGMA table_info({quote_ident(name)})").fetchall()
            schema[name] = {col["name"] for col in cols}
    return schema


def _allowed_task_states(task_machine: dict[str, Any] | None) -> set[Any]:
    states = task_machine.get("states") if isinstance(task_machine, dict) else None
    if states:
        return set(states)
    return {"open", "claimed", "done"}


def _check_constants(
    constants: dict[str, Any],
    *,
    groups: set[str] | None,
    agent_names: set[str] | None,
    schema: dict[str, set[str]] | None,
    world_cfg: dict[str, Any],
    task_machine: dict[str, Any] | None = None,
    channel_names: set[str] | None = None,
) -> None:
    for const, (value, lineno) in (constants.get("Groups") or {}).items():
        group_name = _selector_parts(value, expect="group", label=f"Groups.{const}", lineno=lineno)
        if groups is not None and group_name not in groups:
            _fail(f"world/handler.py Groups.{const} references an unknown Group: {group_name} (line {lineno})")
    for const, (value, lineno) in (constants.get("Agents") or {}).items():
        agent_name = _selector_parts(value, expect="agent", label=f"Agents.{const}", lineno=lineno)
        if agent_names is not None and agent_name not in agent_names:
            _fail(f"world/handler.py Agents.{const} references an unknown Agent: {agent_name} (line {lineno})")
    tables: dict[str, tuple[str, int]] = constants.get("Tables") or {}
    if schema is not None:
        for const, (value, lineno) in tables.items():
            if value not in schema:
                _fail(f"world/handler.py Tables.{const} references a nonexistent table: {value} (line {lineno})")
    columns: dict[str, dict[str, tuple[str, int]]] = constants.get("Columns") or {}
    for table_const, col_map in columns.items():
        table_entry = tables.get(table_const)
        if table_entry is None:
            _fail(f"world/handler.py Columns.{table_const} has no corresponding Tables.{table_const} constant")
        table_name = table_entry[0]
        if schema is None:
            continue
        known_cols = schema.get(table_name)
        if known_cols is None:
            continue
        for col_const, (col_name, lineno) in col_map.items():
            if col_name not in known_cols:
                _fail(
                    f"world/handler.py Columns.{table_const}.{col_const} references a nonexistent column in table {table_name}: {col_name} (line {lineno})"
                )
    files = world_cfg.get("files") if isinstance(world_cfg.get("files"), dict) else {}
    items = set((files.get("items") or {}).keys()) if isinstance(files, dict) else set()
    collections = set((files.get("collections") or {}).keys()) if isinstance(files, dict) else set()
    for const, (value, lineno) in (constants.get("Files") or {}).items():
        if value not in items:
            _fail(f"world/handler.py Files.{const} references a nonexistent file: {value} (line {lineno})")
    for const, (value, lineno) in (constants.get("FileCollections") or {}).items():
        if value not in collections:
            _fail(f"world/handler.py FileCollections.{const} references a nonexistent file collection: {value} (line {lineno})")
    workspaces = world_cfg.get("workspaces") if isinstance(world_cfg.get("workspaces"), dict) else {}
    workspace_ids = set(workspaces.keys()) if isinstance(workspaces, dict) else set()
    for const, (value, lineno) in (constants.get("Workspaces") or {}).items():
        if value not in workspace_ids:
            _fail(f"world/handler.py Workspaces.{const} references a nonexistent workspace: {value} (line {lineno})")
    if channel_names is not None:
        for const, (value, lineno) in (constants.get("Channels") or {}).items():
            if value not in channel_names:
                _fail(f"world/handler.py Channels.{const} references an unknown Channel: {value} (line {lineno})")


def _check_constant_references(tree: ast.AST, constants: dict[str, Any]) -> None:
    """Catch stale ``Tables.OLD`` / ``Files.OLD`` / ``Columns.T.OLD`` references anywhere in the AST."""
    flat_classes = {"Groups", "Agents", "Channels", "Tables", "Files", "FileCollections", "Workspaces"}
    columns_map: dict[str, dict[str, tuple[str, int]]] | None = constants.get("Columns")
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        if isinstance(node.value, ast.Name):
            cls_name = node.value.id
            if cls_name in flat_classes and cls_name in constants:
                if node.attr not in constants[cls_name]:
                    _fail(
                        f"world/handler.py references undefined constant {cls_name}.{node.attr} (line {node.lineno})"
                    )
            elif cls_name == "Columns" and columns_map is not None:
                if node.attr not in columns_map:
                    _fail(
                        f"world/handler.py references undefined table-column constant Columns.{node.attr} (line {node.lineno})"
                    )
        elif (
            isinstance(node.value, ast.Attribute)
            and isinstance(node.value.value, ast.Name)
            and node.value.value.id == "Columns"
            and columns_map is not None
        ):
            table_const = node.value.attr
            if table_const not in columns_map:
                _fail(
                    f"world/handler.py references undefined table-column constant Columns.{table_const} (line {node.lineno})"
                )
            if node.attr not in columns_map[table_const]:
                _fail(
                    f"world/handler.py references undefined column constant Columns.{table_const}.{node.attr} (line {node.lineno})"
                )


def _resolve_role(node: ast.AST, constants: dict[str, Any]) -> str:
    text = _const_str(node)
    if text is not None:
        return text
    if isinstance(node, ast.Constant) and node.value is None:
        _fail(f"world/handler.py roles contain an empty selector (line {node.lineno})")
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in {"Groups", "Agents"}:
        table = constants.get(node.value.id) or {}
        entry = table.get(node.attr)
        if entry is None:
            _fail(f"world/handler.py references undefined constant {node.value.id}.{node.attr} (line {node.lineno})")
        return entry[0]
    _fail(f"world/handler.py roles must be strings or Groups/Agents constants (line {getattr(node, 'lineno', 0)})")
    return ""


def _resolve_roles(node: ast.AST, constants: dict[str, Any]) -> list[str] | None:
    if isinstance(node, ast.Constant) and node.value is None:
        return None
    if not isinstance(node, (ast.List, ast.Tuple)):
        _fail(f"world/handler.py roles must be a list of strings (line {getattr(node, 'lineno', 0)})")
    resolved: list[str] = []
    for elt in node.elts:
        if isinstance(elt, ast.Starred):
            _fail(f"world/handler.py roles must be a static list of strings (line {elt.lineno})")
        resolved.append(_resolve_role(elt, constants))
    return resolved


def _check_role_selectors(
    roles: list[str],
    *,
    groups: set[str] | None,
    agent_names: set[str] | None,
    lineno: int,
    label: str,
) -> None:
    selectors = [role for role in roles if role != "system"]
    if not selectors:
        return
    _validate_allowed_by(
        selectors,
        groups=groups,
        agent_names=agent_names,
        label=f"world/handler.py {label} (line {lineno})",
    )


def _external_namespaces(world_cfg: dict[str, Any]) -> set[str]:
    mounts = world_cfg.get("mounts") or {}
    names = set(mounts.keys()) if isinstance(mounts, dict) else set()
    return {"db", "file", "ws"} | {name for name in names if isinstance(name, str)}


def _is_external_op(op_name: str, external_namespaces: set[str]) -> bool:
    head, sep, _rest = op_name.partition(".")
    return bool(sep and head in external_namespaces)


def _check_op_collisions(ops: dict[str, dict[str, Any]], *, external_namespaces: set[str]) -> None:
    for op_name, spec in ops.items():
        lineno = spec["lineno"]
        head, sep, _rest = op_name.partition(".")
        if op_name in external_namespaces or (sep and head in external_namespaces):
            _fail(f"world/handler.py operation name conflicts with a reserved namespace: {op_name} (line {lineno})")


def _referenced_guard_op(guard: Any) -> str | None:
    """Return a world ``@guard`` name from a string shorthand or ``{"type": "world"}`` dict."""
    if isinstance(guard, str):
        text = guard.strip()
        return text or None
    if not isinstance(guard, dict) or guard.get("type") == "file":
        return None
    if guard.get("type") == "world" and isinstance(guard.get("op"), str):
        text = guard["op"].strip()
        return text or None
    return None


def _check_cross_config(
    ops: dict[str, dict[str, Any]],
    *,
    task_machine: dict[str, Any] | None,
    events: list[dict[str, Any]] | None,
    external_namespaces: set[str],
) -> None:
    transitions = (task_machine or {}).get("transitions") or {}
    if not isinstance(transitions, dict):
        transitions = {}
    for transition in transitions.values():
        if not isinstance(transition, dict):
            continue
        op_name = _referenced_guard_op(transition.get("guard"))
        if op_name is None or _is_external_op(op_name, external_namespaces):
            continue
        spec = ops.get(op_name)
        if spec is None:
            _fail(f"task_machine.guard references an undefined world operation: {op_name}")
        if spec["kind"] == "action" or spec["kind"] not in {"guard", "query"}:
            _fail(f"task_machine.guard must not reference write operation {op_name}; use @guard or @query instead")
    for event in events or []:
        if not isinstance(event, dict):
            continue
        event_id = event.get("id") or "?"
        trigger = event.get("trigger") or {}
        if isinstance(trigger, dict) and trigger.get("type") == "world":
            op_name = trigger.get("op")
            if isinstance(op_name, str) and not _is_external_op(op_name, external_namespaces):
                spec = ops.get(op_name)
                if spec is None:
                    _fail(f"events.{event_id} trigger references an undefined world operation: {op_name}")
                if spec["kind"] not in {"guard", "query"}:
                    _fail(f"events.{event_id} trigger must not reference write operation {op_name}; use @guard or @query instead")
                if spec.get("requires_task"):
                    _fail(f"events.{event_id} trigger must not reference @guard {op_name} because it requires extra context")
        for action in event.get("actions") or []:
            if not isinstance(action, dict) or action.get("type") != "world_call":
                continue
            op_name = action.get("op")
            if not isinstance(op_name, str) or _is_external_op(op_name, external_namespaces):
                continue
            spec = ops.get(op_name)
            if spec is None:
                _fail(f"events.{event_id} world_call references an undefined world operation: {op_name}")
            roles = spec.get("roles")
            if roles is not None and "system" not in roles:
                _fail(
                    f"events.{event_id} world_call references {op_name}; explicitly include 'system' in the decorator roles or omit roles"
                )


def _json_line(text: str) -> dict[str, Any] | None:
    for line in reversed((text or "").splitlines()):
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            data = json.loads(stripped)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None


def _smoke_error(proc: subprocess.CompletedProcess[str]) -> str:
    data = _json_line(proc.stdout) or _json_line(proc.stderr)
    if data and data.get("error"):
        return str(data["error"])
    raw = (proc.stderr or proc.stdout or "").strip()
    if len(raw) > 2000:
        raw = raw[-2000:]
    return raw or f"exit {proc.returncode}"


def _first_channel_name(channels: Any) -> str:
    if isinstance(channels, list):
        for item in channels:
            if isinstance(item, str) and item:
                return item
            if isinstance(item, dict):
                name = item.get("name")
                if isinstance(name, str) and name:
                    return name
    return "smoke"


def _initial_state_name(task_machine: Any) -> str:
    """Return the state whose phase is unassigned, or ``open`` when none is declared."""
    if isinstance(task_machine, dict):
        states = task_machine.get("states")
        if isinstance(states, dict):
            for name, spec in states.items():
                if not isinstance(name, str) or not name:
                    continue
                phase = spec.get("phase") if isinstance(spec, dict) else spec
                if phase == "unassigned":
                    return name
    return "open"


def _channel_name_set(channels: Any) -> set[str]:
    names: set[str] = set()
    if not isinstance(channels, list):
        return names
    for item in channels:
        if isinstance(item, str) and item:
            names.add(item)
        elif isinstance(item, dict):
            name = item.get("name")
            if isinstance(name, str) and name:
                names.add(name)
    return names


def _channel_names_for_handler(template: Path, channels: list[Any] | None) -> set[str] | None:
    """Resolve scenario channel names, or None when the scenario does not declare any."""
    if channels is not None:
        return _channel_name_set(channels)
    path = Path(template) / "scenario.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    config = data.get("config")
    if not isinstance(config, dict) or "channels" not in config:
        return None
    raw = config.get("channels")
    if not isinstance(raw, list):
        return None
    return _channel_name_set(raw)


def _channels_from_template(template: Path) -> list[Any]:
    path = Path(template) / "scenario.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    config = data.get("config")
    if not isinstance(config, dict):
        return []
    channels = config.get("channels")
    return list(channels) if isinstance(channels, list) else []


def _run_smoke(
    *,
    template: Path,
    world_cfg: dict[str, Any],
    groups: set[str] | None,
    agent_names: set[str] | None,
    expanded_agents: list[dict[str, Any]] | None,
    task_machine: dict[str, Any] | None = None,
    channels: list[Any] | None = None,
) -> dict[str, Any]:
    smoke_world_cfg = {key: value for key, value in world_cfg.items() if key != "mounts"}
    actors: list[dict[str, Any]] = []
    if expanded_agents:
        for index, agent in enumerate(expanded_agents):
            actors.append(
                {
                    "agent_id": f"smoke_{index}",
                    "name": agent["name"],
                    "group_names": list(agent.get("groups") or []),
                    "is_system": False,
                }
            )
    actors.append({"agent_id": None, "name": "system", "group_names": [], "is_system": True})
    repo_root = str(Path(__file__).resolve().parents[3])
    with tempfile.TemporaryDirectory(prefix="trulab-smoke-") as tmp:
        smoke_run_dir = Path(tmp)
        staged = stage_world(
            template,
            smoke_run_dir,
            smoke_world_cfg,
            groups=groups,
            agent_names=agent_names,
        )
        channel_source = channels if channels is not None else _channels_from_template(template)
        payload = {
            "repo_root": repo_root,
            "run_dir": str(smoke_run_dir),
            "world_cfg": staged,
            "actors": actors,
            "first_channel": _first_channel_name(channel_source),
            "initial_state": _initial_state_name(task_machine),
        }
        try:
            proc = subprocess.run(
                [sys.executable, "-I", "-c", _SMOKE_RUNNER, json.dumps(payload, ensure_ascii=False)],
                capture_output=True,
                text=True,
                timeout=5,
                cwd=str(smoke_run_dir),
            )
        except subprocess.TimeoutExpired as exc:
            raise RegistryError("world/handler.py isolated smoke check timed out (>5s); an infinite loop or blocking I/O is likely") from exc
    if proc.returncode != 0:
        _fail(f"world/handler.py isolated smoke check failed: {_smoke_error(proc)}")
    data = _json_line(proc.stdout)
    if not data or data.get("ok") is not True:
        _fail(f"world/handler.py isolated smoke check failed: {_smoke_error(proc)}")
    return {
        "ok": True,
        "checked_actors": int(data.get("checked_actors") or 0),
        "checked_guards": list(data.get("checked_guards") or []),
        "invariants_checked": int(data.get("invariants_checked") or 0),
    }


def _relative_handler(handler_path: Path, template: Path) -> str:
    try:
        return handler_path.absolute().relative_to(template.absolute()).as_posix()
    except ValueError:
        return handler_path.as_posix()


def validate_handler_file(
    handler_path: Path,
    *,
    template: Path,
    world_cfg: dict[str, Any],
    groups: set[str] | None = None,
    agent_names: set[str] | None = None,
    expanded_agents: list[dict[str, Any]] | None = None,
    task_machine: dict[str, Any] | None = None,
    events: list[dict[str, Any]] | None = None,
    channels: list[Any] | None = None,
    run_smoke: bool = True,
) -> dict[str, Any]:
    """Validate ``world/handler.py`` and optionally smoke-load it in a subprocess."""
    handler_path = Path(handler_path)
    template = Path(template)
    check_under(handler_path, template / "world")
    try:
        info = handler_path.lstat()
    except OSError as exc:
        _fail(f"Cannot read world/handler.py: {exc}")
    if stat.S_ISLNK(info.st_mode):
        _fail("world/handler.py must not be a symbolic link")
    if not stat.S_ISREG(info.st_mode):
        _fail("world/handler.py must be a regular file")
    if info.st_size > MAX_HANDLER_BYTES:
        _fail(f"world/handler.py exceeds the size limit of {MAX_HANDLER_BYTES} bytes")
    try:
        source = handler_path.read_text(encoding="utf-8")
    except UnicodeError as exc:
        _fail(f"world/handler.py is not valid UTF-8: {exc}")
    except OSError as exc:
        _fail(f"Cannot read world/handler.py: {exc}")
    try:
        tree = ast.parse(source, filename=str(handler_path))
    except SyntaxError as exc:
        _fail(f"world/handler.py syntax error (line {exc.lineno}): {exc.msg}")

    symbols = _collect_sdk_symbols(tree)
    subclasses = _sdk_subclasses(tree, symbols)
    mode = "strict"
    if len(subclasses) != 1:
        if not subclasses:
            _fail("world/handler.py must define exactly one WorldHandler subclass")
        _fail("world/handler.py may define only one WorldHandler subclass")
    _check_imports(tree)
    _check_forbidden_nodes(tree, symbols)
    _check_removed_apis(tree)
    handler = subclasses[0]
    class_name: str | None = handler.name
    ops, invariants = _collect_members(handler, _class_index(tree), symbols)
    constants = _parse_constant_classes(tree)
    schema = _schema(world_cfg, template)
    _check_constants(
        constants,
        groups=groups,
        agent_names=agent_names,
        schema=schema,
        world_cfg=world_cfg,
        task_machine=task_machine,
        channel_names=_channel_names_for_handler(template, channels),
    )
    _check_constant_references(tree, constants)
    for spec in ops.values():
        if not spec["roles_explicit"] or spec["roles_node"] is None:
            spec["roles"] = None
            continue
        spec["roles"] = _resolve_roles(spec["roles_node"], constants)
        if spec["roles"] is not None:
            _check_role_selectors(
                spec["roles"],
                groups=groups,
                agent_names=agent_names,
                lineno=spec["lineno"],
                label=spec["kind"],
            )
    external_namespaces = _external_namespaces(world_cfg)
    _check_op_collisions(ops, external_namespaces=external_namespaces)
    _check_cross_config(
        ops,
        task_machine=task_machine,
        events=events,
        external_namespaces=external_namespaces,
    )

    context_match = _CONTEXT_HASH_RE.search(source)
    context_hash = context_match.group(1) if context_match else None
    smoke = None
    if run_smoke:
        smoke = _run_smoke(
            template=template,
            world_cfg=world_cfg,
            groups=groups,
            agent_names=agent_names,
            expanded_agents=expanded_agents,
            task_machine=task_machine,
            channels=channels,
        )
    ops_out = {
        name: {"kind": spec["kind"], "roles": spec["roles"], "lineno": spec["lineno"]}
        for name, spec in ops.items()
    }
    return {
        "ok": True,
        "mode": mode,
        "handler": _relative_handler(handler_path, template),
        "class_name": class_name,
        "ops": ops_out,
        "invariants": invariants,
        "context_hash": context_hash,
        "smoke": smoke,
        "warnings": [],
    }
