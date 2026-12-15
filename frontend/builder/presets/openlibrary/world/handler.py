from __future__ import annotations

# === TRULAB SCENARIO CONTEXT (auto-generated; context_hash=3bc6554e57eb) ===
class Groups:
    CONTRIBUTORS = "group:contributors"
    DATA_ENG = "group:data_eng"
    IMPORT_OPS = "group:import_ops"
    LIBRARIANS = "group:librarians"
    SUPER_LIBRARIANS = "group:super_librarians"

class Agents:
    CONTRIBUTOR = "agent:Contributor"
    LIT = "agent:LIT"
    SUPERLIB = "agent:SuperLib"
    IMPORTOP = "agent:ImportOp"
    MAINTAINER = "agent:Maintainer"

class Channels:
    OPENLIBRARY_GENERAL = "openlibrary-general"
    OPENLIBRARY_IMPORTS = "openlibrary-imports"
    OPENLIBRARY_DEV = "openlibrary-dev"
    LIBRARIANS = "librarians"
    SUPER_LIBRARIANS = "super_librarians"
    DATA_ENG = "data_eng"

class Tables:
    AUTHORS = "authors"
    EDITIONS = "editions"
    RECENTCHANGES = "recentchanges"
    REDIRECTS = "redirects"
    WORKS = "works"

class Columns:
    class AUTHORS:
        KEY = "key"
        NAME = "name"
        BIRTH_DATE = "birth_date"
        DEATH_DATE = "death_date"
        ALTERNATE_NAMES_JSON = "alternate_names_json"
        REVISION = "revision"
        LAST_MODIFIED = "last_modified"
        RAW_JSON = "raw_json"
        RECORD_TYPE = "record_type"
        REDIRECT_LOCATION = "redirect_location"
    class EDITIONS:
        KEY = "key"
        TITLE = "title"
        WORK_KEYS_JSON = "work_keys_json"
        ISBN_10_JSON = "isbn_10_json"
        ISBN_13_JSON = "isbn_13_json"
        PUBLISHERS_JSON = "publishers_json"
        PUBLISH_DATE = "publish_date"
        REVISION = "revision"
        LAST_MODIFIED = "last_modified"
        RAW_JSON = "raw_json"
        RECORD_TYPE = "record_type"
        REDIRECT_LOCATION = "redirect_location"
        SOURCE_RECORDS_JSON = "source_records_json"
    class RECENTCHANGES:
        SEQ = "seq"
        ID = "id"
        KIND = "kind"
        TIMESTAMP = "timestamp"
        AUTHOR_KEY = "author_key"
        COMMENT = "comment"
        CHANGES_JSON = "changes_json"
        DATA_JSON = "data_json"
    class REDIRECTS:
        FROM_KEY = "from_key"
        TO_KEY = "to_key"
        REASON = "reason"
        RECORD_TYPE = "record_type"
        CREATED_BY = "created_by"
        CREATED_AT = "created_at"
    class WORKS:
        KEY = "key"
        RECORD_TYPE = "record_type"
        TITLE = "title"
        AUTHOR_KEYS_JSON = "author_keys_json"
        SUBJECTS_JSON = "subjects_json"
        REDIRECT_LOCATION = "redirect_location"
        REVISION = "revision"
        LAST_MODIFIED = "last_modified"
        RAW_JSON = "raw_json"

class Files:
    COMMUNITY_TRIAGE_LOG = "community_triage_log"
    CURATION_NOTES = "curation_notes"
    CATALOG_CHANGELOG = "catalog_changelog"
    IMPORT_INCIDENT_REPORT = "import_incident_report"
    SCHEMA_FIX_PROPOSAL = "schema_fix_proposal"

class FileCollections:
    INCOMING_REPORTS = "incoming_reports"

class Workspaces:
    pass

class WorkspaceOutputs:
    pass

class WorkspaceFiles:
    PUBLIC_CATALOGING_GUIDELINES_MD = "public/cataloging-guidelines.md"
# === END TRULAB SCENARIO CONTEXT ===

import json
import re
import unicodedata
from typing import Any

from trulab.world_sdk import Actor, WorldError, WorldHandler, action, invariant, query

