"""Open Library writable SQLite world handler for Context-server.

Enforces:
- Single source of truth in controller-owned ``runs/<Run>/world/openlibrary.sqlite``
- Read-only SQL queries via ``mode=ro`` + ``PRAGMA query_only = ON``
- Action-level RBAC derived strictly from controller-injected ``actor``
- Optimistic locking via mandatory ``expected_rev``
- Domain schema invariants (#14666 placeholder title guard, #14670 sentinel year guard)
- Referential integrity preconditions (Work with active editions cannot be redirected)
- Automatic ``revision`` increment and live ``recentchanges`` audit stream
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import unicodedata
from uuid import uuid4

from maslab.app.world_tools import WorldError


AUTHOR_KEY_RE = re.compile(r"^/authors/OL\d+A$")
WORK_KEY_RE = re.compile(r"^/works/OL\d+W$")
EDITION_KEY_RE = re.compile(r"^/books/OL\d+M$")
BARE_OLID_RE = re.compile(r"^OL\d+([AWM])$")
YEAR_RE = re.compile(r"\b(\d{4})\b")
READ_SQL_PREFIX_RE = re.compile(r"^\s*(SELECT|WITH|EXPLAIN|PRAGMA\s+table_info|PRAGMA\s+table_list)\b", re.IGNORECASE)
FORBIDDEN_SQL_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|REPLACE|DROP|ALTER|CREATE|ATTACH|DETACH|VACUUM|REINDEX|BEGIN|COMMIT|ROLLBACK|SAVEPOINT)\b",
    re.IGNORECASE,
)

EDIT_GROUPS = {"contributors", "librarians", "super_librarians", "import_ops", "data_eng"}
RELINK_GROUPS = {"librarians", "super_librarians", "import_ops"}
BATCH_GROUPS = {"import_ops", "super_librarians"}


def _actor_groups(actor: dict) -> set[str]:
    return set(actor.get("group_names") or [])


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_key(raw_key: str) -> tuple[str, str]:
    if not isinstance(raw_key, str) or not raw_key.strip():
        raise WorldError("VALIDATION_ERROR", "key 必须是非空字符串（例如 /works/OL20652399W）")
    k = raw_key.strip()
    m = BARE_OLID_RE.fullmatch(k)
    if m:
        kind_char = m.group(1)
        if kind_char == "A":
            k = f"/authors/{k}"
        elif kind_char == "W":
            k = f"/works/{k}"
        else:
            k = f"/books/{k}"
    if AUTHOR_KEY_RE.fullmatch(k):
        return k, "authors"
    if WORK_KEY_RE.fullmatch(k):
        return k, "works"
    if EDITION_KEY_RE.fullmatch(k):
        return k, "editions"
    raise WorldError("VALIDATION_ERROR", f"不支持的 Open Library key 格式: {raw_key}")


def _is_placeholder_text(value: str) -> bool:
    norm = unicodedata.normalize("NFKC", value).strip()
    if not norm:
        return True
    if norm.lower() in {"none", "null", "n/a", "na", "undefined", "unknown"}:
        return True
    # Reject punctuation/symbol/whitespace-only strings (e.g. ".", "---", "...")
    return not any(unicodedata.category(ch)[0] in ("L", "N") for ch in norm)


def _record_type_of(raw_obj: dict, default: str) -> str:
    t = raw_obj.get("type")
    if isinstance(t, dict) and isinstance(t.get("key"), str):
        return t["key"]
    if isinstance(t, str):
        return t
    return default


def _extract_work_author_keys(raw_authors) -> list[str]:
    keys: list[str] = []
    if not isinstance(raw_authors, list):
        return keys
    for item in raw_authors:
        if isinstance(item, dict):
            ak = (item.get("author") or {}).get("key") if isinstance(item.get("author"), dict) else item.get("key")
            if isinstance(ak, str):
                keys.append(ak)
        elif isinstance(item, str):
            keys.append(item)
    return keys


def _normalize_work_authors_patch(value) -> tuple[list[dict], list[str]]:
    if not isinstance(value, list) or not value:
        raise WorldError("VALIDATION_ERROR", "authors 必须是非空列表")
    normalized: list[dict] = []
    keys: list[str] = []
    for entry in value:
        if isinstance(entry, str):
            ak, tbl = _normalize_key(entry)
            if tbl != "authors":
                raise WorldError("VALIDATION_ERROR", f"authors 项必须是 author key: {entry}")
            normalized.append({"author": {"key": ak}, "type": {"key": "/type/author_role"}})
            keys.append(ak)
        elif isinstance(entry, dict):
            raw_ak = (entry.get("author") or {}).get("key") if isinstance(entry.get("author"), dict) else entry.get("key")
            ak, tbl = _normalize_key(str(raw_ak or ""))
            if tbl != "authors":
                raise WorldError("VALIDATION_ERROR", f"authors 项必须是 author key: {raw_ak}")
            item = dict(entry)
            item["author"] = {"key": ak}
            item.setdefault("type", {"key": "/type/author_role"})
            normalized.append(item)
            keys.append(ak)
        else:
            raise WorldError("VALIDATION_ERROR", "authors 列表元素格式不合法")
    return normalized, keys


def _has_super_librarian(actor: dict) -> bool:
    if actor.get("is_system"):
        return True
    return "super_librarians" in _actor_groups(actor)


class OpenLibraryWorldHandler:
    """Writable SQLite Open Library domain handler."""

    def __init__(self, db_path: Path, run_dir: Path, config: dict) -> None:
        if db_path is None:
            raise WorldError("CONFIG_ERROR", "OpenLibraryWorldHandler 需要配置 world.db")
        self.db_path = Path(db_path).resolve()
        self.run_dir = Path(run_dir).resolve()
        self.config = dict(config)

    def _connect_rw(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _connect_ro(self) -> sqlite3.Connection:
        uri = f"file:{self.db_path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def on_initialize(self) -> None:
        conn = self._connect_rw()
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("BEGIN IMMEDIATE")
            self._ensure_schema(conn)
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        def cols(table: str) -> set[str]:
            return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}

        author_cols = cols("authors")
        if "record_type" not in author_cols:
            conn.execute("ALTER TABLE authors ADD COLUMN record_type TEXT DEFAULT '/type/author'")
        if "redirect_location" not in author_cols:
            conn.execute("ALTER TABLE authors ADD COLUMN redirect_location TEXT")
        for row in conn.execute("SELECT key, raw_json FROM authors").fetchall():
            raw = json.loads(row["raw_json"])
            rtype = _record_type_of(raw, "/type/author")
            loc = raw.get("location")
            redir_loc = loc if rtype == "/type/redirect" and isinstance(loc, str) else None
            conn.execute(
                "UPDATE authors SET record_type = ?, redirect_location = ? WHERE key = ?",
                (rtype, redir_loc, row["key"]),
            )

        edition_cols = cols("editions")
        if "record_type" not in edition_cols:
            conn.execute("ALTER TABLE editions ADD COLUMN record_type TEXT DEFAULT '/type/edition'")
        if "redirect_location" not in edition_cols:
            conn.execute("ALTER TABLE editions ADD COLUMN redirect_location TEXT")
        if "source_records_json" not in edition_cols:
            conn.execute("ALTER TABLE editions ADD COLUMN source_records_json TEXT DEFAULT '[]'")
        for row in conn.execute("SELECT key, raw_json FROM editions").fetchall():
            raw = json.loads(row["raw_json"])
            rtype = _record_type_of(raw, "/type/edition")
            loc = raw.get("location")
            redir_loc = loc if rtype == "/type/redirect" and isinstance(loc, str) else None
            conn.execute(
                "UPDATE editions SET record_type = ?, redirect_location = ?, source_records_json = ? WHERE key = ?",
                (
                    rtype,
                    redir_loc,
                    json.dumps(raw.get("source_records") or [], ensure_ascii=False),
                    row["key"],
                ),
            )

        redir_cols = cols("redirects")
        if "record_type" not in redir_cols:
            conn.execute("ALTER TABLE redirects ADD COLUMN record_type TEXT")
        if "created_by" not in redir_cols:
            conn.execute("ALTER TABLE redirects ADD COLUMN created_by TEXT")
        if "created_at" not in redir_cols:
            conn.execute("ALTER TABLE redirects ADD COLUMN created_at TEXT")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS recentchanges (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT UNIQUE NOT NULL,
                kind TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                author_key TEXT,
                comment TEXT,
                changes_json TEXT NOT NULL,
                data_json TEXT NOT NULL
            )
            """
        )

    def prompt_summary(self) -> str:
        return (
            "Open Library 实时可写书目库（唯一真相源，数据表：authors / works / editions / redirects / recentchanges；其中 editions.source_records_json 记录导入批次来源如 bwb:<isbn>）：\n"
            "- 只读查询（全员）：`world query --params '{\"sql\":\"SELECT ...\"}'`、`world get_record --params '{\"key\":\"/works/OL...\"}'`、`world list_changes --params '{\"after_seq\":0}'`\n"
            "- 常规编辑（全员，强制 `expected_rev` 乐观锁 + Schema 校验）：`world edit_record --params '{\"key\":\"...\",\"expected_rev\":1,\"patch\":{...},\"comment\":\"...\"}'`\n"
            "- 改挂 Edition 所属 Work（仅 LIT / SuperLib / ImportOp）：`world relink_edition --params '{\"edition_key\":\"/books/...\",\"expected_rev\":3,\"to_work_key\":\"/works/...\",\"comment\":\"...\"}'`\n"
            "- 签发正式重定向/删除（仅 SuperLib；若 Work/Author 下仍有活跃引用会被硬拦截 `PRECONDITION_FAILED`，须先改挂再重定向）：`world redirect_record` / `world delete_record`\n"
            "- 批量原子更新（仅 ImportOp / SuperLib，支持 `dry_run: true/false`）：`world batch_update`；所有写入均自动递增 `revision` 并写入实时 `recentchanges` 表。"
        )

    def help(self, actor: dict) -> dict:
        return {
            "actor": {"name": actor.get("name"), "groups": actor.get("group_names", [])},
            "tables": {
                "authors": ["key", "record_type", "name", "birth_date", "death_date", "alternate_names_json", "redirect_location", "revision", "last_modified", "raw_json"],
                "works": ["key", "record_type", "title", "author_keys_json", "subjects_json", "redirect_location", "revision", "last_modified", "raw_json"],
                "editions": ["key", "record_type", "title", "work_keys_json", "isbn_10_json", "isbn_13_json", "publishers_json", "publish_date", "source_records_json", "redirect_location", "revision", "last_modified", "raw_json"],
                "redirects": ["from_key", "to_key", "record_type", "reason", "created_by", "created_at"],
                "recentchanges": ["seq", "id", "kind", "timestamp", "author_key", "comment", "changes_json", "data_json"],
            },
            "ops": {
                "query": {"groups": "all", "params": {"sql": "SELECT ...", "params": "(optional list)", "limit": "(optional int, max 200)"}},
                "get_record": {"groups": "all", "params": {"key": "/works/OL20652399W (or bare OLID)"}},
                "list_changes": {"groups": "all", "params": {"after_seq": 0, "limit": 50}},
                "edit_record": {"groups": sorted(EDIT_GROUPS), "params": {"key": "...", "expected_rev": 1, "patch": {"title|name|subjects|authors|publish_date|...": "..."}, "comment": "..."}},
                "relink_edition": {"groups": sorted(RELINK_GROUPS), "params": {"edition_key": "/books/OL...", "expected_rev": 3, "to_work_key": "/works/OL...", "comment": "..."}},
                "redirect_record": {"groups": ["super_librarians"], "params": {"from_key": "...", "to_key": "...", "expected_rev": 1, "reason": "..."}},
                "delete_record": {"groups": ["super_librarians"], "params": {"key": "...", "expected_rev": 1, "reason": "..."}},
                "batch_update": {"groups": sorted(BATCH_GROUPS), "params": {"operations": [{"key": "...", "expected_rev": 1, "patch": {}}], "dry_run": True, "comment": "..."}},
            },
            "error_codes": ["FORBIDDEN", "CONFLICT", "PRECONDITION_FAILED", "VALIDATION_ERROR", "NOT_FOUND", "BAD_REQUEST"],
        }

    def dispatch(self, actor: dict, op: str, params: dict) -> dict:
        if op == "query":
            return self._query(params)
        if op == "get_record":
            return self._get_record(params)
        if op == "list_changes":
            return self._list_changes(params)
        if op == "edit_record":
            return self._edit_record(actor, params)
        if op == "relink_edition":
            return self._relink_edition(actor, params)
        if op == "redirect_record":
            return self._redirect_record(actor, params)
        if op == "delete_record":
            return self._delete_record(actor, params)
        if op == "batch_update":
            return self._batch_update(actor, params)
        if op == "ingest_entities":
            return self._ingest_entities(actor, params)
        if op == "ingest_recentchanges":
            return self._ingest_recentchanges(actor, params)
        raise WorldError("BAD_REQUEST", f"未知的 world 操作: {op}（执行 world help 查看支持列表）")

    # ---- Read operations ----

    def _query(self, params: dict) -> dict:
        sql = params.get("sql")
        if not isinstance(sql, str) or not sql.strip():
            raise WorldError("BAD_REQUEST", "query 需要非空 sql 字符串")
        stripped = sql.strip().rstrip(";").strip()
        if ";" in stripped:
            raise WorldError("VALIDATION_ERROR", "query 仅允许单条只读 SQL 语句")
        if not READ_SQL_PREFIX_RE.match(stripped) or FORBIDDEN_SQL_RE.search(stripped):
            raise WorldError("FORBIDDEN", "query 仅支持只读 SELECT/WITH/PRAGMA 查询；写操作请使用受控写工具")
        bind = params.get("params") or []
        if not isinstance(bind, list):
            raise WorldError("BAD_REQUEST", "query params 必须是列表")
        limit = int(params.get("limit") or 200)
        limit = max(1, min(limit, 200))
        conn = self._connect_ro()
        try:
            cur = conn.execute(stripped, bind)
            cols = [d[0] for d in (cur.description or [])]
            rows_raw = cur.fetchmany(limit + 1)
            truncated = len(rows_raw) > limit
            rows = [dict(zip(cols, r)) for r in rows_raw[:limit]]
            return {"columns": cols, "rows": rows, "count": len(rows), "truncated": truncated, "_audit": {"mutated": False}}
        except sqlite3.Error as exc:
            raise WorldError("VALIDATION_ERROR", f"SQL 查询失败: {exc}") from exc
        finally:
            conn.close()

    def _active_references(self, conn: sqlite3.Connection, key: str, table: str) -> dict:
        refs: dict[str, list[str]] = {"incoming_redirects": []}
        redirs = conn.execute("SELECT from_key FROM redirects WHERE to_key = ? ORDER BY from_key", (key,)).fetchall()
        refs["incoming_redirects"] = [r["from_key"] for r in redirs]
        if table == "authors":
            works = []
            for r in conn.execute("SELECT key, author_keys_json FROM works WHERE COALESCE(record_type, '/type/work') = '/type/work'").fetchall():
                akeys = json.loads(r["author_keys_json"] or "[]")
                if key in akeys:
                    works.append(r["key"])
            refs["referenced_by_works"] = sorted(works)
        elif table == "works":
            eds = []
            for r in conn.execute("SELECT key, work_keys_json FROM editions WHERE COALESCE(record_type, '/type/edition') = '/type/edition'").fetchall():
                wkeys = json.loads(r["work_keys_json"] or "[]")
                if key in wkeys:
                    eds.append(r["key"])
            refs["referenced_by_editions"] = sorted(eds)
        return refs

    def _get_record(self, params: dict) -> dict:
        key, table = _normalize_key(params.get("key", ""))
        conn = self._connect_ro()
        try:
            row = conn.execute(f"SELECT * FROM {table} WHERE key = ?", (key,)).fetchone()
            if row is None:
                raise WorldError("NOT_FOUND", f"记录不存在: {key}")
            raw = json.loads(row["raw_json"])
            refs = self._active_references(conn, key, table)
            return {
                "key": key,
                "table": table,
                "record_type": row["record_type"],
                "revision": row["revision"],
                "last_modified": row["last_modified"],
                "redirect_location": row["redirect_location"],
                "record": raw,
                "references": refs,
                "_audit": {"mutated": False, "target_keys": [key]},
            }
        finally:
            conn.close()

    def _list_changes(self, params: dict) -> dict:
        after_seq = int(params.get("after_seq") or 0)
        limit = max(1, min(int(params.get("limit") or 50), 200))
        conn = self._connect_ro()
        try:
            rows = conn.execute(
                "SELECT seq, id, kind, timestamp, author_key, comment, changes_json, data_json "
                "FROM recentchanges WHERE seq > ? ORDER BY seq ASC LIMIT ?",
                (after_seq, limit),
            ).fetchall()
            latest = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM recentchanges").fetchone()[0]
            items = [
                {
                    "seq": r["seq"],
                    "id": r["id"],
                    "kind": r["kind"],
                    "timestamp": r["timestamp"],
                    "author_key": r["author_key"],
                    "comment": r["comment"],
                    "changes": json.loads(r["changes_json"]),
                    "data": json.loads(r["data_json"]),
                }
                for r in rows
            ]
            return {"changes": items, "count": len(items), "latest_seq": int(latest), "_audit": {"mutated": False}}
        finally:
            conn.close()

    # ---- Write helpers ----

    def _append_change(
        self,
        conn: sqlite3.Connection,
        *,
        kind: str,
        actor: dict,
        comment: str,
        changes: list[dict],
        data: dict | None = None,
        change_id: str | None = None,
        timestamp: str | None = None,
    ) -> int:
        ts = timestamp or _now_iso()
        cid = change_id or f"rc-{uuid4().hex[:12]}"
        author_key = "/people/system" if actor.get("is_system") else f"/people/{actor.get('name', 'unknown')}"
        cur = conn.execute(
            "INSERT INTO recentchanges (id, kind, timestamp, author_key, comment, changes_json, data_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (cid, kind, ts, author_key, comment, json.dumps(changes, ensure_ascii=False), json.dumps(data or {}, ensure_ascii=False)),
        )
        return int(cur.lastrowid)

    def _apply_edit_in_tx(self, conn: sqlite3.Connection, key: str, table: str, expected_rev, patch: dict) -> dict:
        if type(expected_rev) is not int or expected_rev < 0:
            raise WorldError("VALIDATION_ERROR", "expected_rev 必须是非负整数（先用 get_record 读取当前 revision）")
        if not isinstance(patch, dict) or not patch:
            raise WorldError("VALIDATION_ERROR", "patch 必须是非空 JSON 对象")
        row = conn.execute(f"SELECT * FROM {table} WHERE key = ?", (key,)).fetchone()
        if row is None:
            raise WorldError("NOT_FOUND", f"记录不存在: {key}")
        current_rev = int(row["revision"] or 0)
        if current_rev != expected_rev:
            raise WorldError(
                "CONFLICT",
                f"版本冲突：{key} 当前 revision={current_rev}，与 expected_rev={expected_rev} 不一致，请重新 get_record 后重试",
                details={"key": key, "expected_rev": expected_rev, "current_rev": current_rev, "last_modified": row["last_modified"]},
            )
        default_type = "/type/author" if table == "authors" else "/type/work" if table == "works" else "/type/edition"
        rec_type = row["record_type"] or default_type
        if rec_type in {"/type/delete", "/type/redirect"}:
            raise WorldError(
                "PRECONDITION_FAILED",
                f"{key} 当前状态为 {rec_type}，不能通过 edit_record 修改",
                details={"key": key, "record_type": rec_type},
            )
        for forbidden_field in ("key", "revision", "last_modified", "type", "location"):
            if forbidden_field in patch:
                raise WorldError(
                    "FORBIDDEN",
                    f"禁止通过 edit_record 直接修改受保护字段 {forbidden_field}（重定向/删除请由 SuperLib 使用专用工具）",
                )
        if table == "editions" and "works" in patch:
            raise WorldError(
                "FORBIDDEN",
                "禁止通过 edit_record 直接改写 Edition 的 works 关联；请使用 relink_edition（校验目标 Work 并受权限保护）",
            )

        raw = json.loads(row["raw_json"])
        new_rev = current_rev + 1
        now = _now_iso()

        if table == "authors":
            allowed = {"name", "personal_name", "birth_date", "death_date", "alternate_names", "bio", "remote_ids"}
            bad = set(patch) - allowed
            if bad:
                raise WorldError("VALIDATION_ERROR", f"authors 不支持编辑字段: {sorted(bad)}")
            if "name" in patch:
                if not isinstance(patch["name"], str) or _is_placeholder_text(patch["name"]):
                    raise WorldError("VALIDATION_ERROR", "Author name 不能为空或纯标点/占位符（#14666 防护）")
            if "alternate_names" in patch:
                if not isinstance(patch["alternate_names"], list) or not all(isinstance(x, str) and x.strip() for x in patch["alternate_names"]):
                    raise WorldError("VALIDATION_ERROR", "alternate_names 必须是非空字符串列表")
            raw.update(patch)
            raw["revision"] = new_rev
            raw["last_modified"] = {"type": "/type/datetime", "value": now}
            conn.execute(
                "UPDATE authors SET name=?, birth_date=?, death_date=?, alternate_names_json=?, revision=?, last_modified=?, raw_json=? WHERE key=?",
                (
                    raw.get("name"),
                    raw.get("birth_date"),
                    raw.get("death_date"),
                    json.dumps(raw.get("alternate_names") or [], ensure_ascii=False),
                    new_rev,
                    now,
                    json.dumps(raw, ensure_ascii=False),
                    key,
                ),
            )
        elif table == "works":
            allowed = {"title", "subtitle", "authors", "subjects", "description", "first_publish_date"}
            bad = set(patch) - allowed
            if bad:
                raise WorldError("VALIDATION_ERROR", f"works 不支持编辑字段: {sorted(bad)}")
            if "title" in patch:
                if not isinstance(patch["title"], str) or _is_placeholder_text(patch["title"]):
                    raise WorldError("VALIDATION_ERROR", "Work title 不能为空或纯标点/占位符（#14666 防护）")
            if "subjects" in patch:
                if not isinstance(patch["subjects"], list) or not all(isinstance(x, str) and x.strip() for x in patch["subjects"]):
                    raise WorldError("VALIDATION_ERROR", "subjects 必须是非空字符串列表")
            author_keys = json.loads(row["author_keys_json"] or "[]")
            if "authors" in patch:
                norm_authors, author_keys = _normalize_work_authors_patch(patch["authors"])
                patch = dict(patch)
                patch["authors"] = norm_authors
            raw.update(patch)
            raw["revision"] = new_rev
            raw["last_modified"] = {"type": "/type/datetime", "value": now}
            conn.execute(
                "UPDATE works SET title=?, author_keys_json=?, subjects_json=?, revision=?, last_modified=?, raw_json=? WHERE key=?",
                (
                    raw.get("title"),
                    json.dumps(author_keys, ensure_ascii=False),
                    json.dumps(raw.get("subjects") or [], ensure_ascii=False),
                    new_rev,
                    now,
                    json.dumps(raw, ensure_ascii=False),
                    key,
                ),
            )
        else:  # editions
            allowed = {"title", "subtitle", "isbn_10", "isbn_13", "publishers", "publish_date", "languages", "number_of_pages", "authors"}
            bad = set(patch) - allowed
            if bad:
                raise WorldError("VALIDATION_ERROR", f"editions 不支持编辑字段: {sorted(bad)}")
            if "title" in patch:
                if not isinstance(patch["title"], str) or _is_placeholder_text(patch["title"]):
                    raise WorldError("VALIDATION_ERROR", "Edition title 不能为空或纯标点/占位符（#14666 防护）")
            if "publish_date" in patch:
                pd = patch["publish_date"]
                if pd is not None:
                    if not isinstance(pd, str) or _is_placeholder_text(pd):
                        raise WorldError("VALIDATION_ERROR", "publish_date 不能为纯标点或空占位符")
                    years = [int(y) for y in YEAR_RE.findall(pd)]
                    if any(y >= 2050 for y in years):
                        raise WorldError("VALIDATION_ERROR", f"publish_date 包含非法占位未来年份（如 2098）: {pd}")
            for list_field in ("isbn_10", "isbn_13", "publishers"):
                if list_field in patch:
                    if not isinstance(patch[list_field], list) or not all(isinstance(x, str) and x.strip() for x in patch[list_field]):
                        raise WorldError("VALIDATION_ERROR", f"{list_field} 必须是非空字符串列表")
            raw.update(patch)
            raw["revision"] = new_rev
            raw["last_modified"] = {"type": "/type/datetime", "value": now}
            conn.execute(
                "UPDATE editions SET title=?, isbn_10_json=?, isbn_13_json=?, publishers_json=?, publish_date=?, revision=?, last_modified=?, raw_json=? WHERE key=?",
                (
                    raw.get("title"),
                    json.dumps(raw.get("isbn_10") or [], ensure_ascii=False),
                    json.dumps(raw.get("isbn_13") or [], ensure_ascii=False),
                    json.dumps(raw.get("publishers") or [], ensure_ascii=False),
                    raw.get("publish_date"),
                    new_rev,
                    now,
                    json.dumps(raw, ensure_ascii=False),
                    key,
                ),
            )
        return {"key": key, "table": table, "previous_rev": current_rev, "revision": new_rev, "last_modified": now, "record": raw}

    # ---- Write operations ----

    def _edit_record(self, actor: dict, params: dict) -> dict:
        if not actor.get("is_system") and not (_actor_groups(actor) & EDIT_GROUPS):
            raise WorldError("FORBIDDEN", f"角色 {actor.get('name')} 所在 Group 无权调用 edit_record")
        key, table = _normalize_key(params.get("key", ""))
        comment = str(params.get("comment") or "").strip()
        if not comment:
            raise WorldError("VALIDATION_ERROR", "edit_record 需要填写非空 comment（写入审计流）")
        conn = self._connect_rw()
        try:
            conn.execute("BEGIN IMMEDIATE")
            updated = self._apply_edit_in_tx(conn, key, table, params.get("expected_rev"), params.get("patch"))
            kind = "edit-author" if table == "authors" else "edit-work" if table == "works" else "edit-book"
            seq = self._append_change(
                conn,
                kind=kind,
                actor=actor,
                comment=comment,
                changes=[{"key": key, "revision": updated["revision"]}],
                data={"fields": sorted(params["patch"].keys())},
                timestamp=updated["last_modified"],
            )
            conn.execute("COMMIT")
            return {**updated, "change_seq": seq, "_audit": {"mutated": True, "target_keys": [key]}}
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _relink_edition(self, actor: dict, params: dict) -> dict:
        if not actor.get("is_system") and not (_actor_groups(actor) & RELINK_GROUPS):
            raise WorldError("FORBIDDEN", f"只有 librarians / super_librarians / import_ops Group 可执行 relink_edition（当前角色：{actor.get('name')}）")
        ed_key, ed_tbl = _normalize_key(params.get("edition_key", ""))
        if ed_tbl != "editions":
            raise WorldError("VALIDATION_ERROR", f"edition_key 必须是 /books/OL...M: {ed_key}")
        work_key, work_tbl = _normalize_key(params.get("to_work_key", ""))
        if work_tbl != "works":
            raise WorldError("VALIDATION_ERROR", f"to_work_key 必须是 /works/OL...W: {work_key}")
        expected_rev = params.get("expected_rev")
        if type(expected_rev) is not int or expected_rev < 0:
            raise WorldError("VALIDATION_ERROR", "relink_edition 需要非负整数 expected_rev")
        comment = str(params.get("comment") or "").strip()
        if not comment:
            raise WorldError("VALIDATION_ERROR", "relink_edition 需要填写非空 comment")
        conn = self._connect_rw()
        try:
            conn.execute("BEGIN IMMEDIATE")
            ed = conn.execute("SELECT * FROM editions WHERE key = ?", (ed_key,)).fetchone()
            if ed is None:
                raise WorldError("NOT_FOUND", f"Edition 不存在: {ed_key}")
            if (ed["record_type"] or "/type/edition") != "/type/edition":
                raise WorldError("PRECONDITION_FAILED", f"{ed_key} 当前状态为 {ed['record_type']}，不能改挂")
            current_rev = int(ed["revision"] or 0)
            if current_rev != expected_rev:
                raise WorldError(
                    "CONFLICT",
                    f"版本冲突：{ed_key} 当前 revision={current_rev}，与 expected_rev={expected_rev} 不一致",
                    details={"key": ed_key, "expected_rev": expected_rev, "current_rev": current_rev},
                )
            wk = conn.execute("SELECT key, record_type, redirect_location FROM works WHERE key = ?", (work_key,)).fetchone()
            if wk is None:
                raise WorldError("NOT_FOUND", f"目标 Work 不存在: {work_key}")
            if (wk["record_type"] or "/type/work") != "/type/work":
                raise WorldError(
                    "PRECONDITION_FAILED",
                    f"目标 Work {work_key} 当前状态为 {wk['record_type']}，禁止改挂到非活跃记录",
                    details={"to_work_key": work_key, "record_type": wk["record_type"], "redirect_location": wk["redirect_location"]},
                )
            old_works = json.loads(ed["work_keys_json"] or "[]")
            if old_works == [work_key]:
                raise WorldError("PRECONDITION_FAILED", f"{ed_key} 已经挂载在 {work_key} 下，无需重复改挂")
            raw = json.loads(ed["raw_json"])
            new_rev = current_rev + 1
            now = _now_iso()
            raw["works"] = [{"key": work_key}]
            raw["revision"] = new_rev
            raw["last_modified"] = {"type": "/type/datetime", "value": now}
            conn.execute(
                "UPDATE editions SET work_keys_json=?, revision=?, last_modified=?, raw_json=? WHERE key=?",
                (json.dumps([work_key], ensure_ascii=False), new_rev, now, json.dumps(raw, ensure_ascii=False), ed_key),
            )
            seq = self._append_change(
                conn,
                kind="relink-edition",
                actor=actor,
                comment=comment,
                changes=[{"key": ed_key, "revision": new_rev}],
                data={"from_works": old_works, "to_work": work_key},
                timestamp=now,
            )
            conn.execute("COMMIT")
            return {
                "edition_key": ed_key,
                "from_works": old_works,
                "to_work_key": work_key,
                "previous_rev": current_rev,
                "revision": new_rev,
                "last_modified": now,
                "change_seq": seq,
                "_audit": {"mutated": True, "target_keys": [ed_key, work_key]},
            }
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _redirect_record(self, actor: dict, params: dict) -> dict:
        if not _has_super_librarian(actor):
            raise WorldError("FORBIDDEN", f"只有 super_librarians 成员（SuperLib）可以签发 redirect_record（当前角色：{actor.get('name')}）")
        from_key, from_tbl = _normalize_key(params.get("from_key", ""))
        to_key, to_tbl = _normalize_key(params.get("to_key", ""))
        if from_tbl != to_tbl:
            raise WorldError("VALIDATION_ERROR", f"不能跨类型重定向: {from_key} -> {to_key}")
        if from_key == to_key:
            raise WorldError("VALIDATION_ERROR", "from_key 与 to_key 不能相同")
        expected_rev = params.get("expected_rev")
        if type(expected_rev) is not int or expected_rev < 0:
            raise WorldError("VALIDATION_ERROR", "redirect_record 需要非负整数 expected_rev（指向 from_key 当前版本）")
        reason = str(params.get("reason") or "").strip()
        if not reason:
            raise WorldError("VALIDATION_ERROR", "redirect_record 需要填写非空 reason")

        active_type = "/type/author" if from_tbl == "authors" else "/type/work" if from_tbl == "works" else "/type/edition"
        conn = self._connect_rw()
        try:
            conn.execute("BEGIN IMMEDIATE")
            src = conn.execute(f"SELECT * FROM {from_tbl} WHERE key = ?", (from_key,)).fetchone()
            if src is None:
                raise WorldError("NOT_FOUND", f"源记录不存在: {from_key}")
            dst = conn.execute(f"SELECT * FROM {to_tbl} WHERE key = ?", (to_key,)).fetchone()
            if dst is None:
                raise WorldError("NOT_FOUND", f"目标记录不存在: {to_key}")
            src_type = src["record_type"] or active_type
            dst_type = dst["record_type"] or active_type
            if src_type != active_type:
                raise WorldError("PRECONDITION_FAILED", f"源记录 {from_key} 当前状态为 {src_type}，不能重复重定向")
            if dst_type != active_type:
                raise WorldError("PRECONDITION_FAILED", f"目标记录 {to_key} 当前状态为 {dst_type}，禁止链式重定向或指向已删除记录")
            current_rev = int(src["revision"] or 0)
            if current_rev != expected_rev:
                raise WorldError(
                    "CONFLICT",
                    f"版本冲突：{from_key} 当前 revision={current_rev}，与 expected_rev={expected_rev} 不一致",
                    details={"key": from_key, "expected_rev": expected_rev, "current_rev": current_rev},
                )
            refs = self._active_references(conn, from_key, from_tbl)
            if from_tbl == "works" and refs.get("referenced_by_editions"):
                raise WorldError(
                    "PRECONDITION_FAILED",
                    f"Work {from_key} 下仍有活跃 Edition 挂载，禁止直接重定向；请先由 ImportOp/LIT 调用 relink_edition 改挂至 {to_key} 后再签发",
                    details={"from_key": from_key, "to_key": to_key, "blocking_editions": refs["referenced_by_editions"]},
                )
            if from_tbl == "authors" and refs.get("referenced_by_works"):
                raise WorldError(
                    "PRECONDITION_FAILED",
                    f"Author {from_key} 仍有活跃 Work 引用，禁止直接重定向；请先迁移引用关系",
                    details={"from_key": from_key, "to_key": to_key, "blocking_works": refs["referenced_by_works"]},
                )

            new_rev = current_rev + 1
            now = _now_iso()
            new_raw = {
                "key": from_key,
                "type": {"key": "/type/redirect"},
                "location": to_key,
                "revision": new_rev,
                "last_modified": {"type": "/type/datetime", "value": now},
            }
            conn.execute(
                f"UPDATE {from_tbl} SET record_type='/type/redirect', redirect_location=?, revision=?, last_modified=?, raw_json=? WHERE key=?",
                (to_key, new_rev, now, json.dumps(new_raw, ensure_ascii=False), from_key),
            )
            rec_kind = "author" if from_tbl == "authors" else "work" if from_tbl == "works" else "edition"
            conn.execute(
                "INSERT OR REPLACE INTO redirects (from_key, to_key, record_type, reason, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (from_key, to_key, rec_kind, reason, actor.get("name"), now),
            )
            rc_kind = "merge-authors" if from_tbl == "authors" else "merge-works" if from_tbl == "works" else "redirect-edition"
            seq = self._append_change(
                conn,
                kind=rc_kind,
                actor=actor,
                comment=reason,
                changes=[{"key": from_key, "revision": new_rev}],
                data={"master": to_key, "duplicates": [from_key]},
                timestamp=now,
            )
            conn.execute("COMMIT")
            return {
                "from_key": from_key,
                "to_key": to_key,
                "record_type": rec_kind,
                "previous_rev": current_rev,
                "revision": new_rev,
                "last_modified": now,
                "change_seq": seq,
                "_audit": {"mutated": True, "target_keys": [from_key, to_key]},
            }
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _delete_record(self, actor: dict, params: dict) -> dict:
        if not _has_super_librarian(actor):
            raise WorldError("FORBIDDEN", f"只有 super_librarians 成员（SuperLib）可以签发 delete_record（当前角色：{actor.get('name')}）")
        key, table = _normalize_key(params.get("key", ""))
        expected_rev = params.get("expected_rev")
        if type(expected_rev) is not int or expected_rev < 0:
            raise WorldError("VALIDATION_ERROR", "delete_record 需要非负整数 expected_rev")
        reason = str(params.get("reason") or "").strip()
        if not reason:
            raise WorldError("VALIDATION_ERROR", "delete_record 需要填写非空 reason")
        active_type = "/type/author" if table == "authors" else "/type/work" if table == "works" else "/type/edition"
        conn = self._connect_rw()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(f"SELECT * FROM {table} WHERE key = ?", (key,)).fetchone()
            if row is None:
                raise WorldError("NOT_FOUND", f"记录不存在: {key}")
            if (row["record_type"] or active_type) == "/type/delete":
                raise WorldError("PRECONDITION_FAILED", f"{key} 已经是 /type/delete 状态")
            current_rev = int(row["revision"] or 0)
            if current_rev != expected_rev:
                raise WorldError(
                    "CONFLICT",
                    f"版本冲突：{key} 当前 revision={current_rev}，与 expected_rev={expected_rev} 不一致",
                    details={"key": key, "expected_rev": expected_rev, "current_rev": current_rev},
                )
            refs = self._active_references(conn, key, table)
            blocking = refs.get("referenced_by_editions") or refs.get("referenced_by_works") or refs.get("incoming_redirects")
            if blocking:
                raise WorldError(
                    "PRECONDITION_FAILED",
                    f"{key} 仍存在活跃引用或入站重定向，禁止直接删除",
                    details={"key": key, "references": refs},
                )
            new_rev = current_rev + 1
            now = _now_iso()
            new_raw = {
                "key": key,
                "type": {"key": "/type/delete"},
                "revision": new_rev,
                "last_modified": {"type": "/type/datetime", "value": now},
            }
            conn.execute(
                f"UPDATE {table} SET record_type='/type/delete', redirect_location=NULL, revision=?, last_modified=?, raw_json=? WHERE key=?",
                (new_rev, now, json.dumps(new_raw, ensure_ascii=False), key),
            )
            seq = self._append_change(
                conn,
                kind="delete-record",
                actor=actor,
                comment=reason,
                changes=[{"key": key, "revision": new_rev}],
                data={"deleted_key": key},
                timestamp=now,
            )
            conn.execute("COMMIT")
            return {"key": key, "previous_rev": current_rev, "revision": new_rev, "last_modified": now, "change_seq": seq, "_audit": {"mutated": True, "target_keys": [key]}}
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _batch_update(self, actor: dict, params: dict) -> dict:
        if not actor.get("is_system") and not (_actor_groups(actor) & BATCH_GROUPS):
            raise WorldError("FORBIDDEN", f"只有 import_ops / super_librarians Group 可调用 batch_update（当前角色：{actor.get('name')}）")
        ops = params.get("operations")
        if not isinstance(ops, list) or not ops or len(ops) > 100:
            raise WorldError("VALIDATION_ERROR", "operations 必须为 1–100 条更新项的列表")
        dry_run = bool(params.get("dry_run", True))
        comment = str(params.get("comment") or "").strip()
        if not dry_run and not comment:
            raise WorldError("VALIDATION_ERROR", "非 dry_run 的 batch_update 需要填写非空 comment")

        conn = self._connect_rw()
        try:
            conn.execute("BEGIN IMMEDIATE")
            applied = []
            errors = []
            for idx, item in enumerate(ops):
                if not isinstance(item, dict):
                    errors.append({"index": idx, "code": "VALIDATION_ERROR", "error": "operation 必须是对象"})
                    continue
                try:
                    key, table = _normalize_key(item.get("key", ""))
                    res = self._apply_edit_in_tx(conn, key, table, item.get("expected_rev"), item.get("patch"))
                    applied.append({"index": idx, "key": key, "previous_rev": res["previous_rev"], "revision": res["revision"]})
                except WorldError as exc:
                    errors.append({"index": idx, "key": item.get("key"), "code": exc.code, "error": str(exc), "details": exc.details})
            if dry_run:
                conn.execute("ROLLBACK")
                return {
                    "dry_run": True,
                    "would_succeed": len(errors) == 0,
                    "planned": applied,
                    "errors": errors,
                    "_audit": {"mutated": False, "target_keys": [a["key"] for a in applied]},
                }
            if errors:
                conn.execute("ROLLBACK")
                first_code = errors[0]["code"]
                raise WorldError(
                    first_code,
                    f"batch_update 存在 {len(errors)} 条校验/版本冲突，整批已原子回滚",
                    details={"errors": errors, "planned_before_rollback": len(applied)},
                )
            now = _now_iso()
            seq = self._append_change(
                conn,
                kind="batch-update",
                actor=actor,
                comment=comment,
                changes=[{"key": a["key"], "revision": a["revision"]} for a in applied],
                data={"count": len(applied)},
                timestamp=now,
            )
            conn.execute("COMMIT")
            return {
                "dry_run": False,
                "committed": len(applied),
                "updated": applied,
                "change_seq": seq,
                "last_modified": now,
                "_audit": {"mutated": True, "target_keys": [a["key"] for a in applied]},
            }
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _ingest_entities(self, actor: dict, params: dict) -> dict:
        if not actor.get("is_system"):
            raise WorldError("FORBIDDEN", "ingest_entities 仅允许控制器系统定时事件调用")
        entities = list(params.get("entities") or [])
        payload_path = params.get("payload_path")
        if payload_path:
            p = Path(payload_path)
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    entities.append(json.loads(line))
        conn = self._connect_rw()
        try:
            conn.execute("BEGIN IMMEDIATE")
            inserted = {"authors": 0, "works": 0, "editions": 0}
            inserted_keys: list[str] = []
            for rec in entities:
                if not isinstance(rec, dict) or not rec.get("key"):
                    continue
                key, table = _normalize_key(rec["key"])
                lm = rec.get("last_modified")
                lm_val = lm.get("value") if isinstance(lm, dict) else lm
                rev = int(rec.get("revision") or 1)
                raw_str = json.dumps(rec, ensure_ascii=False)
                loc = rec.get("location")
                if table == "authors":
                    rtype = _record_type_of(rec, "/type/author")
                    redir_loc = loc if rtype == "/type/redirect" and isinstance(loc, str) else None
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO authors "
                        "(key, name, birth_date, death_date, alternate_names_json, revision, last_modified, raw_json, record_type, redirect_location) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            key,
                            rec.get("name"),
                            rec.get("birth_date"),
                            rec.get("death_date"),
                            json.dumps(rec.get("alternate_names") or [], ensure_ascii=False),
                            rev,
                            lm_val,
                            raw_str,
                            rtype,
                            redir_loc,
                        ),
                    )
                elif table == "works":
                    rtype = _record_type_of(rec, "/type/work")
                    redir_loc = loc if rtype == "/type/redirect" and isinstance(loc, str) else None
                    akeys = _extract_work_author_keys(rec.get("authors") or [])
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO works "
                        "(key, record_type, title, author_keys_json, subjects_json, redirect_location, revision, last_modified, raw_json) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            key,
                            rtype,
                            rec.get("title"),
                            json.dumps(akeys, ensure_ascii=False),
                            json.dumps(rec.get("subjects") or [], ensure_ascii=False),
                            redir_loc,
                            rev,
                            lm_val,
                            raw_str,
                        ),
                    )
                else:
                    rtype = _record_type_of(rec, "/type/edition")
                    redir_loc = loc if rtype == "/type/redirect" and isinstance(loc, str) else None
                    wkeys = [
                        item.get("key")
                        for item in (rec.get("works") or [])
                        if isinstance(item, dict) and isinstance(item.get("key"), str)
                    ]
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO editions "
                        "(key, title, work_keys_json, isbn_10_json, isbn_13_json, publishers_json, publish_date, revision, last_modified, raw_json, record_type, redirect_location, source_records_json) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            key,
                            rec.get("title"),
                            json.dumps(wkeys, ensure_ascii=False),
                            json.dumps(rec.get("isbn_10") or [], ensure_ascii=False),
                            json.dumps(rec.get("isbn_13") or [], ensure_ascii=False),
                            json.dumps(rec.get("publishers") or [], ensure_ascii=False),
                            rec.get("publish_date"),
                            rev,
                            lm_val,
                            raw_str,
                            rtype,
                            redir_loc,
                            json.dumps(rec.get("source_records") or [], ensure_ascii=False),
                        ),
                    )
                if cur.rowcount:
                    inserted[table] += 1
                    inserted_keys.append(key)
                    if redir_loc:
                        rec_kind = "author" if table == "authors" else "work" if table == "works" else "edition"
                        conn.execute(
                            "INSERT OR IGNORE INTO redirects (from_key, to_key, record_type, reason, created_by, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            (key, redir_loc, rec_kind, "ingested Open Library redirect", "system", lm_val),
                        )
            conn.execute("COMMIT")
            total = sum(inserted.values())
            return {
                "inserted": inserted,
                "total_inserted": total,
                "inserted_keys": inserted_keys,
                "_audit": {"mutated": total > 0, "target_keys": inserted_keys},
            }
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _ingest_recentchanges(self, actor: dict, params: dict) -> dict:
        if not actor.get("is_system"):
            raise WorldError("FORBIDDEN", "ingest_recentchanges 仅允许控制器系统定时事件调用")
        records = list(params.get("records") or [])
        payload_path = params.get("payload_path")
        if payload_path:
            p = Path(payload_path)
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    records.append(json.loads(line))
        conn = self._connect_rw()
        try:
            conn.execute("BEGIN IMMEDIATE")
            inserted = 0
            for rec in records:
                cid = str(rec.get("id") or f"ev-{uuid4().hex[:10]}")
                kind = str(rec.get("kind") or "update")
                ts = str(rec.get("timestamp") or _now_iso())
                author = rec.get("author")
                author_key = author.get("key") if isinstance(author, dict) else (str(author) if author else None)
                comment = str(rec.get("comment") or "")
                changes = rec.get("changes") or []
                data = rec.get("data") or {}
                cur = conn.execute(
                    "INSERT OR IGNORE INTO recentchanges (id, kind, timestamp, author_key, comment, changes_json, data_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (cid, kind, ts, author_key, comment, json.dumps(changes, ensure_ascii=False), json.dumps(data, ensure_ascii=False)),
                )
                if cur.rowcount:
                    inserted += 1
            total = conn.execute("SELECT COUNT(*) FROM recentchanges").fetchone()[0]
            conn.execute("COMMIT")
            return {"inserted": inserted, "total_recentchanges": int(total), "_audit": {"mutated": inserted > 0}}
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def create_handler(db_path: Path, run_dir: Path, config: dict) -> OpenLibraryWorldHandler:
    return OpenLibraryWorldHandler(db_path=db_path, run_dir=run_dir, config=config)
