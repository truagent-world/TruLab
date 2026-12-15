"""L2 operation decorators and ``WorldHandler`` dispatch."""
from __future__ import annotations

import copy
import inspect
import sqlite3
import types
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

from trulab.protocol.errors import RegistryError, WorldError
from trulab.world.l2.facades import FilesFacade, ReadContext, TxContext, WorkspacesFacade
from trulab.world.l2.types import (
    Actor,
    OpResult,
    _CALL,
    _CallState,
    _InvariantSpec,
    _OpSpec,
    _Param,
    _actor_inject_mode,
    _check_value,
    _coerce_actor,
    _current_call,
    _is_actor_annotation,
    _normalize_roles,
    _param_schemas,
    _parse_annotation,
    _roles_are_system_only,
    _task_annotation_info,
    _validate_op_name,
    fit_world_response,
)
from trulab.world.store import (
    INVARIANT_ID_RE,
    format_target_key,
    is_sqlite_auth_error,
    make_write_sql_authorizer,
    read_only_world_call,
    readonly_sql_authorizer,
)


def _build_op_spec(
    func: Any,
    *,
    kind: str,
    op_name: str,
    roles: Any,
    summary: str,
    supports_dry_run: bool,
    mutated: bool,
) -> _OpSpec:
    if inspect.iscoroutinefunction(func):
        raise RegistryError(f"Operation {op_name} must not be an async function")
    if not isinstance(summary, str):
        raise RegistryError("summary must be a string")
    if kind == "action" and type(supports_dry_run) is not bool:
        raise RegistryError("dry_run must be a boolean")
    signature = inspect.signature(func)
    params: list[_Param] = []
    inject_actor = False
    actor_param: str | None = None
    actor_mode = "object"
    pass_dry_run = False
    skipped_self = False
    seen_value_param = False
    for param in signature.parameters.values():
        if not skipped_self and param.name == "self" and param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            skipped_self = True
            continue
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            raise RegistryError(f"Operation {op_name} does not support *args or **kwargs so that a deterministic parameter schema can be generated")
        if _task_annotation_info(param.annotation)[0]:
            raise RegistryError(f"Operation {op_name} cannot use TaskView")
        if kind == "action" and param.name == "dry_run":
            pass_dry_run = True
            continue
        mode = _actor_inject_mode(param) if not seen_value_param and not pass_dry_run else None
        if mode is not None:
            if inject_actor:
                raise RegistryError(f"Operation {op_name} cannot inject actor more than once")
            inject_actor = True
            actor_param = param.name
            actor_mode = mode
            continue
        if param.name == "actor" or _is_actor_annotation(param.annotation):
            raise RegistryError(f"Operation {op_name} cannot declare actor as a regular parameter")
        seen_value_param = True
        annotation = _parse_annotation(param.annotation, op_name=op_name, param=param.name)
        if kind == "guard" and annotation.kind in {"list", "dict"}:
            raise RegistryError(f"@guard on operation {op_name} accepts only scalar parameters")
        required = param.default is inspect.Parameter.empty
        params.append(
            _Param(
                name=param.name,
                annotation=annotation,
                required=required,
                has_default=not required,
                default=None if required else param.default,
            )
        )
    visible_dry_run = bool(supports_dry_run or pass_dry_run) if kind == "action" else False
    return _OpSpec(
        name=op_name,
        kind=kind,
        summary=summary,
        roles=_normalize_roles(roles),
        supports_dry_run=visible_dry_run,
        mutated=mutated,
        inject_actor=inject_actor,
        actor_param=actor_param,
        pass_dry_run=pass_dry_run if kind == "action" else False,
        params=tuple(params),
        param_schemas=_param_schemas(params),
        attr=func.__name__,
        actor_mode=actor_mode,
    )


def _decorate_op(
    func: Any,
    *,
    kind: str,
    roles: Any,
    summary: str,
    supports_dry_run: bool,
    mutated: bool,
    name: str | None,
) -> Any:
    op_name = _validate_op_name(name or func.__name__)
    spec = _build_op_spec(
        func,
        kind=kind,
        op_name=op_name,
        roles=roles,
        summary=summary,
        supports_dry_run=supports_dry_run,
        mutated=mutated,
    )
    setattr(func, "__trulab_op__", spec)
    return func