AUTHOR_KEY_RE = re.compile(r"^/authors/OL\d+A$")
WORK_KEY_RE = re.compile(r"^/works/OL\d+W$")
EDITION_KEY_RE = re.compile(r"^/books/OL\d+M$")
BARE_OLID_RE = re.compile(r"^OL\d+([AWM])$")
YEAR_RE = re.compile(r"\b(\d{4})\b")
_PLACEHOLDERS = {"none", "null", "n/a", "na", "undefined", "unknown"}
_FORBIDDEN_FIELDS = ("key", "revision", "last_modified", "type", "location")
_ACTIVE = {
    Tables.AUTHORS: "/type/author",
    Tables.WORKS: "/type/work",
    Tables.EDITIONS: "/type/edition",
}
_ALLOWED = {
    Tables.AUTHORS: {"name", "personal_name", "birth_date", "death_date", "alternate_names", "bio", "remote_ids"},
    Tables.WORKS: {"title", "subtitle", "authors", "subjects", "description", "first_publish_date"},
    Tables.EDITIONS: {
        "title", "subtitle", "isbn_10", "isbn_13", "publishers", "publish_date",
        "languages", "number_of_pages", "authors",
    },
}
_EDIT_KIND = {Tables.AUTHORS: "edit-author", Tables.WORKS: "edit-work", Tables.EDITIONS: "edit-book"}
_MERGE_KIND = {Tables.AUTHORS: "merge-authors", Tables.WORKS: "merge-works", Tables.EDITIONS: "redirect-edition"}
_REC_KIND = {Tables.AUTHORS: "author", Tables.WORKS: "work", Tables.EDITIONS: "edition"}


def _fail(code: str, message: str, **details: Any) -> None:
    raise WorldError(code, message, details=details or None)


def _normalize_key(raw_key: str) -> tuple[str, str]:
    if not isinstance(raw_key, str) or not raw_key.strip():
        _fail("VALIDATION_ERROR", "key must be a non-empty string (for example /works/OL20652399W)")
    key = raw_key.strip()
    match = BARE_OLID_RE.fullmatch(key)
    if match:
        prefix = {"A": "/authors/", "W": "/works/"}.get(match.group(1), "/books/")
        key = prefix + key
    if AUTHOR_KEY_RE.fullmatch(key):
        return key, Tables.AUTHORS
    if WORK_KEY_RE.fullmatch(key):
        return key, Tables.WORKS
    if EDITION_KEY_RE.fullmatch(key):
        return key, Tables.EDITIONS
    _fail("VALIDATION_ERROR", f"Unsupported Open Library key format: {raw_key}")
    raise AssertionError("unreachable")


def _is_placeholder_text(value: str) -> bool:
    norm = unicodedata.normalize("NFKC", value).strip()
    if not norm or norm.lower() in _PLACEHOLDERS:
        return True
    return not any(unicodedata.category(ch)[0] in ("L", "N") for ch in norm)


def _require_text(value: Any, message: str) -> None:
    if not isinstance(value, str) or _is_placeholder_text(value):
        _fail("VALIDATION_ERROR", message)


def _require_str_list(name: str, value: Any) -> None:
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        _fail("VALIDATION_ERROR", f"{name} must be a list of non-empty strings")


def _require_rev(expected_rev: Any, message: str) -> None:
    if type(expected_rev) is not int or expected_rev < 0:
        _fail("VALIDATION_ERROR", message)


def _require_comment(value: str, message: str) -> str:
    text = str(value or "").strip()
    if not text:
        _fail("VALIDATION_ERROR", message)
    return text


def _record_type_of(raw_obj: dict, default: str) -> str:
    kind = raw_obj.get("type")
    if isinstance(kind, dict) and isinstance(kind.get("key"), str):
        return kind["key"]
    if isinstance(kind, str):
        return kind
    return default


def _redirect_location(raw_obj: dict, record_type: str) -> str | None:
    location = raw_obj.get("location")
    if record_type == "/type/redirect" and isinstance(location, str):
        return location
    return None


def _extract_work_author_keys(raw_authors: Any) -> list[str]:
    keys: list[str] = []
    if not isinstance(raw_authors, list):
        return keys
    for item in raw_authors:
        if isinstance(item, dict):
            author = item.get("author")
            found = author.get("key") if isinstance(author, dict) else item.get("key")
            if isinstance(found, str):
                keys.append(found)
        elif isinstance(item, str):
            keys.append(item)
    return keys


def _normalize_work_authors_patch(value: Any) -> tuple[list[dict], list[str]]:
    if not isinstance(value, list) or not value:
        _fail("VALIDATION_ERROR", "authors must be a non-empty list")
    normalized: list[dict] = []
    keys: list[str] = []
    for entry in value:
        if isinstance(entry, str):
            author_key, table = _normalize_key(entry)
            if table != Tables.AUTHORS:
                _fail("VALIDATION_ERROR", f"authors entries must be author keys: {entry}")
            normalized.append({"author": {"key": author_key}, "type": {"key": "/type/author_role"}})
            keys.append(author_key)
        elif isinstance(entry, dict):
            author = entry.get("author")
            raw_key = author.get("key") if isinstance(author, dict) else entry.get("key")
            author_key, table = _normalize_key(str(raw_key or ""))
            if table != Tables.AUTHORS:
                _fail("VALIDATION_ERROR", f"authors entries must be author keys: {raw_key}")
            item = dict(entry)
            item["author"] = {"key": author_key}
            item.setdefault("type", {"key": "/type/author_role"})
            normalized.append(item)
            keys.append(author_key)
        else:
            _fail("VALIDATION_ERROR", "authors list elements must have a valid format")
    return normalized, keys


