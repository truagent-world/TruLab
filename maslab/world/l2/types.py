"""L2 types, annotation parsing, and the provider result contract.

Parameter annotations are interpreted without ``typing.get_type_hints`` or
``eval``. Python 3.9 stores ``str | None`` as a string under
``from __future__ import annotations`` and cannot evaluate that union.
"""
from __future__ import annotations

import ast
import contextvars
import copy
import inspect
import json
import math
import re
import types
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable, Literal, Protocol

from maslab.protocol.errors import RegistryError, WorldError
from maslab.protocol.tool_protocol import LIMIT as TOOL_MESSAGE_LIMIT
from maslab.world.store import authorize_actor


def fit_world_response(result: dict[str, Any]) -> dict[str, Any]:
    """Ensure a world response fits inside the ``tools.sock`` JSON line budget."""
    body = {k: v for k, v in result.items() if k != "_audit"}
    message = json.dumps({"ok": True, "result": body}, ensure_ascii=False).encode("utf-8")
    if len(message) + 1 > TOOL_MESSAGE_LIMIT:
        raise WorldError("RESULT_TOO_LARGE", "Result exceeds the tool reply limit")
    return result


@dataclass
class OpResult:
    """Structured result returned by any ``WorldProvider.execute`` call."""

    data: dict[str, Any]
    mutated: bool = False
    target_keys: list[str] = field(default_factory=list)
    audit_extra: dict[str, Any] = field(default_factory=dict)


class WorldProvider(Protocol):
    """Unified service-resource provider contract used by ``WorldGateway``."""

    name: str
    namespace: str | None
    concurrency: Literal["serialized", "concurrent"]
    read_only: bool

    def initialize(self) -> None: ...

    def close(self) -> None: ...

    def prompt_summary(self, actor: dict[str, Any] | None = None) -> str: ...

    def help(self, actor: dict[str, Any]) -> dict[str, Any] | None: ...

    def execute(
        self,
        actor: dict[str, Any],
        op: str,
        params: dict[str, Any],
        *,
        read_only_check: bool = False,
    ) -> OpResult: ...


_OP_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_JSON_TYPES = {
    "any": "any",
    "none": "any",
    "str": "string",
    "int": "integer",
    "float": "number",
    "bool": "boolean",
    "list": "array",
    "dict": "object",
    "literal": "any",
    "union": "any",
}
_SIMPLE_KINDS = {
    "str": "str",
    "int": "int",
    "float": "float",
    "bool": "bool",
    "Any": "any",
    "dict": "dict",
    "Dict": "dict",
    "Mapping": "dict",
    "MutableMapping": "dict",
    "list": "list",
    "List": "list",
    "Sequence": "list",
    "MutableSequence": "list",
}
_LIST_BASES = {"list", "List", "Sequence", "MutableSequence"}
_DICT_BASES = {"dict", "Dict", "Mapping", "MutableMapping"}
_ACTOR_ANNOTATIONS = {"Actor", "maslab.world_sdk.Actor", "maslab.world.l2.types.Actor", "maslab.world.l2.Actor"}
_TASK_VIEW_ANNOTATIONS = {"TaskView", "maslab.world_sdk.TaskView", "maslab.world.l2.types.TaskView", "maslab.world.l2.TaskView"}


@dataclass(frozen=True)
class _Ann:
    kind: str
    label: str
    item: _Ann | None = None
    key: _Ann | None = None
    val: _Ann | None = None
    options: tuple[Any, ...] = ()
    members: tuple[_Ann, ...] = ()
    nullable: bool = False


_ANY = _Ann(kind="any", label="Any")
_STR = _Ann(kind="str", label="str")


@dataclass(frozen=True)
class _Param:
    name: str
    annotation: _Ann
    required: bool
    has_default: bool
    default: Any = None


@dataclass(frozen=True)
class _OpSpec:
    name: str
    kind: str
    summary: str
    roles: tuple[str, ...] | None
    supports_dry_run: bool
    mutated: bool
    inject_actor: bool
    actor_param: str | None
    pass_dry_run: bool
    params: tuple[_Param, ...]
    param_schemas: dict[str, Any]
    attr: str
    inject_task: bool = False
    task_param: str | None = None
    task_nullable: bool = True