def action(
    fn: Any = None,
    *,
    roles: list[str] | None = None,
    summary: str = "",
    dry_run: bool = True,
    name: str | None = None,
) -> Any:
    """Mark a mutating world operation. Bare ``@action`` and ``@action(...)`` both work."""

    def decorate(func: Any) -> Any:
        return _decorate_op(
            func,
            kind="action",
            roles=roles,
            summary=summary,
            supports_dry_run=bool(dry_run),
            mutated=True,
            name=name,
        )

    if callable(fn) and not isinstance(fn, type):
        return decorate(fn)
    if fn is not None:
        raise RegistryError("Invalid arguments to the action decorator")
    return decorate


def query(
    fn: Any = None,
    *,
    roles: list[str] | None = None,
    summary: str = "",
    name: str | None = None,
) -> Any:
    """Mark a read-only world operation."""

    def decorate(func: Any) -> Any:
        return _decorate_op(
            func,
            kind="query",
            roles=roles,
            summary=summary,
            supports_dry_run=False,
            mutated=False,
            name=name,
        )

    if callable(fn) and not isinstance(fn, type):
        return decorate(fn)
    if fn is not None:
        raise RegistryError("Invalid arguments to the query decorator")
    return decorate


def guard(
    fn: Any = None,
    *,
    roles: list[str] | None = None,
    summary: str = "",
    name: str | None = None,
) -> Any:
    """Mark a read-only predicate used by task guards and world triggers."""

    def decorate(func: Any) -> Any:
        return _decorate_op(
            func,
            kind="guard",
            roles=roles,
            summary=summary,
            supports_dry_run=False,
            mutated=False,
            name=name,
        )

    if callable(fn) and not isinstance(fn, type):
        return decorate(fn)
    if fn is not None:
        raise RegistryError("Invalid arguments to the guard decorator")
    return decorate


def invariant(
    _fn: Any = None,
    *,
    id: str | None = None,
    message: str,
    error_code: str = "INVARIANT_VIOLATION",
) -> Any:
    """Attach an invariant checked inside every ``SqliteStore.write_tx`` commit."""
    if _fn is not None:
        raise RegistryError("invariant must be written as @invariant(...)")

    def decorate(func: Any) -> Any:
        inv_id = id or func.__name__
        if not isinstance(inv_id, str) or not INVARIANT_ID_RE.fullmatch(inv_id):
            raise RegistryError(f"Invalid Python invariant id: {inv_id!r}")
        if not isinstance(message, str) or not message.strip():
            raise RegistryError(f"Python invariant {inv_id} must provide a non-empty message")
        if not isinstance(error_code, str) or not error_code.strip():
            raise RegistryError(f"Python invariant {inv_id} error_code must be a non-empty string")
        spec = _InvariantSpec(
            inv_id=inv_id,
            message=message.strip(),
            error_code=error_code.strip(),
            attr=func.__name__,
        )
        setattr(func, "__trulab_invariant__", spec)
        return func

    return decorate


def _unwrap_function(value: Any) -> Any:
    if isinstance(value, (staticmethod, classmethod)):
        value = value.__func__
    if isinstance(value, types.FunctionType):
        return value
    return None


def _collect_declarations(cls: type) -> tuple[dict[str, _OpSpec], list[_InvariantSpec]]:
    ops: dict[str, _OpSpec] = {}
    op_owner: dict[str, str] = {}
    invariants: dict[str, _InvariantSpec] = {}
    inv_owner: dict[str, str] = {}
    for klass in reversed(cls.__mro__):
        if klass is object:
            continue
        for attr, value in klass.__dict__.items():
            fn = _unwrap_function(value)
            if attr in op_owner:
                ops.pop(op_owner.pop(attr), None)
            if attr in inv_owner:
                invariants.pop(inv_owner.pop(attr), None)
            if fn is None:
                continue
            op_spec = getattr(fn, "__trulab_op__", None)
            inv_spec = getattr(fn, "__trulab_invariant__", None)
            if isinstance(op_spec, _OpSpec):
                if op_spec.name in ops:
                    raise RegistryError(f"Duplicate world operation name: {op_spec.name}")
                stored = op_spec if op_spec.attr == attr else replace(op_spec, attr=attr)
                ops[stored.name] = stored
                op_owner[attr] = stored.name
            if isinstance(inv_spec, _InvariantSpec):
                if inv_spec.inv_id in invariants:
                    raise RegistryError(f"Duplicate world invariant id: {inv_spec.inv_id}")
                stored_inv = inv_spec if inv_spec.attr == attr else replace(inv_spec, attr=attr)
                invariants[stored_inv.inv_id] = stored_inv
                inv_owner[attr] = stored_inv.inv_id
    return ops, list(invariants.values())


