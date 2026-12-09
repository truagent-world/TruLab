"""Controlled workspaces: seed projection, artifact archive, and ``ws.*`` provider."""
from __future__ import annotations

import base64
import errno
import fcntl
import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import tempfile
from typing import Any, Callable, Iterator

from maslab.protocol.errors import RegistryError, WorldError
from maslab.world.l1.mounts import _validate_allowed_by
from maslab.world.l2.types import OpResult, fit_world_response
from maslab.world.store import WORLD_DIR, authorize_actor, check_under, is_read_only_world_call, safe_world_rel


WS_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
ARTIFACT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,127}$")
_EXT_RE = re.compile(r"^\.[a-z0-9][a-z0-9._-]{0,31}$")
DEFAULT_MAX_BYTES = 4 * 1024 * 1024
HARD_MAX_BYTES = 16 * 1024 * 1024
DEFAULT_READ_LIMIT = 32768
MAX_READ_LIMIT = 131072
DEFAULT_LIST_LIMIT = 100
MAX_LIST_LIMIT = 500
_OVERWRITE = frozenset({"owner_only", "versioned", "deny"})
_WS_KEYS = frozenset({"mode", "src", "access_by", "description", "artifacts"})
_ARTIFACT_KEYS = frozenset({"submit_by", "read_by", "allowed_extensions", "max_bytes", "overwrite_policy"})
_MODES = frozenset({"readonly", "isolated_copy"})
_SUBMIT_PARAMS = {"workspace", "src_path", "artifact_id", "summary", "expected_rev", "dry_run", "content", "content_b64"}
_WS_PARAMS: dict[str, set[str]] = {
    "ws.list": set(),
    "ws.submit": set(_SUBMIT_PARAMS),
    "ws.artifacts": {"workspace", "prefix", "limit"},
    "ws.read": {"workspace", "artifact_id", "offset", "limit"},
    "ws.fetch": {"workspace", "artifact_id", "dst_path"},
}
_MUTATING = frozenset({"ws.submit"})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS artifacts (
    workspace_id TEXT NOT NULL,
    artifact_id TEXT NOT NULL,
    owner TEXT NOT NULL,
    rev INTEGER NOT NULL,
    size_bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    summary TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    rel_blob_path TEXT NOT NULL,
    PRIMARY KEY (workspace_id, artifact_id)
)
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _actor_name(actor: dict[str, Any]) -> str:
    if actor.get("name"):
        return str(actor["name"])
    return "system" if actor.get("is_system") else "unknown"


def _selectors(
    raw: Any,
    *,
    groups: set[str] | None,
    agent_names: set[str] | None,
    label: str,
    default: list[str] | None = None,
) -> list[str]:
    if raw is None:
        return list(default or [])
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise RegistryError(f"{label} 必须是选择器列表")
    if not raw:
        return []
    rest = [item for item in raw if item != "*"]
    validated: list[str] = []
    if rest:
        validated = list(_validate_allowed_by(rest, groups=groups, agent_names=agent_names, label=label) or [])
    if "*" in raw:
        return ["*"] + [item for item in validated if item != "*"]
    return validated


def _max_bytes(raw: Any, label: str) -> int:
    if raw is None:
        return DEFAULT_MAX_BYTES
    if type(raw) is not int or not 1 <= raw <= HARD_MAX_BYTES:
        raise RegistryError(f"{label} 必须是 1 到 {HARD_MAX_BYTES} 之间的整数")
    return raw


def _extensions(raw: Any, label: str) -> list[str] | None:
    if raw is None:
        return None
    if not isinstance(raw, list) or not raw or any(not isinstance(item, str) for item in raw):
        raise RegistryError(f"{label} 必须是以 . 开头的小写扩展名列表")
    out: list[str] = []
    for item in raw:
        if item != item.lower() or not _EXT_RE.fullmatch(item) or item in out:
            raise RegistryError(f"{label} 扩展名不合法: {item!r}")
        out.append(item)
    return out


def _safe_segments(value: str, label: str) -> list[str]:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value or value.startswith("/"):
        raise RegistryError(f"{label} 路径不合法: {value!r}")
    parts = value.split("/")
    if any(part in {"", ".", ".."} or part.startswith(".") for part in parts):
        raise RegistryError(f"{label} 不允许空段、隐藏段或路径穿越: {value}")
    return parts


def validate_artifact_id(value: Any) -> str:
    """Reject traversal, absolute paths, and hidden segments in an artifact id."""
    if not isinstance(value, str) or not ARTIFACT_ID_RE.fullmatch(value):
        raise WorldError("VALIDATION_ERROR", "artifact_id 不合法", details={"rule": "artifact_id"})
    parts = value.split("/")
    if any(part in {"", ".", ".."} or part.startswith(".") for part in parts):
        raise WorldError(
            "VALIDATION_ERROR",
            "artifact_id 不允许空段、隐藏段或路径穿越",
            details={"rule": "artifact_id"},
        )
    return value


def _artifact_extension(artifact_id: str) -> str:
    name = artifact_id.rsplit("/", 1)[-1]
    if "." not in name or name.startswith("."):
        return ""
    return "." + name.rsplit(".", 1)[-1].lower()


def _src_rel(raw: Any, label: str) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw:
        raise RegistryError(f"{label} 必须是 world/workspaces/ 下的相对路径")
    text = raw
    if not text.startswith("world/"):
        _safe_segments(text, label)
        text = "world/workspaces/" + text
    rel = safe_world_rel(text, label)
    parts = rel.parts
    if len(parts) < 3 or parts[1] != "workspaces":
        raise RegistryError(f"{label} 必须位于 world/workspaces/ 下: {raw}")
    return rel.as_posix()


