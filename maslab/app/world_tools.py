"""Domain-agnostic world gateway hosting a local handler and/or read-only external mounts."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile
import threading
from uuid import uuid4

from maslab.app.registry import RegistryError
from maslab.app.runtime_config import RuntimeConfig
from maslab.app.task_machine import actor_matches_selector
from maslab.app.world_mounts import WorldError, build_mount, validate_mounts_config


WORLD_DIR = "world"
ALLOWED_WORLD_KEYS = {"handler", "db", "description", "settings", "expose_to_agents", "mounts"}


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


def validate_world_config(
    world_cfg,
    template: Path,
    *,
    groups: set[str] | None = None,
    agent_names: set[str] | None = None,
) -> dict | None:
    """Validate optional ``config.world`` declaration in a scenario template."""
    if world_cfg is None:
        return None
    if not isinstance(world_cfg, dict) or set(world_cfg) - ALLOWED_WORLD_KEYS:
        raise RegistryError("config.world 字段不合法")

    handler_rel = None
    if world_cfg.get("handler") is not None:
        handler_rel = _safe_world_rel(world_cfg.get("handler"), "world.handler")
        handler_file = template / handler_rel
        if handler_file.is_symlink() or not handler_file.is_file():
            raise RegistryError(f"world.handler 文件不存在: {handler_rel}")

    db_rel = None
    if world_cfg.get("db") is not None:
        if handler_rel is None:
            raise RegistryError("声明 world.db 时必须同时声明 world.handler")
        db_rel = _safe_world_rel(world_cfg.get("db"), "world.db")
        db_file = template / db_rel
        if db_file.is_symlink() or not db_file.is_file():
            raise RegistryError(f"world.db 文件不存在: {db_rel}")

    mounts = validate_mounts_config(world_cfg.get("mounts"), groups=groups, agent_names=agent_names)
    if handler_rel is None and not mounts:
        raise RegistryError("config.world 至少需要声明 handler 或 mounts")

    description = world_cfg.get("description", "")
    if not isinstance(description, str):
        raise RegistryError("world.description 必须是字符串")
    settings = world_cfg.get("settings", {})
    if not isinstance(settings, dict):
        raise RegistryError("world.settings 必须是对象")
    expose_to_agents = world_cfg.get("expose_to_agents", True)
    if not isinstance(expose_to_agents, bool):
        raise RegistryError("world.expose_to_agents 必须是布尔值")

    result = {
        "handler": handler_rel.as_posix() if handler_rel else None,
        "db": db_rel.as_posix() if db_rel else None,
        "description": description,
        "settings": settings,
        "expose_to_agents": expose_to_agents,
    }
    if mounts:
        result["mounts"] = mounts
    return result


def stage_world(
    template: Path,
    run_root: Path,
    world_cfg: dict,
    *,
    groups: set[str] | None = None,
    agent_names: set[str] | None = None,
) -> dict:
    """Copy template ``world/`` (when needed) into controller-owned ``runs/<Run>/world/`` (0700)."""
    normalized = validate_world_config(world_cfg, template, groups=groups, agent_names=agent_names)
    assert normalized is not None
    run_root = run_root.resolve()
    source_root = template / WORLD_DIR
    needs_dir = bool(normalized.get("handler") or normalized.get("db"))
    if not needs_dir and not source_root.exists():
        return normalized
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
    """Thread-safe host wrapping a local handler and optional read-only external mounts."""

    def __init__(
        self,
        run_dir: Path,
        config: dict,
        handler=None,
        *,
        mounts: dict | None = None,
        runtime: RuntimeConfig | None = None,
    ) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.config = dict(config)
        self.handler = handler
        self.mounts = dict(mounts or {})
        self.runtime = runtime or RuntimeConfig()
        self._local_lock = threading.RLock()
        self._lock = self._local_lock

    @classmethod
    def from_run(cls, run_dir: Path, config: dict, *, runtime: RuntimeConfig | None = None) -> "WorldGateway":
        run_dir = Path(run_dir).resolve()
        rt = runtime or RuntimeConfig()
        world_root = run_dir / WORLD_DIR
        handler = None

        if config.get("handler"):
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

        mounts: dict = {}
        try:
            for name, mcfg in (config.get("mounts") or {}).items():
                mounts[name] = build_mount(name, mcfg, run_dir=run_dir, runtime=rt)
        except BaseException:
            for m in mounts.values():
                try:
                    m.close()
                except Exception:
                    pass
            raise

        return cls(run_dir, config, handler, mounts=mounts, runtime=rt)

    def initialize(self) -> None:
        hook = getattr(self.handler, "on_initialize", None) if self.handler is not None else None
        if callable(hook):
            with self._local_lock:
                hook()

    def close(self) -> None:
        if self.handler is not None:
            for attr in ("on_close", "close"):
                hook = getattr(self.handler, attr, None)
                if callable(hook):
                    try:
                        with self._local_lock:
                            hook()
                    except Exception:
                        pass
                    break
        for mount in list(self.mounts.values()):
            try:
                mount.close()
            except Exception:
                pass

    @property
    def expose_to_agents(self) -> bool:
        return bool(self.config.get("expose_to_agents", True))

    @property
    def has_external_mounts(self) -> bool:
        return bool(self.mounts)

    def prompt_summary(self) -> str:
        parts: list[str] = []
        if self.handler is not None:
            fn = getattr(self.handler, "prompt_summary", None)
            if callable(fn):
                text = fn()
                if isinstance(text, str) and text.strip():
                    parts.append(text.strip())
        if not parts:
            desc = str(self.config.get("description") or "").strip()
            if desc:
                parts.append(desc)
        if self.mounts:
            mount_summary = ", ".join(f"{name}({m.config['type']})" for name, m in self.mounts.items())
            parts.append(f"只读外部挂载: {mount_summary}")
        return " | ".join(parts)

    def _resolve_mount(self, op_name: str):
        if "." not in op_name:
            return None
        mount_name, sub_op = op_name.split(".", 1)
        if mount_name in self.mounts and sub_op:
            return mount_name, self.mounts[mount_name], sub_op
        return None

    @staticmethod
    def _mount_allowed_for_actor(mount, actor: dict) -> bool:
        if actor.get("is_system"):
            return True
        selectors = getattr(mount, "allowed_by", None) or []
        if not selectors:
            return True
        return any(actor_matches_selector(sel, actor=actor, task={}, is_member=True) for sel in selectors)

    def _check_mount_access(self, mount_name: str, mount, actor: dict) -> None:
        if not self._mount_allowed_for_actor(mount, actor):
            raise WorldError("FORBIDDEN", f"当前角色无权访问只读挂载 {mount_name}")

    def check(self, actor: dict, op: str, params: dict | None = None) -> bool:
        """Execute a silent system-level read predicate against local handler or read-only mounts."""
        if not isinstance(op, str) or not op.strip():
            raise WorldError("BAD_REQUEST", "缺少 world 检查操作名")
        op_name = op.strip()
        payload = {} if params is None else params
        if not isinstance(payload, dict):
            raise WorldError("BAD_REQUEST", "world 参数必须是 JSON 对象")

        mount_target = self._resolve_mount(op_name)
        if mount_target is not None:
            mount_name, mount, sub_op = mount_target
            self._check_mount_access(mount_name, mount, actor)
            raw, _ = mount.call(actor, sub_op, payload)
            if isinstance(raw, dict):
                if raw.get("is_error"):
                    return False
                if "matched" in raw:
                    return bool(raw["matched"])
                if "ok" in raw:
                    return bool(raw["ok"])
                if "value" in raw:
                    return bool(raw["value"])
                return bool(raw.get("text") or raw.get("content"))
            return bool(raw)

        if self.handler is None:
            raise WorldError("UNKNOWN_OP", f"未知 world 检查操作: {op_name}")
        with self._local_lock:
            raw = self.handler.dispatch(actor, op_name, payload)
        if isinstance(raw, dict):
            if "matched" in raw:
                return bool(raw["matched"])
            if "ok" in raw:
                return bool(raw["ok"])
            return bool(raw.get("value"))
        return bool(raw)

    def call(self, actor: dict, op: str, params: dict | None = None) -> tuple[dict, dict]:
        if not isinstance(op, str) or not op.strip():
            raise WorldError("BAD_REQUEST", "缺少 world 操作名（例如 help、query、get_record）")
        op_name = op.strip()
        payload = {} if params is None else params
        if not isinstance(payload, dict):
            raise WorldError("BAD_REQUEST", "world 参数必须是 JSON 对象")

        if op_name == "help":
            mount_helps: dict[str, dict] = {}
            for mount_name, mount in self.mounts.items():
                if self._mount_allowed_for_actor(mount, actor):
                    mount_helps[mount_name] = mount.help(actor)
            if self.handler is not None:
                with self._local_lock:
                    help_fn = getattr(self.handler, "help", None)
                    local_res = help_fn(actor) if callable(help_fn) else {"description": self.prompt_summary()}
                result = dict(local_res) if isinstance(local_res, dict) else {"description": str(local_res)}
                if mount_helps:
                    result["mounts"] = mount_helps
                return result, {"mutated": False, "target_keys": []}
            return {
                "actor": actor.get("name"),
                "description": self.prompt_summary(),
                "ops": [],
                "mounts": mount_helps,
            }, {"mutated": False, "target_keys": []}

        mount_target = self._resolve_mount(op_name)
        if mount_target is not None:
            mount_name, mount, sub_op = mount_target
            self._check_mount_access(mount_name, mount, actor)
            result, audit = mount.call(actor, sub_op, payload)
            clean_audit = dict(audit or {})
            clean_audit["mutated"] = False
            clean_audit.setdefault("target_keys", [])
            return result, clean_audit

        if self.handler is None:
            raise WorldError("UNKNOWN_OP", f"未知 world 操作: {op_name}")
        with self._local_lock:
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
