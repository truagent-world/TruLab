"""Transaction, document, and workspace-file facades for an L2 handler."""
from __future__ import annotations

import base64
import errno
import hashlib
import os
import sqlite3
import stat
from pathlib import Path
from typing import Any, Callable

from maslab.protocol.errors import RegistryError, WorldError
from maslab.world.l2.types import _current_call
from maslab.world.store import (
    check_under,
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


class FilesFacade:
    """Read-only access limited to ``public/`` and ``channels/<logical-name>/``.

    Optional resolvers map those logical roots onto controller-owned directories.
    Without a resolver, paths stay under ``run_dir/public`` and ``run_dir/channels``.
    """

    def __init__(
        self,
        handler: WorldHandler,
        *,
        channel_dir_resolver: Callable[[str], Path | None] | None = None,
        public_dir_resolver: Callable[[], Path | None] | None = None,
    ) -> None:
        self._handler = handler
        self._channel_dir_resolver = channel_dir_resolver
        self._public_dir_resolver = public_dir_resolver

    def _reject(self, rel: Any, reason: str) -> None:
        message = f"文件路径不在允许的只读工作区 (public/ 或 channels/) 内: {rel}"
        if reason == "path_symlink_or_escape":
            message = f"文件路径越出只读工作区或包含符号链接: {rel}"
        raise WorldError(
            "FORBIDDEN",
            message,
            details={"reason": reason, "path": rel if isinstance(rel, str) else str(rel)},
        )

    def _workspace_root_allowed(self, root: Path, run_dir: Path) -> bool:
        """True when ``root`` is not a symlink and stays inside ``run_dir``.

        ``check_under`` is lexical, so a resolved run directory and a path that
        still travels through an ancestor symlink (``/var`` -> ``/private/var``)
        would disagree. Fall back to the resolved path, then reject any symlink
        at or below the run directory.
        """
        if root.is_symlink():
            return False
        try:
            check_under(root, run_dir)
            return True
        except RegistryError:
            pass
        try:
            check_under(root.resolve(), run_dir)
        except (RegistryError, OSError):
            return False
        boundary = run_dir.resolve()
        probe = root.absolute()
        while probe != probe.parent:
            try:
                if probe.resolve() == boundary:
                    return True
            except OSError:
                return False
            if probe.is_symlink():
                return False
            probe = probe.parent
        return False

    def _resolve(self, rel: str) -> tuple[Path, tuple[str, ...]]:
        if (
            not isinstance(rel, str)
            or not rel
            or len(rel) > 1024
            or "\\" in rel
            or "\x00" in rel
            or ":" in rel
            or rel.startswith("/")
        ):
            self._reject(rel, "path_outside_workspace")
        parts = rel.split("/")
        if (
            any(part in ("", ".", "..") or part.startswith(".") for part in parts)
            or len(parts) < 2
            or parts[0] not in {"public", "channels"}
        ):
            self._reject(rel, "path_outside_workspace")
        run_dir = self._handler.run_dir
        if run_dir is None:
            raise WorldError("CONFIG_ERROR", "当前场景未配置运行目录")
        if parts[0] == "public":
            base_root = self._public_dir_resolver() if self._public_dir_resolver else None
            root = Path(base_root) if base_root is not None else (run_dir / "public")
            if not self._workspace_root_allowed(root, run_dir):
                self._reject(rel, "path_symlink_or_escape")
            return root, tuple(parts[1:])
        if len(parts) < 3:
            self._reject(rel, "path_outside_workspace")
        resolved_ch = self._channel_dir_resolver(parts[1]) if self._channel_dir_resolver else None
        if resolved_ch is not None:
            root = Path(resolved_ch)
            if not self._workspace_root_allowed(root, run_dir):
                self._reject(rel, "path_symlink_or_escape")
            if root.exists():
                try:
                    check_under(root, root.parent)
                except RegistryError:
                    self._reject(rel, "path_symlink_or_escape")
            return root, tuple(parts[2:])
        channels_root = run_dir / "channels"
        if channels_root.is_symlink():
            self._reject(rel, "path_symlink_or_escape")
        root = channels_root / parts[1]
        if not self._workspace_root_allowed(root, run_dir):
            self._reject(rel, "path_symlink_or_escape")
        return root, tuple(parts[2:])

    def _map_open_error(self, rel_label: str, exc: OSError) -> None:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            self._reject(rel_label, "path_symlink_or_escape")
        raise WorldError("NOT_FOUND", f"文件不存在: {rel_label}", details={"path": rel_label}) from exc

    def _open_regular_nofollow(self, root: Path, rel_parts: tuple[str, ...], rel_label: str) -> tuple[int, os.stat_result]:
        """Open one regular file by walking ``dir_fd`` + ``O_NOFOLLOW`` from a verified root."""
        run_dir = self._handler.run_dir
        if run_dir is None:
            raise WorldError("CONFIG_ERROR", "当前场景未配置运行目录")
        if not rel_parts or any(part in ("", ".", "..") or part.startswith(".") for part in rel_parts):
            self._reject(rel_label, "path_symlink_or_escape")
        if not self._workspace_root_allowed(root, run_dir):
            self._reject(rel_label, "path_symlink_or_escape")
        open_root = root.resolve()
        dir_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
        file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        parent = -1
        fd = -1
        try:
            try:
                parent = os.open(open_root, dir_flags)
            except OSError as exc:
                self._map_open_error(rel_label, exc)
            for part in rel_parts[:-1]:
                try:
                    child = os.open(part, dir_flags, dir_fd=parent)
                except OSError as exc:
                    self._map_open_error(rel_label, exc)
                os.close(parent)
                parent = child
            try:
                fd = os.open(rel_parts[-1], file_flags, dir_fd=parent)
            except OSError as exc:
                self._map_open_error(rel_label, exc)
            try:
                info = os.fstat(fd)
            except OSError as exc:
                self._map_open_error(rel_label, exc)
            if not stat.S_ISREG(info.st_mode):
                raise WorldError("NOT_FOUND", f"文件不存在: {rel_label}", details={"path": rel_label})
            owned = fd
            fd = -1
            return owned, info
        finally:
            if fd >= 0:
                os.close(fd)
            if parent >= 0:
                os.close(parent)

    def _read_fd(self, fd: int, info: os.stat_result, rel: str, max_bytes: int, *, what: str) -> bytes:
        try:
            if info.st_size > max_bytes:
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"文件超过{what}上限: {rel}",
                    details={"path": rel, "size_bytes": int(info.st_size), "max_bytes": max_bytes},
                )
            with os.fdopen(fd, "rb", closefd=False) as handle:
                data = handle.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"文件超过{what}上限: {rel}",
                    details={"path": rel, "size_bytes": len(data), "max_bytes": max_bytes},
                )
            return data
        finally:
            os.close(fd)

    def exists(self, rel: str) -> bool:
        """Return True when ``rel`` is an existing regular file inside the read-only workspace."""
        root, parts = self._resolve(rel)
        try:
            fd, _info = self._open_regular_nofollow(root, parts, rel)
        except WorldError as exc:
            if exc.code == "NOT_FOUND":
                return False
            raise
        os.close(fd)
        return True

    def stat(self, rel: str) -> dict[str, Any]:
        root, parts = self._resolve(rel)
        fd, info = self._open_regular_nofollow(root, parts, rel)
        os.close(fd)
        return {"path": rel, "size_bytes": int(info.st_size), "mtime": float(info.st_mtime)}

    def read_text(self, rel: str, *, max_bytes: int = 65536) -> str:
        if type(max_bytes) is not int or max_bytes < 0:
            raise WorldError("VALIDATION_ERROR", "max_bytes 必须是非负整数", details={"param": "max_bytes"})
        root, parts = self._resolve(rel)
        fd, info = self._open_regular_nofollow(root, parts, rel)
        data = self._read_fd(fd, info, rel, max_bytes, what="读取")
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WorldError("VALIDATION_ERROR", f"文件不是有效的 UTF-8 文本: {rel}", details={"path": rel}) from exc

    def sha256(self, rel: str, *, max_bytes: int = 64 * 1024 * 1024) -> str:
        if type(max_bytes) is not int or max_bytes < 0:
            raise WorldError("VALIDATION_ERROR", "max_bytes 必须是非负整数", details={"param": "max_bytes"})
        root, parts = self._resolve(rel)
        fd, info = self._open_regular_nofollow(root, parts, rel)
        try:
            if info.st_size > max_bytes:
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"文件超过哈希上限: {rel}",
                    details={"path": rel, "size_bytes": int(info.st_size), "max_bytes": max_bytes},
                )
            digest = hashlib.sha256()
            remaining = max_bytes
            with os.fdopen(fd, "rb", closefd=False) as handle:
                while True:
                    chunk = handle.read(1024 * 1024)
                    if not chunk:
                        break
                    if len(chunk) > remaining:
                        raise WorldError(
                            "VALIDATION_ERROR",
                            f"文件超过哈希上限: {rel}",
                            details={"path": rel, "max_bytes": max_bytes},
                        )
                    remaining -= len(chunk)
                    digest.update(chunk)
            return digest.hexdigest()
        finally:
            os.close(fd)

    def _event_payload_parts(self, events_root: Path, payload_path: str) -> tuple[str, ...]:
        candidate = Path(payload_path)
        if ".." in candidate.parts:
            raise WorldError(
                "FORBIDDEN",
                f"事件载荷路径越出 .events/ 目录或包含符号链接: {payload_path}",
                details={"reason": "path_symlink_or_escape", "path": payload_path},
            )
        run_dir = self._handler.run_dir
        if run_dir is None or not self._workspace_root_allowed(events_root, run_dir):
            raise WorldError(
                "FORBIDDEN",
                "事件载荷目录不能是符号链接",
                details={"reason": "path_symlink_or_escape", "path": payload_path},
            )
        if candidate.is_absolute():
            resolved_events = events_root.resolve()
            anchor = next(
                (anc for anc in candidate.parents if not anc.is_symlink() and anc.resolve() == resolved_events),
                None,
            )
            if anchor is None:
                raise WorldError(
                    "FORBIDDEN",
                    f"事件载荷路径越出 .events/ 目录或包含符号链接: {payload_path}",
                    details={"reason": "path_symlink_or_escape", "path": payload_path},
                )
            rel_parts = candidate.relative_to(anchor).parts
        else:
            rel_parts = candidate.parts
        if any(part in ("", ".", "..") or part.startswith(".") for part in rel_parts):
            raise WorldError(
                "FORBIDDEN",
                f"事件载荷路径越出 .events/ 目录或包含符号链接: {payload_path}",
                details={"reason": "path_symlink_or_escape", "path": payload_path},
            )
        return rel_parts

    def read_event_payload(self, payload_path: str, *, max_bytes: int = 16 * 1024 * 1024) -> str:
        """Read a controller-staged event payload under ``run_dir/.events`` during system calls."""
        state = _current_call()
        if state is None or not state.actor.is_system:
            raise WorldError(
                "FORBIDDEN",
                "仅系统事件调用允许读取事件载荷文件",
                details={"reason": "system_only_event_payload"},
            )
        if type(max_bytes) is not int or max_bytes < 0:
            raise WorldError("VALIDATION_ERROR", "max_bytes 必须是非负整数", details={"param": "max_bytes"})
        if not isinstance(payload_path, str) or not payload_path or "\x00" in payload_path:
            raise WorldError(
                "FORBIDDEN",
                "事件载荷路径不合法",
                details={"reason": "path_outside_events", "path": str(payload_path)},
            )
        run_dir = self._handler.run_dir
        if run_dir is None:
            raise WorldError("CONFIG_ERROR", "当前场景未配置运行目录")
        events_root = run_dir / ".events"
        rel_parts = self._event_payload_parts(events_root, payload_path)
        if not rel_parts:
            raise WorldError("NOT_FOUND", f"事件载荷文件不存在: {payload_path}", details={"path": payload_path})
        try:
            fd, info = self._open_regular_nofollow(events_root, rel_parts, payload_path)
        except WorldError as exc:
            if exc.code == "NOT_FOUND":
                raise WorldError("NOT_FOUND", f"事件载荷文件不存在: {payload_path}", details={"path": payload_path}) from exc
            if exc.code == "FORBIDDEN":
                raise WorldError(
                    "FORBIDDEN",
                    f"事件载荷路径越出 .events/ 目录或包含符号链接: {payload_path}",
                    details={"reason": "path_symlink_or_escape", "path": payload_path},
                ) from exc
            raise
        try:
            if info.st_size > max_bytes:
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"事件载荷文件超过读取上限: {payload_path}",
                    details={"path": payload_path, "size_bytes": int(info.st_size), "max_bytes": max_bytes},
                )
            with os.fdopen(fd, "rb", closefd=False) as handle:
                data = handle.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"事件载荷文件超过读取上限: {payload_path}",
                    details={"path": payload_path, "size_bytes": len(data), "max_bytes": max_bytes},
                )
        finally:
            os.close(fd)
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WorldError(
                "VALIDATION_ERROR",
                f"事件载荷文件不是有效的 UTF-8 文本: {payload_path}",
                details={"path": payload_path},
            ) from exc