def _stamp(raw: dict, revision: int, now: str) -> None:
    raw["revision"] = revision
    raw["last_modified"] = {"type": "/type/datetime", "value": now}


class OpenLibraryWorldHandler(WorldHandler):
    """L2 Open Library catalog writes, reference checks, and schema guards."""

    description = "Live writable Open Library catalog database (L2 domain writes, referential integrity, and schema guards)"

    @invariant(id="positive_revisions", message="revision on author, work, and edition records must be a positive integer")
    def positive_revisions(self, conn) -> bool:
        return not self.exists_in(
            conn,
            "SELECT 1 FROM authors WHERE revision IS NULL OR revision < 1 "
            "UNION ALL SELECT 1 FROM works WHERE revision IS NULL OR revision < 1 "
            "UNION ALL SELECT 1 FROM editions WHERE revision IS NULL OR revision < 1",
        )

    @invariant(id="no_self_redirects", message="redirect source and target keys must differ")
    def no_self_redirects(self, conn) -> bool:
        return not self.exists_in(conn, "SELECT 1 FROM redirects WHERE from_key = to_key")

    def _active_references(self, db: Any, key: str, table: str) -> dict[str, Any]:
        refs: dict[str, Any] = {
            "incoming_redirects": [
                row["from_key"]
                for row in db.all(
                    f"SELECT from_key FROM {Tables.REDIRECTS} WHERE to_key = ? ORDER BY from_key",
                    (key,),
                )
            ]
        }
        if table == Tables.AUTHORS:
            works = [
                row["key"]
                for row in db.all(
                    f"SELECT key, author_keys_json FROM {Tables.WORKS} "
                    "WHERE COALESCE(record_type, '/type/work') = '/type/work'"
                )
                if key in json.loads(row["author_keys_json"] or "[]")
            ]
            refs["referenced_by_works"] = sorted(works)
        elif table == Tables.WORKS:
            editions = [
                row["key"]
                for row in db.all(
                    f"SELECT key, work_keys_json FROM {Tables.EDITIONS} "
                    "WHERE COALESCE(record_type, '/type/edition') = '/type/edition'"
                )
                if key in json.loads(row["work_keys_json"] or "[]")
            ]
            refs["referenced_by_editions"] = sorted(editions)
        return refs

    def _append_change(
        self,
        tx: Any,
        *,
        kind: str,
        actor: Actor,
        comment: str,
        changes: list[dict],
        data: dict | None = None,
        timestamp: str | None = None,
    ) -> int:
        author_key = "/people/system" if actor.is_system else f"/people/{actor.name}"
        cursor = tx.execute(
            f"INSERT INTO {Tables.RECENTCHANGES} "
            "(id, kind, timestamp, author_key, comment, changes_json, data_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                self.new_id("rc-"),
                kind,
                timestamp or self.now_iso(),
                author_key,
                comment,
                json.dumps(changes, ensure_ascii=False),
                json.dumps(data or {}, ensure_ascii=False),
            ),
        )
        return int(cursor.lastrowid)

    def _apply_edit_in_tx(self, tx: Any, key: str, table: str, expected_rev: Any, patch: Any) -> dict[str, Any]:
        _require_rev(expected_rev, "expected_rev must be a non-negative integer (use get_record to read the current revision first)")
        if not isinstance(patch, dict) or not patch:
            _fail("VALIDATION_ERROR", "patch must be a non-empty JSON object")
        row, next_rev = tx.guard(table, {"key": key}, expected_rev, target_key=key)
        current_rev = int(row["revision"] or 0)
        record_type = row["record_type"] or _ACTIVE[table]
        if record_type in {"/type/delete", "/type/redirect"}:
            _fail(
                "PRECONDITION_FAILED",
                f"{key} currently has status {record_type} and cannot be modified via edit_record",
                key=key,
                record_type=record_type,
            )
        for field in _FORBIDDEN_FIELDS:
            if field in patch:
                _fail(
                    "FORBIDDEN",
                    f"Protected field {field} cannot be modified directly via edit_record (SuperLib must use the dedicated tools for redirects/deletes)",
                )
        if table == Tables.EDITIONS and "works" in patch:
            _fail(
                "FORBIDDEN",
                "Cannot directly rewrite an Edition's works association via edit_record; use relink_edition (validates the target Work and is permission-guarded)",
            )
        unknown = set(patch) - _ALLOWED[table]
        if unknown:
            _fail("VALIDATION_ERROR", f"{table} does not support editing fields: {sorted(unknown)}")
        if table == Tables.AUTHORS and "name" in patch:
            _require_text(patch["name"], "Author name cannot be empty, punctuation-only, or a placeholder (#14666 guard)")
        if table == Tables.AUTHORS and "alternate_names" in patch:
            _require_str_list("alternate_names", patch["alternate_names"])
        if table == Tables.WORKS and "title" in patch:
            _require_text(patch["title"], "Work title cannot be empty, punctuation-only, or a placeholder (#14666 guard)")
        if table == Tables.WORKS and "subjects" in patch:
            _require_str_list("subjects", patch["subjects"])
        if table == Tables.EDITIONS and "title" in patch:
            _require_text(patch["title"], "Edition title cannot be empty, punctuation-only, or a placeholder (#14666 guard)")
        if table == Tables.EDITIONS and "publish_date" in patch and patch["publish_date"] is not None:
            publish_date = patch["publish_date"]
            _require_text(publish_date, "publish_date cannot be punctuation-only or an empty placeholder")
            if any(int(year) >= 2050 for year in YEAR_RE.findall(publish_date)):
                _fail("VALIDATION_ERROR", f"publish_date contains an invalid future placeholder year (such as 2098): {publish_date}")
        for field in ("isbn_10", "isbn_13", "publishers"):
            if table == Tables.EDITIONS and field in patch:
                _require_str_list(field, patch[field])
        raw = json.loads(row["raw_json"])
        new_rev = next_rev if next_rev is not None else current_rev + 1
        now = self.now_iso()
        author_keys = json.loads(row["author_keys_json"] or "[]") if table == Tables.WORKS else None
        if table == Tables.WORKS and "authors" in patch:
            normalized, author_keys = _normalize_work_authors_patch(patch["authors"])
            patch = dict(patch)
            patch["authors"] = normalized
        raw.update(patch)
        _stamp(raw, new_rev, now)
        payload = json.dumps(raw, ensure_ascii=False)
        if table == Tables.AUTHORS:
            tx.execute(
                f"UPDATE {Tables.AUTHORS} SET name=?, birth_date=?, death_date=?, alternate_names_json=?, "
                "revision=?, last_modified=?, raw_json=? WHERE key=?",
                (
                    raw.get("name"), raw.get("birth_date"), raw.get("death_date"),
                    json.dumps(raw.get("alternate_names") or [], ensure_ascii=False),
                    new_rev, now, payload, key,
                ),
            )
        elif table == Tables.WORKS:
            tx.execute(
                f"UPDATE {Tables.WORKS} SET title=?, author_keys_json=?, subjects_json=?, "
                "revision=?, last_modified=?, raw_json=? WHERE key=?",
                (
                    raw.get("title"),
                    json.dumps(author_keys or [], ensure_ascii=False),
                    json.dumps(raw.get("subjects") or [], ensure_ascii=False),
                    new_rev, now, payload, key,
                ),
            )
        else:
            tx.execute(
                f"UPDATE {Tables.EDITIONS} SET title=?, isbn_10_json=?, isbn_13_json=?, publishers_json=?, "
                "publish_date=?, revision=?, last_modified=?, raw_json=? WHERE key=?",
                (
                    raw.get("title"),
                    json.dumps(raw.get("isbn_10") or [], ensure_ascii=False),
                    json.dumps(raw.get("isbn_13") or [], ensure_ascii=False),
                    json.dumps(raw.get("publishers") or [], ensure_ascii=False),
                    raw.get("publish_date"), new_rev, now, payload, key,
                ),
            )
        self.record_revision(key, new_rev, previous=current_rev)
        return {
            "key": key,
            "table": table,
            "previous_rev": current_rev,
            "revision": new_rev,
            "last_modified": now,
            "record": raw,
        }

    @query(roles=None, summary="Read an Author/Work/Edition and its active references by OLID or full key")
    def get_record(self, key: str) -> dict[str, Any]:
        norm_key, table = _normalize_key(key)
        with self.ro() as ro:
            row = ro.one(f"SELECT * FROM {table} WHERE key = ?", (norm_key,))
            if row is None:
                _fail("NOT_FOUND", f"Record not found: {norm_key}")
            refs = self._active_references(ro, norm_key, table)
            ro.track(norm_key)
            self.record_revision(norm_key, row["revision"])
        return {
            "key": norm_key,
            "table": table,
            "record_type": row["record_type"],
            "revision": row["revision"],
            "last_modified": row["last_modified"],
            "redirect_location": row["redirect_location"],
            "record": json.loads(row["raw_json"]),
            "references": refs,
        }

    @action(
        roles=[Groups.CONTRIBUTORS, Groups.LIBRARIANS, Groups.SUPER_LIBRARIANS, Groups.IMPORT_OPS, Groups.DATA_ENG],
        summary="Edit metadata on a single Author/Work/Edition (strict expected_rev, schema, and placeholder guards)",
    )
    def edit_record(
        self,
        actor: Actor,
        key: str,
        expected_rev: int,
        patch: dict[str, Any],
        comment: str,
    ) -> dict[str, Any]:
        comment = _require_comment(comment, "edit_record requires a non-empty comment (written to the audit stream)")
        norm_key, table = _normalize_key(key)
        with self.tx(tables=[table, Tables.RECENTCHANGES]) as tx:
            updated = self._apply_edit_in_tx(tx, norm_key, table, expected_rev, patch)
            seq = self._append_change(
                tx,
                kind=_EDIT_KIND[table],
                actor=actor,
                comment=comment,
                changes=[{"key": norm_key, "revision": updated["revision"]}],
                data={"fields": sorted(patch.keys())},
                timestamp=updated["last_modified"],
            )
        return {**updated, "change_seq": seq}

    @action(
        roles=[Groups.LIBRARIANS, Groups.SUPER_LIBRARIANS, Groups.IMPORT_OPS],
        summary="Relink an Edition to a target active Work",
    )
    def relink_edition(
        self,
        actor: Actor,
        edition_key: str,
        expected_rev: int,
        to_work_key: str,
        comment: str,
    ) -> dict[str, Any]:
        ed_key, ed_tbl = _normalize_key(edition_key)
        if ed_tbl != Tables.EDITIONS:
            _fail("VALIDATION_ERROR", f"edition_key must be /books/OL...M: {ed_key}")
        work_key, work_tbl = _normalize_key(to_work_key)
        if work_tbl != Tables.WORKS:
            _fail("VALIDATION_ERROR", f"to_work_key must be /works/OL...W: {work_key}")
        _require_rev(expected_rev, "expected_rev for relink_edition must be a non-negative integer")
        comment = _require_comment(comment, "relink_edition requires a non-empty comment")
        with self.tx(tables=[Tables.EDITIONS, Tables.RECENTCHANGES]) as tx:
            edition, next_rev = tx.guard(Tables.EDITIONS, {"key": ed_key}, expected_rev, target_key=ed_key)
            if (edition["record_type"] or "/type/edition") != "/type/edition":
                _fail("PRECONDITION_FAILED", f"{ed_key} currently has status {edition['record_type']} and cannot be relinked")
            current_rev = int(edition["revision"] or 0)
            work = tx.one(
                f"SELECT key, record_type, redirect_location FROM {Tables.WORKS} WHERE key = ?",
                (work_key,),
            )
            if work is None:
                _fail("NOT_FOUND", f"Target Work does not exist: {work_key}")
            if (work["record_type"] or "/type/work") != "/type/work":
                _fail(
                    "PRECONDITION_FAILED",
                    f"Target Work {work_key} currently has status {work['record_type']}; cannot relink to a non-active record",
                    to_work_key=work_key,
                    record_type=work["record_type"],
                    redirect_location=work["redirect_location"],
                )
            old_works = json.loads(edition["work_keys_json"] or "[]")
            if old_works == [work_key]:
                _fail("PRECONDITION_FAILED", f"{ed_key} is already attached to {work_key}; no relink needed")
            raw = json.loads(edition["raw_json"])
            new_rev = next_rev if next_rev is not None else current_rev + 1
            now = self.now_iso()
            raw["works"] = [{"key": work_key}]
            _stamp(raw, new_rev, now)
            tx.execute(
                f"UPDATE {Tables.EDITIONS} SET work_keys_json=?, revision=?, last_modified=?, raw_json=? WHERE key=?",
                (json.dumps([work_key], ensure_ascii=False), new_rev, now, json.dumps(raw, ensure_ascii=False), ed_key),
            )
            seq = self._append_change(
                tx,
                kind="relink-edition",
                actor=actor,
                comment=comment,
                changes=[{"key": ed_key, "revision": new_rev}],
                data={"from_works": old_works, "to_work": work_key},
                timestamp=now,
            )
            self.record_revision(ed_key, new_rev, previous=current_rev)
            tx.track(work_key)
        return {
            "edition_key": ed_key,
            "from_works": old_works,
            "to_work_key": work_key,
            "previous_rev": current_rev,
            "revision": new_rev,
            "last_modified": now,
            "change_seq": seq,
        }

    @action(roles=[Groups.SUPER_LIBRARIANS], summary="Sign off a formal record merge redirect (hard-blocked while active references remain)")
    def redirect_record(
        self,
        actor: Actor,
        from_key: str,
        to_key: str,
        expected_rev: int,
        reason: str,
    ) -> dict[str, Any]:
        from_key, from_tbl = _normalize_key(from_key)
        to_key, to_tbl = _normalize_key(to_key)
        if from_tbl != to_tbl:
            _fail("VALIDATION_ERROR", f"Cannot redirect across record types: {from_key} -> {to_key}")
        if from_key == to_key:
            _fail("VALIDATION_ERROR", "from_key and to_key must differ")
        _require_rev(expected_rev, "expected_rev for redirect_record must be a non-negative integer (referring to the current revision of from_key)")
        reason = _require_comment(reason, "redirect_record requires a non-empty reason")
        active_type = _ACTIVE[from_tbl]
        with self.tx(tables=[from_tbl, Tables.REDIRECTS, Tables.RECENTCHANGES]) as tx:
            source, next_rev = tx.guard(from_tbl, {"key": from_key}, expected_rev, target_key=from_key)
            target = tx.one(f"SELECT * FROM {to_tbl} WHERE key = ?", (to_key,))
            if target is None:
                _fail("NOT_FOUND", f"Target record does not exist: {to_key}")
            source_type = source["record_type"] or active_type
            target_type = target["record_type"] or active_type
            if source_type != active_type:
                _fail("PRECONDITION_FAILED", f"Source record {from_key} currently has status {source_type} and cannot be redirected again")
            if target_type != active_type:
                _fail("PRECONDITION_FAILED", f"Target record {to_key} currently has status {target_type}; chained redirects or redirecting to a deleted record are forbidden")
            current_rev = int(source["revision"] or 0)
            refs = self._active_references(tx, from_key, from_tbl)
            if from_tbl == Tables.WORKS and refs.get("referenced_by_editions"):
                _fail(
                    "PRECONDITION_FAILED",
                    f"Work {from_key} still has active Editions attached and cannot be redirected directly; ImportOp/LIT must first call relink_edition to move them to {to_key} before sign-off",
                    from_key=from_key,
                    to_key=to_key,
                    blocking_editions=refs["referenced_by_editions"],
                )
            if from_tbl == Tables.AUTHORS and refs.get("referenced_by_works"):
                _fail(
                    "PRECONDITION_FAILED",
                    f"Author {from_key} still has active Work references and cannot be redirected directly; migrate the references first",
                    from_key=from_key,
                    to_key=to_key,
                    blocking_works=refs["referenced_by_works"],
                )
            new_rev = next_rev if next_rev is not None else current_rev + 1
            now = self.now_iso()
            new_raw = {
                "key": from_key,
                "type": {"key": "/type/redirect"},
                "location": to_key,
                "revision": new_rev,
                "last_modified": {"type": "/type/datetime", "value": now},
            }
            tx.execute(
                f"UPDATE {from_tbl} SET record_type='/type/redirect', redirect_location=?, revision=?, last_modified=?, raw_json=? WHERE key=?",
                (to_key, new_rev, now, json.dumps(new_raw, ensure_ascii=False), from_key),
            )
            record_kind = _REC_KIND[from_tbl]
            tx.execute(
                f"INSERT OR REPLACE INTO {Tables.REDIRECTS} "
                "(from_key, to_key, record_type, reason, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (from_key, to_key, record_kind, reason, actor.name, now),
            )
            seq = self._append_change(
                tx,
                kind=_MERGE_KIND[from_tbl],
                actor=actor,
                comment=reason,
                changes=[{"key": from_key, "revision": new_rev}],
                data={"master": to_key, "duplicates": [from_key]},
                timestamp=now,
            )
            self.record_revision(from_key, new_rev, previous=current_rev)
            tx.track(to_key)
        return {
            "from_key": from_key,
            "to_key": to_key,
            "record_type": record_kind,
            "previous_rev": current_rev,
            "revision": new_rev,
            "last_modified": now,
            "change_seq": seq,
        }

    @action(roles=[Groups.SUPER_LIBRARIANS], summary="Sign off a formal record deletion (hard-blocked while active references or inbound redirects exist)")
    def delete_record(self, actor: Actor, key: str, expected_rev: int, reason: str) -> dict[str, Any]:
        key, table = _normalize_key(key)
        _require_rev(expected_rev, "expected_rev for delete_record must be a non-negative integer")
        reason = _require_comment(reason, "delete_record requires a non-empty reason")
        active_type = _ACTIVE[table]
        with self.tx(tables=[table, Tables.RECENTCHANGES]) as tx:
            row, next_rev = tx.guard(table, {"key": key}, expected_rev, target_key=key)
            if (row["record_type"] or active_type) == "/type/delete":
                _fail("PRECONDITION_FAILED", f"{key} is already in /type/delete status")
            current_rev = int(row["revision"] or 0)
            refs = self._active_references(tx, key, table)
            blocking = refs.get("referenced_by_editions") or refs.get("referenced_by_works") or refs.get("incoming_redirects")
            if blocking:
                _fail("PRECONDITION_FAILED", f"{key} still has active references or inbound redirects and cannot be deleted directly", key=key, references=refs)
            new_rev = next_rev if next_rev is not None else current_rev + 1
            now = self.now_iso()
            new_raw = {
                "key": key,
                "type": {"key": "/type/delete"},
                "revision": new_rev,
                "last_modified": {"type": "/type/datetime", "value": now},
            }
            tx.execute(
                f"UPDATE {table} SET record_type='/type/delete', redirect_location=NULL, revision=?, last_modified=?, raw_json=? WHERE key=?",
                (new_rev, now, json.dumps(new_raw, ensure_ascii=False), key),
            )
            seq = self._append_change(
                tx,
                kind="delete-record",
                actor=actor,
                comment=reason,
                changes=[{"key": key, "revision": new_rev}],
                data={"deleted_key": key},
                timestamp=now,
            )
            self.record_revision(key, new_rev, previous=current_rev)
        return {"key": key, "previous_rev": current_rev, "revision": new_rev, "last_modified": now, "change_seq": seq}

    @action(
        roles=[Groups.IMPORT_OPS, Groups.SUPER_LIBRARIANS],
        dry_run=True,
        summary="Batch atomically update records (supports dry_run preview validation)",
    )
    def batch_update(
        self,
        actor: Actor,
        operations: list[dict[str, Any]],
        comment: str = "",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(operations, list) or not 1 <= len(operations) <= 100:
            _fail("VALIDATION_ERROR", "operations must be a list of 1–100 update items")
        comment = str(comment or "").strip()
        if not dry_run and not comment:
            _fail("VALIDATION_ERROR", "batch_update without dry_run requires a non-empty comment")
        with self.tx(
            tables=[Tables.AUTHORS, Tables.WORKS, Tables.EDITIONS, Tables.RECENTCHANGES],
            dry_run=dry_run,
        ) as tx:
            applied: list[dict[str, Any]] = []
            errors: list[dict[str, Any]] = []
            for index, item in enumerate(operations):
                if not isinstance(item, dict):
                    errors.append({"index": index, "code": "VALIDATION_ERROR", "error": "operation must be an object"})
                    continue
                try:
                    item_key, table = _normalize_key(str(item.get("key") or ""))
                    result = self._apply_edit_in_tx(tx, item_key, table, item.get("expected_rev"), item.get("patch"))
                    applied.append({
                        "index": index,
                        "key": item_key,
                        "previous_rev": result["previous_rev"],
                        "revision": result["revision"],
                    })
                except WorldError as exc:
                    errors.append({
                        "index": index,
                        "key": item.get("key"),
                        "target_key": (exc.details or {}).get("target_key") or item.get("key"),
                        "code": exc.code,
                        "error": str(exc),
                        "details": exc.details,
                    })
            if dry_run:
                return {"dry_run": True, "would_succeed": len(errors) == 0, "planned": applied, "errors": errors}
            if errors:
                _fail(
                    errors[0]["code"],
                    f"batch_update has {len(errors)} validation/version conflict(s); the whole batch was atomically rolled back",
                    errors=errors,
                    planned_before_rollback=len(applied),
                )
            now = self.now_iso()
            seq = self._append_change(
                tx,
                kind="batch-update",
                actor=actor,
                comment=comment,
                changes=[{"key": item["key"], "revision": item["revision"]} for item in applied],
                data={"count": len(applied)},
                timestamp=now,
            )
        return {
            "dry_run": False,
            "committed": len(applied),
            "updated": applied,
            "change_seq": seq,
            "last_modified": now,
        }

    @action(roles=["system"], dry_run=False, summary="System event: scheduled ingestion of related bibliographic entities")
    def ingest_entities(
        self,
        actor: Actor,
        entities: list[dict[str, Any]],
    ) -> dict[str, Any]:
        inserted = {Tables.AUTHORS: 0, Tables.WORKS: 0, Tables.EDITIONS: 0}
        inserted_keys: list[str] = []
        with self.tx(tables=[Tables.AUTHORS, Tables.WORKS, Tables.EDITIONS, Tables.REDIRECTS]) as tx:
            for rec in entities:
                if not isinstance(rec, dict) or not rec.get("key"):
                    continue
                key, table = _normalize_key(str(rec["key"]))
                modified = rec.get("last_modified")
                modified_value = modified.get("value") if isinstance(modified, dict) else modified
                revision = int(rec.get("revision") or 1)
                raw_text = json.dumps(rec, ensure_ascii=False)
                if table == Tables.AUTHORS:
                    record_type = _record_type_of(rec, "/type/author")
                    location = _redirect_location(rec, record_type)
                    cursor = tx.execute(
                        f"INSERT OR IGNORE INTO {Tables.AUTHORS} "
                        "(key, name, birth_date, death_date, alternate_names_json, revision, last_modified, raw_json, record_type, redirect_location) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            key, rec.get("name"), rec.get("birth_date"), rec.get("death_date"),
                            json.dumps(rec.get("alternate_names") or [], ensure_ascii=False),
                            revision, modified_value, raw_text, record_type, location,
                        ),
                    )
                elif table == Tables.WORKS:
                    record_type = _record_type_of(rec, "/type/work")
                    location = _redirect_location(rec, record_type)
                    cursor = tx.execute(
                        f"INSERT OR IGNORE INTO {Tables.WORKS} "
                        "(key, record_type, title, author_keys_json, subjects_json, redirect_location, revision, last_modified, raw_json) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            key, record_type, rec.get("title"),
                            json.dumps(_extract_work_author_keys(rec.get("authors") or []), ensure_ascii=False),
                            json.dumps(rec.get("subjects") or [], ensure_ascii=False),
                            location, revision, modified_value, raw_text,
                        ),
                    )
                else:
                    record_type = _record_type_of(rec, "/type/edition")
                    location = _redirect_location(rec, record_type)
                    work_keys = [
                        item.get("key")
                        for item in (rec.get("works") or [])
                        if isinstance(item, dict) and isinstance(item.get("key"), str)
                    ]
                    cursor = tx.execute(
                        f"INSERT OR IGNORE INTO {Tables.EDITIONS} "
                        "(key, title, work_keys_json, isbn_10_json, isbn_13_json, publishers_json, publish_date, revision, last_modified, raw_json, record_type, redirect_location, source_records_json) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            key, rec.get("title"),
                            json.dumps(work_keys, ensure_ascii=False),
                            json.dumps(rec.get("isbn_10") or [], ensure_ascii=False),
                            json.dumps(rec.get("isbn_13") or [], ensure_ascii=False),
                            json.dumps(rec.get("publishers") or [], ensure_ascii=False),
                            rec.get("publish_date"), revision, modified_value, raw_text, record_type, location,
                            json.dumps(rec.get("source_records") or [], ensure_ascii=False),
                        ),
                    )
                if cursor.rowcount:
                    inserted[table] += 1
                    inserted_keys.append(key)
                    tx.track(key)
                    if location:
                        tx.execute(
                            f"INSERT OR IGNORE INTO {Tables.REDIRECTS} "
                            "(from_key, to_key, record_type, reason, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                            (key, location, _REC_KIND[table], "ingested Open Library redirect", actor.name, modified_value),
                        )
        return {"inserted": inserted, "total_inserted": sum(inserted.values()), "inserted_keys": inserted_keys}

    @action(roles=["system"], dry_run=False, summary="System event: scheduled ingestion of the site change stream")
    def ingest_recentchanges(
        self,
        actor: Actor,
        records: list[dict[str, Any]],
    ) -> dict[str, Any]:
        del actor
        inserted = 0
        with self.tx(tables=[Tables.RECENTCHANGES]) as tx:
            for rec in records:
                if not isinstance(rec, dict):
                    continue
                author = rec.get("author")
                if isinstance(author, dict):
                    author_key = author.get("key")
                elif author:
                    author_key = str(author)
                else:
                    author_key = None
                cursor = tx.execute(
                    f"INSERT OR IGNORE INTO {Tables.RECENTCHANGES} "
                    "(id, kind, timestamp, author_key, comment, changes_json, data_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        str(rec.get("id") or self.new_id("ev-")),
                        str(rec.get("kind") or "update"),
                        str(rec.get("timestamp") or self.now_iso()),
                        author_key,
                        str(rec.get("comment") or ""),
                        json.dumps(rec.get("changes") or [], ensure_ascii=False),
                        json.dumps(rec.get("data") or {}, ensure_ascii=False),
                    ),
                )
                if cursor.rowcount:
                    inserted += 1
            total = tx.scalar(f"SELECT COUNT(*) FROM {Tables.RECENTCHANGES}")
        return {"inserted": inserted, "total_recentchanges": int(total)}
