"""Domain-agnostic gateway for local handlers and read-only mounts."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import shutil
import tempfile
import threading
from uuid import uuid4

from maslab.platform.core.runtime_config import RuntimeConfig
from maslab.platform.tools.world_mounts import build_mount
from maslab.protocol.errors import RegistryError, WorldError
from maslab.protocol.task_machine import actor_matches_selector
# Also re-export the schema helpers used through the historical app module.
from maslab.protocol.world_schema import (
    ALLOWED_WORLD_KEYS, WORLD_DIR, _check_under, _database_config, _safe_world_rel,
    _validate_allowed_by, validate_mounts_config, validate_world_config,
)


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
    needs_dir = bool(normalized.get("handler") or normalized.get("database"))
    if source_root.is_symlink() or ((needs_dir or source_root.exists()) and not source_root.is_dir()):
        raise RegistryError("场景缺少 world/ 目录")
    if not source_root.exists():
        return normalized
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
    """Route authorized world operations while keeping external I/O outside the handler lock."""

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

        if config.get("database") is not None:
            from maslab.platform.tools.generic_db import GenericSqliteHandler

            config = validate_world_config(config, run_dir)
            handler = GenericSqliteHandler(run_dir, config["database"])
        elif config.get("handler"):
            handler_rel = _safe_world_rel(config.get("handler"), "world.handler")
            handler_path = run_dir / handler_rel
            _check_under(handler_path, world_root)
            if not handler_path.is_file():
                raise RegistryError(f"Run 缺少已暂存的 world handler: {handler_rel}")
            db_path = None
            if config.get("db"):
                db_rel = _safe_world_rel(config["db"], "world.db")
                db_path = run_dir / db_rel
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
        for resource in self.mounts.values():
            try:
                resource.close()
            except Exception:
                pass

    @property
    def expose_to_agents(self) -> bool:
        return bool(self.config.get("expose_to_agents", True))

    @property
    def has_external_mounts(self) -> bool:
        return bool(self.mounts)

    def prompt_summary(self, actor=None) -> str:
        parts: list[str] = []
        if self.handler is not None:
            fn = getattr(self.handler, "prompt_summary", None)
            if callable(fn):
                text = fn(actor) if self.config.get("database") is not None else fn()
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

    @staticmethod
    def _resolve(resources, op_name):
        name, sep, sub_op = op_name.partition(".")
        if sep and name in resources:
            return name, resources[name], sub_op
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
        """Evaluate a silent read predicate through the configured backend."""
        if not isinstance(op, str) or not op.strip():
            raise WorldError("BAD_REQUEST", "缺少 world 检查操作名")
        op_name = op.strip()
        payload = {} if params is None else params
        if not isinstance(payload, dict):
            raise WorldError("BAD_REQUEST", "world 参数必须是 JSON 对象")

        if self.config.get("database") is not None and op_name in {"db.insert", "db.update", "db.delete"}:
            raise WorldError("FORBIDDEN", "只读世界检查不能修改数据库")

        mount_target = self._resolve(self.mounts, op_name)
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
                    local_res = help_fn(actor) if callable(help_fn) else {"description": self.prompt_summary(actor)}
                result = dict(local_res) if isinstance(local_res, dict) else {"description": str(local_res)}
                if mount_helps:
                    result["mounts"] = mount_helps
            else:
                result = {"actor": actor.get("name"), "description": self.prompt_summary(actor),
                          "ops": [], "mounts": mount_helps}
            return result, {"mutated": False, "target_keys": []}

        mount_target = self._resolve(self.mounts, op_name)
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
