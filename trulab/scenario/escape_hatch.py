"""Parse the single optional Python Custom Code file of a scenario package.

A scenario package may ship one Python file (``world/handler.py`` by
convention) that combines:

* L1 configuration overrides in a top-level ``OVERRIDES`` dict.  The dict is
  read with :func:`ast.literal_eval`, so no user Python code is executed.
* An optional L2 ``WorldHandler`` subclass that the normal handler validator
  checks before a run starts.

The browser downloads the reference file as ``scenario_custom_code.py``.
Keeping both layers in one file avoids a second, competing Custom Code path.

Everything here is pure ``ast`` analysis: parsing and summarising user source
never imports or executes it.
"""

from __future__ import annotations

import ast
import copy
from typing import Any

__all__ = [
    "ALLOWED_OVERRIDE_KEYS",
    "ATOMIC_OVERRIDE_KEYS",
    "MERGE_OVERRIDE_KEYS",
    "apply_escape_hatch_overrides",
    "extract_handler_summary",
    "parse_escape_hatch",
    "render_escape_hatch_template",
]


# Top-level keys accepted inside ``OVERRIDES``.  They mirror the config keys
# the scenario loader understands; anything else is rejected before a run.
ALLOWED_OVERRIDE_KEYS = frozenset(
    {
        "briefing",
        "agents",
        "channels",
        "default_channel",
        "adhoc_channels",
        "task_templates",
        "task_machine",
        "tasks",
        "events",
        "world",
    }
)

# These sections are merged recursively so an override only changes the
# entries it names and keeps the rest of the UI-generated structure.
MERGE_OVERRIDE_KEYS = frozenset({"task_templates", "world"})

# These sections are atomic: a declared override replaces the UI value.
ATOMIC_OVERRIDE_KEYS = ALLOWED_OVERRIDE_KEYS - MERGE_OVERRIDE_KEYS

_ALLOWED_KEYS_TEXT = ", ".join(sorted(ALLOWED_OVERRIDE_KEYS))

