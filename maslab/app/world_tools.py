"""Domain-agnostic gateway for local handlers, read-only mounts and managed services."""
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
from maslab.app.world_mounts import WorldError, _validate_allowed_by, build_mount, validate_mounts_config
from maslab.runtime.world_drivers import build_service, validate_services_config


WORLD_DIR = "world"
ALLOWED_WORLD_KEYS = {"handler", "db", "database", "description", "settings", "expose_to_agents", "mounts", "services"}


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
    root = root.absolute()
    path = path.absolute()
    if root.is_symlink() or not path.is_relative_to(root):
        raise RegistryError("世界文件路径越出授权目录或使用符号链接")
    for part in [path, *path.parents]:
        if part == root:
            break
        if part.is_symlink():
            raise RegistryError("世界文件路径不允许符号链接")
    if not path.resolve().is_relative_to(root.resolve()):
        raise RegistryError("世界文件路径越出授权目录")


def _database_config(raw, template: Path, *, groups=None, agent_names=None) -> dict:
    if not isinstance(raw, dict) or set(raw) - {"engine", "seed_sql", "db", "tables"}:
        raise RegistryError("world.database 字段不合法")
    if raw.get("engine", "sqlite") != "sqlite":
        raise RegistryError("world.database.engine 仅支持 sqlite")
    sources = raw.keys() & {"seed_sql", "db"}
    if len(sources) != 1:
        raise RegistryError("world.database 需要指定 seed_sql 或 db 其中之一")
    source = next(iter(sources))
    rel = _safe_world_rel(raw[source], f"world.database.{source}")
    path = template / rel
    _check_under(path, template / WORLD_DIR)
    suffix = ".sql" if source == "seed_sql" else ".sqlite"
    if rel.suffix.lower() != suffix or not path.is_file():
        raise RegistryError(f"world.database.{source} 需要已有的 {suffix} 文件")

    tables = raw.get("tables")
    if not isinstance(tables, dict) or not tables:
        raise RegistryError("world.database.tables 必须是非空对象")
    normalized = {}
    seen = set()
    for name, table in tables.items():
        if not isinstance(name, str) or not name or "\x00" in name:
            raise RegistryError("world.database.tables 表名不合法")
        folded = name.casefold()
        if folded.startswith("sqlite_") or folded in seen:
            raise RegistryError(f"world.database.tables 表名保留或重复: {name!r}")
        seen.add(folded)
        if not isinstance(table, dict) or set(table) - {"read_by", "write_by", "version_column"}:
            raise RegistryError(f"world.database.tables.{name} 字段不合法")
        entry = {}
        for key in ("read_by", "write_by"):
            selectors = table.get(key, [])
            label = f"world.database.tables.{name}.{key}"
            if not isinstance(selectors, list):
                raise RegistryError(f"{label} 必须是选择器列表")
            entry[key] = _validate_allowed_by(
                selectors, groups=groups, agent_names=agent_names, label=label,
            ) if selectors else []
        if "version_column" in table:
            col = table["version_column"]
            if not isinstance(col, str) or not col or "\x00" in col:
                raise RegistryError(f"world.database.tables.{name}.version_column 列名不合法")
            entry["version_column"] = col
        normalized[name] = entry
    return {"engine": "sqlite", source: rel.as_posix(), "tables": normalized}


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
        _check_under(handler_file, template / WORLD_DIR)
        if not handler_file.is_file():
            raise RegistryError(f"world.handler 文件不存在: {handler_rel}")

    db_rel = None
    if world_cfg.get("db") is not None:
        if handler_rel is None:
            raise RegistryError("声明 world.db 时必须同时声明 world.handler")
        db_rel = _safe_world_rel(world_cfg.get("db"), "world.db")
        db_file = template / db_rel
        _check_under(db_file, template / WORLD_DIR)
        if not db_file.is_file():
            raise RegistryError(f"world.db 文件不存在: {db_rel}")

    mounts = validate_mounts_config(world_cfg.get("mounts"), groups=groups, agent_names=agent_names)
    services = validate_services_config(world_cfg.get("services"), mounts=mounts, groups=groups, agent_names=agent_names)
    database = None
    if world_cfg.get("database") is not None:
        if handler_rel is not None or db_rel is not None or "db" in mounts:
            raise RegistryError("world.database 不能与手写 handler、顶层 db 或名为 db 的挂载同时使用")
        database = _database_config(world_cfg["database"], template, groups=groups, agent_names=agent_names)
    if handler_rel is None and database is None and not mounts and not services:
        raise RegistryError("config.world 至少需要声明 handler、database、mounts 或 services")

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
    if database is not None:
        result["database"] = database
    if mounts:
        result["mounts"] = mounts
    if services:
        result["services"] = services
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
    if normalized.get("services") and run_root.absolute() != run_root.resolve():
        raise RegistryError("服务 Run 路径不允许符号链接或路径穿越")
    run_root = run_root.resolve()
    source_root = template / WORLD_DIR
    needs_dir = bool(normalized.get("handler") or normalized.get("database"))
    if source_root.is_symlink() or ((needs_dir or source_root.exists()) and not source_root.is_dir()):
        raise RegistryError("场景缺少 world/ 目录")
    if not source_root.exists() and not normalized.get("services"):
        return normalized
    dest_root = run_root / WORLD_DIR
    if dest_root.is_symlink():
        raise RegistryError("Run world 目录不能是符号链接")
    dest_root.mkdir(mode=0o700, exist_ok=True)
    os.chmod(dest_root, 0o700)
    for src in sorted(source_root.rglob("*")):
        if normalized.get("services") and src.name.startswith(".service-"):
            raise RegistryError("场景 world/ 不得包含服务运行元数据")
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
        services: dict | None = None,
        runtime: RuntimeConfig | None = None,
    ) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.config = dict(config)
        self.handler = handler
        self.mounts = dict(mounts or {})
        self.services = dict(services or {})
        self.runtime = runtime or RuntimeConfig()
        self._local_lock = threading.RLock()
        self._lock = self._local_lock

    @classmethod
    def from_run(cls, run_dir: Path, config: dict, *, runtime: RuntimeConfig | None = None,
                 runner=None, opener=None, secret_resolver=None) -> "WorldGateway":
        if config.get("services") and Path(run_dir).absolute() != Path(run_dir).resolve():
            raise RegistryError("服务 Run 路径不允许符号链接或路径穿越")
        run_dir = Path(run_dir).resolve()
        rt = runtime or RuntimeConfig()
        world_root = run_dir / WORLD_DIR
        handler = None

        if config.get("database") is not None or config.get("services"):
            config = validate_world_config(config, run_dir)
        if config.get("database") is not None:
            from maslab.app.generic_db import GenericSqliteHandler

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

        services = {
            name: build_service(name, scfg, run_dir=run_dir, runner=runner, opener=opener,
                                secret_resolver=secret_resolver)
            for name, scfg in (config.get("services") or {}).items()
        }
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

        return cls(run_dir, config, handler, mounts=mounts, services=services, runtime=rt)

    def initialize(self) -> None:
        hook = getattr(self.handler, "on_initialize", None) if self.handler is not None else None
        if callable(hook):
            with self._local_lock:
                hook()
        for service in self.services.values():
            service.initialize()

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
        for resource in (*self.mounts.values(), *self.services.values()):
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
        services = [name for name, service in self.services.items() if service.help(actor or {}).get("ops")]
        if services:
            parts.append("可用服务: " + ", ".join(services))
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
        service_target = self._resolve(self.services, op_name)
        if service_target:
            _, service, sub_op = service_target
            if service.is_mutating(sub_op):
                raise WorldError("FORBIDDEN", "只读世界检查不能执行写操作")
            result, _ = service.call(actor, sub_op, payload)
            if result.get("truncated"):
                return False
            if "body" in result:
                body = result["body"]
                if isinstance(body, dict):
                    for key in ("matched", "ok", "value"):
                        if key in body:
                            return bool(body[key])
                return bool(body)
            return result.get("exit_code") == 0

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
            if self.services:
                result["services"] = {name: info for name, service in self.services.items()
                                      if (info := service.help(actor)).get("ops")}
            return result, {"mutated": False, "target_keys": []}

        service_target = self._resolve(self.services, op_name)
        if service_target:
            _, service, sub_op = service_target
            return service.call(actor, sub_op, payload)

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
