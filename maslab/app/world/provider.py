"""Unified WorldProvider protocol and CustomHandlerProvider adapter."""
from __future__ import annotations

from dataclasses import dataclass, field
import importlib.util
import inspect
import json
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import uuid4

from maslab.app.world.store import SqliteStore
from maslab.protocol.errors import RegistryError, WorldError
from maslab.protocol.tool_protocol import LIMIT as TOOL_MESSAGE_LIMIT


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


def normalize_handler_result(raw: Any) -> OpResult:
    """Split optional ``_audit`` metadata out of a handler return payload."""
    if isinstance(raw, dict) and "_audit" in raw:
        audit = dict(raw.get("_audit") or {})
        data = {k: v for k, v in raw.items() if k != "_audit"}
    elif isinstance(raw, dict):
        audit = {}
        data = dict(raw)
    else:
        audit = {}
        data = {"value": raw}
    mutated = bool(audit.pop("mutated", False))
    target_keys = [str(k) for k in (audit.pop("target_keys", None) or []) if k is not None]
    return OpResult(data=data, mutated=mutated, target_keys=target_keys, audit_extra=audit)


class CustomHandlerProvider:
    """Adapter wrapping a trusted scenario ``world/handler.py`` implementation."""

    name: str = "handler"
    namespace: str | None = None
    concurrency: Literal["serialized", "concurrent"] = "serialized"
    read_only: bool = False

    def __init__(self, handler: Any) -> None:
        self.handler = handler

    @classmethod
    def from_file(
        cls,
        handler_path: Path,
        *,
        store: SqliteStore | None,
        run_dir: Path,
        config: dict[str, Any],
    ) -> "CustomHandlerProvider":
        mod_name = f"_maslab_world_{uuid4().hex}"
        spec = importlib.util.spec_from_file_location(mod_name, handler_path)
        if spec is None or spec.loader is None:
            raise RegistryError(f"无法加载 world handler: {handler_path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        factory = getattr(module, "create_handler", None)
        if callable(factory):
            handler = factory(store=store, run_dir=run_dir, config=dict(config))
        elif hasattr(module, "WorldHandler"):
            handler = module.WorldHandler(store=store, run_dir=run_dir, config=dict(config))
        else:
            raise RegistryError("world handler 必须提供 create_handler(store=..., run_dir=..., config=...) 或 WorldHandler 类")
        return cls(handler)

    def initialize(self) -> None:
        hook = getattr(self.handler, "on_initialize", None)
        if callable(hook):
            hook()

    def close(self) -> None:
        for attr in ("on_close", "close"):
            hook = getattr(self.handler, attr, None)
            if callable(hook):
                hook()
                break

    def prompt_summary(self, actor: dict[str, Any] | None = None) -> str:
        fn = getattr(self.handler, "prompt_summary", None)
        if not callable(fn):
            return ""
        try:
            sig = inspect.signature(fn)
            positional = [
                p
                for p in sig.parameters.values()
                if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            ]
            accepts_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
            text = fn(actor) if (positional or accepts_varargs) else fn()
        except (TypeError, ValueError):
            text = fn()
        return text.strip() if isinstance(text, str) and text.strip() else ""

    def help(self, actor: dict[str, Any]) -> dict[str, Any] | None:
        fn = getattr(self.handler, "help", None)
        if callable(fn):
            res = fn(actor)
            if res is None:
                return None
            return dict(res) if isinstance(res, dict) else {"description": str(res)}
        summary = self.prompt_summary(actor)
        return {"description": summary} if summary else {}

    def execute(
        self,
        actor: dict[str, Any],
        op: str,
        params: dict[str, Any],
        *,
        read_only_check: bool = False,
    ) -> OpResult:
        raw = self.handler.dispatch(actor, op, params)
        res = normalize_handler_result(raw)
        if read_only_check and res.mutated:
            raise WorldError("FORBIDDEN", "只读世界检查不能执行写操作")
        return res