_TEMPLATE = '''"""Custom Code for {label}.

This is the single optional Python file a scenario package may ship.  Download
it as ``scenario_custom_code.py`` and save it as ``world/handler.py`` (or point
``config.world.handler`` at it).  It can declare L1 configuration overrides and,
optionally, one L2 ``WorldHandler`` subclass.  The server reads ``OVERRIDES``
with ``ast.literal_eval`` only, so the L1 section never executes Python code.
The optional handler runs only after validation, and only when the server is
started with ``--allow-custom-handler``.

Precedence: every key written in ``OVERRIDES`` wins over the configuration
built in the browser.  ``world`` and ``task_templates`` are merged
recursively; assigning ``None`` to a nested key deletes that UI-generated
entry.  Lists and atomic sections (``agents``, ``channels``, ``tasks``,
``events``, ...) are replaced as a whole.
"""

# The only executable-looking statement in an L1-only file is this literal
# dict.  Allowed top-level keys: {allowed_keys}.
OVERRIDES = {{
    # "briefing": "One shared goal that every agent reads before acting.",
    #
    # # Atomic sections replace the browser value as a whole:
    # "agents": [
    #     {{"name": "Editor", "role": "Turns sources into a draft."}},
    #     {{"name": "Reviewer", "role": "Reviews the draft and files findings."}},
    # ],
    #
    # # A nested None removes an item that the browser generated:
    # "world": {{
    #     "files": {{"collections": {{"deliveries": None}}}},
    # }},
}}

# ---------------------------------------------------------------------------
# 1. L1 world.database: table permissions, row policy, columns, concurrency
# ---------------------------------------------------------------------------
# "world": {{
#     "database": {{
#         "db": "world/app.sqlite",             # or "seed_sql": "world/seed.sql"
#         "defaults": {{"read_by": ["*"]}},       # defaults only grant reads
#         "tables": {{
#             "tickets": {{
#                 "read_by": ["*"],
#                 "write_by": ["group:staff"],
#                 # Optional finer write permissions:
#                 # "insert_by": ["*"], "update_by": ["group:staff"],
#                 # "delete_by": ["agent:Lead"],
#                 "row_policy": {{
#                     "owner_column": "created_by",
#                     "read_scope": "all",
#                     "update_scope": "owner_or_roles",
#                     "update_bypass_roles": ["group:staff"],
#                 }},
#                 "columns": {{
#                     "status": {{"enum": ["open", "done"], "not_blank": True}},
#                     "title": {{"min_length": 1, "max_length": 200}},
#                     "created_by": {{"auto_fill": "actor_name", "immutable": True}},
#                 }},
#                 "concurrency": {{"mode": "optimistic", "version_column": "rev"}},
#             }},
#         }},
#     }},
# }}

# ---------------------------------------------------------------------------
# 2. L1 world.files: writable and append-only items, dynamic collections
# ---------------------------------------------------------------------------
# "world": {{
#     "files": {{
#         "items": {{
#             "notes/handbook.md": {{
#                 "src": "world/public/handbook.md",
#                 "read_by": ["*"],
#                 "write_by": ["group:staff"],       # omit for a read-only item
#             }},
#             "notes/audit.md": {{
#                 "initial_content": "# Audit log\\n",
#                 "read_by": ["*"],
#                 "append_by": ["*"],                 # append-only writers
#                 "auto_stamp_actor": True,           # prefix each append with the actor
#             }},
#         }},
#         "collections": {{
#             "reports": {{
#                 "prefix": "reports/",
#                 "read_by": ["*"],
#                 "create_by": ["*"],
#                 "write_by": ["group:staff"],
#                 "allowed_extensions": [".md", ".csv"],
#                 "auto_stamp_actor": True,
#                 "concurrency": {{"mode": "optimistic"}},
#             }},
#         }},
#     }},
# }}

# ---------------------------------------------------------------------------
# 3. L1 world.workspaces: readonly / shared / isolated / git
# ---------------------------------------------------------------------------
# "world": {{
#     "workspaces": {{
#         "reference": {{"mode": "readonly", "src": "world/workspaces/reference"}},
#         "team": {{"mode": "shared", "src": "world/workspaces/team", "access_by": ["*"]}},
#         "sandbox": {{"mode": "isolated", "src": "world/workspaces/sandbox"}},
#         # ``branch`` is optional for git workspaces and defaults to "main".
#         "repo": {{"mode": "git", "src": "world/workspaces/repo", "branch": "release"}},
#     }},
# }}

# ---------------------------------------------------------------------------
# 4. L1 world.mounts: read-only web and MCP resources
# ---------------------------------------------------------------------------
# "world": {{
#     "mounts": {{
#         "docs": {{
#             "preset": "web_readonly",
#             "allowed_by": ["*"],
#             "allowed_domains": ["example.org"],
#             "description": "Read-only public documentation.",
#         }},
#         "kb": {{
#             "type": "mcp",
#             "transport": "stdio",
#             "command": ["example-mcp", "--stdio"],
#             "allowed_by": ["group:staff"],
#             "allow_tools": ["search", "read"],
#             "description": "Read-only knowledge-base tools.",
#         }},
#     }},
# }}

# ---------------------------------------------------------------------------
# 5. Channels, tasks, task machine, and events
# ---------------------------------------------------------------------------
# "channels": [{{"name": "review-desk", "members": ["Reviewer"], "wake_mode": "mention_only"}}],
# "default_channel": True,          # add #general for multi-agent scenarios
# "adhoc_channels": "shared_peers", # off | shared_peers | any
#
# "task_templates": {{
#     "draft": {{
#         "title": "Draft {{topic}}",
#         "instruction": "Write {{topic}} and save it under reports/.",
#         "tags": ["writing"],
#     }},
# }},
#
# "task_machine": {{
#     "states": {{
#         "open": {{"phase": "unassigned"}},
#         "review": {{"phase": "active", "wake": ["Reviewer"]}},
#         "done": {{"phase": "terminal"}},
#     }},
#     "transitions": {{
#         "submit": {{"from": ["open"], "to": "review", "by": ["*"]}},
#         "approve": {{
#             "from": ["review"],
#             "to": "done",
#             "by": ["Reviewer"],
#             # A world guard blocks the transition until the file exists.
#             "guard": {{
#                 "type": "world",
#                 "op": "file.exists",
#                 "params": {{"file_id": "reports/final.md"}},
#             }},
#         }},
#     }},
# }},
#
# "tasks": [
#     {{"title": "Draft the report", "instruction": "Use the shared files.", "eligible": ["*"]}},
#     {{"template": "draft", "params": {{"topic": "release notes"}}, "tags": ["writing"]}},
# ],
#
# "events": [
#     {{
#         "id": "kickoff",
#         "trigger": {{"type": "at", "seconds": 5}},
#         "actions": [{{"type": "agent_wake", "agent": "Editor"}}],
#     }},
#     {{
#         "id": "delivered",
#         "trigger": {{"type": "world", "op": "file.exists", "params": {{"file_id": "reports/final.md"}}}},
#         "actions": [{{
#             "type": "task_transition",
#             "transition": "approve",
#             "match": {{"tag": "writing"}},
#             "note": "Review the delivered report.",
#         }}],
#         "blocking": True,
#     }},
#     {{
#         "id": "seed",
#         "trigger": {{"type": "task", "state": "open", "count_gte": 1}},
#         "actions": [{{
#             "type": "world_call",
#             "op": "ingest",
#             "params": {{}},
#             "payload_src": "events/seed.jsonl",
#             "payload_param": "rows",
#             "payload_format": "jsonl",
#         }}],
#     }},
# ],

# ---------------------------------------------------------------------------
# 6. Optional L2 WorldHandler: code runs only with --allow-custom-handler
# ---------------------------------------------------------------------------
# Keep at most one WorldHandler subclass in this file.  Remove the leading
# "# " from the block below to enable it.
#
# from trulab.world_sdk import WorldHandler, action, guard, invariant, query
#
#
# class CustomWorld(WorldHandler):
#     @guard(summary="At least one report exists")
#     def has_report(self, file_id: str) -> bool:
#         return self.files.exists(file_id)
#
#     @invariant(id="reports_are_named", message="reports must start with reports/")
#     def reports_are_named(self, conn) -> bool:
#         return not self.exists_in(conn, "SELECT 1 FROM files WHERE 0")
#
#     @query(roles=["*"])
#     def world_status(self, actor: str) -> dict:
#         return {{"actor": actor, "branch": self.workspaces.git_head("repo")}}
#
#     @action(roles=["*"])
#     def submit_report(self, actor: str, ticket_id: int, body: str) -> dict:
#         # self.tx(...) is a write transaction; self.files and self.workspaces
#         # expose controlled files and read-only git inspection.
#         with self.tx(tables=["tickets"]) as tx:
#             row, _next = tx.guard("tickets", {{"id": ticket_id}})
#             tx.execute(
#                 "UPDATE tickets SET status = ? WHERE id = ?",
#                 ("done", ticket_id),
#             )
#         self.files.write("reports/result.md", body)
#         return {{"ticket": ticket_id, "by": actor, "title": row.get("title")}}
'''