@dataclass(frozen=True)
class _InvariantSpec:
    inv_id: str
    message: str
    error_code: str
    attr: str


@dataclass(frozen=True)
class Actor:
    """Controller-injected principal. Membership is explicit; ``matches`` applies RBAC."""

    name: str
    agent_id: str | None = None
    groups: frozenset[str] = frozenset()
    is_system: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "groups", frozenset(self.groups))

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Actor:
        """Build an actor from the controller dict (``name``, ``agent_id``, ``group_names``, ``is_system``)."""
        if not isinstance(raw, dict):
            raise WorldError("BAD_REQUEST", "actor 必须是对象")
        is_system = bool(raw.get("is_system"))
        name = raw.get("name")
        if not isinstance(name, str) or not name:
            name = "system" if is_system else ""
        agent_id = raw.get("agent_id")
        if agent_id is not None and not isinstance(agent_id, str):
            agent_id = str(agent_id)
        group_names = raw.get("group_names") or []
        if isinstance(group_names, str) or not isinstance(group_names, (list, tuple, set, frozenset)):
            group_names = []
        groups = frozenset(group for group in group_names if isinstance(group, str))
        return cls(name=name, agent_id=agent_id, groups=groups, is_system=is_system)

    def in_group(self, group: str) -> bool:
        """Return True only when ``group`` is an explicit membership, ignoring ``is_system``."""
        return group in self.groups

    def matches(self, selectors: Any, *, default_allow: bool = False) -> bool:
        """Match ``group:*`` / ``agent:*`` / ``system`` selectors via ``authorize_actor``."""
        raw_selectors = None if selectors is None else list(selectors)
        return authorize_actor(raw_selectors, self.to_dict(), default_allow=default_allow)

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "name": self.name,
            "group_names": sorted(self.groups),
            "is_system": self.is_system,
        }


@dataclass
class _CallState:
    actor: Actor
    op: str
    dry_run: bool
    read_only: bool
    target_keys: list[str]


_CALL: contextvars.ContextVar[_CallState | None] = contextvars.ContextVar("maslab_world_call", default=None)


def _current_call() -> _CallState | None:
    return _CALL.get()


def _coerce_actor(actor: Actor | dict[str, Any]) -> Actor:
    if isinstance(actor, Actor):
        return actor
    if isinstance(actor, dict):
        return Actor.from_dict(actor)
    raise WorldError("BAD_REQUEST", "actor 必须是对象")


@dataclass(frozen=True)
class TaskView:
    """Read-only task snapshot injected into ``@guard`` or returned by ``self.tasks``."""

    id: str
    channel: str
    title: str
    status: str
    phase: str
    assignee: str | None = None
    eligible: tuple[str, ...] = ()
    thread_id: str | None = None

    def __post_init__(self) -> None:
        eligible = self.eligible
        if eligible is None:
            normalized: tuple[str, ...] = ()
        elif isinstance(eligible, tuple) and all(isinstance(item, str) for item in eligible):
            return
        elif isinstance(eligible, (list, tuple)):
            normalized = tuple(str(item) for item in eligible)
        else:
            normalized = ()
        object.__setattr__(self, "eligible", normalized)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "TaskView":
        """Build a snapshot from the canonical TaskView keys."""
        if not isinstance(raw, dict):
            raise WorldError("BAD_REQUEST", "task 必须是对象")

        def _text(key: str, default: str = "") -> str:
            value = raw.get(key)
            if value is None:
                return default
            return value if isinstance(value, str) else str(value)

        def _optional(key: str) -> str | None:
            if key not in raw or raw.get(key) is None:
                return None
            value = raw.get(key)
            return value if isinstance(value, str) else str(value)

        eligible = raw.get("eligible")
        return cls(
            id=_text("id"),
            channel=_text("channel"),
            title=_text("title"),
            status=_text("status"),
            phase=_text("phase"),
            assignee=_optional("assignee"),
            eligible=eligible if isinstance(eligible, (list, tuple)) else (),
            thread_id=_optional("thread_id"),
        )


def _coerce_task_view(task: TaskView | dict[str, Any] | None) -> TaskView | None:
    if task is None:
        return None
    if isinstance(task, TaskView):
        return task
    if isinstance(task, dict):
        return TaskView.from_dict(task)
    raise WorldError("BAD_REQUEST", "task 必须是对象", details={"reason": "invalid_task"})


