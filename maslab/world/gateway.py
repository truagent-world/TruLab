"""Configuration validation, Run staging, and unified ``WorldGateway`` router."""
from __future__ import annotations

from contextlib import nullcontext
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
from typing import Any, Callable

from maslab.protocol.runtime_config import RuntimeConfig
from maslab.world.concurrency import ConcurrencyTracker, extract_conflict_keys
from maslab.world.l1.database import GenericDbProvider, verify_l1_database_schema
from maslab.world.l1.files import FileProvider, FileStore, validate_files_config
from maslab.world.l1.mounts import (
    ReadOnlyMcpMount,
    ReadOnlyWebMount,
    _validate_allowed_by,
    build_mount,
    validate_mounts_config,
)
from maslab.world.l1.workspaces import (
    WorkspaceProvider,
    projection_specs,
    stage_workspaces,
    validate_workspaces_config,
)
from maslab.world.l2.provider import CustomHandlerProvider
from maslab.world.l2.types import WorldProvider
from maslab.world.store import (
    WORLD_DIR,
    SqliteStore,
    check_under,
    list_user_tables,
    offline_schema_connection,
    safe_world_rel,
)
from maslab.protocol.errors import RegistryError, WorldError


ALLOWED_WORLD_KEYS = {"handler", "database", "files", "description", "settings", "mounts", "workspaces"}
_DB_KEYS = frozenset({"engine", "seed_sql", "db", "tables", "defaults"})
_DEFAULT_KEYS = frozenset({"read_by", "concurrency"})
_DEFAULT_WRITE_KEYS = frozenset({"write_by", "insert_by", "update_by", "delete_by"})
SQLITE_DB_SUFFIXES = frozenset({".sqlite", ".db", ".sqlite3"})
_TABLE_KEYS = frozenset(
    {
        "description",
        "read_by",
        "write_by",
        "insert_by",
        "update_by",
        "delete_by",
        "concurrency",
        "row_policy",
        "columns",
    }
)
_ROW_POLICY_KEYS = frozenset(
    {
        "owner_column",
        "read_scope",
        "update_scope",
        "update_bypass_roles",
        "delete_scope",
        "delete_bypass_roles",
    }
)
_COLUMN_KEYS = frozenset(
    {
        "auto_fill",
        "auto_fill_on",
        "immutable",
        "writable_by",
        "forbid_owner",
        "hidden_from",
        "not_blank",
        "enum",
        "min",
        "max",
        "min_length",
        "max_length",
        "regex",
        "default",
    }
)
_READ_SCOPES = frozenset({"all", "owner_only"})
_MUTATION_SCOPES = frozenset({"any", "owner_only", "owner_or_roles", "not_owner"})
_AUTO_FILL = frozenset({"actor_name", "actor_id", "now_iso", "uuid"})
_AUTO_FILL_ON = frozenset({"insert", "update", "both"})
_EXPOSURE_KEYS = ("read_by", "write_by", "insert_by", "update_by", "delete_by")


def _table_exposed(policy: dict[str, Any]) -> bool:
    return any(policy.get(key) for key in _EXPOSURE_KEYS)


def _selector_list(
    raw: Any,
    *,
    label: str,
    groups: set[str] | None,
    agent_names: set[str] | None,
) -> list[str]:
    if raw is None or raw == []:
        if raw is not None and not isinstance(raw, list):
            raise RegistryError(f"{label} 必须是选择器列表")
        return []
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise RegistryError(f"{label} 必须是选择器列表")
    rest = [item for item in raw if item != "*"]
    validated: list[str] = []
    if rest:
        validated = list(_validate_allowed_by(rest, groups=groups, agent_names=agent_names, label=label) or [])
    if "*" in raw:
        return ["*"] + [item for item in validated if item != "*"]
    return validated