def _unknown_key_error(keys) -> ValueError:
    return ValueError(
        "Unknown OVERRIDES key(s): %s. Allowed keys: %s."
        % (", ".join(sorted(str(key) for key in keys)), _ALLOWED_KEYS_TEXT)
    )


def _literal_error(lineno: int) -> ValueError:
    return ValueError(
        "OVERRIDES must be a literal dict (line %d); variables, function calls, and other "
        "expressions are not allowed." % lineno
    )


def _is_world_handler_base(node: ast.AST, known: set[str]) -> bool:
    """Return True when ``node`` names ``WorldHandler`` or a detected subclass."""
    if isinstance(node, ast.Name):
        return node.id == "WorldHandler" or node.id.endswith("WorldHandler") or node.id in known
    if isinstance(node, ast.Attribute):
        return node.attr == "WorldHandler"
    if isinstance(node, ast.Subscript):
        return _is_world_handler_base(node.value, known)
    return False


def _handler_class_nodes(tree: ast.Module) -> list[ast.ClassDef]:
    """Detected top-level ``WorldHandler`` subclasses, in definition order."""
    known: set[str] = set()
    found: list[ast.ClassDef] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        if any(_is_world_handler_base(base, known) for base in node.bases):
            known.add(node.name)
            found.append(node)
    return found


# Decorator names that describe a world operation or an invariant.
_OPERATION_DECORATORS = frozenset({"action", "query", "guard", "invariant"})

# Parameters that the world runtime injects instead of exposing to callers.
_INJECTED_PARAM_NAMES = frozenset({"self", "actor", "dry_run"})


