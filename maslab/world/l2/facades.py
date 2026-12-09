"""Transaction, document, and workspace facades for an L2 handler."""
from __future__ import annotations

import base64
import sqlite3
from typing import Any

from maslab.protocol.errors import WorldError
from maslab.world.l2.types import _current_call
from maslab.world.store import (
    format_target_key,
    is_sqlite_auth_error,
    sql_row_to_json,
)


def _constraint_kind(message: str) -> str:
    lowered = message.lower()
    if "unique constraint" in lowered:
        return "unique_violation"
    if "not null" in lowered:
        return "not_null_violation"
    if "foreign key" in lowered:
        return "foreign_key_violation"
    if "check constraint" in lowered:
        return "check_violation"
    return "constraint_violation"


def _execute_sql(conn: sqlite3.Connection, sql: str, params: Any) -> sqlite3.Cursor:
    try:
        return conn.execute(sql, params)
    except sqlite3.IntegrityError as exc:
        raise WorldError(
            "CONSTRAINT",
            str(exc),
            details={"constraint_type": _constraint_kind(str(exc)), "sqlite_error": str(exc)},
        ) from exc
    except sqlite3.DatabaseError as exc:
        if is_sqlite_auth_error(exc):
            raise WorldError(
                "FORBIDDEN",
                f"SQL 越权操作: {exc}",
                details={"reason": "sql_authorizer_denied"},
            ) from exc
        raise


def _json_cell(value: Any) -> Any:
    if isinstance(value, bytes):
        return {"$blob": base64.b64encode(value).decode("ascii")}
    return value


