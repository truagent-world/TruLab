"""Shared SQLite store, path security, RBAC matching, and concurrency guards."""
from __future__ import annotations

import base64
import contextvars
from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
import tempfile
from typing import Any, Callable, Iterable, Iterator

from maslab.protocol.errors import RegistryError, WorldError
from maslab.protocol.task_machine import actor_matches_selector


WORLD_DIR = "world"
MAX_WORLD_JSON_BYTES = 1024 * 1024
INVARIANT_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
STRICT_ALLOWED_IMPORTS = frozenset(
    {
        "__future__",
        "maslab.world_sdk",
        "maslab.protocol.errors",
        "typing",
        "dataclasses",
        "datetime",
        "decimal",
        "math",
        "statistics",
        "json",
        "re",
        "uuid",
        "hashlib",
        "collections",
        "itertools",
        "functools",
        "enum",
        "unicodedata",
    }
)
_DANGEROUS_SQL_FUNCTIONS = frozenset({"load_extension", "readfile", "writefile", "fts3_tokenizer", "edit"})
_READ_ONLY_WORLD_CALL: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "maslab_read_only_world_call", default=False
)


def world_import_allowed(module: str) -> bool:
    """True for an exact allow-listed module, or a non-maslab submodule of one."""
    if module in STRICT_ALLOWED_IMPORTS:
        return True
    top = module.split(".", 1)[0]
    if top == "maslab":
        return False
    return top in STRICT_ALLOWED_IMPORTS


def is_read_only_world_call() -> bool:
    """True while a ``@guard`` / ``@query`` (or read-only check) is executing."""
    return bool(_READ_ONLY_WORLD_CALL.get())


def set_read_only_world_call(value: bool) -> contextvars.Token:
    return _READ_ONLY_WORLD_CALL.set(bool(value))


def reset_read_only_world_call(token: contextvars.Token) -> None:
    _READ_ONLY_WORLD_CALL.reset(token)


@contextmanager
def read_only_world_call(enabled: bool) -> Iterator[None]:
    """Mark the current context as a read-only world call for the duration of the block."""
    token = set_read_only_world_call(enabled)
    try:
        yield
    finally:
        reset_read_only_world_call(token)
_RECURSIVE_ACTION = getattr(sqlite3, "SQLITE_RECURSIVE", 33)


def safe_world_rel(value: Any, label: str) -> PurePosixPath:
    """Validate a safe POSIX relative path strictly inside ``world/``."""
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


def check_under(path: Path, root: Path) -> None:
    """Verify ``path`` stays under ``root`` without following symlinks."""
    abs_root = root.absolute()
    resolved_root = abs_root.resolve()
    abs_path = path.absolute()
    if abs_root.is_symlink() or not (
        abs_path.is_relative_to(abs_root) or abs_path.is_relative_to(resolved_root)
    ):
        raise RegistryError("世界文件路径越出授权目录或使用符号链接")
    for part in [abs_path, *abs_path.parents]:
        if part == abs_root or part == resolved_root:
            break
        if part.is_symlink():
            raise RegistryError("世界文件路径不允许符号链接")
    if not abs_path.resolve().is_relative_to(resolved_root):
        raise RegistryError("世界文件路径越出授权目录")


def quote_ident(name: str) -> str:
    """Quote a SQLite identifier safely."""
    return '"' + name.replace('"', '""') + '"'


def equals_clause(fields: Iterable[str]) -> str:
    """Build a parameterized NULL-safe equality conjunction."""
    return " AND ".join(f"{quote_ident(k)} IS ?" for k in fields)


