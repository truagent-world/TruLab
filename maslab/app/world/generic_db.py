"""Declarative SQLite CRUD provider backed by ``SqliteStore``."""
from __future__ import annotations

import base64
import json
import math
import sqlite3
from typing import Any, Literal

from maslab.app.world.provider import OpResult, fit_world_response
from maslab.app.world.store import (
    SqliteStore,
    TableInfo,
    authorize_actor,
    equals_clause,
    format_target_key,
    is_sqlite_auth_error,
    quote_ident,
)
from maslab.protocol.errors import WorldError
from maslab.protocol.tool_protocol import LIMIT as TOOL_MESSAGE_LIMIT


MAX_READ_TARGET_KEYS = 100

_PARAMETERS: dict[str, dict[str, str]] = {
    "db.schema": {"table": "optional table; omit to see accessible schemas"},
    "db.query": {"table": "table name", "where": "optional equality filters", "limit": "1..1000 (default 100)"},
    "db.insert": {"table": "table name", "values": "column/value object"},
    "db.update": {
        "table": "table name",
        "key": "primary key object",
        "values": "column/value object",
        "expected_rev": "required for optimistic tables; optional when version_column is configured",
    },
    "db.delete": {
        "table": "table name",
        "key": "primary key object",
        "expected_rev": "required for optimistic tables; optional when version_column is configured",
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
    if not isinstance(values, dict) or any(k not in allowed_set for k in values):
        raise WorldError("BAD_REQUEST", "Expected an object containing permitted column names")
    return {k: _sql_value(v) for k, v in values.items()}


class GenericDbProvider:
    """Declarative SQLite ``db.*`` provider implementing the ``WorldProvider`` protocol."""

    name: str = "db"
    namespace: str | None = "db"
    concurrency: Literal["serialized", "concurrent"] = "serialized"
    read_only: bool = False

    def __init__(self, store: SqliteStore) -> None:
        self.store = store

    def initialize(self) -> None:
        # Store initialization is handled by WorldGateway before providers start.
        return None

    def close(self) -> None:
        return None

    def _operations(self, actor: dict[str, Any], name: str) -> list[str]:
        policy = self.store.tables_policy.get(name)
        if policy is None:
            return []
        read_sel = policy.get("read_by") or []
        write_sel = policy.get("write_by") or []
        if not read_sel and not write_sel:
            return []
        read = bool(read_sel) and authorize_actor(read_sel, actor, default_allow=False)
        write = bool(write_sel) and authorize_actor(write_sel, actor, default_allow=False)
        ops = ["db.schema", "db.query"] if read else []
        if write:
            ops.extend(("db.insert", "db.update", "db.delete"))
        return ops

    def prompt_summary(self, actor: dict[str, Any] | None = None) -> str:
        tables = [
            name
            for name, policy in self.store.tables_policy.items()
            if (policy.get("read_by") or policy.get("write_by"))
            and (actor is None or bool(self._operations(actor, name)))
        ]
        return "可用数据表: " + ", ".join(sorted(tables)) if tables else ""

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
            }
        )

    def _schema(self, conn: sqlite3.Connection, table: str) -> dict[str, Any]:
        info = self.store.table_info(conn, table)
        return {
            "table": table,
            "primary_key": list(info.primary_key),
            "columns": [{"name": col, "type": typ} for col, typ in info.columns.items()],
            "concurrency": self.store.concurrency_of(table),
        }

    def _make_authorizer(self, actor: dict[str, Any], table: str, full_op: str):
        def authorize(action: int, obj: str | None, column: str | None, database: str | None, origin: str | None) -> int:
            # SQLite may fire triggers or foreign-key checks across tables; block indirect mutations.
            if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
                if obj != table or origin is not None or full_op == "db.query":
                    return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_READ and obj != table:
                if obj is None or "db.query" not in self._operations(actor, obj):
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        return authorize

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
        if read_only_check and full_op in {"db.insert", "db.update", "db.delete"}:
            raise WorldError("FORBIDDEN", "只读世界检查不能修改数据库")
        if not isinstance(params, dict) or params.keys() - _PARAMETERS[full_op].keys():
            raise WorldError("BAD_REQUEST", "Unexpected database parameters")
        table = params.get("table")
        all_schemas = full_op == "db.schema" and "table" not in params
        if not all_schemas:
            if not isinstance(table, str) or not table:
                raise WorldError("BAD_REQUEST", "A table name is required")
            if full_op not in self._operations(actor, table):
                raise WorldError("FORBIDDEN", "Table or operation unavailable")

        try:
            if full_op in {"db.schema", "db.query"}:
                with self.store.read_tx() as conn:
                    if all_schemas:
                        schemas = {
                            name: self._schema(conn, name)
                            for name in self.store.tables_policy
                            if "db.schema" in self._operations(actor, name)
                        }
                        return OpResult(data=_fit_response({"tables": schemas}), mutated=False, target_keys=[])
                    assert isinstance(table, str)
                    if full_op == "db.schema":
                        return OpResult(data=_fit_response(self._schema(conn, table)), mutated=False, target_keys=[])
                    info = self.store.table_info(conn, table)
                    conn.set_authorizer(self._make_authorizer(actor, table, full_op))
                    return self._query(conn, table, info, params)

            assert isinstance(table, str)
            with self.store.write_tx() as conn:
                info = self.store.table_info(conn, table)
                conn.set_authorizer(self._make_authorizer(actor, table, full_op))
                res = self._write(conn, full_op, table, info, params)
                _fit_response(res.data)
                return res
        except sqlite3.IntegrityError as exc:
            raise WorldError("CONSTRAINT", "Database constraint rejected the change") from exc
        except sqlite3.Error as exc:
            if is_sqlite_auth_error(exc):
                raise WorldError("FORBIDDEN", "Indirect database operation is not authorized") from exc
            raise WorldError("DB_ERROR", "Database operation could not be completed") from exc

    def _query(self, conn: sqlite3.Connection, table: str, info: TableInfo, params: dict[str, Any]) -> OpResult:
        columns = list(info.columns)
        if info.rowid:
            columns.insert(0, info.rowid)
        filters = _fields(params.get("where", {}), columns)
        limit = params.get("limit", 100)
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise WorldError("BAD_REQUEST", "limit must be an integer between 1 and 1000")
        projection = ", ".join(map(quote_ident, columns))
        sql = f"SELECT {projection} FROM {quote_ident(table)}"
        if filters:
            sql += " WHERE " + equals_clause(filters)
        sql += " ORDER BY " + ", ".join(map(quote_ident, info.primary_key)) + " LIMIT ?"
        rows: list[dict[str, Any]] = []
        target_keys: list[str] = []
        size = 0
        for record in conn.execute(sql, [*filters.values(), limit]):
            row = {col: _json_value(record[col]) for col in columns}
            size += len(json.dumps(row, ensure_ascii=False).encode("utf-8")) + 2
            if size > TOOL_MESSAGE_LIMIT:
                raise WorldError("RESULT_TOO_LARGE", "Narrow the query or reduce its limit")
            rows.append(row)
            if len(target_keys) < MAX_READ_TARGET_KEYS and not any(row[col] is None for col in info.primary_key):
                pk_map = {col: row[col] for col in info.primary_key}
                target_keys.append(format_target_key(table, pk_map))
        data = _fit_response({"rows": rows, "matched": bool(rows)})
        return OpResult(data=data, mutated=False, target_keys=target_keys)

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

    def _write(
        self,
        conn: sqlite3.Connection,
        op: str,
        table: str,
        info: TableInfo,
        params: dict[str, Any],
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
        if op == "db.insert":
            values = _fields(params.get("values"), allowed)
            if version is not None:
                values[version] = 1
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
                if not values:
                    raise WorldError("BAD_REQUEST", "At least one writable field is required")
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

        returning = list(primary)
        if version is not None:
            returning.append(version)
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
        if version is not None:
            data["rev"] = rows[0][version]
        return OpResult(data=data, mutated=True, target_keys=[target])