def _artifacts_config(
    raw: Any,
    *,
    groups: set[str] | None,
    agent_names: set[str] | None,
    label: str,
) -> dict[str, Any]:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict) or set(raw) - _ARTIFACT_KEYS:
        raise RegistryError(f"{label} 字段不合法")
    policy = raw.get("overwrite_policy", "owner_only")
    if policy not in _OVERWRITE:
        raise RegistryError(f"{label}.overwrite_policy 仅支持 owner_only、versioned 或 deny")
    return {
        "submit_by": _selectors(
            raw.get("submit_by", []),
            groups=groups,
            agent_names=agent_names,
            label=f"{label}.submit_by",
        ),
        "read_by": _selectors(
            raw.get("read_by", []),
            groups=groups,
            agent_names=agent_names,
            label=f"{label}.read_by",
        ),
        "allowed_extensions": _extensions(raw.get("allowed_extensions"), f"{label}.allowed_extensions"),
        "max_bytes": _max_bytes(raw.get("max_bytes"), f"{label}.max_bytes"),
        "overwrite_policy": policy,
    }


def validate_workspaces_config(
    raw_ws: Any,
    template_dir: Path,
    *,
    groups: set[str] | None = None,
    agent_names: set[str] | None = None,
) -> dict[str, Any]:
    """Validate ``world.workspaces.<ws_id>`` and return the normalized map."""
    if raw_ws is None:
        return {}
    if not isinstance(raw_ws, dict) or not raw_ws:
        raise RegistryError("world.workspaces 必须是非空对象")
    template_dir = Path(template_dir)
    normalized: dict[str, dict[str, Any]] = {}
    for ws_id, spec in raw_ws.items():
        label = f"world.workspaces.{ws_id}"
        if not isinstance(ws_id, str) or not WS_ID_RE.fullmatch(ws_id):
            raise RegistryError(f"world.workspaces id 不合法: {ws_id!r}")
        if not isinstance(spec, dict) or set(spec) - _WS_KEYS:
            raise RegistryError(f"{label} 字段不合法")
        mode = spec.get("mode")
        if mode not in _MODES:
            raise RegistryError(f"{label}.mode 必须是 readonly 或 isolated_copy")
        description = spec.get("description", "")
        if not isinstance(description, str):
            raise RegistryError(f"{label}.description 必须是字符串")
        src_rel = _src_rel(spec.get("src"), f"{label}.src")
        if src_rel is not None:
            src_path = template_dir / src_rel
            check_under(src_path, template_dir / WORLD_DIR / "workspaces")
            if src_path.is_symlink() or not src_path.is_dir():
                raise RegistryError(f"{label}.src 必须是 world/workspaces/ 下的真实目录")
            for child in src_path.rglob("*"):
                if child.is_symlink():
                    raise RegistryError(f"{label}.src 不允许符号链接: {child.name}")
        normalized[ws_id] = {
            "mode": mode,
            "access_by": _selectors(
                spec.get("access_by", ["*"]),
                groups=groups,
                agent_names=agent_names,
                label=f"{label}.access_by",
                default=["*"],
            ),
            "description": description,
            "artifacts": _artifacts_config(
                spec.get("artifacts"),
                groups=groups,
                agent_names=agent_names,
                label=f"{label}.artifacts",
            ),
        }
        if src_rel is not None:
            normalized[ws_id]["src"] = src_rel
    return normalized


