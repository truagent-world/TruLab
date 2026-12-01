"""Configuration validation, Run staging, and unified ``WorldGateway`` router."""
from __future__ import annotations

from contextlib import nullcontext
import os
from pathlib import Path
import shutil
import tempfile
import threading
from typing import Any

from maslab.app.runtime_config import RuntimeConfig
from maslab.app.world.concurrency import ConcurrencyTracker, extract_conflict_keys
from maslab.app.world.generic_db import GenericDbProvider
from maslab.app.world.mounts import (
    ReadOnlyMcpMount,
    ReadOnlyWebMount,
    _validate_allowed_by,
    build_mount,
    validate_mounts_config,
)
from maslab.app.world.ops import (
    DeclarativeOpProvider,
    validate_invariants_config,
    validate_operations_config,
    verify_declarative_sql_against_db,
)
from maslab.app.world.provider import CustomHandlerProvider, WorldProvider
from maslab.app.world.store import WORLD_DIR, SqliteStore, check_under, safe_world_rel
from maslab.protocol.errors import RegistryError, WorldError


ALLOWED_WORLD_KEYS = {"handler", "database", "operations", "description", "settings", "mounts"}
SQLITE_DB_SUFFIXES = frozenset({".sqlite", ".db", ".sqlite3"})


def _concurrency_config(raw: Any, label: str) -> dict[str, Any]:
    if raw is None:
        return {"mode": "none"}
    if not isinstance(raw, dict) or set(raw) - {"mode", "version_column"}:
        raise RegistryError(f"{label} 字段不合法（仅允许 mode 与 version_column）")
    mode = raw.get("mode", "none")
    if mode not in {"none", "optimistic"}:
        raise RegistryError(f"{label}.mode 仅支持 'none' 或 'optimistic'")
    entry: dict[str, Any] = {"mode": mode}
    if "version_column" in raw and raw["version_column"] is not None:
        col = raw["version_column"]
        if not isinstance(col, str) or not col or "\x00" in col:
            raise RegistryError(f"{label}.version_column 列名不合法")
        entry["version_column"] = col
    if mode == "optimistic" and not entry.get("version_column"):
        raise RegistryError(f"{label}.mode='optimistic' 必须提供 version_column")
    return entry


def _database_config(
    raw: Any,
    template: Path,
    *,
    allow_empty_tables: bool,
    groups: set[str] | None = None,
    agent_names: set[str] | None = None,
) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) - {"engine", "seed_sql", "db", "tables", "invariants"}:
        raise RegistryError("world.database 字段不合法")
    if raw.get("engine", "sqlite") != "sqlite":
        raise RegistryError("world.database.engine 仅支持 sqlite")
    sources = raw.keys() & {"seed_sql", "db"}
    if len(sources) != 1:
        raise RegistryError("world.database 需要指定 seed_sql 或 db 其中之一")
    source = next(iter(sources))
    rel = safe_world_rel(raw[source], f"world.database.{source}")
    path = template / rel
    check_under(path, template / WORLD_DIR)
    allowed_suffixes = {".sql"} if source == "seed_sql" else SQLITE_DB_SUFFIXES
    if rel.suffix.lower() not in allowed_suffixes or not path.is_file():
        expected = "/".join(sorted(allowed_suffixes))
        raise RegistryError(f"world.database.{source} 需要已有的 {expected} 文件")

    tables = raw.get("tables")
    if tables is None:
        if not allow_empty_tables:
            raise RegistryError("未提供 world.handler 或 world.operations 时，world.database.tables 必须是非空对象")
        tables = {}
    elif not isinstance(tables, dict) or (not allow_empty_tables and not tables):
        raise RegistryError("world.database.tables 必须是非空对象")

    normalized: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    for name, table in tables.items():
        if not isinstance(name, str) or not name or "\x00" in name:
            raise RegistryError("world.database.tables 表名不合法")
        folded = name.casefold()
        if folded.startswith("sqlite_") or folded in seen:
            raise RegistryError(f"world.database.tables 表名保留或重复: {name!r}")
        seen.add(folded)
        if not isinstance(table, dict):
            raise RegistryError(f"world.database.tables.{name} 字段不合法")
        if "version_column" in table:
            raise RegistryError(
                f"world.database.tables.{name}.version_column 已移除；"
                '请改用 concurrency: {"mode": "optimistic", "version_column": "..."}'
            )
        if set(table) - {"read_by", "write_by", "concurrency"}:
            raise RegistryError(f"world.database.tables.{name} 字段不合法")
        entry: dict[str, Any] = {}
        for key in ("read_by", "write_by"):
            selectors = table.get(key, [])
            label = f"world.database.tables.{name}.{key}"
            if not isinstance(selectors, list):
                raise RegistryError(f"{label} 必须是选择器列表")
            entry[key] = (
                _validate_allowed_by(
                    selectors,
                    groups=groups,
                    agent_names=agent_names,
                    label=label,
                )
                if selectors
                else []
            )
        entry["concurrency"] = _concurrency_config(
            table.get("concurrency"),
            f"world.database.tables.{name}.concurrency",
        )
        normalized[name] = entry

    invariants = validate_invariants_config(raw.get("invariants"), template)
    out: dict[str, Any] = {"engine": "sqlite", source: rel.as_posix(), "tables": normalized}
    if invariants:
        out["invariants"] = invariants
    return out