class TasksFacade:
    """Read-only task board. Empty when the controller did not install a reader."""

    def __init__(self, task_reader: Callable[[], Iterable[TaskView | dict[str, Any]]] | None = None) -> None:
        self._task_reader = task_reader

    def _load(self) -> list[TaskView]:
        reader = self._task_reader
        if reader is None:
            return []
        raw = reader()
        if raw is None:
            return []
        views: list[TaskView] = []
        for item in raw:
            view = _coerce_task_view(item)
            if view is not None:
                views.append(view)
        return views

    def _matches(
        self,
        view: TaskView,
        *,
        channel: str | None,
        state: str | None,
        phase: str | None,
        assignee: str | None,
    ) -> bool:
        if channel is not None and view.channel != channel:
            return False
        if state is not None and view.status != state:
            return False
        if phase is not None and view.phase != phase:
            return False
        if assignee is not None and view.assignee != assignee:
            return False
        return True

    def all(self) -> list[TaskView]:
        """Return every visible task snapshot."""
        return self._load()

    def list(
        self,
        *,
        channel: str | None = None,
        state: str | None = None,
        phase: str | None = None,
        assignee: str | None = None,
    ) -> list[TaskView]:
        """Filter snapshots. ``state`` matches ``TaskView.status``."""
        return [
            view
            for view in self._load()
            if self._matches(view, channel=channel, state=state, phase=phase, assignee=assignee)
        ]

    def count(
        self,
        *,
        channel: str | None = None,
        state: str | None = None,
        phase: str | None = None,
        assignee: str | None = None,
    ) -> int:
        return len(self.list(channel=channel, state=state, phase=phase, assignee=assignee))

    def exists(
        self,
        *,
        channel: str | None = None,
        state: str | None = None,
        phase: str | None = None,
        assignee: str | None = None,
    ) -> bool:
        return self.count(channel=channel, state=state, phase=phase, assignee=assignee) > 0

    def get(self, task_id: str) -> TaskView | None:
        for view in self._load():
            if view.id == task_id:
                return view
        return None


def _roles_are_system_only(roles: tuple[str, ...] | None) -> bool:
    return roles is not None and all(role == "system" for role in roles)


def _normalize_roles(roles: Any) -> tuple[str, ...] | None:
    if roles is None:
        return None
    if isinstance(roles, str) or not isinstance(roles, (list, tuple)):
        raise RegistryError("roles 必须是字符串列表或 None")
    normalized: list[str] = []
    for role in roles:
        if not isinstance(role, str) or not role:
            raise RegistryError("roles 必须是字符串列表或 None")
        normalized.append(role)
    return tuple(normalized)


def _validate_op_name(name: str) -> str:
    if not isinstance(name, str) or name == "help" or not _OP_NAME_RE.fullmatch(name):
        raise RegistryError(f"world 操作名不合法: {name}")
    return name


def _is_actor_annotation(annotation: Any) -> bool:
    if annotation is Actor:
        return True
    if isinstance(annotation, str):
        return annotation.strip() in _ACTOR_ANNOTATIONS
    return False