class TxContext:
    """Write transaction bound to the active ``WorldHandler`` call."""

    def __init__(self, handler: WorldHandler, conn: sqlite3.Connection, dry_run: bool) -> None:
        self._handler = handler
        self.conn = conn
        self.dry_run = dry_run

    def guard(
        self,
        table: str,
        key: dict[str, Any],
        expected_rev: Any = None,
        *,
        target_key: str | None = None,
    ) -> tuple[dict[str, Any], int | None]:
        """Lock a row, enforce optimistic revision checks, and record ``target_keys``."""
        store = self._handler.store
        if store is None:
            raise WorldError("CONFIG_ERROR", "当前场景未配置 world.database")
        row, next_rev = store.guard_write(self.conn, table, key, expected_rev, target_key=target_key)
        token = target_key or format_target_key(table, key)
        self._handler.track(token)
        return sql_row_to_json(row), next_rev

    def track(self, target_key: str) -> str:
        return self._handler.track(target_key)

    def track_row(self, table: str, key: dict[str, Any]) -> str:
        return self._handler.track_row(table, key)

    def execute(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
        return _execute_sql(self.conn, sql, params)

    def one(self, sql: str, params: Any = ()) -> dict[str, Any] | None:
        row = self.execute(sql, params).fetchone()
        if row is None:
            return None
        return sql_row_to_json(row)

    def all(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        return [sql_row_to_json(row) for row in self.execute(sql, params).fetchall()]

    def scalar(self, sql: str, params: Any = ()) -> Any:
        row = self.execute(sql, params).fetchone()
        if row is None:
            return None
        return _json_cell(row[0])

    def exists(self, sql: str, params: Any = ()) -> bool:
        return self.execute(sql, params).fetchone() is not None


class ReadContext:
    """Read-only connection guarded by ``readonly_sql_authorizer``."""

    def __init__(self, handler: WorldHandler, conn: sqlite3.Connection) -> None:
        self._handler = handler
        self.conn = conn

    def track(self, target_key: str) -> str:
        return self._handler.track(target_key)

    def track_row(self, table: str, key: dict[str, Any]) -> str:
        return self._handler.track_row(table, key)

    def execute(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
        return _execute_sql(self.conn, sql, params)

    def one(self, sql: str, params: Any = ()) -> dict[str, Any] | None:
        row = self.execute(sql, params).fetchone()
        if row is None:
            return None
        return sql_row_to_json(row)

    def all(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        return [sql_row_to_json(row) for row in self.execute(sql, params).fetchall()]

    def scalar(self, sql: str, params: Any = ()) -> Any:
        row = self.execute(sql, params).fetchone()
        if row is None:
            return None
        return _json_cell(row[0])

    def exists(self, sql: str, params: Any = ()) -> bool:
        return self.execute(sql, params).fetchone() is not None


class DocsFacade:
    """Privileged ``DocumentStore`` access for handler code.

    ``exists`` returns the boolean content predicate (``matched``), so
    ``if self.docs.exists("reports/x", contains="OK")`` is the normal check.
    ``exists_detail`` returns the full store payload. Mutating calls honor the
    active operation's ``dry_run`` and refuse to run inside ``@query`` / ``@guard``.
    Actor name is preserved for ``owner`` / ``updated_by``; ``is_system`` is set
    so handler code is not blocked by L1 ACLs unless ``enforce_l1=True``.
    """

    def __init__(self, handler: WorldHandler) -> None:
        self._handler = handler

    def _store(self) -> DocumentStore:
        store = self._handler._doc_store
        if store is None:
            raise WorldError("BAD_REQUEST", "当前场景未启用受控文档存储 (world.documents)")
        return store

    def _actor(self, enforce_l1: bool) -> dict[str, Any]:
        state = _current_call()
        if state is None:
            return {"agent_id": None, "name": "system", "group_names": [], "is_system": True}
        actor = state.actor.to_dict()
        if not enforce_l1:
            actor["is_system"] = True
        return actor

    def _dry_run(self, dry_run: bool | None) -> bool:
        if dry_run is not None:
            if type(dry_run) is not bool:
                raise WorldError(
                    "VALIDATION_ERROR",
                    "dry_run 必须是布尔值",
                    details={"param": "dry_run", "expected": "boolean"},
                )
            return dry_run
        state = _current_call()
        return bool(state.dry_run) if state is not None else False

    def _ensure_writable(self) -> None:
        state = _current_call()
        if state is not None and state.read_only:
            raise WorldError(
                "FORBIDDEN",
                "只读操作不能修改受控文档",
                details={"reason": "read_only_violation"},
            )

    def _track(self, doc_id: str) -> None:
        if isinstance(doc_id, str) and doc_id:
            self._handler.track(f"doc:{doc_id}")

    def list(
        self,
        collection: str | None = None,
        owner: str | None = None,
        prefix: str | None = None,
        *,
        enforce_l1: bool = False,
    ) -> dict[str, Any]:
        result = self._store().list_docs(
            self._actor(enforce_l1),
            collection=collection,
            owner=owner,
            prefix=prefix,
        )
        for item in result.get("documents") or []:
            if isinstance(item, dict) and isinstance(item.get("doc_id"), str):
                self._track(item["doc_id"])
        return result

    def exists(
        self,
        doc_id: str,
        *,
        contains: str | None = None,
        regex: str | None = None,
        min_bytes: int | None = None,
        enforce_l1: bool = False,
    ) -> bool:
        """Return True when the document exists and every content assertion matches."""
        detail = self.exists_detail(
            doc_id,
            contains=contains,
            regex=regex,
            min_bytes=min_bytes,
            enforce_l1=enforce_l1,
        )
        return bool(detail.get("matched"))

    def exists_detail(
        self,
        doc_id: str,
        *,
        contains: str | None = None,
        regex: str | None = None,
        min_bytes: int | None = None,
        enforce_l1: bool = False,
    ) -> dict[str, Any]:
        self._track(doc_id)
        return self._store().exists_doc(
            self._actor(enforce_l1),
            doc_id,
            contains=contains,
            regex=regex,
            min_bytes=min_bytes,
        )

    def read(
        self,
        doc_id: str,
        *,
        start_line: int | None = None,
        end_line: int | None = None,
        enforce_l1: bool = False,
    ) -> dict[str, Any]:
        self._track(doc_id)
        return self._store().read_doc(
            self._actor(enforce_l1),
            doc_id,
            start_line=start_line,
            end_line=end_line,
        )

    def search(
        self,
        query_text: str,
        *,
        doc_id: str | None = None,
        collection: str | None = None,
        regex: bool = False,
        limit: int = 50,
        enforce_l1: bool = False,
    ) -> dict[str, Any]:
        if doc_id:
            self._track(doc_id)
        result = self._store().search_docs(
            self._actor(enforce_l1),
            query_text,
            doc_id=doc_id,
            collection=collection,
            regex=regex,
            limit=limit,
        )
        for found in result.get("doc_ids") or []:
            if isinstance(found, str):
                self._track(found)
        return result

    def history(self, doc_id: str, *, limit: int = 20, enforce_l1: bool = False) -> dict[str, Any]:
        self._track(doc_id)
        return self._store().history_doc(self._actor(enforce_l1), doc_id, limit=limit)

    def create(
        self,
        collection: str,
        name: str,
        content: str,
        *,
        format: str = "markdown",
        title: str = "",
        dry_run: bool | None = None,
        enforce_l1: bool = False,
    ) -> dict[str, Any]:
        store = self._store()
        self._ensure_writable()
        result = store.create_doc(
            self._actor(enforce_l1),
            collection,
            name,
            content,
            fmt=format,
            title=title,
            dry_run=self._dry_run(dry_run),
        )
        doc_id = result.get("doc_id")
        if isinstance(doc_id, str):
            self._track(doc_id)
        return result

    def write(
        self,
        doc_id: str,
        content: str,
        *,
        expected_rev: Any = None,
        summary: str = "",
        dry_run: bool | None = None,
        enforce_l1: bool = False,
    ) -> dict[str, Any]:
        store = self._store()
        self._ensure_writable()
        self._track(doc_id)
        return store.write_doc(
            self._actor(enforce_l1),
            doc_id,
            content,
            expected_rev=expected_rev,
            summary=summary,
            dry_run=self._dry_run(dry_run),
        )

    def patch(
        self,
        doc_id: str,
        target: str,
        replacement: str,
        *,
        expected_rev: Any = None,
        replace_all: bool = False,
        summary: str = "",
        dry_run: bool | None = None,
        enforce_l1: bool = False,
    ) -> dict[str, Any]:
        store = self._store()
        self._ensure_writable()
        self._track(doc_id)
        return store.patch_doc(
            self._actor(enforce_l1),
            doc_id,
            target,
            replacement,
            expected_rev=expected_rev,
            replace_all=replace_all,
            summary=summary,
            dry_run=self._dry_run(dry_run),
        )

    def append(
        self,
        doc_id: str,
        content: str,
        *,
        expected_rev: Any = None,
        summary: str = "",
        dry_run: bool | None = None,
        enforce_l1: bool = False,
    ) -> dict[str, Any]:
        store = self._store()
        self._ensure_writable()
        self._track(doc_id)
        return store.append_doc(
            self._actor(enforce_l1),
            doc_id,
            content,
            expected_rev=expected_rev,
            summary=summary,
            dry_run=self._dry_run(dry_run),
        )

    def delete(
        self,
        doc_id: str,
        *,
        expected_rev: Any = None,
        dry_run: bool | None = None,
        enforce_l1: bool = False,
    ) -> dict[str, Any]:
        store = self._store()
        self._ensure_writable()
        self._track(doc_id)
        return store.delete_doc(
            self._actor(enforce_l1),
            doc_id,
            expected_rev=expected_rev,
            dry_run=self._dry_run(dry_run),
        )

    def lock(self, doc_id: str, *, reason: str = "", dry_run: bool | None = None) -> dict[str, Any]:
        store = self._store()
        self._ensure_writable()
        self._track(doc_id)
        actor_name = self._actor(False).get("name") or "system"
        return store.lock_doc(doc_id, actor_name=str(actor_name), reason=reason, dry_run=self._dry_run(dry_run))

    def unlock(self, doc_id: str, *, reason: str = "", dry_run: bool | None = None) -> dict[str, Any]:
        store = self._store()
        self._ensure_writable()
        self._track(doc_id)
        actor_name = self._actor(False).get("name") or "system"
        return store.unlock_doc(doc_id, actor_name=str(actor_name), reason=reason, dry_run=self._dry_run(dry_run))


class WorkspacesFacade:
    """Privileged read access to committed workspace artifacts for an L2 handler."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler

    def _store(self) -> Any:
        store = getattr(self._handler, "_workspace_store", None)
        if store is None:
            raise WorldError("CONFIG_ERROR", "当前场景未配置 workspaces")
        return store

    def exists(self, workspace: str, artifact_id: str) -> bool:
        return bool(self._store().exists_artifact(workspace, artifact_id))

    def meta(self, workspace: str, artifact_id: str) -> dict[str, Any] | None:
        return self._store().meta_artifact(workspace, artifact_id)

    def read_text(self, workspace: str, artifact_id: str, max_bytes: int = 32768) -> str:
        return self._store().read_text_artifact(workspace, artifact_id, max_bytes=max_bytes)

    def list(self, workspace: str | None = None, prefix: str | None = None) -> list[dict[str, Any]]:
        return list(self._store().list_artifacts(workspace, prefix))