def _normalize_result(spec: _OpSpec, raw: Any, *, dry_run: bool) -> dict[str, Any]:
    if spec.kind == "guard":
        if isinstance(raw, dict) and "matched" in raw:
            data = dict(raw)
            data["matched"] = bool(data["matched"])
        else:
            data = {"matched": bool(raw)}
    elif isinstance(raw, dict):
        data = dict(raw)
    elif raw is None:
        data = {"ok": True}
    else:
        data = {"value": raw}
    if dry_run and spec.kind == "action":
        data["dry_run"] = True
    return data


class WorldHandler:
    """Base class for an L2 scenario handler. Declare operations with ``@action`` / ``@query`` / ``@guard``."""

    description: str = ""
    _ops: dict[str, _OpSpec] = {}
    _invariants: list[_InvariantSpec] = []

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        ops, invariants = _collect_declarations(cls)
        cls._ops = ops
        cls._invariants = invariants

    def __init__(
        self,
        *,
        store: Any = None,
        files: Any = None,
        run_dir: Path | None = None,
        config: dict[str, Any] | None = None,
    ) -> None:
        self.store = store
        self._file_store = files
        self.run_dir = Path(run_dir).resolve() if run_dir is not None else None
        self.config = dict(config or {})
        self.files = FilesFacade(self)
        self.workspaces = WorkspacesFacade(self)

    @property
    def op_names(self) -> tuple[str, ...]:
        return tuple(sorted(self._ops))

    def _effective_description(self) -> str:
        text = self.description
        if isinstance(text, str) and text.strip():
            return text.strip()
        raw = self.config.get("description") if isinstance(self.config, dict) else ""
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
        docstring = self.__class__.__doc__
        if isinstance(docstring, str) and docstring.strip():
            return docstring.strip()
        return ""

    def _register_invariants(self) -> None:
        if self.store is None:
            return
        for spec in self._invariants:
            bound = getattr(self, spec.attr)
            self.store.register_invariant(
                spec.inv_id,
                bound,
                message=spec.message,
                error_code=spec.error_code,
            )

    def on_initialize(self) -> None:
        return None

    def on_close(self) -> None:
        return None

    def track(self, target_key: str) -> str:
        if not isinstance(target_key, str) or not target_key:
            raise WorldError("VALIDATION_ERROR", "target_key must be a non-empty string")
        state = _current_call()
        if state is not None and target_key not in state.target_keys:
            state.target_keys.append(target_key)
        return target_key

    def record_revision(self, key: str, revision: int, *, previous: int | None = None) -> None:
        """Attach explicit version evidence to this call only, without recording content."""
        state = _current_call()
        if state is None or state.dry_run or type(revision) is not int:
            return
        if previous is None:
            state.revisions.append({"resource_key": key, "read_rev": revision})
        elif not state.read_only and type(previous) is int:
            state.revisions.append({"resource_key": key, "before_rev": previous, "after_rev": revision})

    def track_row(self, table: str, key: dict[str, Any]) -> str:
        return self.track(format_target_key(table, key))

    def now_iso(self) -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def new_id(self, prefix: str = "") -> str:
        return f"{prefix}{uuid4().hex[:12]}"

    @contextmanager
    def tx(self, tables: list[str] | None = None, *, dry_run: bool | None = None) -> Iterator[TxContext]:
        """Open ``SqliteStore.write_tx``. ``tables`` installs a write allow-list authorizer."""
        if self.store is None:
            raise WorldError("CONFIG_ERROR", "world.database is not configured for this Scenario")
        state = _current_call()
        if state is not None and state.read_only:
            raise WorldError("FORBIDDEN", "Read-only operations cannot open a write transaction", details={"reason": "read_only_violation"})
        if dry_run is None and state is not None:
            effective = bool(state.dry_run)
        else:
            effective = bool(dry_run)
        if tables is not None:
            if isinstance(tables, str) or not isinstance(tables, (list, tuple, set, frozenset)):
                raise WorldError("VALIDATION_ERROR", "tables must be a list of table names")
            if any(not isinstance(name, str) or not name for name in tables):
                raise WorldError("VALIDATION_ERROR", "tables must be a list of table names")
        with self.store.write_tx(dry_run=effective) as conn:
            if tables is not None or state is not None:
                allowed_tables = set(tables) if tables is not None else None
                conn.set_authorizer(make_write_sql_authorizer(allowed_tables))
            yield TxContext(self, conn, effective)

    @contextmanager
    def ro(self) -> Iterator[ReadContext]:
        if self.store is None:
            raise WorldError("CONFIG_ERROR", "world.database is not configured for this Scenario")
        with self.store.read_tx() as conn:
            conn.set_authorizer(readonly_sql_authorizer)
            yield ReadContext(self, conn)

    def one(self, sql: str, params: Any = ()) -> dict[str, Any] | None:
        with self.ro() as ro:
            return ro.one(sql, params)

    def all(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        with self.ro() as ro:
            return ro.all(sql, params)

    def scalar(self, sql: str, params: Any = ()) -> Any:
        with self.ro() as ro:
            return ro.scalar(sql, params)

    def exists(self, sql: str, params: Any = ()) -> bool:
        with self.ro() as ro:
            return ro.exists(sql, params)

    def exists_in(self, conn: sqlite3.Connection, sql: str, params: Any = ()) -> bool:
        try:
            row = conn.execute(sql, params).fetchone()
        except sqlite3.DatabaseError as exc:
            if is_sqlite_auth_error(exc):
                raise WorldError(
                    "FORBIDDEN",
                    f"Unauthorized SQL operation: {exc}",
                    details={"reason": "sql_authorizer_denied"},
                ) from exc
            raise
        return row is not None

    def help(self, actor: dict[str, Any] | Actor) -> dict[str, Any] | None:
        actor_obj = _coerce_actor(actor)
        visible: dict[str, Any] = {}
        for name, spec in sorted(self._ops.items()):
            if spec.kind == "guard" and not actor_obj.is_system:
                continue
            if spec.roles is not None and not actor_obj.matches(spec.roles):
                continue
            visible[name] = {
                "kind": spec.kind,
                "summary": spec.summary,
                "supports_dry_run": spec.supports_dry_run,
                "params": copy.deepcopy(spec.param_schemas),
            }
        if not visible:
            return None
        return fit_world_response(
            {
                "type": "handler",
                "description": self._effective_description(),
                "ops": visible,
            }
        )

    def prompt_summary(self, actor: dict[str, Any] | Actor | None = None) -> str:
        if actor is None:
            visible = [
                name
                for name, spec in sorted(self._ops.items())
                if spec.kind != "guard" and not _roles_are_system_only(spec.roles)
            ]
        else:
            actor_obj = _coerce_actor(actor)
            if actor_obj.is_system:
                visible = [
                    name
                    for name, spec in sorted(self._ops.items())
                    if spec.roles is None or actor_obj.matches(spec.roles)
                ]
            else:
                visible = [
                    name
                    for name, spec in sorted(self._ops.items())
                    if spec.kind != "guard" and (spec.roles is None or actor_obj.matches(spec.roles))
                ]
        if not visible:
            return ""
        return "Available domain operations: " + ", ".join(visible)

    def _bind(
        self,
        spec: _OpSpec,
        actor: Actor,
        params: dict[str, Any] | None,
        *,
        task: Any = None,
    ) -> tuple[dict[str, Any], bool]:
        if params is None:
            raw: dict[Any, Any] = {}
        elif isinstance(params, dict):
            raw = dict(params)
        else:
            raise WorldError("BAD_REQUEST", "world params must be a JSON object", details={"op": spec.name})
        effective_dry_run = False
        if spec.kind == "action" and (spec.supports_dry_run or spec.pass_dry_run):
            if "dry_run" in raw:
                flag = raw.pop("dry_run")
                if type(flag) is not bool:
                    raise WorldError(
                        "VALIDATION_ERROR",
                        "dry_run must be a boolean",
                        details={"op": spec.name, "param": "dry_run", "expected": "boolean"},
                    )
                effective_dry_run = flag
        public = {param.name for param in spec.params}
        unknown = [key for key in raw if key not in public]
        if unknown:
            labels = sorted(str(key) for key in unknown)
            raise WorldError(
                "BAD_REQUEST",
                "Unknown parameters: " + ", ".join(labels),
                details={"op": spec.name, "unknown_params": labels},
            )
        kwargs: dict[str, Any] = {}
        if spec.inject_actor and spec.actor_param:
            if spec.actor_mode == "str":
                kwargs[spec.actor_param] = actor.name
            elif spec.actor_mode == "dict":
                kwargs[spec.actor_param] = actor.to_dict()
            else:
                kwargs[spec.actor_param] = actor
        del task
        for param in spec.params:
            if param.name in raw:
                kwargs[param.name] = _check_value(param.annotation, raw[param.name], param=param.name, op=spec.name)
            elif param.required:
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"Missing required parameter: {param.name}",
                    details={"op": spec.name, "param": param.name, "rule": "required"},
                )
        if spec.pass_dry_run:
            kwargs["dry_run"] = effective_dry_run
        return kwargs, effective_dry_run

    def dispatch(
        self,
        actor: dict[str, Any] | Actor,
        op: str,
        params: dict[str, Any] | None = None,
        *,
        read_only_check: bool = False,
        task: Any = None,
    ) -> OpResult:
        if not isinstance(op, str) or op not in self._ops:
            raise WorldError(
                "UNKNOWN_OP",
                f"Unknown world operation: {op}",
                details={"op": op, "available_ops": list(self.op_names)},
            )
        spec = self._ops[op]
        actor_obj = _coerce_actor(actor)
        if spec.roles is not None and not actor_obj.matches(spec.roles):
            raise WorldError(
                "FORBIDDEN",
                f"Actor {actor_obj.name} is not allowed to call {op}",
                details={
                    "reason": "role_denied",
                    "op": op,
                    "actor": actor_obj.name,
                    "allowed_by": list(spec.roles),
                },
            )
        if spec.kind == "guard" and not read_only_check and not actor_obj.is_system:
            raise WorldError(
                "FORBIDDEN",
                f"Guard operation {op} is reserved for internal system/state-machine checks",
                details={"reason": "guard_internal_only", "op": op},
            )
        if read_only_check and spec.kind == "action":
            raise WorldError(
                "FORBIDDEN",
                f"Read-only world check cannot execute a write operation: {op}",
                details={"reason": "read_only_violation", "op": op},
            )
        kwargs, effective_dry_run = self._bind(spec, actor_obj, params, task=task)
        state = _CallState(
            actor=actor_obj,
            op=op,
            dry_run=effective_dry_run,
            read_only=read_only_check or spec.kind != "action",
            target_keys=[],
        )
        token = _CALL.set(state)
        try:
            with read_only_world_call(state.read_only):
                method = getattr(self, spec.attr)
                raw = method(**kwargs)
                data = _normalize_result(spec, raw, dry_run=effective_dry_run)
                try:
                    fitted = fit_world_response(data)
                except (TypeError, ValueError) as exc:
                    raise WorldError("INTERNAL_ERROR", f"Operation {op} returned a result that is not JSON-serializable: {exc}") from exc
                mutated = spec.kind == "action" and not effective_dry_run
                # Failed handlers and rolled-back previews never publish revision evidence.
                audit = {"revisions": state.revisions} if state.revisions and not effective_dry_run else {}
                return OpResult(data=fitted, mutated=mutated, target_keys=list(state.target_keys), audit_extra=audit)
        finally:
            _CALL.reset(token)