def _dotted_annotation(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted_annotation(node.value)
        if base:
            return base + "." + node.attr
    return None


def _is_none_annotation(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and node.value is None:
        return True
    return isinstance(node, ast.Name) and node.id in {"None", "NoneType"}


def _task_ast_info(node: ast.AST, *, _depth: int = 0) -> tuple[bool, bool]:
    """Return ``(is_task_view, nullable)`` without evaluating the annotation."""
    if _depth > 4:
        return False, False
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            parsed = ast.parse(node.value, mode="eval").body
        except SyntaxError:
            return False, False
        return _task_ast_info(parsed, _depth=_depth + 1)
    if isinstance(node, (ast.Name, ast.Attribute)):
        return _dotted_annotation(node) in _TASK_VIEW_ANNOTATIONS, False
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        if _is_none_annotation(node.left):
            is_task, _nullable = _task_ast_info(node.right, _depth=_depth + 1)
            return (True, True) if is_task else (False, False)
        if _is_none_annotation(node.right):
            is_task, _nullable = _task_ast_info(node.left, _depth=_depth + 1)
            return (True, True) if is_task else (False, False)
        return False, False
    if isinstance(node, ast.Subscript):
        base = _dotted_annotation(node.value) or ""
        if base not in {"Optional", "Union", "typing.Optional", "typing.Union"}:
            return False, False
        args = _slice_args(node.slice)
        if base.endswith("Optional"):
            if len(args) != 1:
                return False, False
            is_task, _nullable = _task_ast_info(args[0], _depth=_depth + 1)
            return (True, True) if is_task else (False, False)
        taskish = False
        other = False
        has_none = False
        for arg in args:
            if _is_none_annotation(arg):
                has_none = True
                continue
            is_task, _nullable = _task_ast_info(arg, _depth=_depth + 1)
            if is_task:
                taskish = True
            else:
                other = True
        if taskish and not other:
            return True, has_none
    return False, False


def _is_task_view_type(annotation: Any) -> bool:
    if annotation is TaskView:
        return True
    name = getattr(annotation, "__name__", None) or getattr(annotation, "__qualname__", None)
    module = getattr(annotation, "__module__", None)
    return name == "TaskView" and module in {"maslab.world_sdk", "maslab.world.l2", "maslab.world.l2.types"}


def _task_annotation_info(annotation: Any) -> tuple[bool, bool]:
    """Return ``(is_task_view, nullable)`` for a live or string annotation."""
    if annotation is inspect.Parameter.empty:
        return False, False
    if isinstance(annotation, str):
        text = annotation.strip()
        if text in _TASK_VIEW_ANNOTATIONS:
            return True, False
        try:
            tree = ast.parse(text, mode="eval")
        except SyntaxError:
            return False, False
        return _task_ast_info(tree.body)
    if _is_task_view_type(annotation):
        return True, False
    try:
        import typing

        origin = typing.get_origin(annotation)
        args = typing.get_args(annotation) if origin is not None else ()
    except Exception:
        return False, False
    union_type = getattr(types, "UnionType", None)
    if origin is not typing.Union and not (union_type is not None and origin is union_type):
        return False, False
    taskish = False
    other = False
    has_none = False
    for arg in args:
        if arg is type(None):
            has_none = True
            continue
        is_task, nested_nullable = _task_annotation_info(arg)
        if is_task:
            taskish = True
            has_none = has_none or nested_nullable
        else:
            other = True
    if taskish and not other:
        return True, has_none
    return False, False


def _param_is_actor(param: inspect.Parameter) -> bool:
    if _task_annotation_info(param.annotation)[0]:
        return False
    return param.name == "actor" or _is_actor_annotation(param.annotation)


def _param_task_injection(param: inspect.Parameter) -> tuple[bool, bool]:
    """Return ``(inject, nullable)`` for a ``@guard`` task parameter."""
    is_task, ann_nullable = _task_annotation_info(param.annotation)
    has_none_default = param.default is None
    if is_task:
        return True, bool(ann_nullable or has_none_default)
    if param.name == "task" and param.annotation is inspect.Parameter.empty:
        return True, has_none_default
    return False, False


def _literal_label(options: tuple[Any, ...]) -> str:
    return "Literal[" + ", ".join(repr(option) for option in options) + "]"


def _literal_json_type(options: tuple[Any, ...]) -> str:
    kinds: set[str] = set()
    for option in options:
        if isinstance(option, bool):
            kinds.add("boolean")
        elif isinstance(option, str):
            kinds.add("string")
        elif isinstance(option, int):
            kinds.add("integer")
        elif isinstance(option, float):
            kinds.add("number")
        else:
            kinds.add("any")
    if len(kinds) == 1:
        return kinds.pop()
    return "any"


def _json_type(annotation: _Ann) -> str:
    if annotation.kind == "literal":
        return _literal_json_type(annotation.options)
    if annotation.kind == "union":
        kinds = {_json_type(member) for member in annotation.members}
        if len(kinds) == 1:
            return kinds.pop()
        return "any"
    return _JSON_TYPES.get(annotation.kind, "any")


def _schema_for(annotation: _Ann) -> dict[str, Any]:
    if annotation.kind == "literal":
        schema: dict[str, Any] = {"type": _literal_json_type(annotation.options), "enum": list(annotation.options)}
    else:
        schema = {"type": _json_type(annotation)}
        if annotation.kind == "list" and annotation.item is not None:
            if not (annotation.item.kind == "any" and not annotation.item.nullable):
                schema["items"] = _schema_for(annotation.item)
    if annotation.nullable:
        schema["nullable"] = True
    return schema


def _copy_default(value: Any) -> Any:
    if isinstance(value, (list, dict)):
        try:
            return copy.deepcopy(value)
        except Exception:
            return value
    return value


def _flatten_union(parts: list[_Ann]) -> _Ann:
    nullable = False
    members: list[_Ann] = []
    for part in parts:
        if part.kind == "none":
            nullable = True
            continue
        if part.kind == "union":
            nullable = nullable or part.nullable
            members.extend(part.members)
            continue
        if part.nullable:
            nullable = True
            members.append(replace(part, nullable=False, label=part.label.split(" | None")[0]))
            continue
        members.append(part)
    if not members:
        return _Ann(kind="none", label="None", nullable=True)
    if len(members) == 1:
        only = members[0]
        label = only.label + " | None" if nullable and not only.label.endswith("| None") else only.label
        if nullable and "| None" not in label:
            label = only.label + " | None"
        return replace(only, nullable=only.nullable or nullable, label=label if nullable else only.label)
    label = " | ".join(member.label for member in members)
    if nullable:
        label += " | None"
    return _Ann(kind="union", label=label, members=tuple(members), nullable=nullable)


def _from_name(name: str) -> _Ann:
    if name in {"Any"}:
        return _ANY
    if name in {"None", "NoneType"}:
        return _Ann(kind="none", label="None")
    kind = _SIMPLE_KINDS.get(name)
    if kind == "any":
        return _ANY
    if kind == "str":
        return _STR
    if kind == "int":
        return _Ann(kind="int", label="int")
    if kind == "float":
        return _Ann(kind="float", label="float")
    if kind == "bool":
        return _Ann(kind="bool", label="bool")
    if kind == "list":
        return _Ann(kind="list", label="list", item=_ANY)
    if kind == "dict":
        return _Ann(kind="dict", label="dict", key=_STR, val=_ANY)
    raise RegistryError(f"不支持的类型注解: {name}")


def _base_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    raise RegistryError("不支持的类型注解")


def _slice_args(node: ast.AST) -> list[ast.AST]:
    index = getattr(ast, "Index", None)
    if index is not None and isinstance(node, index):
        node = node.value  # type: ignore[attr-defined]
    if isinstance(node, ast.Tuple):
        return list(node.elts)
    return [node]


def _literal_value(node: ast.AST) -> Any:
    if isinstance(node, ast.Constant):
        value = node.value
        if isinstance(value, bool) or value is None or isinstance(value, (str, int)):
            return value
        if isinstance(value, float):
            if not math.isfinite(value):
                raise RegistryError("Literal 不能包含 NaN 或 Infinity")
            return value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)) and isinstance(node.operand, ast.Constant):
        value = node.operand.value
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise RegistryError("Literal 只支持标量")
        if isinstance(value, float) and not math.isfinite(value):
            raise RegistryError("Literal 不能包含 NaN 或 Infinity")
        return value if isinstance(node.op, ast.UAdd) else -value
    raise RegistryError("Literal 只支持标量")


