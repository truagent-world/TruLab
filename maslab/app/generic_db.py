"""SQLite world with declaratively authorized tables."""

import base64
from contextlib import closing
import fcntl
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
import tempfile

from maslab.app.registry import RegistryError
from maslab.app.task_machine import actor_matches_selector
from maslab.app.world_mounts import WorldError
from maslab.runtime.tools import LIMIT as TOOL_MESSAGE_LIMIT


_PARAMETERS = {
    "db.schema": {"table": "optional table; omit to see accessible schemas"},
    "db.query": {"table": "table name", "where": "optional equality filters", "limit": "1..1000 (default 100)"},
    "db.insert": {"table": "table name", "values": "column/value object"},
    "db.update": {"table": "table name", "key": "primary key object", "values": "column/value object",
                  "expected_rev": "required for versioned tables"},
    "db.delete": {"table": "table name", "key": "primary key object", "expected_rev": "required for versioned tables"},
}


def _quote(name):
    return '"' + name.replace('"', '""') + '"'


def _equals(fields):
    return " AND ".join(f"{_quote(k)} IS ?" for k in fields)


def _read_audit():
    return {"mutated": False, "target_keys": []}


def _fit_response(result):
    # Match the public tools.sock JSON envelope; mutations are checked before commit.
    body = {k: v for k, v in result.items() if k != "_audit"}
    message = json.dumps({"ok": True, "result": body}, ensure_ascii=False).encode("utf-8")
    if len(message) + 1 > TOOL_MESSAGE_LIMIT:
        raise WorldError("RESULT_TOO_LARGE", "Result exceeds the tool reply limit")
    return result


def _json_value(value):
    if isinstance(value, bytes):
        return {"$blob": base64.b64encode(value).decode("ascii")}
    return value


def _sql_value(value):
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


def _fields(values, allowed):
    if not isinstance(values, dict) or any(k not in allowed for k in values):
        raise WorldError("BAD_REQUEST", "Expected an object containing permitted column names")
    return {k: _sql_value(v) for k, v in values.items()}


def _seed_authorizer(action, first, second, db_name, source):
    # Seed SQL can create and fill the private database, never open other files.
    if db_name == "temp" or action in (
        sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH,
        sqlite3.SQLITE_CREATE_VTABLE, sqlite3.SQLITE_DROP_VTABLE,
    ):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_PRAGMA:
        pragma = (first or "").lower()
        if pragma == "foreign_keys" and (second or "on").lower() in {"1", "on", "true", "yes"}:
            return sqlite3.SQLITE_OK
        if pragma not in {"user_version", "application_id"}:
            return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION and (second or "").lower() in {
        "load_extension", "readfile", "writefile", "fts3_tokenizer", "edit",
    }:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


