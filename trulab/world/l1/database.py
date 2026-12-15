"""Declarative SQLite CRUD provider backed by ``SqliteStore``."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
import math
import re
import sqlite3
from typing import Any, Literal
from uuid import uuid4

from trulab.world.l2.types import OpResult, fit_world_response
from trulab.world.store import (
    SqliteStore,
    TableInfo,
    authorize_actor,
    equals_clause,
    format_target_key,
    is_sqlite_auth_error,
    offline_schema_connection,
    quote_ident,
)
from trulab.protocol.errors import RegistryError, WorldError
from trulab.protocol.tool_protocol import LIMIT as TOOL_MESSAGE_LIMIT


MAX_READ_TARGET_KEYS = 100

_READ_OPS = frozenset({"db.schema", "db.get", "db.query", "db.count", "db.exists"})
_WRITE_OPS = frozenset({"db.insert", "db.update", "db.delete"})
_WHERE_OPS = frozenset(
    {
        "$eq",
        "$ne",
        "$gt",
        "$gte",
        "$lt",
        "$lte",
        "$in",
        "$not_in",
        "$contains",
        "$startswith",
        "$is_null",
    }
)
_AUTO_FILL = frozenset({"actor_name", "actor_id", "now_iso", "uuid"})
_CONSTRAINT_KEYS = frozenset(
    {"not_blank", "enum", "min", "max", "min_length", "max_length", "regex", "default"}
)

_PARAMETERS: dict[str, dict[str, str]] = {
    "db.schema": {"table": "optional table; omit to see accessible schemas"},
    "db.get": {"table": "table name", "key": "primary key object", "columns": "optional visible column list"},
    "db.query": {
        "table": "table name",
        "where": "equality or operator filters",
        "columns": "optional visible column list",
        "order_by": "optional list of {column, dir}",
        "limit": "1..1000 (default 100)",
        "offset": ">= 0 (default 0)",
    },
    "db.count": {"table": "table name", "where": "optional filters"},
    "db.exists": {"table": "table name", "where": "optional filters"},
    "db.insert": {"table": "table name", "values": "column/value object", "dry_run": "roll back after validation"},
    "db.update": {
        "table": "table name",
        "key": "primary key object",
        "values": "column/value object",
        "expected_rev": "required for optimistic tables; optional when version_column is configured",
        "dry_run": "roll back after validation",
    },
    "db.delete": {
        "table": "table name",
        "key": "primary key object",
        "expected_rev": "required for optimistic tables; optional when version_column is configured",
        "dry_run": "roll back after validation",
    },
}


_fit_response = fit_world_response


def _json_value(value: Any) -> Any:
    if isinstance(value, bytes):
        return {"$blob": base64.b64encode(value).decode("ascii")}
    return value


def _sql_value(value: Any) -> Any:
    if isinstance(value, dict) and set(value) == {"$blob"} and isinstance(value["$blob"], str):
        try:
            return base64.b64decode(value["$blob"], validate=True)
        except ValueError as exc:
            raise WorldError("BAD_REQUEST", "Invalid base64 BLOB") from exc
    if value is None or isinstance(value, (str, bool)):
        return value
    if type(value) is int and -(2**63) <= value < 2**63:
        return value
    if type(value) is float and math.isfinite(value):
        return value
    raise WorldError("BAD_REQUEST", "Expected a SQLite scalar or a base64 $blob object")


def _fields(values: Any, allowed: set[str] | frozenset[str] | tuple[str, ...] | list[str]) -> dict[str, Any]:
    allowed_set = set(allowed)
    if not isinstance(values, dict):
        raise WorldError("BAD_REQUEST", f"Parameters must be a JSON object (allowed columns: {sorted(allowed_set)})")
    extra = sorted(k for k in values if k not in allowed_set)
    if extra:
        raise WorldError("BAD_REQUEST", f"Unknown columns {extra} (allowed columns: {sorted(allowed_set)})")
    return {k: _sql_value(v) for k, v in values.items()}


def _actor_label(actor: dict[str, Any]) -> str:
    if actor.get("name"):
        return str(actor["name"])
    return "system" if actor.get("is_system") else "unknown"


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _like_pattern(value: str, *, prefix: bool) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    if prefix:
        return escaped + "%"
    return "%" + escaped + "%"


def _enum_contains(value: Any, allowed: list[Any]) -> bool:
    for item in allowed:
        if isinstance(value, bool) or isinstance(item, bool):
            if isinstance(value, bool) and isinstance(item, bool) and bool(value) is bool(item):
                return True
            continue
        if item == value:
            return True
    return False


def _constraint_error(table: str, exc: sqlite3.IntegrityError) -> WorldError:
    text = str(exc)
    lowered = text.lower()
    if "unique constraint" in lowered:
        kind = "unique_violation"
        message = f"Table {table} violates a UNIQUE constraint"
    elif "not null" in lowered:
        kind = "not_null_violation"
        message = f"Table {table} violates a NOT NULL constraint"
    elif "foreign key" in lowered:
        kind = "foreign_key_violation"
        message = f"Table {table} violates a FOREIGN KEY constraint"
    elif "check constraint" in lowered:
        kind = "check_violation"
        message = f"Table {table} violates a CHECK constraint"
    else:
        kind = "constraint_violation"
        message = f"Table {table} violates a database constraint"
    return WorldError(
        "CONSTRAINT",
        message,
        details={"table": table, "constraint_type": kind, "sqlite_error": text},
    )


def _l1_schema_needed(database: dict[str, Any]) -> bool:
    for spec in (database.get("tables") or {}).values():
        if spec.get("row_policy") or spec.get("columns"):
            return True
    return False


def verify_l1_database_schema(database: dict[str, Any], template: Any) -> None:
    """Offline check that declared L1 columns, owners, and version columns exist.

    Version-column-only tables stay validated at ``SqliteStore.initialize`` so an
    invalid ``version_column`` still fails after staging, without publishing a database.
    """
    if not _l1_schema_needed(database):
        return
    tables = database.get("tables") or {}
    with offline_schema_connection(database, template) as conn:
        for name, spec in tables.items():
            matches = conn.execute(f"PRAGMA main.table_list({quote_ident(name)})").fetchall()
            if name.casefold().startswith("sqlite_") or not any(
                row["name"] == name and row["type"] == "table" for row in matches
            ):
                raise RegistryError(f"world.database.tables.{name} does not exist in the database or is not an ordinary table")
            rows = conn.execute(f"PRAGMA main.table_xinfo({quote_ident(name)})").fetchall()
            visible = {row["name"]: row for row in rows if row["hidden"] != 1}
            writable = {row["name"] for row in rows if row["hidden"] == 0}
            primary = {row["name"] for row in rows if row["pk"]}
            version = (spec.get("concurrency") or {}).get("version_column")
            if version is not None:
                meta = visible.get(version)
                if (
                    meta is None
                    or version not in writable
                    or version in primary
                    or "INT" not in str(meta["type"] or "").upper()
                ):
                    raise RegistryError(
                        f"world.database.tables.{name}.concurrency.version_column must be a writable, non-primary-key integer column: {version}"
                    )
            owner = (spec.get("row_policy") or {}).get("owner_column")
            if owner is not None and owner not in visible:
                raise RegistryError(
                    f"Column does not exist for world.database.tables.{name}.row_policy.owner_column: {owner}"
                )
            for col in (spec.get("columns") or {}):
                if col not in visible:
                    raise RegistryError(f"Column does not exist: world.database.tables.{name}.columns.{col}")


class GenericDbProvider:
    """Declarative SQLite ``db.*`` provider implementing the ``WorldProvider`` protocol."""

    name: str = "db"
    namespace: str | None = "db"
    concurrency: Literal["serialized", "concurrent"] = "serialized"
    read_only: bool = False

    def __init__(self, store: SqliteStore) -> None:
        self.store = store
        self._regex_cache: dict[tuple[str, str], re.Pattern[str]] = {}

    def initialize(self) -> None:
        # Store initialization is handled by WorldGateway before providers start.
        return None

    def close(self) -> None:
        return None

    def _policy(self, name: str) -> dict[str, Any] | None:
        policy = self.store.tables_policy.get(name)
        return policy if isinstance(policy, dict) else None

    def _can(self, policy: dict[str, Any], key: str, actor: dict[str, Any]) -> bool:
        selectors = policy.get(key) or []
        return bool(selectors) and authorize_actor(list(selectors), actor, default_allow=False)

    def _operations(self, actor: dict[str, Any], name: str) -> list[str]:
        policy = self._policy(name)
        if policy is None:
            return []
        ops: list[str] = []
        if self._can(policy, "read_by", actor):
            ops.extend(("db.schema", "db.get", "db.query", "db.count", "db.exists"))
        if self._can(policy, "insert_by", actor):
            ops.append("db.insert")
        if self._can(policy, "update_by", actor):
            ops.append("db.update")
        if self._can(policy, "delete_by", actor):
            ops.append("db.delete")
        return ops

    def _authorized(self, actor: dict[str, Any], name: str, full_op: str) -> bool:
        return full_op in self._operations(actor, name)

    def _exposed(self, policy: dict[str, Any]) -> bool:
        return any(
            policy.get(key)
            for key in ("read_by", "write_by", "insert_by", "update_by", "delete_by")
        )

    def _column_specs(self, table: str) -> dict[str, dict[str, Any]]:
        raw = (self._policy(table) or {}).get("columns") or {}
        return raw if isinstance(raw, dict) else {}

    def _row_policy(self, table: str) -> dict[str, Any]:
        raw = (self._policy(table) or {}).get("row_policy") or {}
        return raw if isinstance(raw, dict) else {}

    def _hidden_names(self, actor: dict[str, Any], table: str) -> set[str]:
        if actor.get("is_system"):
            return set()
        hidden: set[str] = set()
        for name, spec in self._column_specs(table).items():
            selectors = spec.get("hidden_from") or []
            if selectors and authorize_actor(list(selectors), actor, default_allow=False):
                hidden.add(name)
        return hidden

    def _may_write_column(self, actor: dict[str, Any], spec: dict[str, Any]) -> bool:
        selectors = spec.get("writable_by") or []
        if not selectors or actor.get("is_system"):
            return True
        return authorize_actor(list(selectors), actor, default_allow=False)

    def _visible_tables(self, actor: dict[str, Any]) -> list[str]:
        return sorted(name for name in self.store.tables_policy if self._operations(actor, name))

    def prompt_summary(self, actor: dict[str, Any] | None = None) -> str:
        tables = [
            name
            for name, policy in self.store.tables_policy.items()
            if self._exposed(policy) and (actor is None or bool(self._operations(actor, name)))
        ]
        return "Available tables: " + ", ".join(sorted(tables)) if tables else ""

    def help(self, actor: dict[str, Any]) -> dict[str, Any] | None:
        tables: dict[str, list[str]] = {}
        for name in self.store.tables_policy:
            ops = self._operations(actor, name)
            if ops:
                tables[name] = ops
        if not tables:
            return None
        visible = sorted({op for ops in tables.values() for op in ops})
        return _fit_response(
            {
                "type": "sqlite",
                "tables": tables,
                "ops": visible,
                "parameters": {op: _PARAMETERS[op] for op in visible},
                "where_operators": sorted(_WHERE_OPS),
            }
        )

    def _schema(self, conn: sqlite3.Connection, table: str, actor: dict[str, Any]) -> dict[str, Any]:
        info = self.store.table_info(conn, table)
        hidden = self._hidden_names(actor, table)
        specs = self._column_specs(table)
        policy = self._policy(table) or {}
        version = self.store.concurrency_of(table).get("version_column")
        xinfo = {
            row["name"]: row
            for row in conn.execute(f"PRAGMA main.table_xinfo({quote_ident(table)})").fetchall()
        }
        columns: list[dict[str, Any]] = []
        writable_columns: list[str] = []
        auto_fill_columns: list[dict[str, Any]] = []
        immutable_columns: list[str] = []
        column_rules: dict[str, dict[str, Any]] = {}
        for name, typ in info.columns.items():
            if name in hidden:
                continue
            meta = xinfo.get(name)
            spec = specs.get(name) or {}
            columns.append(
                {
                    "name": name,
                    "type": typ,
                    "nullable": (not bool(meta["notnull"])) if meta is not None else True,
                    "is_pk": name in info.primary_key,
                    "writable": name in info.writable,
                }
            )
            if spec.get("auto_fill"):
                auto_fill_columns.append(
                    {
                        "name": name,
                        "auto_fill": spec["auto_fill"],
                        "auto_fill_on": spec.get("auto_fill_on", "insert"),
                    }
                )
            elif name != version and name in info.writable and self._may_write_column(actor, spec):
                writable_columns.append(name)
            if spec.get("immutable"):
                immutable_columns.append(name)
            rules = {key: spec[key] for key in _CONSTRAINT_KEYS if key in spec}
            if rules:
                column_rules[name] = rules
        row_policy = self._row_policy(table)
        return {
            "table": table,
            "description": policy.get("description") or "",
            "primary_key": list(info.primary_key),
            "columns": columns,
            "concurrency": self.store.concurrency_of(table),
            "allowed_ops": self._operations(actor, table),
            "writable_columns": writable_columns,
            "auto_fill_columns": auto_fill_columns,
            "immutable_columns": immutable_columns,
            "column_rules": column_rules,
            "row_policy": row_policy or None,
        }

    def _make_authorizer(self, actor: dict[str, Any], table: str, full_op: str):
        def authorize(action: int, obj: str | None, column: str | None, database: str | None, origin: str | None) -> int:
            # SQLite may fire triggers or foreign-key checks across tables; block indirect mutations.
            if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
                if obj != table or origin is not None or full_op in _READ_OPS:
                    return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_READ and obj != table:
                if obj is None or "db.query" not in self._operations(actor, obj):
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        return authorize

    def _deny(self, actor: dict[str, Any], table: str, full_op: str) -> None:
        actor_name = _actor_label(actor)
        if self._policy(table) is None:
            raise WorldError(
                "FORBIDDEN",
                f"Table {table} does not exist or is not visible to the current role",
                details={
                    "reason": "table_unavailable",
                    "table": table,
                    "available_tables": self._visible_tables(actor),
                },
            )
        allowed = self._operations(actor, table)
        raise WorldError(
            "FORBIDDEN",
            f"Actor {actor_name} lacks {full_op} permission on table {table} (currently allowed: {allowed})",
            details={
                "reason": "op_denied",
                "table": table,
                "op": full_op,
                "actor": actor_name,
                "allowed_ops": allowed,
            },
        )

    def _column_forbidden(
        self,
        table: str,
        column: str,
        reason: str,
        *,
        writable: list[str],
    ) -> None:
        messages = {
            "column_auto_fill": f"Column {table}.{column} is auto-filled by the server and cannot be supplied manually",
            "column_immutable": f"Column {table}.{column} is immutable",
            "column_denied": f"The current role cannot write column {table}.{column}",
            "column_forbid_owner": f"The row owner cannot modify column {table}.{column}",
            "column_hidden": f"Column {table}.{column} is hidden from the current role",
        }
        raise WorldError(
            "FORBIDDEN",
            messages.get(reason, f"Access to column {table}.{column} is not allowed"),
            details={
                "reason": reason,
                "table": table,
                "column": column,
                "writable_columns": list(writable),
            },
        )

    def execute(
        self,
        actor: dict[str, Any],
        op: str,
        params: dict[str, Any],
        *,
        read_only_check: bool = False,
    ) -> OpResult:
        full_op = op if op.startswith("db.") else f"db.{op}"
        if full_op not in _PARAMETERS:
            raise WorldError("UNKNOWN_OP", f"Unknown database operation: {full_op}")
        if read_only_check and full_op in _WRITE_OPS:
            raise WorldError("FORBIDDEN", "Read-only world check cannot modify the database")
        if not isinstance(params, dict) or params.keys() - _PARAMETERS[full_op].keys():
            raise WorldError("BAD_REQUEST", "Unexpected database parameters")
        table = params.get("table")
        all_schemas = full_op == "db.schema" and "table" not in params
        if not all_schemas:
            if not isinstance(table, str) or not table:
                raise WorldError("BAD_REQUEST", "A table name is required")
            if not self._authorized(actor, table, full_op):
                self._deny(actor, table, full_op)

        dry_run = False
        if full_op in _WRITE_OPS and "dry_run" in params:
            if type(params["dry_run"]) is not bool:
                raise WorldError("VALIDATION_ERROR", "dry_run must be a boolean")
            dry_run = params["dry_run"]

        try:
            if full_op in _READ_OPS:
                with self.store.read_tx() as conn:
                    if all_schemas:
                        schemas = {
                            name: self._schema(conn, name, actor)
                            for name in self.store.tables_policy
                            if self._authorized(actor, name, "db.schema")
                        }
                        return OpResult(data=_fit_response({"tables": schemas}), mutated=False, target_keys=[])
                    assert isinstance(table, str)
                    if full_op == "db.schema":
                        return OpResult(
                            data=_fit_response(self._schema(conn, table, actor)),
                            mutated=False,
                            target_keys=[],
                        )
                    info = self.store.table_info(conn, table)
                    conn.set_authorizer(self._make_authorizer(actor, table, full_op))
                    if full_op == "db.query":
                        return self._query(conn, actor, table, info, params)
                    if full_op == "db.get":
                        return self._get(conn, actor, table, info, params)
                    if full_op == "db.count":
                        return self._count(conn, actor, table, info, params)
                    return self._exists(conn, actor, table, info, params)

            assert isinstance(table, str)
            with self.store.write_tx(dry_run=dry_run) as conn:
                info = self.store.table_info(conn, table)
                conn.set_authorizer(self._make_authorizer(actor, table, full_op))
                res = self._write(conn, actor, full_op, table, info, params, dry_run=dry_run)
                _fit_response(res.data)
                return res
        except sqlite3.IntegrityError as exc:
            raise _constraint_error(table if isinstance(table, str) else "", exc) from exc
        except sqlite3.Error as exc:
            if is_sqlite_auth_error(exc):
                raise WorldError("FORBIDDEN", "Indirect database operation is not authorized") from exc
            raise WorldError("DB_ERROR", "Database operation could not be completed") from exc

    def _output_columns(
        self,
        info: TableInfo,
        hidden: set[str],
        requested: Any,
        *,
        table: str,
        writable: list[str],
    ) -> list[str]:
        known = [col for col in info.columns if col not in hidden]
        if info.rowid and info.rowid not in known:
            known = [info.rowid, *known]
        if requested is None:
            return known
        if not isinstance(requested, list) or not requested or any(not isinstance(col, str) or not col for col in requested):
            raise WorldError("BAD_REQUEST", "columns must be a non-empty list of column names")
        seen: set[str] = set()
        out: list[str] = []
        known_set = set(known)
        for col in requested:
            if col in hidden:
                self._column_forbidden(table, col, "column_hidden", writable=writable)
            if col not in known_set:
                raise WorldError("BAD_REQUEST", f"Table {table} has no column {col!r} (visible columns: {sorted(known_set)})")
            if col not in seen:
                seen.add(col)
                out.append(col)
        return out

    def _writable_names(self, actor: dict[str, Any], table: str, info: TableInfo) -> list[str]:
        version = self.store.concurrency_of(table).get("version_column")
        hidden = self._hidden_names(actor, table)
        names: list[str] = []
        for name in info.columns:
            spec = self._column_specs(table).get(name) or {}
            if name in hidden or name == version or name not in info.writable or spec.get("auto_fill"):
                continue
            if self._may_write_column(actor, spec):
                names.append(name)
        return names

    def _compile_where(
        self,
        actor: dict[str, Any],
        table: str,
        info: TableInfo,
        where: Any,
        *,
        apply_read_scope: bool,
    ) -> tuple[str, list[Any]]:
        if where is None:
            where = {}
        if not isinstance(where, dict):
            raise WorldError("BAD_REQUEST", "where must be an object")
        hidden = self._hidden_names(actor, table)
        known = set(info.columns)
        if info.rowid:
            known.add(info.rowid)
        writable = self._writable_names(actor, table, info)
        clauses: list[str] = []
        params: list[Any] = []
        for col, spec in where.items():
            if not isinstance(col, str) or not col:
                raise WorldError("BAD_REQUEST", "Invalid column name in where")
            if col in hidden:
                self._column_forbidden(table, col, "column_hidden", writable=writable)
            if col not in known:
                visible = sorted(known - hidden)
                raise WorldError("BAD_REQUEST", f"Table {table} has no column {col!r} (visible columns: {visible})")
            quoted = quote_ident(col)
            if isinstance(spec, dict) and set(spec) != {"$blob"}:
                if not spec:
                    raise WorldError(
                        "VALIDATION_ERROR",
                        f"Filter condition for column {col} must not be empty",
                        details={"table": table, "column": col, "rule": "where"},
                    )
                for op, raw in spec.items():
                    if op not in _WHERE_OPS:
                        allowed_ops = sorted(_WHERE_OPS)
                        raise WorldError(
                            "VALIDATION_ERROR",
                            f"Unsupported query operator: {op} (supported: {', '.join(allowed_ops)})",
                            details={
                                "table": table,
                                "column": col,
                                "rule": "where",
                                "operator": op,
                                "allowed_operators": allowed_ops,
                            },
                        )
                    clause, extra = self._where_op(table, col, quoted, op, raw)
                    clauses.append(clause)
                    params.extend(extra)
            else:
                clauses.append(f"{quoted} IS ?")
                params.append(_sql_value(spec))
        if apply_read_scope:
            row_policy = self._row_policy(table)
            owner_col = row_policy.get("owner_column")
            if row_policy.get("read_scope") == "owner_only" and owner_col and not actor.get("is_system"):
                clauses.append(f"{quote_ident(str(owner_col))} IS ?")
                params.append(actor.get("name"))
        if not clauses:
            return "", []
        return " WHERE " + " AND ".join(clauses), params

    def _where_op(self, table: str, col: str, quoted: str, op: str, raw: Any) -> tuple[str, list[Any]]:
        def bad(message: str) -> WorldError:
            return WorldError(
                "VALIDATION_ERROR",
                message,
                details={"table": table, "column": col, "rule": "where", "operator": op},
            )

        if op == "$is_null":
            if type(raw) is not bool:
                raise bad(f"$is_null on column {col} requires a boolean")
            return (f"{quoted} IS NULL" if raw else f"{quoted} IS NOT NULL"), []
        if op in {"$in", "$not_in"}:
            if not isinstance(raw, list) or not raw:
                raise bad(f"{op} on column {col} requires a non-empty array")
            values = [_sql_value(item) for item in raw]
            marks = ", ".join("?" for _ in values)
            keyword = "IN" if op == "$in" else "NOT IN"
            return f"{quoted} {keyword} ({marks})", values
        if op in {"$contains", "$startswith"}:
            if not isinstance(raw, str):
                raise bad(f"{op} on column {col} requires a string")
            return f"{quoted} LIKE ? ESCAPE '\\'", [_like_pattern(raw, prefix=op == "$startswith")]
        if isinstance(raw, (list, tuple)) or (isinstance(raw, dict) and set(raw) != {"$blob"}):
            raise bad(f"{op} on column {col} has a value of an invalid type")
        value = _sql_value(raw)
        if op in {"$gt", "$gte", "$lt", "$lte"} and (value is None or isinstance(value, (bytes, bool))):
            raise bad(f"{op} on column {col} requires a comparable scalar")
        sql_op = {"$eq": "IS", "$ne": "IS NOT", "$gt": ">", "$gte": ">=", "$lt": "<", "$lte": "<="}[op]
        return f"{quoted} {sql_op} ?", [value]

    def _order_by(
        self,
        actor: dict[str, Any],
        table: str,
        info: TableInfo,
        raw: Any,
    ) -> str:
        hidden = self._hidden_names(actor, table)
        writable = self._writable_names(actor, table, info)
        known = set(info.columns)
        if info.rowid:
            known.add(info.rowid)
        if raw is None:
            return ", ".join(f"{quote_ident(col)} ASC" for col in info.primary_key)
        if not isinstance(raw, list) or not raw:
            raise WorldError("BAD_REQUEST", "order_by must be a non-empty list of objects")
        parts: list[str] = []
        for item in raw:
            if not isinstance(item, dict) or set(item) - {"column", "dir"}:
                raise WorldError("BAD_REQUEST", "Each order_by item may contain only column and dir")
            col = item.get("column")
            direction = item.get("dir", "asc")
            if not isinstance(col, str) or not col:
                raise WorldError("BAD_REQUEST", "Invalid order_by.column")
            if col in hidden:
                self._column_forbidden(table, col, "column_hidden", writable=writable)
            if col not in known:
                visible = sorted(known - hidden)
                raise WorldError("BAD_REQUEST", f"Table {table} has no column {col!r} (visible columns: {visible})")
            if direction not in {"asc", "desc"}:
                raise WorldError(
                    "VALIDATION_ERROR",
                    "order_by.dir supports only asc or desc",
                    details={"table": table, "column": col, "rule": "order_by"},
                )
            parts.append(f"{quote_ident(col)} {direction.upper()}")
        return ", ".join(parts)

    def _limit_offset(self, params: dict[str, Any]) -> tuple[int, int]:
        limit = params.get("limit", 100)
        offset = params.get("offset", 0)
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise WorldError("BAD_REQUEST", "limit must be an integer between 1 and 1000")
        if type(offset) is not int or offset < 0:
            raise WorldError("BAD_REQUEST", "offset must be an integer greater than or equal to 0")
        return limit, offset

    def _row_dict(self, record: sqlite3.Row, columns: list[str]) -> dict[str, Any]:
        return {col: _json_value(record[col]) for col in columns}

    def _query(
        self,
        conn: sqlite3.Connection,
        actor: dict[str, Any],
        table: str,
        info: TableInfo,
        params: dict[str, Any],
    ) -> OpResult:
        hidden = self._hidden_names(actor, table)
        writable = self._writable_names(actor, table, info)
        columns = self._output_columns(info, hidden, params.get("columns"), table=table, writable=writable)
        where_sql, where_params = self._compile_where(actor, table, info, params.get("where", {}), apply_read_scope=True)
        limit, offset = self._limit_offset(params)
        order_sql = self._order_by(actor, table, info, params.get("order_by"))
        projection = ", ".join(map(quote_ident, columns))
        sql = (
            f"SELECT {projection} FROM {quote_ident(table)}{where_sql} "
            f"ORDER BY {order_sql} LIMIT ? OFFSET ?"
        )
        rows: list[dict[str, Any]] = []
        target_keys: list[str] = []
        size = 0
        for record in conn.execute(sql, [*where_params, limit, offset]):
            row = self._row_dict(record, columns)
            size += len(json.dumps(row, ensure_ascii=False).encode("utf-8")) + 2
            if size > TOOL_MESSAGE_LIMIT:
                raise WorldError("RESULT_TOO_LARGE", "Narrow the query or reduce its limit")
            rows.append(row)
            if len(target_keys) < MAX_READ_TARGET_KEYS and all(col in row and row[col] is not None for col in info.primary_key):
                pk_map = {col: row[col] for col in info.primary_key}
                target_keys.append(format_target_key(table, pk_map))
        data = _fit_response({"rows": rows, "matched": bool(rows), "count": len(rows), "offset": offset})
        return OpResult(data=data, mutated=False, target_keys=target_keys)

    def _select_for_key(
        self,
        conn: sqlite3.Connection,
        table: str,
        info: TableInfo,
        key: dict[str, Any],
        columns: list[str],
    ) -> sqlite3.Row | None:
        select_cols = list(dict.fromkeys([*columns, *info.primary_key]))
        owner = self._row_policy(table).get("owner_column")
        if isinstance(owner, str) and owner not in select_cols:
            select_cols.append(owner)
        projection = ", ".join(map(quote_ident, select_cols))
        sql = f"SELECT {projection} FROM main.{quote_ident(table)} WHERE {equals_clause(key)}"
        return conn.execute(sql, list(key.values())).fetchone()

    def _owner_hidden_get(
        self,
        actor: dict[str, Any],
        table: str,
        record: sqlite3.Row,
    ) -> bool:
        policy = self._row_policy(table)
        if policy.get("read_scope") != "owner_only" or actor.get("is_system"):
            return False
        owner_col = policy.get("owner_column")
        if not isinstance(owner_col, str):
            return False
        return record[owner_col] != actor.get("name")

    def _get(
        self,
        conn: sqlite3.Connection,
        actor: dict[str, Any],
        table: str,
        info: TableInfo,
        params: dict[str, Any],
    ) -> OpResult:
        primary = list(info.primary_key)
        key = _fields(params.get("key"), primary)
        if set(key) != set(primary) or None in key.values():
            raise WorldError("BAD_REQUEST", "key must contain the complete, non-null primary key")
        hidden = self._hidden_names(actor, table)
        writable = self._writable_names(actor, table, info)
        columns = self._output_columns(info, hidden, params.get("columns"), table=table, writable=writable)
        record = self._select_for_key(conn, table, info, key, columns)
        if record is None or self._owner_hidden_get(actor, table, record):
            raise WorldError("NOT_FOUND", "No matching row", details={"table": table, "key": key})
        row = self._row_dict(record, columns)
        target = format_target_key(table, {col: _json_value(record[col]) for col in primary})
        data = _fit_response({"row": row, "matched": True})
        return OpResult(data=data, mutated=False, target_keys=[target])

    def _count(
        self,
        conn: sqlite3.Connection,
        actor: dict[str, Any],
        table: str,
        info: TableInfo,
        params: dict[str, Any],
    ) -> OpResult:
        where_sql, where_params = self._compile_where(actor, table, info, params.get("where", {}), apply_read_scope=True)
        sql = f"SELECT COUNT(*) AS n FROM {quote_ident(table)}{where_sql}"
        count = int(conn.execute(sql, where_params).fetchone()["n"])
        data = _fit_response({"count": count, "matched": count > 0})
        return OpResult(data=data, mutated=False, target_keys=[])

    def _exists(
        self,
        conn: sqlite3.Connection,
        actor: dict[str, Any],
        table: str,
        info: TableInfo,
        params: dict[str, Any],
    ) -> OpResult:
        where_sql, where_params = self._compile_where(actor, table, info, params.get("where", {}), apply_read_scope=True)
        probe = quote_ident(info.primary_key[0])
        sql = f"SELECT {probe} AS present FROM {quote_ident(table)}{where_sql} LIMIT 1"
        found = conn.execute(sql, where_params).fetchone() is not None
        data = _fit_response({"exists": found, "matched": found})
        return OpResult(data=data, mutated=False, target_keys=[])

    def _auto_value(self, kind: str, actor: dict[str, Any]) -> Any:
        if kind == "actor_name":
            return actor.get("name") or "system"
        if kind == "actor_id":
            return actor.get("agent_id") or "system"
        if kind == "now_iso":
            return _now_iso()
        if kind == "uuid":
            return uuid4().hex[:12]
        raise WorldError("VALIDATION_ERROR", f"Unsupported auto_fill: {kind}")

    def _regex(self, table: str, column: str, pattern: str) -> re.Pattern[str]:
        key = (table, column)
        compiled = self._regex_cache.get(key)
        if compiled is None:
            compiled = re.compile(pattern)
            self._regex_cache[key] = compiled
        return compiled

    def _validate_column_value(self, table: str, column: str, value: Any, spec: dict[str, Any]) -> None:
        def fail(rule: str, message: str, **extra: Any) -> None:
            details: dict[str, Any] = {"table": table, "column": column, "rule": rule}
            details.update(extra)
            raise WorldError("VALIDATION_ERROR", message, details=details)

        if spec.get("not_blank"):
            if not isinstance(value, str) or not value.strip():
                fail("not_blank", f"Column {table}.{column} must not be blank")
        if value is None:
            return
        if "enum" in spec and not _enum_contains(value, list(spec["enum"])):
            fail("enum", f"Column {table}.{column} is not among the allowed values", allowed=list(spec["enum"]))
        if "min" in spec or "max" in spec:
            if isinstance(value, bool) or type(value) not in (int, float) or (
                type(value) is float and not math.isfinite(value)
            ):
                rule = "min" if "min" in spec else "max"
                fail(rule, f"Column {table}.{column} must be a finite number")
            if "min" in spec and value < spec["min"]:
                fail("min", f"Column {table}.{column} must not be less than {spec['min']}", min=spec["min"])
            if "max" in spec and value > spec["max"]:
                fail("max", f"Column {table}.{column} must not be greater than {spec['max']}", max=spec["max"])
        if "min_length" in spec or "max_length" in spec:
            if not isinstance(value, str):
                rule = "min_length" if "min_length" in spec else "max_length"
                fail(rule, f"Column {table}.{column} must be a string")
            if "min_length" in spec and len(value) < spec["min_length"]:
                fail(
                    "min_length",
                    f"Column {table}.{column} length must not be less than {spec['min_length']}",
                    min_length=spec["min_length"],
                )
            if "max_length" in spec and len(value) > spec["max_length"]:
                fail(
                    "max_length",
                    f"Column {table}.{column} length must not exceed {spec['max_length']}",
                    max_length=spec["max_length"],
                )
        if "regex" in spec:
            if not isinstance(value, str) or self._regex(table, column, spec["regex"]).fullmatch(value) is None:
                fail("regex", f"Column {table}.{column} does not match the required format", pattern=spec["regex"])

    def _fill_defaults(self, table: str, values: dict[str, Any], *, on: str, allowed: set[str]) -> None:
        for col, spec in self._column_specs(table).items():
            if "default" not in spec or col in values or col not in allowed:
                continue
            if spec.get("auto_fill") and spec.get("auto_fill_on", "insert") in {on, "both"}:
                continue
            values[col] = _sql_value(spec["default"])

    def _apply_auto_fill(
        self,
        table: str,
        values: dict[str, Any],
        actor: dict[str, Any],
        *,
        on: str,
        current: sqlite3.Row | None = None,
    ) -> None:
        owner_col = self._row_policy(table).get("owner_column")
        is_owner = (
            on == "update"
            and current is not None
            and not actor.get("is_system")
            and isinstance(owner_col, str)
            and current[owner_col] == actor.get("name")
        )
        for col, spec in self._column_specs(table).items():
            kind = spec.get("auto_fill")
            if not kind:
                continue
            when = spec.get("auto_fill_on", "insert")
            if when not in {on, "both"}:
                continue
            if spec.get("writable_by") and not self._may_write_column(actor, spec):
                continue
            if is_owner and spec.get("forbid_owner"):
                continue
            values[col] = self._auto_value(kind, actor)

    def _reject_manual_policy_columns(
        self,
        actor: dict[str, Any],
        table: str,
        info: TableInfo,
        provided: dict[str, Any],
        *,
        on: str,
        current: sqlite3.Row | None,
    ) -> None:
        specs = self._column_specs(table)
        writable = self._writable_names(actor, table, info)
        for col in provided:
            spec = specs.get(col) or {}
            if spec.get("auto_fill") and spec.get("auto_fill_on", "insert") in {on, "both"}:
                self._column_forbidden(table, col, "column_auto_fill", writable=writable)
            if on == "update" and spec.get("immutable"):
                self._column_forbidden(table, col, "column_immutable", writable=writable)
            if spec.get("writable_by") and not self._may_write_column(actor, spec):
                self._column_forbidden(table, col, "column_denied", writable=writable)
            if on == "update" and spec.get("forbid_owner") and current is not None and not actor.get("is_system"):
                owner_col = self._row_policy(table).get("owner_column")
                if isinstance(owner_col, str) and current[owner_col] == actor.get("name"):
                    self._column_forbidden(table, col, "column_forbid_owner", writable=writable)

    def _enforce_row_scope(
        self,
        actor: dict[str, Any],
        table: str,
        key: dict[str, Any],
        row: sqlite3.Row,
        *,
        scope_key: str,
        bypass_key: str,
    ) -> None:
        if actor.get("is_system"):
            return
        policy = self._row_policy(table)
        scope = policy.get(scope_key, "any")
        if scope in (None, "any"):
            return
        owner_col = policy.get("owner_column")
        if not isinstance(owner_col, str):
            return
        is_owner = row[owner_col] == actor.get("name")
        bypass = list(policy.get(bypass_key) or [])
        bypass_ok = bool(bypass) and authorize_actor(bypass, actor, default_allow=False)
        reason = None
        if scope == "owner_only" and not is_owner:
            reason = "row_owner_only"
        elif scope == "owner_or_roles" and not is_owner and not bypass_ok:
            reason = "row_owner_or_roles"
        elif scope == "not_owner" and is_owner:
            reason = "row_not_owner"
        if reason is None:
            return
        raise WorldError(
            "FORBIDDEN",
            f"Actor {_actor_label(actor)} does not satisfy the row-level {scope} policy on table {table}",
            details={
                "reason": reason,
                "table": table,
                "key": key,
                "owner_column": owner_col,
                "bypass_roles": bypass,
            },
        )

    def _visible_write_row(
        self,
        actor: dict[str, Any],
        table: str,
        info: TableInfo,
        record: sqlite3.Row,
    ) -> dict[str, Any]:
        hidden = self._hidden_names(actor, table)
        columns = [col for col in info.columns if col not in hidden]
        return self._row_dict(record, columns)

    def _lookup_actual_rev(
        self,
        conn: sqlite3.Connection,
        table: str,
        version: str,
        key: dict[str, Any],
    ) -> tuple[bool, int | None]:
        row = conn.execute(
            f"SELECT {quote_ident(version)} FROM main.{quote_ident(table)} WHERE {equals_clause(key)}",
            list(key.values()),
        ).fetchone()
        if row is None:
            return False, None
        return True, (int(row[0]) if row[0] is not None else None)

    def _fetch_current(
        self,
        conn: sqlite3.Connection,
        table: str,
        info: TableInfo,
        key: dict[str, Any],
    ) -> sqlite3.Row | None:
        extra = ""
        if info.rowid:
            extra = f"{quote_ident(info.rowid)} AS {quote_ident(info.rowid)}, "
        sql = f"SELECT {extra}* FROM main.{quote_ident(table)} WHERE {equals_clause(key)}"
        return conn.execute(sql, list(key.values())).fetchone()

    def _write(
        self,
        conn: sqlite3.Connection,
        actor: dict[str, Any],
        op: str,
        table: str,
        info: TableInfo,
        params: dict[str, Any],
        *,
        dry_run: bool,
    ) -> OpResult:
        primary = list(info.primary_key)
        conc = self.store.concurrency_of(table)
        mode = conc.get("mode", "none")
        version: str | None = conc.get("version_column")
        allowed = set(info.writable)
        if version is not None:
            allowed.discard(version)

        check_expected = False
        expected: Any = None
        key: dict[str, Any] = {}
        if op == "db.insert":
            values = _fields(params.get("values"), allowed)
            self._reject_manual_policy_columns(actor, table, info, values, on="insert", current=None)
            self._fill_defaults(table, values, on="insert", allowed=allowed)
            self._apply_auto_fill(table, values, actor, on="insert")
            if version is not None:
                values[version] = 1
            for col, value in list(values.items()):
                spec = self._column_specs(table).get(col)
                if spec:
                    self._validate_column_value(table, col, value, spec)
            sql = f"INSERT OR ABORT INTO {quote_ident(table)}"
            if values:
                columns = ", ".join(map(quote_ident, values))
                marks = ", ".join("?" for _ in values)
                sql += f" ({columns}) VALUES ({marks})"
            else:
                sql += " DEFAULT VALUES"
            args = list(values.values())
        else:
            key = _fields(params.get("key"), primary)
            if set(key) != set(primary) or None in key.values():
                raise WorldError("BAD_REQUEST", "key must contain the complete, non-null primary key")
            current = self._fetch_current(conn, table, info, key)
            if current is None:
                raise WorldError("NOT_FOUND", "No matching row")
            if op == "db.update":
                self._enforce_row_scope(
                    actor, table, key, current, scope_key="update_scope", bypass_key="update_bypass_roles"
                )
            else:
                self._enforce_row_scope(
                    actor, table, key, current, scope_key="delete_scope", bypass_key="delete_bypass_roles"
                )
            tk = format_target_key(table, key)
            where_fields = dict(key)
            if mode == "optimistic":
                assert version is not None
                check_expected = True
                expected = params.get("expected_rev")
                if type(expected) is not int or not (-(2**63) <= expected < 2**63):
                    _, actual_rev = self._lookup_actual_rev(conn, table, version, key)
                    raise WorldError(
                        "CONFLICT",
                        "An integer expected_rev is required",
                        details={
                            "table": table,
                            "key": key,
                            "target_key": tk,
                            "expected_rev": expected,
                            "actual_rev": actual_rev,
                        },
                    )
                where_fields[version] = expected
            else:
                if version is None:
                    if "expected_rev" in params:
                        raise WorldError("BAD_REQUEST", "This table does not declare a version column")
                elif "expected_rev" in params and params["expected_rev"] is not None:
                    check_expected = True
                    expected = params["expected_rev"]
                    if type(expected) is not int or not (-(2**63) <= expected < 2**63):
                        raise WorldError(
                            "VALIDATION_ERROR",
                            "expected_rev must be an integer",
                            details={"table": table, "key": key, "target_key": tk, "expected_rev": expected},
                        )
                    where_fields[version] = expected

            args = []
            if op == "db.update":
                values = _fields(params.get("values"), allowed.difference(primary))
                self._reject_manual_policy_columns(actor, table, info, values, on="update", current=current)
                self._apply_auto_fill(table, values, actor, on="update", current=current)
                if version is not None:
                    values.pop(version, None)
                if not values:
                    raise WorldError("BAD_REQUEST", "At least one writable field is required")
                for col, value in values.items():
                    spec = self._column_specs(table).get(col)
                    if spec:
                        self._validate_column_value(table, col, value, spec)
                set_parts = [f"{quote_ident(k)} = ?" for k in values]
                args.extend(values.values())
                if version is not None:
                    if check_expected:
                        if expected == 2**63 - 1:
                            raise WorldError(
                                "CONFLICT",
                                "Revision cannot be incremented",
                                details={"table": table, "key": key, "target_key": tk, "expected_rev": expected},
                            )
                        set_parts.append(f"{quote_ident(version)} = ?")
                        args.append(expected + 1)
                    else:
                        set_parts.append(f"{quote_ident(version)} = {quote_ident(version)} + 1")
                sql = f"UPDATE OR ABORT {quote_ident(table)} SET " + ", ".join(set_parts)
            else:
                sql = f"DELETE FROM {quote_ident(table)}"
            sql += " WHERE " + equals_clause(where_fields)
            args.extend(where_fields.values())

        returning = list(dict.fromkeys([*primary, *info.columns.keys()]))
        sql += " RETURNING " + ", ".join(map(quote_ident, returning))
        rows = conn.execute(sql, args).fetchall()
        if not rows:
            if op != "db.insert" and check_expected and version is not None:
                exists, actual_rev = self._lookup_actual_rev(conn, table, version, key)
                if mode == "optimistic" or exists:
                    raise WorldError(
                        "CONFLICT",
                        "The row or its revision has changed",
                        details={
                            "table": table,
                            "key": key,
                            "target_key": format_target_key(table, key),
                            "expected_rev": expected,
                            "actual_rev": actual_rev,
                        },
                    )
            raise WorldError("NOT_FOUND", "No matching row")
        if len(rows) != 1 or conn.total_changes != 1:
            raise WorldError("CONSTRAINT", "The operation must change exactly one row")
        pk_out = {col: _json_value(rows[0][col]) for col in primary}
        if None in pk_out.values():
            raise WorldError("CONSTRAINT", "The primary key must be non-null")
        target = format_target_key(table, pk_out)
        data: dict[str, Any] = {"key": pk_out}
        if op == "db.delete":
            data["deleted"] = True
        else:
            data["row"] = self._visible_write_row(actor, table, info, rows[0])
        if version is not None:
            data["rev"] = rows[0][version]
        if dry_run:
            data["dry_run"] = True
        return OpResult(data=data, mutated=not dry_run, target_keys=[target])