def _parse_subscript(base: str, slice_node: ast.AST) -> _Ann:
    args = _slice_args(slice_node)
    if base == "Optional":
        if len(args) != 1:
            raise RegistryError("Optional 需要一个类型参数")
        return _flatten_union([_parse_ast(args[0]), _Ann(kind="none", label="None")])
    if base == "Union":
        if not args:
            raise RegistryError("Union 需要类型参数")
        return _flatten_union([_parse_ast(arg) for arg in args])
    if base == "Literal":
        if not args:
            raise RegistryError("Literal 需要至少一个值")
        options = tuple(_literal_value(arg) for arg in args)
        return _Ann(kind="literal", label=_literal_label(options), options=options)
    if base in _LIST_BASES:
        if len(args) != 1:
            raise RegistryError(f"{base} 需要一个类型参数")
        item = _parse_ast(args[0])
        return _Ann(kind="list", label=f"list[{item.label}]", item=item)
    if base in _DICT_BASES:
        if len(args) != 2:
            raise RegistryError(f"{base} 需要键和值两个类型参数")
        key = _parse_ast(args[0])
        val = _parse_ast(args[1])
        return _Ann(kind="dict", label=f"dict[{key.label}, {val.label}]", key=key, val=val)
    raise RegistryError(f"不支持的类型注解: {base}")