def format_target_key(table: str, key: dict[str, Any]) -> str:
    """Build canonical audit/tracker target key ``<table>:<compact-sorted-json>``."""
    return f"{table}:" + json.dumps(key, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def authorize_actor(selectors: list[str] | None, actor: dict[str, Any], *, default_allow: bool = False) -> bool:
    """Evaluate a role selector list against a controller-injected actor."""
    if actor.get("is_system"):
        return True
    if not selectors:
        return default_allow
    return any(actor_matches_selector(sel, actor=actor, task={}, is_member=True) for sel in selectors)


def _seed_authorizer(action: int, first: str | None, second: str | None, db_name: str | None, source: str | None) -> int:
    # Seed SQL can create and fill the private database, never attach external files or load extensions.
    if db_name == "temp" or action in (
        sqlite3.SQLITE_ATTACH,
        sqlite3.SQLITE_DETACH,
        sqlite3.SQLITE_CREATE_VTABLE,
        sqlite3.SQLITE_DROP_VTABLE,
    ):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_PRAGMA:
        pragma = (first or "").lower()
        if pragma == "foreign_keys" and (second or "on").lower() in {"1", "on", "true", "yes"}:
            return sqlite3.SQLITE_OK
        if pragma not in {"user_version", "application_id"}:
            return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION and (second or "").lower() in _DANGEROUS_SQL_FUNCTIONS:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _allow_all_authorizer(
    action: int, first: str | None, second: str | None, db_name: str | None, source: str | None
) -> int:
    """Restore unrestricted execution on a connection (avoids Python 3.9 set_authorizer(None) bug)."""
    return sqlite3.SQLITE_OK


def readonly_sql_authorizer(
    action: int, first: str | None, second: str | None, db_name: str | None, source: str | None
) -> int:
    """Authorize read-only SQLite statements (SELECT/WITH/json_each only; blocks DML/DDL/PRAGMA/sqlite_*)."""
    if db_name == "temp":
        return sqlite3.SQLITE_DENY
    if action not in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, _RECURSIVE_ACTION):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_READ and isinstance(first, str) and first.casefold().startswith("sqlite_"):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION and (second or "").lower() in _DANGEROUS_SQL_FUNCTIONS:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def make_write_sql_authorizer(allowed_write_tables: set[str] | frozenset[str] | None = None):
    """Build a write authorizer permitting only INSERT/UPDATE/DELETE (optional table whitelist) + SELECT."""
    allowed = frozenset(allowed_write_tables) if allowed_write_tables is not None else None

    def authorize(action: int, first: str | None, second: str | None, db_name: str | None, source: str | None) -> int:
        if db_name == "temp":
            return sqlite3.SQLITE_DENY
        if action not in (
            sqlite3.SQLITE_SELECT,
            sqlite3.SQLITE_READ,
            sqlite3.SQLITE_FUNCTION,
            _RECURSIVE_ACTION,
            sqlite3.SQLITE_INSERT,
            sqlite3.SQLITE_UPDATE,
            sqlite3.SQLITE_DELETE,
        ):
            return sqlite3.SQLITE_DENY
        if action in (sqlite3.SQLITE_READ, sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
            if isinstance(first, str) and first.casefold().startswith("sqlite_"):
                return sqlite3.SQLITE_DENY
        if allowed is not None and action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
            if first not in allowed:
                return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION and (second or "").lower() in _DANGEROUS_SQL_FUNCTIONS:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    return authorize


def is_sqlite_auth_error(exc: sqlite3.Error) -> bool:
    """Return True when ``exc`` indicates an authorizer denial across Python 3.9+."""
    auth_code = getattr(sqlite3, "SQLITE_AUTH", None)
    if auth_code is not None and getattr(exc, "sqlite_errorcode", None) == auth_code:
        return True
    msg = str(exc).lower()
    return "not authorized" in msg or "is prohibited" in msg


def scan_sql_statement(sql: Any, *, label: str) -> tuple[str, set[str]]:
    """Lex a single SQLite statement, rejecting multi-statement/positional SQL and returning ``:param`` names."""
    if not isinstance(sql, str) or not sql.strip():
        raise RegistryError(f"{label} 必须是非空 SQL 字符串")
    n = len(sql)
    i = 0
    semi_positions: list[int] = []
    tail_has_code = False
    params: set[str] = set()

    while i < n:
        ch = sql[i]
        # Skip whitespace
        if ch.isspace():
            i += 1
            continue
        # Line comment -- ... \n
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            nl = sql.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
            continue
        # Block comment /* ... */
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            end = sql.find("*/", i + 2)
            if end == -1:
                raise RegistryError(f"{label} 包含未闭合的 SQL 块注释")
            i = end + 2
            continue
        if semi_positions:
            tail_has_code = True
            break
        # Quoted string literal '...' or quoted identifier "..." / `...`
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            closed = False
            while i < n:
                if sql[i] == quote:
                    if i + 1 < n and sql[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                raise RegistryError(f"{label} 包含未闭合的 SQL 引号或标识符")
            continue
        # Bracket identifier [...]
        if ch == "[":
            end = sql.find("]", i + 1)
            if end == -1:
                raise RegistryError(f"{label} 包含未闭合的方括号标识符")
            i = end + 1
            continue
        if ch == ";":
            semi_positions.append(i)
            i += 1
            continue
        if ch == "?":
            raise RegistryError(f"{label} 不允许位置参数 ?，请使用命名参数 :name")
        if ch in ("@", "$"):
            raise RegistryError(f"{label} 请统一使用 :name 命名参数，不要使用 {ch}")
        if ch == ":":
            if i + 1 < n and sql[i + 1] == ":":
                i += 2
                continue
            if i + 1 < n and (sql[i + 1].isalpha() or sql[i + 1] == "_"):
                j = i + 2
                while j < n and (sql[j].isalnum() or sql[j] == "_"):
                    j += 1
                params.add(sql[i + 1 : j])
                i = j
                continue
            raise RegistryError(f"{label} 包含非法 ':' 参数写法")
        i += 1

    if tail_has_code or len(semi_positions) > 1:
        raise RegistryError(f"{label} 仅允许单条 SQL 语句")
    cleaned = sql
    if semi_positions:
        pos = semi_positions[0]
        cleaned = sql[:pos] + sql[pos + 1 :]
    cleaned = cleaned.strip()
    if not cleaned:
        raise RegistryError(f"{label} SQL 语句不能为空")
    return cleaned, params


def sql_row_to_json(row: sqlite3.Row) -> dict[str, Any]:
    """Convert a ``sqlite3.Row`` into a JSON-serializable dict (encoding BLOBs as ``$blob``)."""
    out: dict[str, Any] = {}
    for col in row.keys():
        val = row[col]
        if isinstance(val, bytes):
            out[col] = {"$blob": base64.b64encode(val).decode("ascii")}
        else:
            out[col] = val
    return out


def load_world_json(raw: Any, template: Path, *, label: str, expected_type: type) -> Any:
    """Load an inline JSON value or a bounded ``world/*.json`` reference inside ``template``."""
    if isinstance(raw, expected_type):
        return deepcopy(raw)
    if isinstance(raw, str):
        rel = safe_world_rel(raw, label)
        if rel.suffix.lower() != ".json":
            raise RegistryError(f"{label} 需要 .json 文件: {raw}")
        path = template / rel
        check_under(path, template / WORLD_DIR)
        if not path.exists():
            raise RegistryError(f"{label} 文件不存在: {raw}")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise RegistryError(f"{label} 必须是普通文件: {raw}")
        with path.open("rb") as reader:
            data = reader.read(MAX_WORLD_JSON_BYTES + 1)
        if len(data) > MAX_WORLD_JSON_BYTES:
            raise RegistryError(f"{label} JSON 文件不能超过 1 MiB: {raw}")
        try:
            loaded = json.loads(data.decode("utf-8"))
        except (UnicodeError, ValueError) as exc:
            raise RegistryError(f"{label} 不是有效 UTF-8 JSON ({raw}): {exc}") from exc
        if not isinstance(loaded, expected_type):
            raise RegistryError(f"{label} 内容类型不合法: 期望 {expected_type.__name__}")
        return loaded
    raise RegistryError(f"{label} 必须是 {expected_type.__name__} 或 world/*.json 相对路径")


def validate_invariants_config(raw: Any, template: Path) -> list[dict[str, Any]]:
    """Validate inline or external ``world.database.invariants`` declarations."""
    if raw is None:
        return []
    loaded = load_world_json(raw, template, label="world.database.invariants", expected_type=list)
    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(loaded):
        label = f"world.database.invariants[{idx}]"
        if not isinstance(item, dict) or set(item) - {"id", "assert_sql", "error_code", "message"}:
            raise RegistryError(f"{label} 字段不合法")
        inv_id = item.get("id")
        if not isinstance(inv_id, str) or not INVARIANT_ID_RE.fullmatch(inv_id) or inv_id in seen:
            raise RegistryError(f"{label}.id 不合法或重复: {inv_id!r}")
        seen.add(inv_id)
        cleaned_sql, used_params = scan_sql_statement(item.get("assert_sql"), label=f"{label}.assert_sql")
        if used_params:
            raise RegistryError(f"{label}.assert_sql 不能引用参数占位符: {sorted(used_params)}")
        err_code = item.get("error_code", "INVARIANT_VIOLATION")
        if not isinstance(err_code, str) or not err_code.strip():
            raise RegistryError(f"{label}.error_code 必须是非空字符串")
        msg = item.get("message")
        if not isinstance(msg, str) or not msg.strip():
            raise RegistryError(f"{label}.message 必须是非空字符串")
        normalized.append(
            {
                "id": inv_id,
                "assert_sql": cleaned_sql,
                "error_code": err_code.strip(),
                "message": msg.strip(),
            }
        )
    return normalized


def _explain_readonly(conn: sqlite3.Connection, sql: str, label: str) -> None:
    """Run ``EXPLAIN`` on one read-only statement under ``readonly_sql_authorizer``."""
    _cleaned, used = scan_sql_statement(sql, label=label)
    bindings = {name: None for name in used}
    conn.set_authorizer(readonly_sql_authorizer)
    try:
        conn.execute(f"EXPLAIN {sql}", bindings).fetchall()
    except sqlite3.Error as exc:
        raise RegistryError(f"{label} SQL 静态检查失败: {exc}") from exc
    finally:
        conn.set_authorizer(_allow_all_authorizer)


@contextmanager
def offline_schema_connection(database: dict[str, Any], template: Path) -> Iterator[sqlite3.Connection]:
    """Open a seed script in memory, or a template database read-only, for offline checks."""
    if database.get("seed_sql"):
        seed_path = template / safe_world_rel(database["seed_sql"], "world.database.seed_sql")
        script = seed_path.read_text(encoding="utf-8")
        conn = sqlite3.connect(":memory:", isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.set_authorizer(_seed_authorizer)
            try:
                conn.executescript(script)
            except sqlite3.Error as exc:
                raise RegistryError(f"无法使用 seed_sql 校验声明式操作: {exc}") from exc
            if conn.in_transaction:
                raise RegistryError("world.database.seed_sql 存在未提交事务")
            conn.set_authorizer(_allow_all_authorizer)
            yield conn
        finally:
            conn.close()
        return
    db_path = (template / safe_world_rel(database["db"], "world.database.db")).resolve()
    try:
        conn = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error as exc:
        raise RegistryError(f"无法以只读方式打开数据库进行校验: {exc}") from exc
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA trusted_schema = OFF")
        conn.execute("PRAGMA query_only = ON")
        yield conn
    finally:
        conn.close()


def verify_invariants_against_db(database: dict[str, Any], template: Path) -> None:
    """Offline ``EXPLAIN`` check of declared SQL invariants against the template schema."""
    invariants = list(database.get("invariants") or [])
    if not invariants:
        return
    with offline_schema_connection(database, template) as conn:
        for inv in invariants:
            _explain_readonly(conn, inv["assert_sql"], f"world.database.invariants.{inv['id']}")


@dataclass(frozen=True)
class TableInfo:
    """Inspected SQLite table metadata."""

    name: str
    columns: dict[str, str]
    writable: frozenset[str]
    primary_key: tuple[str, ...]
    rowid: str | None


class SqliteStore:
    """Controller-owned SQLite store with permission checks, transactions, and concurrency policy."""

    def __init__(self, run_dir: Path, database: dict[str, Any]) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.world_dir = self.run_dir / WORLD_DIR
        self.database = dict(database)
        self.tables_policy: dict[str, dict[str, Any]] = {
            name: dict(policy) for name, policy in (database.get("tables") or {}).items()
        }
        self.invariants: list[dict[str, Any]] = [
            dict(inv) for inv in (database.get("invariants") or [])
        ]
        self._py_invariants: list[dict[str, Any]] = []
        self.seed: Path | None = None
        if database.get("seed_sql"):
            self.seed = self.run_dir / safe_world_rel(database["seed_sql"], "database.seed_sql")
            # Package validation rejects dotfiles, so templates cannot collide with the seeded DB file.
            self.path = self.world_dir / ".generic.sqlite"
        else:
            self.path = self.run_dir / safe_world_rel(database["db"], "database.db")

    def concurrency_of(self, table: str) -> dict[str, Any]:
        """Return declared concurrency policy for ``table`` (defaults to mode='none')."""
        policy = self.tables_policy.get(table) or {}
        conc = policy.get("concurrency")
        if isinstance(conc, dict):
            return dict(conc)
        return {"mode": "none"}

    def _private_file(self, path: Path) -> None:
        if path.resolve() != path or not path.is_relative_to(self.world_dir):
            raise RegistryError("Database paths must remain inside the private world directory")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RegistryError("Expected a regular world file with no other hard links: " + path.name)

    def _open(self, path: Path, *, read_only: bool = False) -> sqlite3.Connection:
        self._private_file(path)
        if stat.S_IMODE(self.world_dir.stat().st_mode) != 0o700 or stat.S_IMODE(path.stat().st_mode) != 0o600:
            raise RegistryError("A SQLite world requires a 0700 directory and a 0600 database")
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = path.with_name(path.name + suffix)
            if os.path.lexists(sidecar):
                self._private_file(sidecar)
        if is_read_only_world_call():
            read_only = True
        mode = "ro" if read_only else "rw"
        conn = sqlite3.connect(
            path.as_uri() + f"?mode={mode}",
            uri=True,
            timeout=10.0,
            isolation_level=None,
        )
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA trusted_schema = OFF")
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA temp_store = MEMORY")
            if read_only:
                conn.execute("PRAGMA query_only = ON")
            if is_read_only_world_call():
                conn.set_authorizer(readonly_sql_authorizer)
        except BaseException:
            conn.close()
            raise
        return conn

    def table_info(self, conn: sqlite3.Connection, name: str) -> TableInfo:
        """Inspect ordinary table columns, writable set, primary key, and declared version column."""
        matches = conn.execute(f"PRAGMA main.table_list({quote_ident(name)})").fetchall()
        if name.casefold().startswith("sqlite_") or not any(
            row["name"] == name and row["type"] == "table" for row in matches
        ):
            raise RegistryError("Expected a declared ordinary SQLite table: " + name)
        rows = conn.execute(f"PRAGMA main.table_xinfo({quote_ident(name)})").fetchall()
        columns = {r["name"]: r["type"] for r in rows if r["hidden"] != 1}
        writable = frozenset(r["name"] for r in rows if r["hidden"] == 0)
        pk = [r["name"] for r in sorted(rows, key=lambda r: r["pk"]) if r["pk"]]
        rowid: str | None = None
        if not pk:
            folded = {c.casefold() for c in columns}
            rowid = next((c for c in ("rowid", "_rowid_", "oid") if c not in folded), None)
            if rowid is None:
                raise RegistryError("Table has no accessible row key: " + name)
            pk = [rowid]
        ver_col = self.concurrency_of(name).get("version_column")
        if ver_col is not None and (
            ver_col not in writable or ver_col in pk or "INT" not in columns[ver_col].upper()
        ):
            raise RegistryError("version_column must be a writable non-key integer column: " + name)
        return TableInfo(
            name=name,
            columns=columns,
            writable=writable,
            primary_key=tuple(pk),
            rowid=rowid,
        )

    def _validate_tables(self, conn: sqlite3.Connection) -> None:
        for name in self.tables_policy:
            self.table_info(conn, name)
            ver_col = self.concurrency_of(name).get("version_column")
            if ver_col:
                bad = conn.execute(
                    f"SELECT 1 FROM main.{quote_ident(name)} WHERE typeof({quote_ident(ver_col)}) != 'integer' LIMIT 1"
                ).fetchone()
                if bad:
                    raise RegistryError("Existing revision values must be integers: " + name)

    def initialize(self) -> None:
        """Initialize or validate the private SQLite database under an exclusive world directory lock."""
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
                    with closing(self._open(self.path, read_only=False)) as conn:
                        self._validate_tables(conn)
            finally:
                os.close(fd)
        except (OSError, UnicodeError, sqlite3.Error) as exc:
            raise RegistryError(f"Cannot initialize SQLite world: {exc}") from exc

    def _initialize_from_seed(self) -> None:
        assert self.seed is not None
        self._private_file(self.seed)
        script = self.seed.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory(prefix=".db-init-", dir=self.world_dir) as tmp:
            candidate = Path(tmp) / "database.sqlite"
            candidate.touch(mode=0o600)
            with closing(self._open(candidate, read_only=False)) as conn:
                conn.set_authorizer(_seed_authorizer)
                conn.executescript(script)
                if conn.in_transaction:
                    raise RegistryError("seed_sql left an uncommitted transaction")
            # Reopen on a fresh connection because Python 3.9's set_authorizer(None)
            # does not reliably restore authorization state on an open handle.
            with closing(self._open(candidate, read_only=False)) as conn:
                self._validate_tables(conn)
            os.replace(candidate, self.path)

    @contextmanager
    def read_tx(self) -> Iterator[sqlite3.Connection]:
        """Yield a read-only SQLite connection (``mode=ro`` + ``query_only = ON``)."""
        conn = self._open(self.path, read_only=True)
        try:
            yield conn
        finally:
            conn.close()

    def register_invariant(
        self,
        inv_id: str,
        fn: Callable[[sqlite3.Connection], bool],
        *,
        message: str,
        error_code: str = "INVARIANT_VIOLATION",
    ) -> None:
        """Register or replace a Python invariant checked inside every ``write_tx`` commit."""
        if not isinstance(inv_id, str) or not INVARIANT_ID_RE.fullmatch(inv_id):
            raise RegistryError(f"Python invariant id 不合法: {inv_id!r}")
        if not callable(fn):
            raise RegistryError(f"Python invariant {inv_id} 必须是可调用对象")
        if not isinstance(message, str) or not message.strip():
            raise RegistryError(f"Python invariant {inv_id} 必须提供非空 message")
        if not isinstance(error_code, str) or not error_code.strip():
            raise RegistryError(f"Python invariant {inv_id} 的 error_code 必须是非空字符串")
        entry = {
            "id": inv_id,
            "fn": fn,
            "message": message.strip(),
            "error_code": error_code.strip(),
        }
        self._py_invariants = [item for item in self._py_invariants if item["id"] != inv_id]
        self._py_invariants.append(entry)

    def check_invariants(self, conn: sqlite3.Connection) -> None:
        """Evaluate SQL and Python invariants against the uncommitted transaction."""
        if not self.invariants and not self._py_invariants:
            return
        conn.set_authorizer(readonly_sql_authorizer)
        try:
            for inv in self.invariants:
                row = conn.execute(inv["assert_sql"]).fetchone()
                if row is None or len(row) < 1 or not bool(row[0]):
                    raise WorldError(
                        inv.get("error_code") or "INVARIANT_VIOLATION",
                        inv["message"],
                        details={"invariant_id": inv["id"]},
                    )
            for inv in self._py_invariants:
                try:
                    ok = inv["fn"](conn)
                except WorldError:
                    raise
                except Exception as exc:
                    raise WorldError(
                        inv["error_code"],
                        inv["message"],
                        details={"invariant_id": inv["id"], "error": str(exc)},
                    ) from exc
                if not bool(ok):
                    raise WorldError(
                        inv["error_code"],
                        inv["message"],
                        details={"invariant_id": inv["id"]},
                    )
        finally:
            conn.set_authorizer(_allow_all_authorizer)

    @contextmanager
    def write_tx(
        self,
        *,
        dry_run: bool = False,
        before_commit: Callable[[sqlite3.Connection], None] | None = None,
        check_invariants: bool = True,
    ) -> Iterator[sqlite3.Connection]:
        """Yield a write transaction (``BEGIN IMMEDIATE``) with invariants and commit/rollback."""
        if is_read_only_world_call():
            raise WorldError(
                "FORBIDDEN",
                "只读操作不能开启写事务",
                details={"reason": "read_only_violation"},
            )
        conn = self._open(self.path, read_only=False)
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            if before_commit is not None:
                before_commit(conn)
            if check_invariants and (self.invariants or self._py_invariants):
                self.check_invariants(conn)
            if conn.in_transaction:
                conn.set_authorizer(_allow_all_authorizer)
                conn.execute("ROLLBACK" if dry_run else "COMMIT")
        except BaseException:
            if conn.in_transaction:
                try:
                    conn.set_authorizer(_allow_all_authorizer)
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            raise
        finally:
            conn.close()

    def guard_write(
        self,
        conn: sqlite3.Connection,
        table: str,
        key: dict[str, Any],
        expected_rev: Any = None,
        *,
        target_key: str | None = None,
    ) -> tuple[sqlite3.Row, int | None]:
        """Fetch target row inside ``write_tx`` and enforce per-table concurrency policy."""
        if not key or any(v is None for v in key.values()):
            raise WorldError("BAD_REQUEST", "key must contain the complete, non-null primary key")
        tk = target_key or format_target_key(table, key)
        sql = f"SELECT * FROM main.{quote_ident(table)} WHERE {equals_clause(key.keys())}"
        row = conn.execute(sql, list(key.values())).fetchone()
        if row is None:
            raise WorldError("NOT_FOUND", f"No matching row in {table}: {tk}", details={"table": table, "key": key, "target_key": tk})

        policy = self.concurrency_of(table)
        mode = policy.get("mode", "none")
        ver_col = policy.get("version_column")
        current_rev: int | None = None
        if ver_col is not None and row[ver_col] is not None:
            current_rev = int(row[ver_col])

        if mode == "optimistic":
            if type(expected_rev) is not int or not (-(2**63) <= expected_rev < 2**63):
                raise WorldError(
                    "CONFLICT",
                    "An integer expected_rev is required",
                    details={
                        "table": table,
                        "key": key,
                        "target_key": tk,
                        "expected_rev": expected_rev,
                        "current_rev": current_rev,
                    },
                )
            if current_rev is None or expected_rev != current_rev:
                raise WorldError(
                    "CONFLICT",
                    f"Version conflict on {tk}: expected {expected_rev}, actual {current_rev}",
                    details={
                        "table": table,
                        "key": key,
                        "target_key": tk,
                        "expected_rev": expected_rev,
                        "current_rev": current_rev,
                    },
                )
            if current_rev >= 2**63 - 1:
                raise WorldError(
                    "CONFLICT",
                    "Revision cannot be incremented",
                    details={
                        "table": table,
                        "key": key,
                        "target_key": tk,
                        "expected_rev": expected_rev,
                        "current_rev": current_rev,
                    },
                )
            return row, current_rev + 1

        if expected_rev is not None:
            if ver_col is None:
                raise WorldError("BAD_REQUEST", "This table does not declare a version column")
            if type(expected_rev) is not int or not (-(2**63) <= expected_rev < 2**63):
                raise WorldError("VALIDATION_ERROR", "expected_rev must be an integer")
            if current_rev is None or expected_rev != current_rev:
                raise WorldError(
                    "CONFLICT",
                    f"Version conflict on {tk}: expected {expected_rev}, actual {current_rev}",
                    details={
                        "table": table,
                        "key": key,
                        "target_key": tk,
                        "expected_rev": expected_rev,
                        "current_rev": current_rev,
                    },
                )
        next_rev = (current_rev + 1) if (current_rev is not None and current_rev < 2**63 - 1) else None
        return row, next_rev
