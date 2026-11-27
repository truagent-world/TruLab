"""Domain-agnostic writable world tool gateway authenticated via Unix peer UID.

A scenario may declare ``config.world`` pointing to a handler module and an
optional SQLite database under ``world/``. During Run initialization the
platform stages ``world/`` into ``runs/<Run>/world/`` with mode ``0700``
(controller-only) so Agents cannot bypass RBAC, optimistic locking, schema
validation, or audit logging by mutating the database file directly.
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile
import threading
from uuid import uuid4

from maslab.app.registry import RegistryError


WORLD_DIR = "world"
ALLOWED_WORLD_KEYS = {"handler", "db", "description", "settings"}


class WorldError(RuntimeError):
    """Structured domain error surfaced to Agents with machine-readable code."""

    def __init__(self, code: str, message: str, *, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = str(code)
        self.details = dict(details) if isinstance(details, dict) else {}


def _safe_world_rel(value, label: str) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value or ":" in value or len(value) > 1024:
        raise RegistryError(f"{label} 必须是相对 POSIX 路径")
    parts = value.split("/")
    if any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        raise RegistryError(f"{label} 不允许绝对路径、隐藏文件或路径穿越: {value}")
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value:
        raise RegistryError(f"{label} 路径不规范: {value}")
    if parts[0] != WORLD_DIR or len(parts) < 2:
        raise RegistryError(f"{label} 必须位于 {WORLD_DIR}/ 目录内: {value}")
    return path


def _check_under(path: Path, root: Path) -> None:
    root = root.resolve()
    if not path.resolve().is_relative_to(root):
        raise RegistryError("世界文件路径越出授权目录")
    for part in [path, *path.parents]:
        if part == root:
            break
        if part.is_symlink():
            raise RegistryError("世界文件路径不允许符号链接")


def validate_world_config(world_cfg, template: Path) -> dict | None:
    """Validate optional ``config.world`` declaration in a scenario template."""
    if world_cfg is None:
        return None
    if not isinstance(world_cfg, dict) or set(world_cfg) - ALLOWED_WORLD_KEYS:
        raise RegistryError("config.world 字段不合法")
    handler_rel = _safe_world_rel(world_cfg.get("handler"), "world.handler")
    handler_file = template / handler_rel
    if handler_file.is_symlink() or not handler_file.is_file():
        raise RegistryError(f"world.handler 文件不存在: {handler_rel}")
    db_rel = None
    if world_cfg.get("db") is not None:
        db_rel = _safe_world_rel(world_cfg.get("db"), "world.db")
        db_file = template / db_rel
        if db_file.is_symlink() or not db_file.is_file():
            raise RegistryError(f"world.db 文件不存在: {db_rel}")
    description = world_cfg.get("description", "")
    if not isinstance(description, str):
        raise RegistryError("world.description 必须是字符串")
    settings = world_cfg.get("settings", {})
    if not isinstance(settings, dict):
        raise RegistryError("world.settings 必须是对象")
    return {
        "handler": handler_rel.as_posix(),
        "db": db_rel.as_posix() if db_rel else None,
        "description": description,
        "settings": settings,
    }


def stage_world(template: Path, run_root: Path, world_cfg: dict) -> dict:
    """Copy template ``world/`` into controller-owned ``runs/<Run>/world/`` (0700)."""
    normalized = validate_world_config(world_cfg, template)
    assert normalized is not None
    run_root = run_root.resolve()
    source_root = template / WORLD_DIR
    if source_root.is_symlink() or not source_root.is_dir():
        raise RegistryError("场景缺少 world/ 目录")
    dest_root = run_root / WORLD_DIR
    if dest_root.is_symlink():
        raise RegistryError("Run world 目录不能是符号链接")
    dest_root.mkdir(mode=0o700, exist_ok=True)
    os.chmod(dest_root, 0o700)
    for src in sorted(source_root.rglob("*")):
        if src.is_symlink():
            raise RegistryError(f"world/ 不允许符号链接: {src.name}")
        rel = src.relative_to(source_root)
        if (
            "__pycache__" in rel.parts
            or src.suffix == ".pyc"
            or src.name == ".DS_Store"
            or src.name.endswith(("-wal", "-shm", "-journal"))
        ):
            continue
        target = dest_root / rel
        _check_under(target, dest_root)
        if src.is_dir():
            target.mkdir(mode=0o700, exist_ok=True)
            os.chmod(target, 0o700)
        elif src.is_file() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(target.parent, 0o700)
            fd, temporary = tempfile.mkstemp(prefix=".world-", dir=target.parent)
            try:
                with os.fdopen(fd, "wb") as output, src.open("rb") as reader:
                    shutil.copyfileobj(reader, output)
                    output.flush()
                    os.fsync(output.fileno())
                    os.fchmod(output.fileno(), 0o600)
                try:
                    os.link(temporary, target)
                except FileExistsError:
                    pass
            finally:
                Path(temporary).unlink(missing_ok=True)
    return normalized


class WorldGateway:
    """Thread-safe host wrapping a scenario-supplied writable world handler."""

    def __init__(self, run_dir: Path, config: dict, handler) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.config = dict(config)
        self.handler = handler
        self._lock = threading.RLock()

    @classmethod
    def from_run(cls, run_dir: Path, config: dict) -> "WorldGateway":
        run_dir = Path(run_dir).resolve()
        world_root = run_dir / WORLD_DIR
        handler_rel = _safe_world_rel(config.get("handler"), "world.handler")
        handler_path = (run_dir / handler_rel).resolve()
        _check_under(handler_path, world_root)
        if not handler_path.is_file():
            raise RegistryError(f"Run 缺少已暂存的 world handler: {handler_rel}")
        db_path = None
        if config.get("db"):
            db_rel = _safe_world_rel(config["db"], "world.db")
            db_path = (run_dir / db_rel).resolve()
            _check_under(db_path, world_root)
        mod_name = f"_maslab_world_{uuid4().hex}"
        spec = importlib.util.spec_from_file_location(mod_name, handler_path)
        if spec is None or spec.loader is None:
            raise RegistryError(f"无法加载 world handler: {handler_path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        factory = getattr(module, "create_handler", None)
        if callable(factory):
            handler = factory(db_path=db_path, run_dir=run_dir, config=dict(config))
        elif hasattr(module, "WorldHandler"):
            handler = module.WorldHandler(db_path=db_path, run_dir=run_dir, config=dict(config))
        else:
            raise RegistryError("world handler 必须提供 create_handler(...) 或 WorldHandler 类")
        return cls(run_dir, config, handler)

    def initialize(self) -> None:
        hook = getattr(self.handler, "on_initialize", None)
        if callable(hook):
            with self._lock:
                hook()

    def prompt_summary(self) -> str:
        fn = getattr(self.handler, "prompt_summary", None)
        if callable(fn):
            text = fn()
            if isinstance(text, str) and text.strip():
                return text.strip()
        return str(self.config.get("description") or "").strip()

    def call(self, actor: dict, op: str, params: dict | None = None) -> tuple[dict, dict]:
        if not isinstance(op, str) or not op.strip():
            raise WorldError("BAD_REQUEST", "缺少 world 操作名（例如 help、query、get_record）")
        op_name = op.strip()
        payload = {} if params is None else params
        if not isinstance(payload, dict):
            raise WorldError("BAD_REQUEST", "world 参数必须是 JSON 对象")
        with self._lock:
            if op_name == "help":
                help_fn = getattr(self.handler, "help", None)
                result = help_fn(actor) if callable(help_fn) else {"description": self.prompt_summary()}
                return result, {"mutated": False, "target_keys": []}
            raw = self.handler.dispatch(actor, op_name, payload)
        if isinstance(raw, dict) and "_audit" in raw:
            audit = dict(raw.get("_audit") or {})
            result = {k: v for k, v in raw.items() if k != "_audit"}
        else:
            audit = {}
            result = raw if isinstance(raw, dict) else {"value": raw}
        audit.setdefault("mutated", False)
        audit.setdefault("target_keys", [])
        return result, audit