def _parse_ast(node: ast.AST) -> _Ann:
    if isinstance(node, ast.Constant) and node.value is None:
        return _Ann(kind="none", label="None")
    if isinstance(node, ast.Name):
        return _from_name(node.id)
    if isinstance(node, ast.Attribute):
        return _from_name(node.attr)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _flatten_union([_parse_ast(node.left), _parse_ast(node.right)])
    if isinstance(node, ast.Subscript):
        return _parse_subscript(_base_name(node.value), node.slice)
    raise RegistryError("不支持的类型注解")


def _parse_runtime(annotation: Any) -> _Ann:
    if annotation is Any or annotation is type(None):
        return _ANY if annotation is Any else _Ann(kind="none", label="None")
    if annotation is str:
        return _STR
    if annotation is bool:
        return _Ann(kind="bool", label="bool")
    if annotation is int:
        return _Ann(kind="int", label="int")
    if annotation is float:
        return _Ann(kind="float", label="float")
    if annotation is list:
        return _Ann(kind="list", label="list", item=_ANY)
    if annotation is dict:
        return _Ann(kind="dict", label="dict", key=_STR, val=_ANY)
    origin = getattr(annotation, "__origin__", None)
    if origin is None:
        try:
            import typing

            origin = typing.get_origin(annotation)
            args = typing.get_args(annotation)
        except Exception as exc:
            raise RegistryError(f"不支持的类型注解: {annotation!r}") from exc
    else:
        import typing

        args = typing.get_args(annotation)
    if origin is None:
        raise RegistryError(f"不支持的类型注解: {annotation!r}")
    import typing

    union_type = getattr(types, "UnionType", None)
    if origin is typing.Union or (union_type is not None and origin is union_type):
        return _flatten_union([_parse_runtime(arg) for arg in args])
    if origin is typing.Literal:
        options = tuple(args)
        for option in options:
            if isinstance(option, bool) or option is None or isinstance(option, (str, int)):
                continue
            if isinstance(option, float) and math.isfinite(option):
                continue
            raise RegistryError("Literal 只支持标量")
        return _Ann(kind="literal", label=_literal_label(options), options=options)
    mapping_origins = {dict, typing.Dict, typing.Mapping, typing.MutableMapping}
    sequence_origins = {list, typing.List, typing.Sequence, typing.MutableSequence}
    try:
        from collections.abc import Mapping as AbcMapping
        from collections.abc import MutableMapping as AbcMutableMapping
        from collections.abc import MutableSequence as AbcMutableSequence
        from collections.abc import Sequence as AbcSequence

        mapping_origins |= {AbcMapping, AbcMutableMapping}
        sequence_origins |= {AbcSequence, AbcMutableSequence}
    except Exception:
        pass
    if origin in sequence_origins:
        item = _parse_runtime(args[0]) if args else _ANY
        label = f"list[{item.label}]" if args else "list"
        return _Ann(kind="list", label=label, item=item)
    if origin in mapping_origins:
        if len(args) == 2:
            key = _parse_runtime(args[0])
            val = _parse_runtime(args[1])
        else:
            key, val = _STR, _ANY
        return _Ann(kind="dict", label=f"dict[{key.label}, {val.label}]", key=key, val=val)
    raise RegistryError(f"不支持的类型注解: {annotation!r}")


def _parse_annotation(annotation: Any, *, op_name: str, param: str) -> _Ann:
    """Parse one parameter annotation without evaluating PEP 604 unions."""
    if annotation is inspect.Parameter.empty:
        return _ANY
    try:
        if isinstance(annotation, str):
            try:
                tree = ast.parse(annotation, mode="eval")
            except SyntaxError as exc:
                raise RegistryError(f"无法解析类型注解: {annotation}") from exc
            return _parse_ast(tree.body)
        return _parse_runtime(annotation)
    except RegistryError as exc:
        raise RegistryError(f"操作 {op_name} 的参数 {param} 类型注解无效: {exc}") from exc