def validate_world_config(
    world_cfg: Any,
    template: Path,
    *,
    groups: set[str] | None = None,
    agent_names: set[str] | None = None,
) -> dict[str, Any] | None:
    """Validate optional ``config.world`` declaration in a scenario template."""
    if world_cfg is None:
        return None
    if isinstance(world_cfg, dict) and "expose_to_agents" in world_cfg:
        raise RegistryError(
            "world.expose_to_agents 已移除；config.world 仅用于面向 Agent 的服务型资源，事件观测请改用 events 的 file / observer 触发器"
        )
    if isinstance(world_cfg, dict) and "db" in world_cfg:
        raise RegistryError("顶层 world.db 已移除；请改用 world.database.db（可与 world.handler 共存）")
    if not isinstance(world_cfg, dict) or set(world_cfg) - ALLOWED_WORLD_KEYS:
        raise RegistryError("config.world 字段不合法")

    handler_rel = None
    if world_cfg.get("handler") is not None:
        handler_rel = safe_world_rel(world_cfg.get("handler"), "world.handler")
        handler_file = template / handler_rel
        check_under(handler_file, template / WORLD_DIR)
        if not handler_file.is_file():
            raise RegistryError(f"world.handler 文件不存在: {handler_rel}")

    mounts = validate_mounts_config(world_cfg.get("mounts"), groups=groups, agent_names=agent_names)
    operations = validate_operations_config(
        world_cfg.get("operations"),
        template,
        groups=groups,
        agent_names=agent_names,
    )
    if operations and world_cfg.get("database") is None:
        raise RegistryError("声明 world.operations 时必须同时声明 world.database")

    database = None
    if world_cfg.get("database") is not None:
        if "db" in mounts:
            raise RegistryError("声明 world.database 时不能将挂载命名为 'db'")
        database = _database_config(
            world_cfg["database"],
            template,
            allow_empty_tables=(handler_rel is not None or bool(operations)),
            groups=groups,
            agent_names=agent_names,
        )
    if operations and "ops" in mounts:
        raise RegistryError("声明 world.operations 时不能将挂载命名为 'ops'")
    if handler_rel is not None and "handler" in mounts:
        raise RegistryError("声明 world.handler 时不能将挂载命名为 'handler'")

    has_generic_db = bool(
        database is not None and any(t.get("read_by") or t.get("write_by") for t in database["tables"].values())
    )
    if handler_rel is None and not has_generic_db and not operations and not mounts:
        raise RegistryError("config.world 至少需要声明 handler、带读写权限的 database.tables、operations 或 mounts")

    if database is not None and (database.get("invariants") or operations):
        verify_declarative_sql_against_db(database, operations, template)

    description = world_cfg.get("description", "")
    if not isinstance(description, str):
        raise RegistryError("world.description 必须是字符串")
    settings = world_cfg.get("settings", {})
    if not isinstance(settings, dict):
        raise RegistryError("world.settings 必须是对象")

    result: dict[str, Any] = {
        "handler": handler_rel.as_posix() if handler_rel else None,
        "description": description,
        "settings": settings,
    }
    if database is not None:
        result["database"] = database
    if operations:
        result["operations"] = operations
    if mounts:
        result["mounts"] = mounts
    return result