class GenericSqliteHandler:
    def __init__(self, run_dir: Path, database: dict):
        from maslab.app.world_tools import _safe_world_rel

        root = Path(run_dir).resolve()
        self.database = database
        self.world_dir = root / "world"
        self.seed = None
        if database.get("seed_sql"):
            self.seed = root / _safe_world_rel(database["seed_sql"], "database.seed_sql")
            # Package validation rejects dotfiles, so templates cannot supply the live output.
            self.path = self.world_dir / ".generic.sqlite"
        else:
            self.path = root / _safe_world_rel(database["db"], "database.db")

    def _private_file(self, path: Path):
        if path.resolve() != path or not path.is_relative_to(self.world_dir):
            raise RegistryError("Database paths must remain inside the private world directory")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RegistryError("Expected a regular world file with no other hard links: " + path.name)

    def _open(self, path: Path):
        self._private_file(path)
        if stat.S_IMODE(self.world_dir.stat().st_mode) != 0o700 or stat.S_IMODE(path.stat().st_mode) != 0o600:
            raise RegistryError("A SQLite world requires a 0700 directory and a 0600 database")
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = path.with_name(path.name + suffix)
            if os.path.lexists(sidecar):
                self._private_file(sidecar)
        conn = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA trusted_schema = OFF")
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA temp_store = MEMORY")
        except BaseException:
            conn.close()
            raise
        return conn

    def _connect(self):
        return self._open(self.path)

    def _table_info(self, conn, name):
        matches = conn.execute(f"PRAGMA main.table_list({_quote(name)})").fetchall()
        if name.casefold().startswith("sqlite_") or not any(
            row["name"] == name and row["type"] == "table" for row in matches
        ):
            raise RegistryError("Expected a declared ordinary SQLite table: " + name)
        rows = conn.execute(f"PRAGMA main.table_xinfo({_quote(name)})").fetchall()
        columns = {r["name"]: r["type"] for r in rows if r["hidden"] != 1}
        writable = {r["name"] for r in rows if r["hidden"] == 0}
        pk = [r["name"] for r in sorted(rows, key=lambda r: r["pk"]) if r["pk"]]
        rowid = None
        if not pk:
            folded = {c.casefold() for c in columns}
            rowid = next((c for c in ("rowid", "_rowid_", "oid") if c not in folded), None)
            if rowid is None:
                raise RegistryError("Table has no accessible row key: " + name)
            pk = [rowid]
        revision = self.database["tables"][name].get("version_column")
        if revision is not None and (
            revision not in writable or revision in pk or "INT" not in columns[revision].upper()
        ):
            raise RegistryError("version_column must be a writable non-key integer column: " + name)
        return {"columns": columns, "writable": writable, "primary_key": pk, "rowid": rowid}

    def _validate_tables(self, conn):
        for name, policy in self.database["tables"].items():
            self._table_info(conn, name)
            revision = policy.get("version_column")
            if revision:
                bad = conn.execute(
                    f"SELECT 1 FROM main.{_quote(name)} WHERE typeof({_quote(revision)}) != 'integer' LIMIT 1"
                ).fetchone()
                if bad:
                    raise RegistryError("Existing revision values must be integers: " + name)

    def on_initialize(self):
        if self.world_dir.is_symlink():
            raise RegistryError("Run world directory cannot be a symbolic link")
        self.world_dir.mkdir(mode=0o700, exist_ok=True)
        try:
            fd = os.open(self.world_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fchmod(fd, 0o700)
                fcntl.flock(fd, fcntl.LOCK_EX)
                if self.seed is not None and not os.path.lexists(self.path):
                    self._initialize_from_seed()
                else:
                    self._private_file(self.path)
                    self.path.chmod(0o600)
                    with closing(self._connect()) as conn:
                        self._validate_tables(conn)
            finally:
                os.close(fd)
        except (OSError, UnicodeError, sqlite3.Error) as exc:
            raise RegistryError(f"Cannot initialize SQLite world: {exc}") from exc

    def _initialize_from_seed(self):
        self._private_file(self.seed)
        script = self.seed.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory(prefix=".db-init-", dir=self.world_dir) as tmp:
            candidate = Path(tmp) / "database.sqlite"
            candidate.touch(mode=0o600)
            with closing(self._open(candidate)) as conn:
                conn.set_authorizer(_seed_authorizer)
                conn.executescript(script)
                conn.set_authorizer(None)
                if conn.in_transaction:
                    raise RegistryError("seed_sql left an uncommitted transaction")
                self._validate_tables(conn)
            # The world directory lock covers the existence check and publication.
            os.replace(candidate, self.path)

    def _operations(self, actor, name):
        policy = self.database["tables"].get(name)
        if policy is None:
            return []
        def granted(selectors):
            return actor.get("is_system") or any(
                actor_matches_selector(selector, actor=actor) for selector in selectors
            )

        read = granted(policy["read_by"])
        write = granted(policy["write_by"])
        ops = ["db.schema", "db.query"] if read else []
        if write:
            ops.extend(("db.insert", "db.update", "db.delete"))
        return ops

    def prompt_summary(self, actor=None):
        # The controller supplies the same actor used for tool permissions when building a prompt.
        tables = [name for name in self.database["tables"] if actor is None or self._operations(actor, name)]
        return "可用数据表: " + ", ".join(sorted(tables)) if tables else ""

    def help(self, actor):
        tables = {}
        for name in self.database["tables"]:
            ops = self._operations(actor, name)
            if ops:
                tables[name] = ops
        visible = sorted({op for ops in tables.values() for op in ops})
        return _fit_response({"tables": tables, "ops": visible,
                              "parameters": {op: _PARAMETERS[op] for op in visible}})

    def _schema(self, conn, table):
        info = self._table_info(conn, table)
        return {"table": table, "primary_key": info["primary_key"],
                "columns": [{"name": col, "type": typ} for col, typ in info["columns"].items()],
                "version_column": self.database["tables"][table].get("version_column")}

    def dispatch(self, actor, op, params):
        if op not in _PARAMETERS:
            raise WorldError("UNKNOWN_OP", f"Unknown database operation: {op}")
        if not isinstance(params, dict) or params.keys() - _PARAMETERS[op].keys():
            raise WorldError("BAD_REQUEST", "Unexpected database parameters")
        table = params.get("table")
        all_schemas = op == "db.schema" and "table" not in params
        if not all_schemas:
            if not isinstance(table, str) or not table:
                raise WorldError("BAD_REQUEST", "A table name is required")
            if op not in self._operations(actor, table):
                raise WorldError("FORBIDDEN", "Table or operation unavailable")
        try:
            with closing(self._connect()) as conn, conn:
                if all_schemas:
                    schemas = {name: self._schema(conn, name) for name in self.database["tables"]
                               if "db.schema" in self._operations(actor, name)}
                    return _fit_response({"tables": schemas, "_audit": _read_audit()})
                if op == "db.schema":
                    return _fit_response({**self._schema(conn, table), "_audit": _read_audit()})
                if op != "db.query":
                    conn.execute("BEGIN IMMEDIATE")
                info = self._table_info(conn, table)
                # SQLite may access other tables through triggers or foreign keys.
                # Only an explicit row mutation may be attributed to this tool call.
                def authorize(action, obj, column, database, origin):
                    if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
                        if obj != table or origin is not None or op == "db.query":
                            return sqlite3.SQLITE_DENY
                    if action == sqlite3.SQLITE_READ and obj != table:
                        if "db.query" not in self._operations(actor, obj):
                            return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK

                conn.set_authorizer(authorize)
                if op == "db.query":
                    return self._query(conn, table, info, params)
                return _fit_response(self._write(conn, op, table, info, params))
        except sqlite3.IntegrityError as exc:
            raise WorldError("CONSTRAINT", "Database constraint rejected the change") from exc
        except sqlite3.Error as exc:
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_AUTH:
                raise WorldError("FORBIDDEN", "Indirect database operation is not authorized") from exc
            raise WorldError("DB_ERROR", "Database operation could not be completed") from exc

    def _query(self, conn, table, info, params):
        columns = list(info["columns"])
        if info["rowid"]:
            columns.insert(0, info["rowid"])
        filters = _fields(params.get("where", {}), columns)
        limit = params.get("limit", 100)
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise WorldError("BAD_REQUEST", "limit must be an integer between 1 and 1000")
        projection = ", ".join(map(_quote, columns))
        sql = f"SELECT {projection} FROM {_quote(table)}"
        if filters:
            sql += " WHERE " + _equals(filters)
        sql += " ORDER BY " + ", ".join(map(_quote, info["primary_key"])) + " LIMIT ?"
        rows = []
        size = 0
        for record in conn.execute(sql, [*filters.values(), limit]):
            row = {col: _json_value(record[col]) for col in columns}
            size += len(json.dumps(row, ensure_ascii=False).encode("utf-8")) + 2
            if size > TOOL_MESSAGE_LIMIT:
                raise WorldError("RESULT_TOO_LARGE", "Narrow the query or reduce its limit")
            rows.append(row)
        return _fit_response({"rows": rows, "matched": bool(rows), "_audit": _read_audit()})

    def _write(self, conn, op, table, info, params):
        primary = info["primary_key"]
        version = self.database["tables"][table].get("version_column")
        allowed = set(info["writable"])
        allowed.discard(version)
        if op == "db.insert":
            values = _fields(params.get("values"), allowed)
            if version is not None:
                values[version] = 1
            sql = f"INSERT OR ABORT INTO {_quote(table)}"
            if values:
                columns = ", ".join(map(_quote, values))
                marks = ", ".join("?" for _ in values)
                sql += f" ({columns}) VALUES ({marks})"
            else:
                sql += " DEFAULT VALUES"
            args = list(values.values())
        else:
            key = _fields(params.get("key"), primary)
            if set(key) != set(primary) or None in key.values():
                raise WorldError("BAD_REQUEST", "key must contain the complete, non-null primary key")
            if version is not None:
                expected = params.get("expected_rev")
                if type(expected) is not int or not -(2**63) <= expected < 2**63:
                    raise WorldError("VERSION_CONFLICT", "An integer expected_rev is required")
                key[version] = expected
            elif "expected_rev" in params:
                raise WorldError("BAD_REQUEST", "This table does not declare a version column")
            args = []
            if op == "db.update":
                values = _fields(params.get("values"), allowed.difference(primary))
                if not values:
                    raise WorldError("BAD_REQUEST", "At least one writable field is required")
                if version is not None:
                    if expected == 2**63 - 1:
                        raise WorldError("VERSION_CONFLICT", "Revision cannot be incremented")
                    values[version] = expected + 1
                sql = f"UPDATE OR ABORT {_quote(table)} SET " + ", ".join(f"{_quote(k)} = ?" for k in values)
                args.extend(values.values())
            else:
                sql = f"DELETE FROM {_quote(table)}"
            sql += " WHERE " + _equals(key)
            args.extend(key.values())
        returning = list(primary)
        if version is not None:
            returning.append(version)
        sql += " RETURNING " + ", ".join(map(_quote, returning))
        rows = conn.execute(sql, args).fetchall()
        if not rows:
            if version is not None and op != "db.insert":
                raise WorldError("VERSION_CONFLICT", "The row or its revision has changed")
            raise WorldError("NOT_FOUND", "No matching row")
        if len(rows) != 1 or conn.total_changes != 1:
            raise WorldError("CONSTRAINT", "The operation must change exactly one row")
        key = {col: _json_value(rows[0][col]) for col in primary}
        if None in key.values():
            raise WorldError("CONSTRAINT", "The primary key must be non-null")
        target = table + ":" + json.dumps(key, ensure_ascii=False, separators=(",", ":"))
        result = {"key": key, "_audit": {"mutated": True, "target_keys": [target]}}
        if version is not None:
            result["rev"] = rows[0][version]
        return result