def _finite_number(value: Any, label: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RegistryError(f"{label} 必须是有限数字")
    if isinstance(value, float) and not math.isfinite(value):
        raise RegistryError(f"{label} 必须是有限数字")
    return value


def _scalar_or_none(value: Any, label: str, *, allow_none: bool) -> Any:
    if value is None:
        if allow_none:
            return None
        raise RegistryError(f"{label} 不能是 null")
    if isinstance(value, bool) or isinstance(value, (str, int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise RegistryError(f"{label} 必须是有限标量")
        return value
    raise RegistryError(f"{label} 必须是标量")


def _column_spec(
    raw: Any,
    *,
    label: str,
    groups: set[str] | None,
    agent_names: set[str] | None,
) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) - _COLUMN_KEYS:
        raise RegistryError(f"{label} 字段不合法")
    spec: dict[str, Any] = {}
    if "auto_fill" in raw and raw["auto_fill"] is not None:
        if raw["auto_fill"] not in _AUTO_FILL:
            raise RegistryError(f"{label}.auto_fill 仅支持 actor_name、actor_id、now_iso 或 uuid")
        spec["auto_fill"] = raw["auto_fill"]
    if "auto_fill_on" in raw and raw["auto_fill_on"] is not None:
        if "auto_fill" not in spec:
            raise RegistryError(f"{label}.auto_fill_on 需要同时声明 auto_fill")
        if raw["auto_fill_on"] not in _AUTO_FILL_ON:
            raise RegistryError(f"{label}.auto_fill_on 仅支持 insert、update 或 both")
        spec["auto_fill_on"] = raw["auto_fill_on"]
    elif "auto_fill" in spec:
        spec["auto_fill_on"] = "insert"
    for key in ("immutable", "forbid_owner", "not_blank"):
        if key in raw and raw[key] is not None:
            if not isinstance(raw[key], bool):
                raise RegistryError(f"{label}.{key} 必须是布尔值")
            spec[key] = raw[key]
    for key in ("writable_by", "hidden_from"):
        if key in raw:
            spec[key] = _selector_list(
                raw.get(key),
                label=f"{label}.{key}",
                groups=groups,
                agent_names=agent_names,
            )
    if "enum" in raw and raw["enum"] is not None:
        values = raw["enum"]
        if not isinstance(values, list) or not values:
            raise RegistryError(f"{label}.enum 必须是非空标量列表")
        spec["enum"] = [_scalar_or_none(item, f"{label}.enum", allow_none=False) for item in values]
    if "min" in raw and raw["min"] is not None:
        spec["min"] = _finite_number(raw["min"], f"{label}.min")
    if "max" in raw and raw["max"] is not None:
        spec["max"] = _finite_number(raw["max"], f"{label}.max")
    if "min" in spec and "max" in spec and spec["min"] > spec["max"]:
        raise RegistryError(f"{label} 的 min 不能大于 max")
    if "min_length" in raw and raw["min_length"] is not None:
        if type(raw["min_length"]) is not int or raw["min_length"] < 0:
            raise RegistryError(f"{label}.min_length 必须是非负整数")
        spec["min_length"] = raw["min_length"]
    if "max_length" in raw and raw["max_length"] is not None:
        if type(raw["max_length"]) is not int or raw["max_length"] < 0:
            raise RegistryError(f"{label}.max_length 必须是非负整数")
        spec["max_length"] = raw["max_length"]
    if "min_length" in spec and "max_length" in spec and spec["min_length"] > spec["max_length"]:
        raise RegistryError(f"{label} 的 min_length 不能大于 max_length")
    if "regex" in raw and raw["regex"] is not None:
        if not isinstance(raw["regex"], str) or not raw["regex"]:
            raise RegistryError(f"{label}.regex 必须是非空正则字符串")
        try:
            re.compile(raw["regex"])
        except re.error as exc:
            raise RegistryError(f"{label}.regex 不是合法正则: {exc}") from exc
        spec["regex"] = raw["regex"]
    if "default" in raw:
        spec["default"] = _scalar_or_none(raw["default"], f"{label}.default", allow_none=True)
    return spec


def _row_policy_config(
    raw: Any,
    *,
    label: str,
    groups: set[str] | None,
    agent_names: set[str] | None,
) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) - _ROW_POLICY_KEYS:
        raise RegistryError(f"{label} 字段不合法")
    owner = raw.get("owner_column")
    if not isinstance(owner, str) or not owner or "\x00" in owner:
        raise RegistryError(f"{label}.owner_column 必须是非空列名")
    read_scope = raw.get("read_scope", "all")
    update_scope = raw.get("update_scope", "any")
    delete_scope = raw.get("delete_scope", "any")
    if read_scope not in _READ_SCOPES:
        raise RegistryError(f"{label}.read_scope 仅支持 all 或 owner_only")
    if update_scope not in _MUTATION_SCOPES or delete_scope not in _MUTATION_SCOPES:
        raise RegistryError(f"{label} 的 update_scope/delete_scope 不合法")
    return {
        "owner_column": owner,
        "read_scope": read_scope,
        "update_scope": update_scope,
        "update_bypass_roles": _selector_list(
            raw.get("update_bypass_roles", []),
            label=f"{label}.update_bypass_roles",
            groups=groups,
            agent_names=agent_names,
        ),
        "delete_scope": delete_scope,
        "delete_bypass_roles": _selector_list(
            raw.get("delete_bypass_roles", []),
            label=f"{label}.delete_bypass_roles",
            groups=groups,
            agent_names=agent_names,
        ),
    }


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
    if isinstance(raw, dict) and "invariants" in raw:
        raise RegistryError("world.database.invariants 已移除；请改用 world.handler 的 @invariant")
    if not isinstance(raw, dict) or set(raw) - _DB_KEYS:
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

    defaults_present = "defaults" in raw
    default_read_by: list[str] | None = None
    default_concurrency: dict[str, Any] | None = None
    if defaults_present:
        raw_defaults = raw.get("defaults")
        if not isinstance(raw_defaults, dict):
            raise RegistryError("world.database.defaults 必须是对象")
        if any(key in raw_defaults for key in _DEFAULT_WRITE_KEYS):
            raise RegistryError(
                "world.database.defaults 禁止声明写权限（write_by、insert_by、update_by、delete_by）；请在 tables.<t> 上显式授权"
            )
        if set(raw_defaults) - _DEFAULT_KEYS:
            raise RegistryError("world.database.defaults 仅允许 read_by 与 concurrency")
        if "read_by" in raw_defaults:
            default_read_by = _selector_list(
                raw_defaults.get("read_by"),
                label="world.database.defaults.read_by",
                groups=groups,
                agent_names=agent_names,
            )
        if "concurrency" in raw_defaults:
            default_concurrency = _concurrency_config(raw_defaults.get("concurrency"), "world.database.defaults.concurrency")

    tables = raw.get("tables")
    if tables is None:
        if not allow_empty_tables:
            raise RegistryError("未提供 world.handler 时，world.database.tables 必须是非空对象")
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
        if set(table) - _TABLE_KEYS:
            raise RegistryError(f"world.database.tables.{name} 字段不合法")
        label = f"world.database.tables.{name}"
        description = table.get("description", "")
        if not isinstance(description, str):
            raise RegistryError(f"{label}.description 必须是字符串")
        write_present = "write_by" in table
        write_by = _selector_list(
            table.get("write_by", []),
            label=f"{label}.write_by",
            groups=groups,
            agent_names=agent_names,
        )
        if "read_by" in table:
            read_by = _selector_list(
                table.get("read_by", []),
                label=f"{label}.read_by",
                groups=groups,
                agent_names=agent_names,
            )
        elif default_read_by is not None:
            read_by = list(default_read_by)
        else:
            read_by = []
        entry: dict[str, Any] = {
            "description": description,
            "read_by": read_by,
            "write_by": write_by,
        }
        for key in ("insert_by", "update_by", "delete_by"):
            if key in table:
                entry[key] = _selector_list(
                    table.get(key),
                    label=f"{label}.{key}",
                    groups=groups,
                    agent_names=agent_names,
                )
            elif write_present:
                entry[key] = list(write_by)
            else:
                entry[key] = []
        if "concurrency" in table:
            entry["concurrency"] = _concurrency_config(table.get("concurrency"), f"{label}.concurrency")
        elif default_concurrency is not None:
            entry["concurrency"] = dict(default_concurrency)
        else:
            entry["concurrency"] = {"mode": "none"}
        row_policy = None
        if "row_policy" in table and table["row_policy"] is not None:
            row_policy = _row_policy_config(
                table["row_policy"],
                label=f"{label}.row_policy",
                groups=groups,
                agent_names=agent_names,
            )
            entry["row_policy"] = row_policy
        if "columns" in table and table["columns"] is not None:
            columns = table["columns"]
            if not isinstance(columns, dict):
                raise RegistryError(f"{label}.columns 必须是对象")
            normalized_columns: dict[str, dict[str, Any]] = {}
            for col_name, col_spec in columns.items():
                if not isinstance(col_name, str) or not col_name or "\x00" in col_name:
                    raise RegistryError(f"{label}.columns 列名不合法: {col_name!r}")
                normalized_columns[col_name] = _column_spec(
                    col_spec,
                    label=f"{label}.columns.{col_name}",
                    groups=groups,
                    agent_names=agent_names,
                )
            for col_spec in normalized_columns.values():
                if col_spec.get("forbid_owner") and (row_policy is None or not row_policy.get("owner_column")):
                    raise RegistryError(f"{label}.columns.forbid_owner 需要 row_policy.owner_column")
            entry["columns"] = normalized_columns
        normalized[name] = entry

    if defaults_present:
        with offline_schema_connection({source: rel.as_posix()}, template) as conn:
            user_tables = list_user_tables(conn)
        known = {name.casefold() for name in user_tables}
        for name in normalized:
            if name.casefold() not in known:
                raise RegistryError(f"world.database.tables.{name} 不在数据库 schema 中")
        for actual in user_tables:
            if actual.casefold() in seen:
                continue
            normalized[actual] = {
                "description": "",
                "read_by": list(default_read_by or []),
                "write_by": [],
                "insert_by": [],
                "update_by": [],
                "delete_by": [],
                "concurrency": dict(default_concurrency or {"mode": "none"}),
            }
    return {"engine": "sqlite", source: rel.as_posix(), "tables": normalized}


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
            "world.expose_to_agents 已移除；config.world 仅用于面向 Agent 的服务型资源，事件观测请改用 events 的 file 触发器或 world.handler 的 @guard"
        )
    if isinstance(world_cfg, dict) and "documents" in world_cfg:
        raise RegistryError(
            "world.documents 已移除；请改用 world.files（file.* 工具命名空间）"
        )
    if isinstance(world_cfg, dict) and "db" in world_cfg:
        raise RegistryError("顶层 world.db 已移除；请改用 world.database.db（可与 world.handler 共存）")
    if isinstance(world_cfg, dict) and "operations" in world_cfg:
        raise RegistryError(
            "world.operations 已移除；简单表/文件规则请使用 L1 (world.database.tables / world.files)，"
            "复杂领域逻辑请使用 L2 world.handler (maslab.world_sdk.WorldHandler)"
        )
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

    database = None
    if world_cfg.get("database") is not None:
        if "db" in mounts:
            raise RegistryError("声明 world.database 时不能将挂载命名为 'db'")
        # ``defaults`` alone is a complete read-only policy: the loader
        # introspects every user table and applies the declared defaults.
        # Declaring tables is therefore optional for UI-generated scenarios.
        database = _database_config(
            world_cfg["database"],
            template,
            allow_empty_tables=(
                handler_rel is not None
                or (isinstance(world_cfg["database"], dict) and "defaults" in world_cfg["database"])
            ),
            groups=groups,
            agent_names=agent_names,
        )
    if handler_rel is not None and "handler" in mounts:
        raise RegistryError("声明 world.handler 时不能将挂载命名为 'handler'")

    files = None
    if "file" in mounts and (world_cfg.get("files") is not None or (template / WORLD_DIR / "public").exists() or (template / WORLD_DIR / "private").exists()):
        raise RegistryError("声明 world.files 时不能将挂载命名为 'file'")
    files = validate_files_config(
        world_cfg.get("files"),
        template,
        groups=groups,
        agent_names=agent_names,
    )

    workspaces = None
    if world_cfg.get("workspaces") is not None:
        if "ws" in mounts:
            raise RegistryError("声明 world.workspaces 时不能将挂载命名为 'ws'")
        workspaces = validate_workspaces_config(
            world_cfg["workspaces"],
            template,
            groups=groups,
            agent_names=agent_names,
        )

    has_generic_db = bool(
        database is not None and any(_table_exposed(policy) for policy in database["tables"].values())
    )
    if handler_rel is None and not has_generic_db and not mounts and files is None and not workspaces:
        raise RegistryError(
            "config.world 至少需要声明 handler、带读写权限的 database.tables、files、workspaces 或 mounts"
        )

    if database is not None:
        verify_l1_database_schema(database, template)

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
    if files is not None:
        result["files"] = files
    if workspaces:
        result["workspaces"] = workspaces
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
    files_cfg = normalized.get("files") or {}
    requires_files = any("src" in spec for spec in (files_cfg.get("items") or {}).values())
    requires_template = bool(normalized.get("handler") or normalized.get("database") or requires_files)
    if source_root.is_symlink() or (source_root.exists() and not source_root.is_dir()):
        raise RegistryError("场景缺少 world/ 目录")
    if not source_root.exists():
        if requires_template:
            raise RegistryError("场景缺少 world/ 目录")
        if normalized.get("workspaces"):
            dest_root = run_root / WORLD_DIR
            if dest_root.is_symlink():
                raise RegistryError("Run world 目录不能是符号链接")
            dest_root.mkdir(mode=0o700, exist_ok=True)
            os.chmod(dest_root, 0o700)
            stage_workspaces(normalized["workspaces"], template, dest_root)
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
    if normalized.get("workspaces"):
        stage_workspaces(normalized["workspaces"], template, dest_root)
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
        file_store: FileStore | None = None,
        sandbox_root_resolver: Callable[[str], Path | None] | None = None,
        runtime: RuntimeConfig | None = None,
    ) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.config = dict(config)
        self.store = store
        self.file_store = file_store
        self.sandbox_root_resolver = sandbox_root_resolver
        self.providers: list[WorldProvider] = list(providers or [])
        self.runtime = runtime or RuntimeConfig()
        self._local_lock = threading.RLock()
        self._lock = self._local_lock
        self.tracker = ConcurrencyTracker()

        self._by_namespace: dict[str, WorldProvider] = {}
        self._by_op: dict[str, WorldProvider] = {}
        self.mounts: dict[str, Any] = {}
        for provider in self.providers:
            ns = getattr(provider, "namespace", None)
            op_names = getattr(provider, "op_names", ())
            if ns:
                self._by_namespace[ns] = provider
            elif op_names:
                for op_name in op_names:
                    if op_name in self._by_op:
                        previous = self._by_op[op_name]
                        raise RegistryError(
                            f"world 操作名冲突: {op_name}（{type(previous).__name__} 与 {type(provider).__name__}）"
                        )
                    self._by_op[op_name] = provider
            if isinstance(provider, (ReadOnlyWebMount, ReadOnlyMcpMount)):
                self.mounts[provider.name] = provider

    @classmethod
    def from_run(
        cls,
        run_dir: Path,
        config: dict[str, Any],
        *,
        runtime: RuntimeConfig | None = None,
        sandbox_root_resolver: Callable[[str], Path | None] | None = None,
    ) -> "WorldGateway":
        run_dir = Path(run_dir).resolve()
        rt = runtime or RuntimeConfig()
        world_root = run_dir / WORLD_DIR

        if (
            config.get("database") is not None
            or config.get("files") is not None
            or config.get("handler")
            or config.get("workspaces")
        ):
            config = validate_world_config(config, run_dir) or {}

        store: SqliteStore | None = None
        if config.get("database") is not None:
            store = SqliteStore(run_dir, config["database"])

        def _run_db_invariants() -> None:
            if store is None or not store._py_invariants:
                return
            with store.read_tx() as conn:
                store.check_invariants(conn)

        providers: list[WorldProvider] = []
        file_store: FileStore | None = None
        try:
            if store is not None and any(_table_exposed(policy) for policy in store.tables_policy.values()):
                providers.append(GenericDbProvider(store))

            if config.get("files") is not None:
                file_store = FileStore(
                    run_dir,
                    config["files"],
                    invariant_runner=_run_db_invariants if store is not None else None,
                )
                providers.append(
                    FileProvider(file_store, sandbox_root_resolver=sandbox_root_resolver)
                )

            if config.get("workspaces"):
                providers.append(
                    WorkspaceProvider(
                        config["workspaces"],
                        run_dir=run_dir,
                        sandbox_root_resolver=sandbox_root_resolver,
                        invariant_runner=_run_db_invariants if store is not None else None,
                    )
                )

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
                        files=file_store,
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

        return cls(
            run_dir,
            config,
            store=store,
            providers=providers,
            file_store=file_store,
            sandbox_root_resolver=sandbox_root_resolver,
            runtime=rt,
        )

    def initialize(self) -> None:
        with self._local_lock:
            if self.store is not None:
                self.store.initialize()
            if self.file_store is not None:
                self.file_store.initialize()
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

    @property
    def has_workspaces(self) -> bool:
        return bool(self.config.get("workspaces"))

    def workspace_projections_for(self, actors: Any) -> dict[str, Any]:
        """Per-agent readonly, isolated, and git seed projections for runtime mounts."""
        return projection_specs(self.config.get("workspaces") or {}, self.run_dir / WORLD_DIR, actors)

    def workspace_git_branches(self) -> dict[str, str]:
        """Return ``{ws_id: branch}`` for every declared ``git`` workspace."""
        return {
            ws_id: (spec.get("branch") or "main")
            for ws_id, spec in (self.config.get("workspaces") or {}).items()
            if isinstance(spec, dict) and spec.get("mode") == "git"
        }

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
        raise WorldError("UNKNOWN_OP", f"未知 world 操作: {op_name}")

    def has_agent_tools(self, actor: dict[str, Any]) -> bool:
        """Return True when any provider exposes an operation to this actor.

        A zero-tool rule handler (only ``@guard`` and/or ``roles=["system"]``
        actions, with no database, files, or mounts) returns False for an
        agent actor because ``help`` hides those internal operations.
        """
        if not isinstance(actor, dict):
            return False
        for provider in self.providers:
            ctx = self._local_lock if provider.concurrency == "serialized" else nullcontext()
            with ctx:
                info = provider.help(actor)
            if info is not None:
                return True
        return False

    def check(
        self,
        actor: dict[str, Any],
        op: str,
        params: dict[str, Any] | None = None,
        *,
        task: Any = None,
    ) -> bool:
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
            if isinstance(provider, CustomHandlerProvider):
                res = provider.execute(actor, sub_op, payload, read_only_check=True, task=task)
            else:
                # L1 db.*/file.* predicates act as system-level transition/event gates
                # and return only a boolean without exposing restricted rows/files.
                check_actor = dict(actor) if isinstance(actor, dict) else {"name": "system", "group_names": []}
                check_actor["is_system"] = True
                res = provider.execute(check_actor, sub_op, payload, read_only_check=True)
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