def _dotted_name(node: ast.AST) -> str | None:
    """Return ``A.B.C`` for a name/attribute chain, otherwise ``None``."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted_name(node.value)
        return None if parent is None else parent + "." + node.attr
    return None


def _string_value(node: ast.AST, constants: dict[str, str]) -> str | None:
    """Resolve a literal string or a reference to a known class constant.

    Only literal strings and constant references are resolved; calls, f-strings,
    and every other expression stay opaque so no user code can run.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if isinstance(node, ast.Attribute):
        dotted = _dotted_name(node)
        if dotted is None:
            return None
        if dotted in constants:
            return constants[dotted]
        # Tolerate a module prefix such as ``helpers.Groups.ADMINS``.
        parts = dotted.split(".")
        for index in range(1, len(parts)):
            suffix = ".".join(parts[index:])
            if suffix in constants:
                return constants[suffix]
    return None


def _class_constants(tree: ast.Module) -> dict[str, str]:
    """Collect string constants declared by top-level helper classes.

    ``class Groups: SUPER_LIBRARIANS = "group:super_librarians"`` becomes
    ``{"Groups.SUPER_LIBRARIANS": "group:super_librarians"}``; nested helper
    classes (for example ``Columns.WORKS.KEY``) are included as dotted names.
    """
    table: dict[str, str] = {}

    def collect(node: ast.AST, prefix: str = "") -> None:
        if isinstance(node, ast.ClassDef):
            for child in node.body:
                collect(child, prefix + node.name + ".")
            return
        if isinstance(node, ast.Assign):
            targets = node.targets
            value = node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
            value = node.value
        else:
            return
        text = _string_value(value, {})
        if text is None:
            return
        for target in targets:
            if isinstance(target, ast.Name):
                table[prefix + target.id] = text

    for node in tree.body:
        collect(node)
    return table


def _decorator_kind(decorator: ast.AST) -> tuple[str | None, ast.Call | None]:
    """Classify ``@action``, ``@sdk.action(...)`` and friends."""
    expression = decorator.func if isinstance(decorator, ast.Call) else decorator
    if isinstance(expression, ast.Name):
        name = expression.id
    elif isinstance(expression, ast.Attribute):
        name = expression.attr
    else:
        return None, None
    if name not in _OPERATION_DECORATORS:
        return None, None
    return name, (decorator if isinstance(decorator, ast.Call) else None)


def _keyword_value(call: ast.Call | None, name: str) -> ast.AST | None:
    if call is None:
        return None
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    return None


def _keyword_string(call: ast.Call | None, name: str, constants: dict[str, str]) -> str | None:
    value = _keyword_value(call, name)
    return None if value is None else _string_value(value, constants)


def _resolved_roles(call: ast.Call | None, constants: dict[str, str]) -> list[str]:
    value = _keyword_value(call, "roles")
    if value is None or (isinstance(value, ast.Constant) and value.value is None):
        return ["*"]
    if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
        roles: list[str] = []
        for element in value.elts:
            text = _string_value(element, constants)
            roles.append(text if text is not None else ast.unparse(element))
        return roles
    text = _string_value(value, constants)
    return [text] if text is not None else [ast.unparse(value)]


def _resolved_dry_run(call: ast.Call | None) -> bool:
    value = _keyword_value(call, "dry_run")
    if isinstance(value, ast.Constant) and isinstance(value.value, bool):
        return value.value
    return True


def _mentions_actor(annotation: ast.AST | None) -> bool:
    """True when an annotation refers to the injected ``Actor`` type."""
    if annotation is None:
        return False
    if isinstance(annotation, ast.Name):
        return annotation.id == "Actor"
    if isinstance(annotation, ast.Attribute):
        return annotation.attr == "Actor"
    if isinstance(annotation, ast.Constant):
        return isinstance(annotation.value, str) and "Actor" in annotation.value
    if isinstance(annotation, ast.Subscript):
        return _mentions_actor(annotation.value) or _mentions_actor(annotation.slice)
    if isinstance(annotation, ast.BinOp):
        return _mentions_actor(annotation.left) or _mentions_actor(annotation.right)
    if isinstance(annotation, (ast.List, ast.Tuple)):
        return any(_mentions_actor(item) for item in annotation.elts)
    return False