def stage_world(
    template: Path,
    run_root: Path,
    world_cfg: dict[str, Any],
    *,
    groups: set[str] | None = None,
    agent_names: set[str] | None = None,
) -> dict[str, Any]:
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
        check_under(target, dest_root)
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
    """Unified router across SQLite stores, declarative DB CRUD, read-only mounts, and custom handlers."""

    def __init__(
        self,
        run_dir: Path,
        config: dict[str, Any],
        *,
        store: SqliteStore | None = None,
        providers: list[WorldProvider] | None = None,
        runtime: RuntimeConfig | None = None,
    ) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.config = dict(config)
        self.store = store
        self.providers: list[WorldProvider] = list(providers or [])
        self.runtime = runtime or RuntimeConfig()
        self._local_lock = threading.RLock()
        self._lock = self._local_lock
        self.tracker = ConcurrencyTracker()

        self._by_namespace: dict[str, WorldProvider] = {}
        self._by_op: dict[str, WorldProvider] = {}
        self._default_provider: WorldProvider | None = None
        self.mounts: dict[str, Any] = {}
        for provider in self.providers:
            ns = getattr(provider, "namespace", None)
            op_names = getattr(provider, "op_names", ())
            if ns:
                self._by_namespace[ns] = provider
            elif op_names:
                for op_name in op_names:
                    self._by_op[op_name] = provider
            elif self._default_provider is None:
                self._default_provider = provider
            if isinstance(provider, (ReadOnlyWebMount, ReadOnlyMcpMount)):
                self.mounts[provider.name] = provider

    @classmethod
    def from_run(cls, run_dir: Path, config: dict[str, Any], *, runtime: RuntimeConfig | None = None) -> "WorldGateway":
        run_dir = Path(run_dir).resolve()
        rt = runtime or RuntimeConfig()
        world_root = run_dir / WORLD_DIR

        if config.get("database") is not None or config.get("handler") or config.get("operations"):
            config = validate_world_config(config, run_dir) or {}

        store: SqliteStore | None = None
        if config.get("database") is not None:
            store = SqliteStore(run_dir, config["database"])

        providers: list[WorldProvider] = []
        try:
            if store is not None and any(
                policy.get("read_by") or policy.get("write_by") for policy in store.tables_policy.values()
            ):
                providers.append(GenericDbProvider(store))

            if store is not None and config.get("operations"):
                providers.append(DeclarativeOpProvider(store, config["operations"]))

            for name, mcfg in (config.get("mounts") or {}).items():
                providers.append(build_mount(name, mcfg, run_dir=run_dir, runtime=rt))

            if config.get("handler"):
                handler_rel = safe_world_rel(config["handler"], "world.handler")
                handler_path = run_dir / handler_rel
                check_under(handler_path, world_root)
                if not handler_path.is_file():
                    raise RegistryError(f"Run 缺少已暂存的 world handler: {handler_rel}")
                providers.append(
                    CustomHandlerProvider.from_file(
                        handler_path,
                        store=store,
                        run_dir=run_dir,
                        config=dict(config),
                    )
                )
        except BaseException:
            for provider in providers:
                try:
                    provider.close()
                except Exception:
                    pass
            raise

        return cls(run_dir, config, store=store, providers=providers, runtime=rt)

    def initialize(self) -> None:
        if self.store is not None:
            with self._local_lock:
                self.store.initialize()
        for provider in self.providers:
            ctx = self._local_lock if provider.concurrency == "serialized" else nullcontext()
            with ctx:
                provider.initialize()

    def close(self) -> None:
        for provider in self.providers:
            ctx = self._local_lock if provider.concurrency == "serialized" else nullcontext()
            try:
                with ctx:
                    provider.close()
            except Exception:
                pass

    @property
    def has_external_mounts(self) -> bool:
        return bool(self.mounts)

    def concurrency_summary(self) -> dict[str, Any]:
        """Return runtime concurrency signal summary across all resource keys."""
        return self.tracker.summary()

    def prompt_summary(self, actor: dict[str, Any] | None = None) -> str:
        parts: list[str] = []
        for provider in self.providers:
            text = provider.prompt_summary(actor)
            if isinstance(text, str) and text.strip():
                parts.append(text.strip())
        if not parts:
            desc = str(self.config.get("description") or "").strip()
            if desc:
                parts.append(desc)
        return " | ".join(parts)

    def _resolve(self, op_name: str) -> tuple[WorldProvider, str]:
        prefix, sep, sub_op = op_name.partition(".")
        if sep and prefix in self._by_namespace:
            return self._by_namespace[prefix], sub_op
        if op_name in self._by_op:
            return self._by_op[op_name], op_name
        if self._default_provider is not None:
            return self._default_provider, op_name
        raise WorldError("UNKNOWN_OP", f"未知 world 操作: {op_name}")

    def check(self, actor: dict[str, Any], op: str, params: dict[str, Any] | None = None) -> bool:
        """Evaluate a silent read predicate through the configured provider without mutating state or tracker."""
        if not isinstance(op, str) or not op.strip():
            raise WorldError("BAD_REQUEST", "缺少 world 检查操作名")
        op_name = op.strip()
        payload = {} if params is None else params
        if not isinstance(payload, dict):
            raise WorldError("BAD_REQUEST", "world 参数必须是 JSON 对象")

        provider, sub_op = self._resolve(op_name)
        ctx = self._local_lock if provider.concurrency == "serialized" else nullcontext()
        with ctx:
            res = provider.execute(actor, sub_op, payload, read_only_check=True)
        raw = res.data
        if isinstance(raw, dict):
            if raw.get("is_error"):
                return False
            if "matched" in raw:
                return bool(raw["matched"])
            if "ok" in raw:
                return bool(raw["ok"])
            if "value" in raw:
                return bool(raw["value"])
            if "text" in raw or "content" in raw:
                return bool(raw.get("text") or raw.get("content"))
            return False
        return bool(raw)

    def call(self, actor: dict[str, Any], op: str, params: dict[str, Any] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
        if not isinstance(op, str) or not op.strip():
            raise WorldError("BAD_REQUEST", "缺少 world 操作名（例如 help、query、get_record）")
        op_name = op.strip()
        payload = {} if params is None else params
        if not isinstance(payload, dict):
            raise WorldError("BAD_REQUEST", "world 参数必须是 JSON 对象")

        if op_name == "help":
            providers_help: dict[str, Any] = {}
            for provider in self.providers:
                ctx = self._local_lock if provider.concurrency == "serialized" else nullcontext()
                with ctx:
                    info = provider.help(actor)
                if info is not None:
                    providers_help[provider.name] = info
            envelope = {
                "actor": {
                    "name": actor.get("name"),
                    "groups": list(actor.get("group_names") or []),
                },
                "description": self.prompt_summary(actor),
                "providers": providers_help,
            }
            return envelope, {"mutated": False, "target_keys": []}

        provider, sub_op = self._resolve(op_name)
        actor_name = str(actor.get("name") or ("system" if actor.get("is_system") else "unknown"))
        is_system = bool(actor.get("is_system"))
        ctx = self._local_lock if provider.concurrency == "serialized" else nullcontext()
        try:
            with ctx:
                res = provider.execute(actor, sub_op, payload, read_only_check=False)
        except WorldError as exc:
            if exc.code == "CONFLICT":
                conflict_keys = extract_conflict_keys(exc)
                signals = self.tracker.record_conflict(
                    actor_name,
                    op_name,
                    conflict_keys,
                    details=exc.details,
                    is_system=is_system,
                )
                if signals:
                    exc._concurrency_signals = signals  # type: ignore[attr-defined]
            raise

        mutated = False if provider.read_only else bool(res.mutated)
        target_keys = list(res.target_keys or [])
        if mutated:
            signals = self.tracker.record_write(actor_name, op_name, target_keys, is_system=is_system)
        else:
            self.tracker.record_read(actor_name, target_keys, is_system=is_system)
            signals = []

        audit: dict[str, Any] = {
            "mutated": mutated,
            "target_keys": target_keys,
            **res.audit_extra,
        }
        if signals:
            audit["concurrency_signals"] = signals
        return res.data, audit