def _non_finite(value: Any) -> bool:
    return isinstance(value, float) and not isinstance(value, bool) and not math.isfinite(value)


def _type_error(annotation: _Ann, *, param: str, op: str) -> WorldError:
    return WorldError(
        "VALIDATION_ERROR",
        f"参数 {param} 类型不匹配，期望 {annotation.label}",
        details={"op": op, "param": param, "expected": annotation.label},
    )


def _finite_error(*, param: str, op: str) -> WorldError:
    return WorldError(
        "VALIDATION_ERROR",
        f"参数 {param} 不能是 NaN 或 Infinity",
        details={"op": op, "param": param, "expected": "finite number"},
    )


def _copy_jsonable(value: Any, *, param: str, op: str) -> Any:
    if _non_finite(value):
        raise _finite_error(param=param, op=op)
    if value is None or type(value) is bool or isinstance(value, str):
        return value
    if type(value) is int:
        return value
    if isinstance(value, float):
        return value
    if isinstance(value, list):
        return [_copy_jsonable(item, param=param, op=op) for item in value]
    if isinstance(value, dict):
        copied: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"参数 {param} 的对象键必须是字符串",
                    details={"op": op, "param": param, "expected": "JSON object with string keys"},
                )
            copied[key] = _copy_jsonable(item, param=param, op=op)
        return copied
    raise WorldError(
        "VALIDATION_ERROR",
        f"参数 {param} 必须是合法 JSON 值",
        details={"op": op, "param": param, "expected": "JSON value"},
    )


def _literal_match(value: Any, option: Any) -> bool:
    if isinstance(value, bool) != isinstance(option, bool):
        return False
    return value == option


def _check_value(annotation: _Ann, value: Any, *, param: str, op: str) -> Any:
    if _non_finite(value):
        raise _finite_error(param=param, op=op)
    if value is None:
        if annotation.nullable or annotation.kind in {"none", "any"}:
            return None
        raise _type_error(annotation, param=param, op=op)
    if annotation.kind == "any":
        return _copy_jsonable(value, param=param, op=op)
    if annotation.kind == "none":
        raise _type_error(annotation, param=param, op=op)
    if annotation.kind == "union":
        for member in annotation.members:
            try:
                return _check_value(member, value, param=param, op=op)
            except WorldError:
                continue
        raise _type_error(annotation, param=param, op=op)
    if annotation.kind == "literal":
        for option in annotation.options:
            if _literal_match(value, option):
                return value
        raise WorldError(
            "VALIDATION_ERROR",
            f"参数 {param} 不在允许范围内",
            details={"param": param, "allowed": list(annotation.options), "op": op},
        )
    if annotation.kind == "str":
        if isinstance(value, str):
            return value
        raise _type_error(annotation, param=param, op=op)
    if annotation.kind == "int":
        if type(value) is int and -(2**63) <= value < 2**63:
            return value
        raise _type_error(annotation, param=param, op=op)
    if annotation.kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise _type_error(annotation, param=param, op=op)
        number = float(value)
        if not math.isfinite(number):
            raise _finite_error(param=param, op=op)
        return number
    if annotation.kind == "bool":
        if type(value) is bool:
            return value
        raise _type_error(annotation, param=param, op=op)
    if annotation.kind == "list":
        if not isinstance(value, list):
            raise _type_error(annotation, param=param, op=op)
        item_ann = annotation.item or _ANY
        return [_check_value(item_ann, item, param=param, op=op) for item in value]
    if annotation.kind == "dict":
        if not isinstance(value, dict):
            raise _type_error(annotation, param=param, op=op)
        key_ann = annotation.key or _STR
        val_ann = annotation.val or _ANY
        copied_dict: dict[Any, Any] = {}
        for key, item in value.items():
            checked_key = _check_value(key_ann, key, param=param, op=op)
            copied_dict[checked_key] = _check_value(val_ann, item, param=param, op=op)
        return copied_dict
    raise _type_error(annotation, param=param, op=op)


def _param_schemas(params: list[_Param]) -> dict[str, Any]:
    schemas: dict[str, Any] = {}
    for param in params:
        schema = _schema_for(param.annotation)
        schema["required"] = param.required
        if param.has_default:
            schema["default"] = _copy_default(param.default)
        schemas[param.name] = schema
    return schemas
