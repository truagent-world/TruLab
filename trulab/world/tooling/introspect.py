"""Offline SQLite schema introspection for L1 table-policy editors."""
from __future__ import annotations

from pathlib import Path
import sqlite3
from typing import Any

from trulab.world.store import _allow_all_authorizer, _seed_authorizer, quote_ident
from trulab.protocol.errors import RegistryError


_SQLITE_SUFFIXES = frozenset({".sqlite", ".db", ".sqlite3"})
_VERSION_NAMES = ("rev", "revision", "version")
_OWNER_NAMES = frozenset(
    {"owner", "author", "created_by", "proposer", "assignee", "reviewer", "updated_by"}
)


def _assert_regular_file(path: Path) -> None:
    """Reject non-files and symlinks, including parents planted above the file.

    Direct children of the filesystem root (``/var``, ``/tmp``, ``/etc`` on macOS)
    are OS aliases and are not treated as a user-controlled symlink.
    """
    absolute = path if path.is_absolute() else path.absolute()
    anchor = Path(absolute.anchor)
    cursor = absolute
    while True:
        if cursor.is_symlink() and cursor.parent != anchor:
            raise RegistryError(f"Database path must not contain symbolic links: {cursor}")
        parent = cursor.parent
        if parent == cursor:
            break
        cursor = parent
    if absolute.is_symlink() or not absolute.is_file():
        raise RegistryError(f"Database path must be a regular file: {path}")


def _is_text_type(declared: str) -> bool:
    upper = (declared or "").upper()
    return "CHAR" in upper or "CLOB" in upper or "TEXT" in upper


def _is_int_type(declared: str) -> bool:
    return "INT" in (declared or "").upper()


def _version_rank(name: str) -> tuple[Any, ...]:
    folded = name.casefold()
    if folded in _VERSION_NAMES:
        return (0, _VERSION_NAMES.index(folded), folded)
    for idx, token in enumerate(_VERSION_NAMES):
        if folded == token or folded.endswith("_" + token) or folded.startswith(token + "_"):
            return (1, idx, folded)
    return (2, 0, folded)


def _load_sql(path: Path) -> sqlite3.Connection:
    try:
        script = path.read_text(encoding="utf-8")
    except UnicodeError as exc:
        raise RegistryError(f"SQL seed file is not valid UTF-8: {path.name}") from exc
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.set_authorizer(_seed_authorizer)
        conn.executescript(script)
        if conn.in_transaction:
            raise RegistryError("SQL seed file left an uncommitted transaction")
        conn.set_authorizer(_allow_all_authorizer)
    except RegistryError:
        conn.close()
        raise
    except sqlite3.Error as exc:
        conn.close()
        raise RegistryError(f"Cannot load SQL seed file: {exc}") from exc
    return conn


def _load_sqlite(path: Path) -> sqlite3.Connection:
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error as exc:
        raise RegistryError(f"Cannot open database read-only: {exc}") from exc
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA trusted_schema = OFF")
        conn.execute("PRAGMA query_only = ON")
    except sqlite3.Error as exc:
        conn.close()
        raise RegistryError(f"Cannot prepare read-only database connection: {exc}") from exc
    return conn


def _enum_candidates(
    conn: sqlite3.Connection,
    table: str,
    columns: list[dict[str, Any]],
    row_count: int,
) -> dict[str, list[str]]:
    if row_count < 2:
        return {}
    found: dict[str, list[str]] = {}
    for column in columns:
        if column["is_pk"] or not column["writable"] or not _is_text_type(column["type"]):
            continue
        name = column["name"]
        quoted = quote_ident(name)
        try:
            rows = conn.execute(
                f"SELECT {quoted} AS v FROM main.{quote_ident(table)} WHERE {quoted} IS NOT NULL"
            ).fetchall()
        except sqlite3.Error:
            continue
        values: set[str] = set()
        ok = True
        for row in rows:
            value = row["v"]
            if not isinstance(value, str) or len(value) > 64:
                ok = False
                break
            values.add(value)
            if len(values) > 12:
                ok = False
                break
        if ok and 1 <= len(values) <= 12:
            found[name] = sorted(values)
    return found


def _inspect_table(conn: sqlite3.Connection, name: str) -> dict[str, Any]:
    info_rows = conn.execute(f"PRAGMA main.table_xinfo({quote_ident(name)})").fetchall()
    columns: list[dict[str, Any]] = []
    pk_parts: list[tuple[int, str]] = []
    for row in info_rows:
        if row["hidden"] == 1:
            continue
        col_name = row["name"]
        declared = row["type"] or ""
        is_pk = bool(row["pk"])
        item = {
            "name": col_name,
            "type": declared,
            "nullable": not bool(row["notnull"]),
            "default": row["dflt_value"],
            "is_pk": is_pk,
            "is_integer": _is_int_type(declared),
            "writable": row["hidden"] == 0,
        }
        columns.append(item)
        if is_pk:
            pk_parts.append((int(row["pk"]), col_name))
    pk_parts.sort()
    primary_key = [col for _order, col in pk_parts]
    visible_names = {col["name"].casefold() for col in columns}
    rowid: str | None = None
    if not primary_key:
        rowid = next((alias for alias in ("rowid", "_rowid_", "oid") if alias not in visible_names), None)
        if rowid is not None:
            primary_key = [rowid]
    foreign_keys = [
        {"from": row["from"], "table": row["table"], "to": row["to"]}
        for row in conn.execute(f"PRAGMA main.foreign_key_list({quote_ident(name)})").fetchall()
    ]
    row_count = int(
        conn.execute(f"SELECT COUNT(*) AS n FROM main.{quote_ident(name)}").fetchone()["n"]
    )
    version_columns = [
        col["name"]
        for col in columns
        if col["writable"] and not col["is_pk"] and col["is_integer"]
    ]
    version_columns.sort(key=_version_rank)
    owner_columns = sorted(
        col["name"]
        for col in columns
        if col["writable"] and not col["is_pk"] and _is_text_type(col["type"]) and col["name"].casefold() in _OWNER_NAMES
    )
    return {
        "name": name,
        "primary_key": primary_key,
        "rowid": rowid,
        "row_count": row_count,
        "columns": columns,
        "foreign_keys": foreign_keys,
        "suggested_version_columns": version_columns,
        "suggested_owner_columns": owner_columns,
        "enum_candidates": _enum_candidates(conn, name, columns, row_count),
    }


def inspect_database(path: Path) -> dict[str, Any]:
    """Introspect a ``.sql`` seed or a read-only SQLite file into an editor-facing schema."""
    path = Path(path)
    _assert_regular_file(path)
    suffix = path.suffix.lower()
    if suffix == ".sql":
        conn = _load_sql(path)
    elif suffix in _SQLITE_SUFFIXES:
        conn = _load_sqlite(path)
    else:
        raise RegistryError("Only .sql, .sqlite, .db, or .sqlite3 files are supported")
    try:
        listed = conn.execute("PRAGMA main.table_list").fetchall()
        tables = []
        for row in listed:
            name = row["name"]
            if row["type"] != "table" or not isinstance(name, str) or name.casefold().startswith("sqlite_"):
                continue
            tables.append(_inspect_table(conn, name))
        tables.sort(key=lambda item: item["name"])
    except RegistryError:
        raise
    except sqlite3.Error as exc:
        raise RegistryError(f"Cannot introspect database schema: {exc}") from exc
    finally:
        conn.close()
    return {"source": path.name, "engine": "sqlite", "tables": tables}
