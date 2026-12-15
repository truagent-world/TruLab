"""Transaction, file, and read-only git-workspace facades for an L2 handler."""
from __future__ import annotations

import base64
import os
from pathlib import Path
import re
import sqlite3
import subprocess
from typing import Any

from trulab.protocol.errors import RegistryError, WorldError
from trulab.world.l2.types import _current_call
from trulab.world.store import (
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
                f"Unauthorized SQL operation: {exc}",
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
            raise WorldError("CONFIG_ERROR", "world.database is not configured for this Scenario")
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


class FilesFacade:
    """Privileged ``FileStore`` access for handler code.

    ``exists`` returns the boolean content predicate (``matched``), so
    ``if self.files.exists("reports/x", contains="OK")`` is the normal check.
    ``read_bytes`` and ``meta`` expose raw bytes and metadata for binary files.
    Mutating calls honor the active operation's ``dry_run`` and refuse to run
    inside ``@query`` / ``@guard``. Actor name is preserved for ``owner`` /
    ``updated_by``; ``is_system`` is set so handler code is not blocked by L1
    ACLs unless ``enforce_l1=True``.
    """

    def __init__(self, handler: WorldHandler) -> None:
        self._handler = handler

    def _store(self) -> Any:
        store = self._handler._file_store
        if store is None:
            raise WorldError("BAD_REQUEST", "Controlled Files storage (world.files) is not enabled for this Scenario")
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
                    "dry_run must be a boolean",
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
                "Read-only operations cannot modify Controlled Files",
                details={"reason": "read_only_violation"},
            )

    def _track(self, file_id: str) -> None:
        if isinstance(file_id, str) and file_id:
            self._handler.track(f"file:{file_id}")

    def list(
        self,
        collection: str | None = None,
        owner: str | None = None,
        prefix: str | None = None,
        *,
        enforce_l1: bool = False,
    ) -> dict[str, Any]:
        result = self._store().list_files(
            self._actor(enforce_l1),
            collection=collection,
            owner=owner,
            prefix=prefix,
        )
        for item in result.get("files") or []:
            if isinstance(item, dict) and isinstance(item.get("file_id"), str):
                self._track(item["file_id"])
        return result

    def exists(
        self,
        file_id: str,
        *,
        contains: str | None = None,
        regex: str | None = None,
        min_bytes: int | None = None,
        enforce_l1: bool = False,
    ) -> bool:
        """Return True when the file exists and every content assertion matches."""
        detail = self.exists_detail(
            file_id,
            contains=contains,
            regex=regex,
            min_bytes=min_bytes,
            enforce_l1=enforce_l1,
        )
        return bool(detail.get("matched"))

    def exists_detail(
        self,
        file_id: str,
        *,
        contains: str | None = None,
        regex: str | None = None,
        min_bytes: int | None = None,
        enforce_l1: bool = False,
    ) -> dict[str, Any]:
        self._track(file_id)
        return self._store().exists_file(
            self._actor(enforce_l1),
            file_id,
            contains=contains,
            regex=regex,
            min_bytes=min_bytes,
        )

    def meta(self, file_id: str, *, enforce_l1: bool = False) -> dict[str, Any] | None:
        self._track(file_id)
        return self._store().meta_file(self._actor(enforce_l1), file_id)

    def read(
        self,
        file_id: str,
        *,
        start_line: int | None = None,
        end_line: int | None = None,
        enforce_l1: bool = False,
    ) -> dict[str, Any]:
        self._track(file_id)
        return self._store().read_file(
            self._actor(enforce_l1),
            file_id,
            start_line=start_line,
            end_line=end_line,
        )

    def read_bytes(self, file_id: str, *, enforce_l1: bool = False) -> bytes:
        self._track(file_id)
        return self._store().read_bytes(self._actor(enforce_l1), file_id)

    def search(
        self,
        query_text: str,
        *,
        file_id: str | None = None,
        collection: str | None = None,
        regex: bool = False,
        limit: int = 50,
        enforce_l1: bool = False,
    ) -> dict[str, Any]:
        if file_id:
            self._track(file_id)
        result = self._store().search_files(
            self._actor(enforce_l1),
            query_text,
            file_id=file_id,
            collection=collection,
            regex=regex,
            limit=limit,
        )
        for found in result.get("file_ids") or []:
            if isinstance(found, str):
                self._track(found)
        return result

    def history(self, file_id: str, *, limit: int = 20, enforce_l1: bool = False) -> dict[str, Any]:
        self._track(file_id)
        return self._store().history_file(self._actor(enforce_l1), file_id, limit=limit)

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
        result = store.create_file(
            self._actor(enforce_l1),
            collection,
            name,
            content,
            fmt=format,
            title=title,
            dry_run=self._dry_run(dry_run),
        )
        file_id = result.get("file_id")
        if isinstance(file_id, str):
            self._track(file_id)
        return result

    def write(
        self,
        file_id: str,
        content: str,
        *,
        expected_rev: Any = None,
        summary: str = "",
        dry_run: bool | None = None,
        enforce_l1: bool = False,
    ) -> dict[str, Any]:
        store = self._store()
        self._ensure_writable()
        self._track(file_id)
        return store.write_file(
            self._actor(enforce_l1),
            file_id,
            content,
            expected_rev=expected_rev,
            summary=summary,
            dry_run=self._dry_run(dry_run),
        )

    def patch(
        self,
        file_id: str,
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
        self._track(file_id)
        return store.patch_file(
            self._actor(enforce_l1),
            file_id,
            target,
            replacement,
            expected_rev=expected_rev,
            replace_all=replace_all,
            summary=summary,
            dry_run=self._dry_run(dry_run),
        )

    def append(
        self,
        file_id: str,
        content: str,
        *,
        expected_rev: Any = None,
        summary: str = "",
        dry_run: bool | None = None,
        enforce_l1: bool = False,
    ) -> dict[str, Any]:
        store = self._store()
        self._ensure_writable()
        self._track(file_id)
        return store.append_file(
            self._actor(enforce_l1),
            file_id,
            content,
            expected_rev=expected_rev,
            summary=summary,
            dry_run=self._dry_run(dry_run),
        )

    def delete(
        self,
        file_id: str,
        *,
        expected_rev: Any = None,
        dry_run: bool | None = None,
        enforce_l1: bool = False,
    ) -> dict[str, Any]:
        store = self._store()
        self._ensure_writable()
        self._track(file_id)
        return store.delete_file(
            self._actor(enforce_l1),
            file_id,
            expected_rev=expected_rev,
            dry_run=self._dry_run(dry_run),
        )


_WS_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
_WS_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")


class WorkspacesFacade:
    """Read-only inspection of canonical ``git`` workspaces for handler code.

    The facade reads ``world/repos/<ws_id>.git`` directly with plumbing
    commands. It never mutates the canonical repo, the agent clone, or the
    canonical branch, so it is safe inside ``@query`` and ``@guard``.
    """

    def __init__(self, handler: WorldHandler) -> None:
        self._handler = handler

    def _repo(self, ws_id: Any) -> tuple[Path, str]:
        if not isinstance(ws_id, str) or not _WS_ID_RE.fullmatch(ws_id):
            raise WorldError(
                "VALIDATION_ERROR",
                "Invalid ws_id",
                details={"param": "ws_id", "workspace": ws_id},
            )
        workspaces = (self._handler.config or {}).get("workspaces") or {}
        spec = workspaces.get(ws_id)
        if not isinstance(spec, dict) or spec.get("mode") != "git":
            raise WorldError(
                "BAD_REQUEST",
                f"Workspace {ws_id} is not in git mode",
                details={"workspace": ws_id},
            )
        run_dir = self._handler.run_dir
        if run_dir is None:
            raise WorldError("CONFIG_ERROR", "Run directory is not configured for this Scenario")
        repos_root = Path(run_dir) / "world" / "repos"
        bare = repos_root / f"{ws_id}.git"
        try:
            check_under(bare, repos_root)
        except RegistryError as exc:
            raise WorldError(
                "FORBIDDEN",
                f"Bare repository path for workspace {ws_id} is invalid",
                details={"workspace": ws_id},
            ) from exc
        if bare.is_symlink() or not bare.is_dir():
            raise WorldError("NOT_FOUND", f"Bare repository for workspace {ws_id} does not exist", details={"workspace": ws_id})
        return bare, str(spec.get("branch") or "main")

    @staticmethod
    def _safe_path(path: Any) -> str:
        if (
            not isinstance(path, str)
            or not path
            or path.startswith("/")
            or path.startswith("-")
            or "\\" in path
            or "\x00" in path
        ):
            raise WorldError("VALIDATION_ERROR", "path must be a relative path inside the workspace", details={"param": "path"})
        parts = path.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            raise WorldError("VALIDATION_ERROR", "path must not contain empty segments or path traversal", details={"param": "path"})
        return path

    @staticmethod
    def _safe_ref(ref: Any, branch: str) -> str:
        if ref is None:
            return f"refs/heads/{branch}"
        if not isinstance(ref, str) or not _WS_REF_RE.fullmatch(ref) or ".." in ref:
            raise WorldError("VALIDATION_ERROR", "Invalid ref", details={"param": "ref"})
        return ref

    def _git(self, bare: Path, args: list[str]) -> subprocess.CompletedProcess:
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(
            {
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_PAGER": "cat",
                "LC_ALL": "C",
            }
        )
        try:
            return subprocess.run(
                ["git", "--git-dir", str(bare), *args],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=30,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorldError(
                "INTERNAL_ERROR",
                f"Failed to run git: {exc}",
                details={"reason": "git_failed"},
            ) from exc

    def git_head(self, ws_id: str) -> str:
        """Return the canonical head SHA of the workspace primary branch."""
        bare, branch = self._repo(ws_id)
        proc = self._git(bare, ["rev-parse", "--verify", f"refs/heads/{branch}"])
        if proc.returncode != 0:
            raise WorldError("NOT_FOUND", f"Workspace {ws_id} has no branch {branch}", details={"workspace": ws_id})
        return proc.stdout.decode("utf-8", "replace").strip()

    def git_log(self, ws_id: str, limit: int = 10) -> list[dict[str, Any]]:
        """Return up to ``limit`` commit summaries on the canonical branch."""
        if type(limit) is not int or limit < 1 or limit > 50:
            raise WorldError("VALIDATION_ERROR", "limit must be an integer in 1..50", details={"param": "limit"})
        bare, branch = self._repo(ws_id)
        proc = self._git(
            bare,
            ["log", f"--max-count={limit}", "--format=%H%x1f%an%x1f%s%x1f%aI", f"refs/heads/{branch}"],
        )
        if proc.returncode != 0:
            raise WorldError("NOT_FOUND", f"Workspace {ws_id} has no branch {branch}", details={"workspace": ws_id})
        rows: list[dict[str, Any]] = []
        for line in proc.stdout.decode("utf-8", "replace").splitlines():
            parts = line.split("\x1f")
            if len(parts) != 4:
                continue
            rows.append({"sha": parts[0], "author": parts[1], "message": parts[2], "date": parts[3]})
        return rows

    def git_show(self, ws_id: str, path: str, ref: str | None = None) -> str:
        """Return the text content of ``path`` at ``ref`` (default canonical head)."""
        safe_path = self._safe_path(path)
        bare, branch = self._repo(ws_id)
        target = self._safe_ref(ref, branch)
        proc = self._git(bare, ["show", f"{target}:{safe_path}"])
        if proc.returncode != 0:
            raise WorldError(
                "NOT_FOUND",
                f"{target}:{safe_path} does not exist in workspace {ws_id}",
                details={"workspace": ws_id, "path": safe_path, "ref": target},
            )
        return proc.stdout.decode("utf-8", "replace")

    def git_exists(self, ws_id: str, path: str, ref: str | None = None) -> bool:
        """Return True when ``path`` exists at ``ref`` (default canonical head)."""
        safe_path = self._safe_path(path)
        bare, branch = self._repo(ws_id)
        target = self._safe_ref(ref, branch)
        proc = self._git(bare, ["cat-file", "-e", f"{target}:{safe_path}"])
        return proc.returncode == 0