def _skip_parameter(arg: ast.arg) -> bool:
    return arg.arg in _INJECTED_PARAM_NAMES or _mentions_actor(arg.annotation)


def _format_parameter(arg: ast.arg, default: ast.AST | None) -> str:
    signature = ast.unparse(arg)
    if default is not None:
        signature += " = " + ast.unparse(default)
    return signature


def _parameter_signatures(func: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """Clean signatures of caller-visible parameters, in declaration order."""
    arguments = func.args
    positional = list(arguments.posonlyargs) + list(arguments.args)
    defaults = list(arguments.defaults)
    offset = len(positional) - len(defaults)
    signatures: list[str] = []
    for index, arg in enumerate(positional):
        if _skip_parameter(arg):
            continue
        signatures.append(_format_parameter(arg, defaults[index - offset] if index >= offset else None))
    if arguments.vararg is not None and not _skip_parameter(arguments.vararg):
        signatures.append("*" + ast.unparse(arguments.vararg))
    for arg, default in zip(arguments.kwonlyargs, arguments.kw_defaults):
        if _skip_parameter(arg):
            continue
        signatures.append(_format_parameter(arg, default))
    if arguments.kwarg is not None and not _skip_parameter(arguments.kwarg):
        signatures.append("**" + ast.unparse(arguments.kwarg))
    return signatures


def _docstring_first_line(func: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    docstring = ast.get_docstring(func) or ""
    lines = docstring.strip().splitlines()
    return lines[0].strip() if lines else ""


def _handler_summary_from_tree(tree: ast.Module) -> dict[str, Any] | None:
    """Summarise the single ``WorldHandler`` subclass using ``ast`` only."""
    handlers = _handler_class_nodes(tree)
    if len(handlers) > 1:
        raise ValueError("Define at most one WorldHandler subclass in the custom-code file.")
    if not handlers:
        return None
    handler = handlers[0]
    constants = _class_constants(tree)
    summary: dict[str, Any] = {
        "class_name": handler.name,
        "actions": [],
        "queries": [],
        "guards": [],
        "invariants": [],
    }
    for node in handler.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        kind: str | None = None
        call: ast.Call | None = None
        for decorator in node.decorator_list:
            candidate, candidate_call = _decorator_kind(decorator)
            if candidate is not None:
                kind, call = candidate, candidate_call
                break
        if kind is None:
            continue
        if kind == "invariant":
            summary["invariants"].append(
                {
                    "id": _keyword_string(call, "id", constants) or node.name,
                    "name": node.name,
                    "message": _keyword_string(call, "message", constants) or "",
                }
            )
            continue
        declared_summary = _keyword_string(call, "summary", constants)
        entry = {
            "name": _keyword_string(call, "name", constants) or node.name,
            "params": _parameter_signatures(node),
            "roles": _resolved_roles(call, constants),
            "summary": declared_summary if declared_summary is not None else _docstring_first_line(node),
        }
        if kind == "action":
            entry["dry_run"] = _resolved_dry_run(call)
            summary["actions"].append(entry)
        elif kind == "query":
            summary["queries"].append(entry)
        else:
            summary["guards"].append(entry)
    return summary


def extract_handler_summary(source: str) -> dict[str, Any] | None:
    """Summarise a Custom Code file with stdlib ``ast`` and zero execution.

    Returns ``None`` when the file declares no ``WorldHandler`` subclass;
    otherwise returns ``class_name`` plus ``actions``, ``queries``, ``guards``,
    and ``invariants``.  ``OVERRIDES`` is not required to be valid here: this
    helper only inspects the optional handler.
    """
    if not isinstance(source, str):
        raise ValueError("Custom Code source must be a string.")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise ValueError(
            "Custom Code syntax error at line %s: %s" % (exc.lineno, exc.msg)
        ) from None
    return _handler_summary_from_tree(tree)


def _check_json_value(value: Any, path: str) -> None:
    """Reject literals that JSON configs cannot carry (sets, bytes, ...)."""
    if value is None or isinstance(value, (bool, str, int, float)):
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _check_json_value(item, "%s[%d]" % (path, index))
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("OVERRIDES keys must be strings (%s)." % path)
            _check_json_value(item, "%s.%s" % (path, key))
        return
    raise ValueError(
        "OVERRIDES values must be JSON-compatible (dict, list, string, number, boolean, or None); "
        "found %s at %s." % (type(value).__name__, path)
    )


def _find_overrides(tree: ast.Module) -> ast.AST | None:
    """Return the value node of the single top-level ``OVERRIDES`` assignment."""
    found: ast.AST | None = None
    for node in tree.body:
        targets = []
        value = None
        if isinstance(node, ast.Assign):
            targets = [target for target in node.targets if isinstance(target, ast.Name)]
            value = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            targets = [node.target]
            value = node.value
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            if node.target.id == "OVERRIDES":
                raise ValueError("OVERRIDES must be a single literal assignment, not an augmented assignment.")
            continue
        matched = [target for target in targets if target.id == "OVERRIDES"]
        if not matched:
            continue
        if found is not None:
            raise ValueError("OVERRIDES may be assigned only once in the custom-code file.")
        if value is None:
            raise _literal_error(node.lineno)
        found = value
    return found


def parse_escape_hatch(source: str) -> dict[str, Any]:
    """Parse a Custom Code file without executing user Python code.

    Returns ``{"overrides", "has_handler", "handler_class", "override_keys",
    "handler_summary"}``.
    """
    if not isinstance(source, str):
        raise ValueError("Custom Code source must be a string.")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise ValueError(
            "Custom Code syntax error at line %s: %s" % (exc.lineno, exc.msg)
        ) from None

    value_node = _find_overrides(tree)
    if value_node is None:
        overrides: Any = {}
    else:
        try:
            overrides = ast.literal_eval(value_node)
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            raise _literal_error(value_node.lineno) from None
    if not isinstance(overrides, dict):
        raise ValueError("OVERRIDES must evaluate to a dict, got %s." % type(overrides).__name__)

    if any(not isinstance(key, str) for key in overrides):
        raise ValueError("OVERRIDES keys must be strings.")
    _check_json_value(overrides, "OVERRIDES")
    unknown = set(overrides) - ALLOWED_OVERRIDE_KEYS
    if unknown:
        raise _unknown_key_error(unknown)

    handler_summary = _handler_summary_from_tree(tree)
    return {
        "overrides": overrides,
        "has_handler": handler_summary is not None,
        "handler_class": handler_summary["class_name"] if handler_summary else None,
        "override_keys": sorted(overrides),
        "handler_summary": handler_summary,
    }


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge ``override`` into a copy of ``base``; ``None`` deletes."""
    result = copy.deepcopy(base)
    for key, value in override.items():
        if value is None:
            result.pop(key, None)
        elif isinstance(value, dict):
            current = result.get(key)
            result[key] = _deep_merge(current if isinstance(current, dict) else {}, value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def apply_escape_hatch_overrides(config: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """Return a deep-copied config where every declared override wins.

    ``world`` and ``task_templates`` merge recursively (nested ``None`` deletes
    a UI-generated key); every other allowed section replaces the UI value.
    """
    if not isinstance(config, dict):
        raise ValueError("Scenario config must be a JSON object.")
    if not isinstance(overrides, dict):
        raise ValueError("OVERRIDES must be a dict.")
    _check_json_value(overrides, "OVERRIDES")
    if any(not isinstance(key, str) for key in overrides):
        raise ValueError("OVERRIDES keys must be strings.")
    unknown = set(overrides) - ALLOWED_OVERRIDE_KEYS
    if unknown:
        raise _unknown_key_error(unknown)

    merged = copy.deepcopy(config)
    for key in sorted(overrides):
        value = overrides[key]
        if key in MERGE_OVERRIDE_KEYS:
            if value is None:
                merged.pop(key, None)
                continue
            if not isinstance(value, dict):
                raise ValueError("OVERRIDES[%r] must be a dict or None." % key)
            current = merged.get(key)
            merged[key] = _deep_merge(current if isinstance(current, dict) else {}, value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def render_escape_hatch_template(title: str = "") -> str:
    """Return a clean, commented Python Custom Code template."""
    label = " ".join(str(title or "Scenario").split())[:120].replace('"""', "'''") or "Scenario"
    return _TEMPLATE.format(label=label, allowed_keys=_ALLOWED_KEYS_TEXT)