def _copy_tree_nofollow(src: Path, dest: Path) -> None:
    dest.mkdir(mode=0o700, exist_ok=True)
    os.chmod(dest, 0o700)
    for child in sorted(src.iterdir(), key=lambda item: item.name):
        if child.is_symlink():
            raise RegistryError(f"工作区种子不允许符号链接: {child.name}")
        target = dest / child.name
        if child.is_dir():
            _copy_tree_nofollow(child, target)
            continue
        if not child.is_file():
            raise RegistryError(f"工作区种子只能包含普通文件: {child.name}")
        fd, temporary = tempfile.mkstemp(prefix=".ws-seed-", dir=dest)
        try:
            with os.fdopen(fd, "wb") as output, child.open("rb") as reader:
                shutil.copyfileobj(reader, output)
                output.flush()
                os.fsync(output.fileno())
                os.fchmod(output.fileno(), 0o600)
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def stage_workspaces(workspaces_cfg: dict[str, Any], template_dir: Path, world_dir: Path) -> None:
    """Stage seeds, the artifact directory (0700), and ``.workspaces.sqlite`` (0600)."""
    if not workspaces_cfg:
        return
    template_dir = Path(template_dir)
    world_dir = Path(world_dir)
    if world_dir.is_symlink():
        raise RegistryError("Run world 目录不能是符号链接")
    world_dir.mkdir(mode=0o700, exist_ok=True)
    os.chmod(world_dir, 0o700)
    seeds = world_dir / "workspace_seeds"
    if seeds.exists() and (seeds.is_symlink() or not seeds.is_dir()):
        raise RegistryError("workspace_seeds 必须是目录")
    seeds.mkdir(mode=0o700, exist_ok=True)
    os.chmod(seeds, 0o700)
    for ws_id, spec in workspaces_cfg.items():
        src_rel = spec.get("src")
        if not src_rel:
            continue
        src = template_dir / src_rel
        check_under(src, template_dir / WORLD_DIR / "workspaces")
        if src.is_symlink() or not src.is_dir():
            raise RegistryError(f"工作区 {ws_id} 的 src 必须是真实目录")
        dest = seeds / ws_id
        check_under(dest, seeds)
        if dest.exists():
            continue
        _copy_tree_nofollow(src, dest)
    artifacts = world_dir / "artifacts"
    if artifacts.exists() and (artifacts.is_symlink() or not artifacts.is_dir()):
        raise RegistryError("artifacts 必须是目录")
    artifacts.mkdir(mode=0o700, exist_ok=True)
    os.chmod(artifacts, 0o700)
    db_path = world_dir / ".workspaces.sqlite"
    if db_path.is_symlink():
        raise RegistryError(".workspaces.sqlite 不能是符号链接")
    if not db_path.exists():
        fd = os.open(db_path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        os.close(fd)
    os.chmod(db_path, 0o600)


def _iter_actors(actors: Any) -> Iterator[dict[str, Any]]:
    if isinstance(actors, dict):
        for key, value in actors.items():
            if isinstance(value, dict):
                item = dict(value)
                item.setdefault("name", key)
                item.setdefault("agent_id", item.get("agent_id") or key)
                yield item
            elif isinstance(value, (list, tuple, set, frozenset)):
                yield {"name": str(key), "agent_id": str(key), "group_names": [str(item) for item in value]}
            else:
                yield {"name": str(key), "agent_id": str(key), "group_names": []}
        return
    if isinstance(actors, (list, tuple)):
        for item in actors:
            if isinstance(item, dict):
                yield item


def projection_specs(
    workspaces_cfg: dict[str, Any],
    world_dir: Path,
    actors: Any,
) -> dict[str, dict[str, list[tuple[str, Path | None]]]]:
    """Return per-agent readonly and isolated_copy seed projections."""
    world_dir = Path(world_dir)
    out: dict[str, dict[str, list[tuple[str, Path | None]]]] = {}
    for actor in _iter_actors(actors):
        if actor.get("is_system"):
            continue
        key = str(actor.get("name") or actor.get("agent_id") or "")
        if not key:
            continue
        readonly: list[tuple[str, Path | None]] = []
        isolated: list[tuple[str, Path | None]] = []
        for ws_id, spec in (workspaces_cfg or {}).items():
            if not authorize_actor(list(spec.get("access_by") or []), actor, default_allow=False):
                continue
            seed: Path | None = None
            if spec.get("src"):
                seed = world_dir / "workspace_seeds" / ws_id
            pair = (ws_id, seed)
            if spec.get("mode") == "readonly":
                readonly.append(pair)
            else:
                isolated.append(pair)
        out[key] = {"readonly": readonly, "isolated_copy": isolated}
    return out


def _open_root(root: Path) -> int:
    if root.is_symlink() or not root.is_dir():
        raise WorldError("CONFIG_ERROR", "沙盒根目录必须是真实目录", details={"reason": "sandbox_root"})
    try:
        return os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        raise WorldError("CONFIG_ERROR", f"无法打开沙盒根目录: {exc}", details={"reason": "sandbox_root"}) from exc


def _close_quiet(fd: int | None) -> None:
    if fd is None:
        return
    try:
        os.close(fd)
    except OSError:
        pass


def _walk_dir(root_fd: int, parts: list[str], *, create: bool) -> int:
    """Return a directory fd for ``parts`` under ``root_fd``. Caller closes it."""
    current = root_fd
    opened: list[int] = []
    try:
        for part in parts:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            try:
                nxt = os.open(part, flags, dir_fd=current)
            except FileNotFoundError:
                if not create:
                    raise WorldError("NOT_FOUND", "沙盒路径不存在", details={"reason": "sandbox_path", "path": part})
                try:
                    os.mkdir(part, 0o700, dir_fd=current)
                except FileExistsError:
                    pass
                try:
                    nxt = os.open(part, flags, dir_fd=current)
                except OSError as exc:
                    raise WorldError(
                        "FORBIDDEN",
                        "拒绝符号链接或越界沙盒路径",
                        details={"reason": "symlink_or_escape"},
                    ) from exc
            except OSError as exc:
                code = "NOT_FOUND" if exc.errno == errno.ENOENT else "FORBIDDEN"
                raise WorldError(
                    code,
                    "拒绝符号链接或越界沙盒路径",
                    details={"reason": "symlink_or_escape"},
                ) from exc
            opened.append(nxt)
            current = nxt
        if not opened:
            dup = os.dup(root_fd)
            return dup
        return opened.pop()
    finally:
        for fd in opened:
            _close_quiet(fd)


def _read_sandbox_bytes(root: Path, rel: str, max_bytes: int) -> bytes:
    parts = _safe_segments(rel, "src_path")
    # _safe_segments raises RegistryError; sandbox paths are request params.
    root_fd = _open_root(root)
    dir_fd = None
    file_fd = None
    try:
        parent = parts[:-1]
        dir_fd = _walk_dir(root_fd, parent, create=False) if parent else os.dup(root_fd)
        try:
            file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
        except FileNotFoundError as exc:
            raise WorldError("NOT_FOUND", "沙盒文件不存在", details={"reason": "sandbox_path", "path": rel}) from exc
        except OSError as exc:
            raise WorldError(
                "FORBIDDEN",
                "拒绝符号链接或越界沙盒路径",
                details={"reason": "symlink_or_escape", "path": rel},
            ) from exc
        info = os.fstat(file_fd)
        if not stat.S_ISREG(info.st_mode):
            raise WorldError("VALIDATION_ERROR", "src_path 必须是普通文件", details={"path": rel})
        if info.st_size > max_bytes:
            raise WorldError(
                "VALIDATION_ERROR",
                f"产物超过 max_bytes ({max_bytes})",
                details={"rule": "max_bytes", "size_bytes": int(info.st_size), "max_bytes": max_bytes},
            )
        with os.fdopen(file_fd, "rb", closefd=False) as handle:
            data = handle.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise WorldError(
                "VALIDATION_ERROR",
                f"产物超过 max_bytes ({max_bytes})",
                details={"rule": "max_bytes", "size_bytes": len(data), "max_bytes": max_bytes},
            )
        return data
    finally:
        _close_quiet(file_fd)
        _close_quiet(dir_fd)
        _close_quiet(root_fd)


def _write_sandbox_bytes(root: Path, rel: str, data: bytes) -> None:
    parts = _safe_segments(rel, "dst_path")
    root_fd = _open_root(root)
    dir_fd = None
    file_fd = None
    try:
        dir_fd = _walk_dir(root_fd, parts[:-1], create=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
        try:
            file_fd = os.open(parts[-1], flags, 0o600, dir_fd=dir_fd)
        except OSError as exc:
            raise WorldError(
                "FORBIDDEN",
                "拒绝符号链接或越界沙盒路径",
                details={"reason": "symlink_or_escape", "path": rel},
            ) from exc
        os.write(file_fd, data)
        os.fsync(file_fd)
        os.fchmod(file_fd, 0o600)
    finally:
        _close_quiet(file_fd)
        _close_quiet(dir_fd)
        _close_quiet(root_fd)


def _request_segments(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise WorldError("VALIDATION_ERROR", f"{label} 必须是相对路径", details={"param": label})
    try:
        parts = _safe_segments(value, label)
    except RegistryError as exc:
        raise WorldError("VALIDATION_ERROR", str(exc), details={"param": label, "reason": "path_traversal"}) from exc
    return "/".join(parts)


class WorkspaceStore:
    """Artifact metadata in ``.workspaces.sqlite`` and blobs under ``artifacts/``."""

    def __init__(self, run_dir: Path, workspaces: dict[str, Any]) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.world_dir = self.run_dir / WORLD_DIR
        self.path = self.world_dir / ".workspaces.sqlite"
        self.artifacts_dir = self.world_dir / "artifacts"
        self.config = workspaces
        self.workspaces: dict[str, dict[str, Any]] = dict(workspaces or {})
        self._ready = False

    def _private_file(self, path: Path) -> None:
        if path.is_symlink() or path.resolve() != path or not path.is_relative_to(self.world_dir):
            raise RegistryError("工作区数据库必须位于私有 world 目录内且不能是符号链接")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RegistryError("工作区数据库必须是没有额外硬链接的普通文件")

    def _open(self, *, read_only: bool) -> sqlite3.Connection:
        self._private_file(self.path)
        if stat.S_IMODE(self.world_dir.stat().st_mode) != 0o700 or stat.S_IMODE(self.path.stat().st_mode) != 0o600:
            raise RegistryError("工作区存储需要 0700 world 目录和 0600 数据库文件")
        if is_read_only_world_call():
            read_only = True
        mode = "ro" if read_only else "rw"
        conn = sqlite3.connect(self.path.as_uri() + f"?mode={mode}", uri=True, timeout=10.0, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA trusted_schema = OFF")
            conn.execute("PRAGMA foreign_keys = ON")
            if read_only:
                conn.execute("PRAGMA query_only = ON")
        except BaseException:
            conn.close()
            raise
        return conn

    def initialize(self) -> None:
        if self.world_dir.is_symlink():
            raise RegistryError("Run world 目录不能是符号链接")
        self.world_dir.mkdir(mode=0o700, exist_ok=True)
        try:
            fd = os.open(self.world_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fchmod(fd, 0o700)
                fcntl.flock(fd, fcntl.LOCK_EX)
                self.artifacts_dir.mkdir(mode=0o700, exist_ok=True)
                os.chmod(self.artifacts_dir, 0o700)
                if not os.path.lexists(self.path):
                    self.path.touch(mode=0o600)
                else:
                    self._private_file(self.path)
                self.path.chmod(0o600)
                conn = self._open(read_only=False)
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        conn.execute(_SCHEMA)
                        conn.execute("COMMIT")
                    except BaseException:
                        if conn.in_transaction:
                            conn.execute("ROLLBACK")
                        raise
                finally:
                    conn.close()
            finally:
                os.close(fd)
        except (OSError, UnicodeError, sqlite3.Error) as exc:
            raise RegistryError(f"无法初始化工作区存储: {exc}") from exc
        self._ready = True

    def _require_ready(self) -> None:
        if self._ready:
            return
        if not self.path.exists():
            raise WorldError("BAD_REQUEST", "工作区存储尚未初始化")
        conn = self._open(read_only=True)
        try:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'artifacts'"
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            raise WorldError("BAD_REQUEST", "工作区存储尚未初始化")
        self._ready = True

    def spec(self, workspace: str) -> dict[str, Any]:
        found = self.workspaces.get(workspace)
        if found is None:
            raise WorldError("VALIDATION_ERROR", f"未知工作区: {workspace}", details={"workspace": workspace})
        return found

    def _policy(self, workspace: str) -> dict[str, Any]:
        return dict(self.spec(workspace).get("artifacts") or {})

    def allows(self, actor: dict[str, Any], workspace: str, key: str) -> bool:
        selectors = list(self._policy(workspace).get(key) or [])
        return authorize_actor(selectors, actor, default_allow=False)

    def can_access(self, actor: dict[str, Any], workspace: str) -> bool:
        selectors = list(self.spec(workspace).get("access_by") or [])
        return authorize_actor(selectors, actor, default_allow=False)

    def _fetch(self, conn: sqlite3.Connection, workspace: str, artifact_id: str) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM artifacts WHERE workspace_id = ? AND artifact_id = ?",
            (workspace, artifact_id),
        ).fetchone()

    def _blob_path(self, rel_blob: str) -> Path:
        path = self.world_dir / rel_blob
        check_under(path, self.artifacts_dir)
        return path

    def _write_blob(self, rel_blob: str, data: bytes) -> None:
        path = self._blob_path(rel_blob)
        if path.is_symlink():
            raise WorldError("FORBIDDEN", "产物路径不能是符号链接", details={"reason": "symlink"})
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".artifact-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
                os.fchmod(output.fileno(), 0o600)
            os.replace(temporary, path)
            os.chmod(path, 0o600)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _read_blob(self, rel_blob: str) -> bytes:
        path = self._blob_path(rel_blob)
        if path.is_symlink() or not path.is_file():
            raise WorldError("NOT_FOUND", "归档产物缺失", details={"path": rel_blob})
        return path.read_bytes()

    def _meta_from_row(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "workspace": row["workspace_id"],
            "artifact_id": row["artifact_id"],
            "owner": row["owner"],
            "rev": int(row["rev"]),
            "size_bytes": int(row["size_bytes"]),
            "sha256": row["sha256"],
            "summary": row["summary"] or "",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def exists_artifact(self, workspace: str, artifact_id: str) -> bool:
        self.spec(workspace)
        validate_artifact_id(artifact_id)
        self._require_ready()
        conn = self._open(read_only=True)
        try:
            return self._fetch(conn, workspace, artifact_id) is not None
        finally:
            conn.close()

    def meta_artifact(self, workspace: str, artifact_id: str) -> dict[str, Any] | None:
        self.spec(workspace)
        validate_artifact_id(artifact_id)
        self._require_ready()
        conn = self._open(read_only=True)
        try:
            row = self._fetch(conn, workspace, artifact_id)
        finally:
            conn.close()
        if row is None:
            return None
        return self._meta_from_row(row)

    def read_text_artifact(self, workspace: str, artifact_id: str, *, max_bytes: int = DEFAULT_READ_LIMIT) -> str:
        self.spec(workspace)
        validate_artifact_id(artifact_id)
        if type(max_bytes) is not int or max_bytes < 1:
            raise WorldError("VALIDATION_ERROR", "max_bytes 必须是正整数")
        self._require_ready()
        conn = self._open(read_only=True)
        try:
            row = self._fetch(conn, workspace, artifact_id)
        finally:
            conn.close()
        if row is None:
            raise WorldError("NOT_FOUND", f"产物不存在: {artifact_id}", details={"artifact_id": artifact_id})
        data = self._read_blob(row["rel_blob_path"])
        if len(data) > max_bytes:
            raise WorldError(
                "VALIDATION_ERROR",
                f"产物超过读取上限 ({max_bytes})",
                details={"rule": "max_bytes", "size_bytes": len(data), "max_bytes": max_bytes},
            )
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WorldError("VALIDATION_ERROR", "产物不是 UTF-8 文本", details={"artifact_id": artifact_id}) from exc

    def list_artifacts(self, workspace: str | None = None, prefix: str | None = None) -> list[dict[str, Any]]:
        if workspace is not None:
            self.spec(workspace)
        if prefix is not None and (not isinstance(prefix, str) or "\x00" in prefix or prefix.startswith("/")):
            raise WorldError("VALIDATION_ERROR", "prefix 不合法")
        self._require_ready()
        sql = "SELECT * FROM artifacts"
        params: list[Any] = []
        where: list[str] = []
        if workspace is not None:
            where.append("workspace_id = ?")
            params.append(workspace)
        if prefix:
            where.append("artifact_id LIKE ? ESCAPE '\\'")
            params.append(prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY workspace_id, artifact_id"
        conn = self._open(read_only=True)
        try:
            rows = conn.execute(sql, params).fetchall()
        finally:
            conn.close()
        return [self._meta_from_row(row) for row in rows]

    def submit_artifact(
        self,
        actor: dict[str, Any],
        workspace: str,
        artifact_id: str,
        data: bytes,
        *,
        summary: str = "",
        expected_rev: Any = None,
        dry_run: bool = False,
        invariant_runner: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        spec = self.spec(workspace)
        validate_artifact_id(artifact_id)
        policy = spec.get("artifacts") or {}
        if not authorize_actor(list(policy.get("submit_by") or []), actor, default_allow=False):
            raise WorldError(
                "FORBIDDEN",
                f"角色 {_actor_name(actor)} 不能向工作区 {workspace} 提交产物",
                details={"reason": "submit_denied", "workspace": workspace},
            )
        if not isinstance(summary, str):
            raise WorldError("VALIDATION_ERROR", "summary 必须是字符串")
        extensions = policy.get("allowed_extensions")
        if extensions is not None:
            ext = _artifact_extension(artifact_id)
            if ext not in extensions:
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"产物扩展名 {ext or '(无)'} 不在允许列表中",
                    details={"rule": "allowed_extensions", "extension": ext},
                )
        max_bytes = int(policy.get("max_bytes") or DEFAULT_MAX_BYTES)
        if len(data) > max_bytes:
            raise WorldError(
                "VALIDATION_ERROR",
                f"产物超过 max_bytes ({max_bytes})",
                details={"rule": "max_bytes", "size_bytes": len(data), "max_bytes": max_bytes},
            )
        digest = hashlib.sha256(data).hexdigest()
        actor_name = _actor_name(actor)
        target = f"ws:{workspace}/{artifact_id}"
        self._require_ready()
        if is_read_only_world_call():
            raise WorldError("FORBIDDEN", "只读操作不能提交产物", details={"reason": "read_only_violation"})
        conn = self._open(read_only=False)
        new_rel = ""
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = self._fetch(conn, workspace, artifact_id)
            current = int(row["rev"]) if row is not None else None
            if expected_rev is not None:
                if type(expected_rev) is not int or expected_rev < 0:
                    raise WorldError(
                        "CONFLICT",
                        "expected_rev 必须是非负整数",
                        details={"target_key": target, "expected_rev": expected_rev, "actual_rev": current},
                    )
                if current is None:
                    if expected_rev != 0:
                        raise WorldError(
                            "CONFLICT",
                            f"Version conflict on {target}: expected {expected_rev}, actual None",
                            details={"target_key": target, "expected_rev": expected_rev, "actual_rev": None},
                        )
                elif current != expected_rev:
                    raise WorldError(
                        "CONFLICT",
                        f"Version conflict on {target}: expected {expected_rev}, actual {current}",
                        details={"target_key": target, "expected_rev": expected_rev, "actual_rev": current},
                    )
            if row is not None:
                mode = policy.get("overwrite_policy") or "owner_only"
                if mode == "deny":
                    raise WorldError(
                        "FORBIDDEN",
                        f"工作区 {workspace} 禁止覆盖产物 {artifact_id}",
                        details={"reason": "overwrite_denied", "target_key": target},
                    )
                if mode == "owner_only" and row["owner"] != actor_name and not actor.get("is_system"):
                    raise WorldError(
                        "FORBIDDEN",
                        f"只有产物所有者可以覆盖 {artifact_id}",
                        details={"reason": "owner_only", "owner": row["owner"], "target_key": target},
                    )
                rev = current + 1 if current is not None else 1
                created_at = row["created_at"]
                stored_owner = row["owner"] if mode == "owner_only" else actor_name
            else:
                if expected_rev not in (None, 0):
                    raise WorldError(
                        "CONFLICT",
                        f"Version conflict on {target}: expected {expected_rev}, actual None",
                        details={"target_key": target, "expected_rev": expected_rev, "actual_rev": None},
                    )
                rev = 1
                created_at = _now_iso()
                stored_owner = actor_name
            if rev >= 2**63:
                raise WorldError("CONFLICT", "Revision cannot be incremented", details={"target_key": target})
            new_rel = str(PurePosixPath("artifacts") / workspace / artifact_id / f"r{rev}")
            result = {
                "workspace": workspace,
                "artifact_id": artifact_id,
                "owner": stored_owner,
                "rev": rev,
                "size_bytes": len(data),
                "sha256": digest,
                "summary": summary,
            }
            if dry_run:
                if invariant_runner is not None:
                    invariant_runner()
                result["dry_run"] = True
                conn.execute("ROLLBACK")
                return result
            self._write_blob(new_rel, data)
            now = _now_iso()
            if row is None:
                conn.execute(
                    """
                    INSERT INTO artifacts (
                        workspace_id, artifact_id, owner, rev, size_bytes, sha256, summary,
                        created_at, updated_at, rel_blob_path
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (workspace, artifact_id, result["owner"], rev, len(data), digest, summary, created_at, now, new_rel),
                )
            else:
                conn.execute(
                    """
                    UPDATE artifacts
                       SET owner = ?, rev = ?, size_bytes = ?, sha256 = ?, summary = ?, updated_at = ?, rel_blob_path = ?
                     WHERE workspace_id = ? AND artifact_id = ?
                    """,
                    (result["owner"], rev, len(data), digest, summary, now, new_rel, workspace, artifact_id),
                )
            if invariant_runner is not None:
                invariant_runner()
            conn.execute("COMMIT")
            return result
        except BaseException:
            if conn.in_transaction:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            if new_rel:
                blob = self.world_dir / new_rel
                if blob.is_file() and not blob.is_symlink():
                    try:
                        blob.unlink()
                    except OSError:
                        pass
            raise
        finally:
            conn.close()


class WorkspaceProvider:
    """L1 ``ws.*`` provider over a :class:`WorkspaceStore`."""

    name: str = "workspaces"
    namespace: str | None = "ws"
    concurrency: str = "serialized"
    read_only: bool = False

    def __init__(
        self,
        store: WorkspaceStore,
        *,
        sandbox_root_resolver: Callable[[str], Path | None] | None = None,
        invariant_runner: Callable[[], None] | None = None,
    ) -> None:
        self.store = store
        self.sandbox_root_resolver = sandbox_root_resolver
        self.invariant_runner = invariant_runner

    def initialize(self) -> None:
        return None

    def close(self) -> None:
        return None

    def _visible(self, actor: dict[str, Any] | None) -> list[str]:
        names = list(self.store.workspaces)
        if actor is None:
            return sorted(names)
        return sorted(name for name in names if self.store.can_access(actor, name))

    def prompt_summary(self, actor: dict[str, Any] | None = None) -> str:
        names = self._visible(actor)
        if not names:
            return ""
        return "可用工作区: " + ", ".join(names)

    def _help_ops(self, actor: dict[str, Any]) -> list[str]:
        if actor.get("is_system"):
            return list(_WS_PARAMS)
        ops: set[str] = set()
        for name in self.store.workspaces:
            if self.store.can_access(actor, name):
                ops.add("ws.list")
            if self.store.allows(actor, name, "submit_by"):
                ops.add("ws.submit")
            if self.store.allows(actor, name, "read_by"):
                ops.update({"ws.artifacts", "ws.read", "ws.fetch"})
        return sorted(ops)

    def help(self, actor: dict[str, Any]) -> dict[str, Any] | None:
        ops = self._help_ops(actor)
        if not ops:
            return None
        return fit_world_response(
            {
                "type": "workspaces",
                "ops": ops,
                "op_params": {op: sorted(_WS_PARAMS[op]) for op in ops},
                "workspaces": self._visible(actor),
            }
        )

    def _sandbox(self, actor: dict[str, Any]) -> Path:
        agent_id = actor.get("agent_id")
        if not isinstance(agent_id, str) or not agent_id or self.sandbox_root_resolver is None:
            raise WorldError("CONFIG_ERROR", "无法解析调用方沙盒", details={"reason": "sandbox_root"})
        root = self.sandbox_root_resolver(agent_id)
        if root is None:
            raise WorldError("CONFIG_ERROR", "无法解析调用方沙盒", details={"reason": "sandbox_root"})
        return Path(root)

    def _payload_bytes(self, actor: dict[str, Any], params: dict[str, Any], max_bytes: int) -> bytes:
        has_content = "content" in params
        has_b64 = "content_b64" in params
        has_src = "src_path" in params and params.get("src_path") is not None
        if actor.get("is_system") and (has_content or has_b64):
            if has_content and has_b64:
                raise WorldError("VALIDATION_ERROR", "content 与 content_b64 不能同时提供")
            if has_src:
                raise WorldError("VALIDATION_ERROR", "直接提交内容时不能同时提供 src_path")
            if has_content:
                content = params.get("content")
                if not isinstance(content, str):
                    raise WorldError("VALIDATION_ERROR", "content 必须是字符串")
                return content.encode("utf-8")
            raw = params.get("content_b64")
            if not isinstance(raw, str):
                raise WorldError("VALIDATION_ERROR", "content_b64 必须是字符串")
            try:
                return base64.b64decode(raw, validate=True)
            except (ValueError, TypeError) as exc:
                raise WorldError("VALIDATION_ERROR", "content_b64 不是合法 base64") from exc
        if has_content or has_b64:
            raise WorldError("FORBIDDEN", "只有系统调用可以直接提交产物内容", details={"reason": "system_content"})
        src = params.get("src_path")
        rel = _request_segments(src, "src_path")
        try:
            return _read_sandbox_bytes(self._sandbox(actor), rel, max_bytes)
        except RegistryError as exc:
            raise WorldError("VALIDATION_ERROR", str(exc), details={"param": "src_path"}) from exc

    def _summary_row(self, actor: dict[str, Any], ws_id: str) -> dict[str, Any]:
        spec = self.store.spec(ws_id)
        policy = spec.get("artifacts") or {}
        return {
            "workspace": ws_id,
            "mode": spec.get("mode"),
            "description": spec.get("description") or "",
            "sandbox_rel_path": f"workspaces/{ws_id}",
            "artifacts": {
                "submit_by": list(policy.get("submit_by") or []),
                "read_by": list(policy.get("read_by") or []),
                "allowed_extensions": policy.get("allowed_extensions"),
                "max_bytes": int(policy.get("max_bytes") or DEFAULT_MAX_BYTES),
                "overwrite_policy": policy.get("overwrite_policy") or "owner_only",
                "can_submit": self.store.allows(actor, ws_id, "submit_by"),
                "can_read": self.store.allows(actor, ws_id, "read_by"),
            },
        }

    def execute(
        self,
        actor: dict[str, Any],
        op: str,
        params: dict[str, Any],
        *,
        read_only_check: bool = False,
    ) -> OpResult:
        full_op = op if op.startswith("ws.") else f"ws.{op}"
        if full_op not in _WS_PARAMS:
            raise WorldError("UNKNOWN_OP", f"未知工作区操作: {full_op}")
        if not isinstance(params, dict):
            raise WorldError("BAD_REQUEST", f"{full_op} 参数必须是 JSON 对象")
        extra = set(params) - _WS_PARAMS[full_op]
        if extra:
            raise WorldError("BAD_REQUEST", f"{full_op} 参数不合法: 未知参数 {sorted(extra)}")
        if read_only_check and full_op in _MUTATING:
            raise WorldError("FORBIDDEN", "只读世界检查不能提交产物")
        if full_op == "ws.list":
            rows = [self._summary_row(actor, name) for name in self._visible(actor)]
            return OpResult(data=fit_world_response({"workspaces": rows}), mutated=False, target_keys=[])
        if full_op == "ws.submit":
            return self._submit(actor, params)
        if full_op == "ws.artifacts":
            return self._artifacts(actor, params)
        if full_op == "ws.read":
            return self._read(actor, params)
        return self._fetch(actor, params)

    def _require_workspace(self, params: dict[str, Any]) -> str:
        workspace = params.get("workspace")
        if not isinstance(workspace, str) or not workspace:
            raise WorldError("VALIDATION_ERROR", "缺少参数 workspace")
        self.store.spec(workspace)
        return workspace

    def _submit(self, actor: dict[str, Any], params: dict[str, Any]) -> OpResult:
        workspace = self._require_workspace(params)
        if not self.store.allows(actor, workspace, "submit_by"):
            raise WorldError(
                "FORBIDDEN",
                f"角色 {_actor_name(actor)} 不能向工作区 {workspace} 提交产物",
                details={"reason": "submit_denied", "workspace": workspace},
            )
        summary = params.get("summary", "")
        if not isinstance(summary, str):
            raise WorldError("VALIDATION_ERROR", "summary 必须是字符串")
        artifact_id = validate_artifact_id(params.get("artifact_id"))
        if "dry_run" in params and type(params.get("dry_run")) is not bool:
            raise WorldError("VALIDATION_ERROR", "dry_run 必须是布尔值")
        dry_run = bool(params.get("dry_run"))
        policy = self.store.spec(workspace).get("artifacts") or {}
        data = self._payload_bytes(actor, params, int(policy.get("max_bytes") or DEFAULT_MAX_BYTES))
        result = self.store.submit_artifact(
            actor,
            workspace,
            artifact_id,
            data,
            summary=summary,
            expected_rev=params.get("expected_rev"),
            dry_run=dry_run,
            invariant_runner=self.invariant_runner,
        )
        return OpResult(
            data=fit_world_response(result),
            mutated=not dry_run,
            target_keys=[f"ws:{workspace}/{result['artifact_id']}"],
        )

    def _artifacts(self, actor: dict[str, Any], params: dict[str, Any]) -> OpResult:
        workspace = params.get("workspace")
        if workspace is not None and not isinstance(workspace, str):
            raise WorldError("VALIDATION_ERROR", "workspace 必须是字符串")
        if isinstance(workspace, str):
            self.store.spec(workspace)
        prefix = params.get("prefix")
        limit = params.get("limit", DEFAULT_LIST_LIMIT)
        if type(limit) is not int or not 1 <= limit <= MAX_LIST_LIMIT:
            raise WorldError("VALIDATION_ERROR", f"limit 必须是 1 到 {MAX_LIST_LIMIT} 的整数")
        if workspace is None:
            names = [name for name in self.store.workspaces if self.store.allows(actor, name, "read_by")]
        else:
            if not self.store.allows(actor, workspace, "read_by"):
                raise WorldError(
                    "FORBIDDEN",
                    f"角色 {_actor_name(actor)} 不能读取工作区 {workspace} 的产物",
                    details={"reason": "read_denied", "workspace": workspace},
                )
            names = [workspace]
        rows: list[dict[str, Any]] = []
        for name in names:
            rows.extend(self.store.list_artifacts(name, prefix if isinstance(prefix, str) else None))
        rows.sort(key=lambda item: (item["workspace"], item["artifact_id"]))
        trimmed = rows[:limit]
        keys = [f"ws:{item['workspace']}/{item['artifact_id']}" for item in trimmed[:100]]
        return OpResult(
            data=fit_world_response({"artifacts": trimmed, "count": len(trimmed)}),
            mutated=False,
            target_keys=keys,
        )

    def _read(self, actor: dict[str, Any], params: dict[str, Any]) -> OpResult:
        workspace = self._require_workspace(params)
        if not self.store.allows(actor, workspace, "read_by"):
            raise WorldError(
                "FORBIDDEN",
                f"角色 {_actor_name(actor)} 不能读取工作区 {workspace} 的产物",
                details={"reason": "read_denied", "workspace": workspace},
            )
        artifact_id = validate_artifact_id(params.get("artifact_id"))
        offset = params.get("offset", 0)
        limit = params.get("limit", DEFAULT_READ_LIMIT)
        if type(offset) is not int or offset < 0:
            raise WorldError("VALIDATION_ERROR", "offset 必须是非负整数")
        if type(limit) is not int or not 1 <= limit <= MAX_READ_LIMIT:
            raise WorldError("VALIDATION_ERROR", f"limit 必须是 1 到 {MAX_READ_LIMIT} 的整数")
        meta = self.store.meta_artifact(workspace, artifact_id)
        if meta is None:
            raise WorldError("NOT_FOUND", f"产物不存在: {artifact_id}", details={"artifact_id": artifact_id})
        self.store._require_ready()
        conn = self.store._open(read_only=True)
        try:
            row = self.store._fetch(conn, workspace, artifact_id)
        finally:
            conn.close()
        assert row is not None
        blob = self.store._read_blob(row["rel_blob_path"])
        window = blob[offset : offset + limit]
        try:
            text = window.decode("utf-8")
        except UnicodeDecodeError:
            extra = blob[offset : offset + limit + 3]
            try:
                text = extra.decode("utf-8")
                window = extra
            except UnicodeDecodeError as exc:
                raise WorldError("VALIDATION_ERROR", "产物切片不是有效 UTF-8", details={"artifact_id": artifact_id}) from exc
        consumed = len(window)
        return OpResult(
            data=fit_world_response(
                {
                    "workspace": workspace,
                    "artifact_id": artifact_id,
                    "text": text,
                    "offset": offset,
                    "total_bytes": len(blob),
                    "rev": meta["rev"],
                    "sha256": meta["sha256"],
                    "has_more": offset + consumed < len(blob),
                }
            ),
            mutated=False,
            target_keys=[f"ws:{workspace}/{artifact_id}"],
        )

    def _fetch(self, actor: dict[str, Any], params: dict[str, Any]) -> OpResult:
        workspace = self._require_workspace(params)
        if not self.store.allows(actor, workspace, "read_by"):
            raise WorldError(
                "FORBIDDEN",
                f"角色 {_actor_name(actor)} 不能读取工作区 {workspace} 的产物",
                details={"reason": "read_denied", "workspace": workspace},
            )
        artifact_id = validate_artifact_id(params.get("artifact_id"))
        dst = _request_segments(params.get("dst_path"), "dst_path")
        meta = self.store.meta_artifact(workspace, artifact_id)
        if meta is None:
            raise WorldError("NOT_FOUND", f"产物不存在: {artifact_id}", details={"artifact_id": artifact_id})
        self.store._require_ready()
        conn = self.store._open(read_only=True)
        try:
            row = self.store._fetch(conn, workspace, artifact_id)
        finally:
            conn.close()
        assert row is not None
        data = self.store._read_blob(row["rel_blob_path"])
        _write_sandbox_bytes(self._sandbox(actor), dst, data)
        return OpResult(
            data=fit_world_response(
                {
                    "workspace": workspace,
                    "artifact_id": artifact_id,
                    "dst_path": dst,
                    "size_bytes": len(data),
                    "sha256": meta["sha256"],
                    "rev": meta["rev"],
                }
            ),
            mutated=False,
            target_keys=[f"ws:{workspace}/{artifact_id}"],
        )
