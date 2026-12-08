"""Trusted scenario ``world/handler.py`` loader and ``CustomHandlerProvider``."""
from __future__ import annotations

import builtins
import importlib.util
from pathlib import Path
import sys
from typing import Any, Literal
from uuid import uuid4

from maslab.protocol.errors import RegistryError
from maslab.world.l2.handler import WorldHandler
from maslab.world.l2.types import OpResult, WorldProvider, fit_world_response
from maslab.world.store import STRICT_ALLOWED_IMPORTS, SqliteStore, world_import_allowed

__all__ = [
    "CustomHandlerProvider",
    "OpResult",
    "WorldProvider",
    "fit_world_response",
]


_REAL_IMPORT = builtins.__import__
_REMOVED_BUILTINS = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "open",
        "breakpoint",
        "input",
        "globals",
        "locals",
        "vars",
        "getattr",
        "setattr",
        "delattr",
        "memoryview",
    }
)


def _restricted_import(name: str, globals: Any = None, locals: Any = None, fromlist: Any = (), level: int = 0) -> Any:
    """Import hook that allows only the handler allow-list and rejects relative imports."""
    if level != 0:
        raise ImportError(f"禁止在 world/handler.py 中导入模块: {name}")
    module_name = name if isinstance(name, str) else ""
    if not module_name or not (module_name in STRICT_ALLOWED_IMPORTS or world_import_allowed(module_name)):
        raise ImportError(f"禁止在 world/handler.py 中导入模块: {name}")
    return _REAL_IMPORT(name, globals, locals, fromlist, level)


def _build_restricted_builtins() -> dict[str, Any]:
    restricted = {key: value for key, value in builtins.__dict__.items() if key not in _REMOVED_BUILTINS}
    restricted["__import__"] = _restricted_import
    return restricted


_RESTRICTED_BUILTINS = _build_restricted_builtins()


def _is_sdk_handler(handler: Any) -> bool:
    return isinstance(handler, WorldHandler)


def _handler_subclasses(module: Any) -> list[type]:
    base = WorldHandler
    found: list[type] = []
    for obj in vars(module).values():
        if (
            isinstance(obj, type)
            and issubclass(obj, base)
            and obj is not base
            and obj.__module__ == module.__name__
        ):
            found.append(obj)
    return found


class CustomHandlerProvider:
    """Adapter wrapping a trusted scenario ``world/handler.py`` implementation."""

    name: str = "handler"
    namespace: str | None = None
    concurrency: Literal["serialized", "concurrent"] = "serialized"
    read_only: bool = False

    def __init__(self, handler: Any) -> None:
        if not _is_sdk_handler(handler):
            raise RegistryError("world handler 必须是 maslab.world_sdk.WorldHandler 的实例")
        self.handler = handler
        self.op_names: tuple[str, ...] = tuple(handler.op_names)

    @classmethod
    def from_file(
        cls,
        handler_path: Path,
        *,
        store: SqliteStore | None,
        docs: Any = None,
        run_dir: Path,
        config: dict[str, Any],
        channel_dir_resolver: Any = None,
        public_dir_resolver: Any = None,
        task_reader: Any = None,
    ) -> "CustomHandlerProvider":
        mod_name = f"_maslab_world_{uuid4().hex}"
        spec = importlib.util.spec_from_file_location(mod_name, handler_path)
        if spec is None or spec.loader is None:
            raise RegistryError(f"无法加载 world handler: {handler_path}")
        module = importlib.util.module_from_spec(spec)
        module.__dict__["__builtins__"] = dict(_RESTRICTED_BUILTINS)
        sys.modules[mod_name] = module
        try:
            assert spec.loader is not None
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(mod_name, None)
            raise
        subclasses = _handler_subclasses(module)
        if not subclasses:
            raise RegistryError("world/handler.py 必须定义继承自 maslab.world_sdk.WorldHandler 的子类")
        if len(subclasses) > 1:
            raise RegistryError("world/handler.py 只能定义一个 WorldHandler 子类")
        handler = subclasses[0](
            store=store,
            docs=docs,
            run_dir=run_dir,
            config=dict(config),
            channel_dir_resolver=channel_dir_resolver,
            public_dir_resolver=public_dir_resolver,
            task_reader=task_reader,
        )
        return cls(handler)

    def initialize(self) -> None:
        self.handler._register_invariants()
        self.handler.on_initialize()

    def close(self) -> None:
        self.handler.on_close()

    def prompt_summary(self, actor: dict[str, Any] | None = None) -> str:
        return self.handler.prompt_summary(actor)

    def help(self, actor: dict[str, Any]) -> dict[str, Any] | None:
        return self.handler.help(actor)

    def execute(
        self,
        actor: dict[str, Any],
        op: str,
        params: dict[str, Any],
        *,
        read_only_check: bool = False,
        task: Any = None,
    ) -> OpResult:
        return self.handler.dispatch(actor, op, params, read_only_check=read_only_check, task=task)
