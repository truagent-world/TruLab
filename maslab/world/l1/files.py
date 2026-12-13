"""Controlled collaborative files: configuration, store, and ``file.*`` provider.

This module is the P0 replacement for the old ``documents`` layer. Every file
(text or binary) lives under one uniform ``file_id`` namespace with a single
private SQLite store (``world/.files.sqlite``) and content-addressed binary
blobs (``world/blobs/<sha256>``). There is no legacy ``doc.*`` alias.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import base64
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
import tempfile
from typing import Any, Callable, Iterator, Literal

from maslab.world.l1.mounts import _validate_allowed_by
from maslab.world.l2.types import OpResult, fit_world_response
from maslab.world.store import (
    WORLD_DIR,
    authorize_actor,
    check_under,
    is_read_only_world_call,
    readonly_sql_authorizer,
    safe_world_rel,
)
from maslab.protocol.errors import RegistryError, WorldError


MAX_READ_TARGET_KEYS = 100
DEFAULT_MAX_BYTES = 4 * 1024 * 1024
HARD_MAX_BYTES = 16 * 1024 * 1024
DEFAULT_MAX_FILES = 200
HARD_MAX_FILES = 1000
FILE_FORMATS = frozenset({"markdown", "text", "json", "yaml", "binary"})
ITEM_ID_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}(?:/[A-Za-z0-9][A-Za-z0-9_.-]{0,127})*$"
)
COLLECTION_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
FILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}$")
_EXT_RE = re.compile(r"^\.[a-z0-9][a-z0-9._-]{0,31}$")
_OWNER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
_DYNAMIC_SELECTOR_RE = re.compile(r"^(?:\*|agent:[A-Za-z][A-Za-z0-9_-]{0,63}|group:[A-Za-z][A-Za-z0-9_-]{0,63})$")
_ITEM_KEYS = frozenset(
    {
        "src",
        "initial_content",
        "title",
        "format",
        "max_bytes",
        "read_by",
        "write_by",
        "append_by",
        "auto_stamp_actor",
        "concurrency",
        "immutable",
    }
)
_COLLECTION_KEYS = frozenset(
    {
        "prefix",
        "description",
        "allowed_formats",
        "allowed_extensions",
        "max_bytes",
        "max_files",
        "read_by",
        "create_by",
        "write_by",
        "append_by",
        "delete_by",
        "owner_policy",
        "auto_stamp_actor",
        "concurrency",
    }
)
_OWNER_POLICY_KEYS = frozenset(
    {
        "read_scope",
        "write_scope",
        "write_bypass_roles",
        "delete_scope",
        "delete_bypass_roles",
    }
)
_READ_SCOPES = frozenset({"all", "owner_only"})
_WRITE_SCOPES = frozenset({"any", "owner_only", "owner_or_roles", "not_owner"})
_MUTATING = frozenset(
    {"file.create", "file.write", "file.patch", "file.append", "file.delete", "file.upload"}
)
_FILE_PARAMS: dict[str, set[str]] = {
    "file.list": {"collection", "owner", "prefix"},
    "file.read": {"file_id", "start_line", "end_line"},
    "file.search": {"query", "file_id", "collection", "regex", "limit"},
    "file.exists": {"file_id", "contains", "regex", "min_bytes"},
    "file.history": {"file_id", "limit"},
    "file.download": {"file_id", "dst_path"},
    "file.create": {"collection", "name", "content", "format", "title", "dry_run", "file_id", "read_by"},
    "file.write": {"file_id", "content", "expected_rev", "summary", "dry_run"},
    "file.patch": {"file_id", "target", "replacement", "expected_rev", "replace_all", "summary", "dry_run"},
    "file.append": {"file_id", "content", "expected_rev", "summary", "dry_run"},
    "file.delete": {"file_id", "expected_rev", "dry_run"},
    "file.upload": {
        "file_id",
        "src_path",
        "collection",
        "summary",
        "format",
        "expected_rev",
        "dry_run",
        "content",
        "content_b64",
    },
}

_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS files (
        file_id TEXT PRIMARY KEY,
        collection_id TEXT,
        title TEXT,
        format TEXT NOT NULL,
        content TEXT,
        rel_blob_path TEXT,
        owner TEXT,
        rev INTEGER NOT NULL DEFAULT 1,
        sha256 TEXT NOT NULL,
        size_bytes INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        updated_by TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS file_revisions (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        file_id TEXT NOT NULL,
        rev INTEGER NOT NULL,
        actor TEXT NOT NULL,
        op TEXT NOT NULL,
        summary TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        size_bytes INTEGER NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS file_dynamic (
        file_id TEXT PRIMARY KEY,
        spec_json TEXT NOT NULL
    )
    """,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _digest_bytes(data: bytes) -> tuple[str, int]:
    return hashlib.sha256(data).hexdigest(), len(data)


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
) -> list[str]:
    if raw is None or raw == []:
        return []
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise RegistryError(f"{label} 必须是选择器列表")
    rest = [item for item in raw if item != "*"]
    validated: list[str] = []
    if rest:
        validated = list(_validate_allowed_by(rest, groups=groups, agent_names=agent_names, label=label) or [])
    if "*" in raw:
        return ["*"] + [item for item in validated if item != "*"]
    return validated


def _check_file_id(file_id: Any, label: str) -> str:
    if not isinstance(file_id, str) or not file_id or len(file_id) > 256 or not ITEM_ID_RE.fullmatch(file_id):
        raise RegistryError(f"{label} 文件 ID 不合法: {file_id!r}")
    return file_id


def _text_format_for_suffix(suffix: str) -> str:
    if suffix == ".md":
        return "markdown"
    if suffix == ".json":
        return "json"
    if suffix in {".yaml", ".yml"}:
        return "yaml"
    return "text"


def _format_for_path(path: Path) -> str:
    return _text_format_for_suffix(path.suffix.lower())


def _file_extension(file_id: str) -> str:
    name = file_id.rsplit("/", 1)[-1]
    if "." not in name or name.startswith("."):
        return ""
    return "." + name.rsplit(".", 1)[-1].lower()


def _iter_regular_files(root: Path, label: str) -> list[Path]:
    if root.is_symlink():
        raise RegistryError(f"{label} 不能是符号链接")
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        kept: list[str] = []
        for dirname in list(dirnames):
            path = current / dirname
            if path.is_symlink():
                raise RegistryError(f"{label} 不允许符号链接: {dirname}")
            if dirname.startswith("."):
                continue
            kept.append(dirname)
        dirnames[:] = kept
        for filename in filenames:
            path = current / filename
            rel = path.relative_to(root)
            if filename.startswith(".") or any(part.startswith(".") for part in rel.parts):
                continue
            if path.is_symlink():
                raise RegistryError(f"{label} 不允许符号链接: {rel.as_posix()}")
            if path.is_file():
                found.append(path)
    found.sort()
    return found


def _readonly_item(*, src: str, read_by: list[str], fmt: str) -> dict[str, Any]:
    return {
        "title": "",
        "format": fmt,
        "max_bytes": DEFAULT_MAX_BYTES,
        "read_by": list(read_by),
        "write_by": [],
        "append_by": [],
        "auto_stamp_actor": False,
        "concurrency": {"mode": "none"},
        "src": src,
        "immutable": True,
    }


def _private_reader(
    owner: str,
    *,
    groups: set[str] | None,
    agent_names: set[str] | None,
) -> list[str]:
    if not _OWNER_RE.fullmatch(owner):
        raise RegistryError(f"world/private/{owner} 所有者名称不合法")
    if groups is None and agent_names is None:
        return [f"agent:{owner}"]
    if agent_names is not None and owner in agent_names:
        return [f"agent:{owner}"]
    if groups is not None and owner in groups:
        return [f"group:{owner}"]
    raise RegistryError(f"world/private/{owner} 必须是已声明的 agent 或 group/pool 名称")


def discover_convention_files(
    template: Path,
    *,
    groups: set[str] | None = None,
    agent_names: set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Auto-register ``world/public`` and ``world/private/<owner>`` files as read-only items."""
    template = Path(template)
    world = template / WORLD_DIR
    found: dict[str, dict[str, Any]] = {}
    public = world / "public"
    if public.exists():
        if public.is_symlink() or not public.is_dir():
            raise RegistryError("world/public 必须是目录且不能是符号链接")
        for path in _iter_regular_files(public, "world/public"):
            rel = path.relative_to(public).as_posix()
            file_id = _check_file_id(f"public/{rel}", "world/public")
            found[file_id] = _readonly_item(
                src=f"world/public/{rel}",
                read_by=["*"],
                fmt=_discovery_format(path),
            )
    private = world / "private"
    if private.exists():
        if private.is_symlink() or not private.is_dir():
            raise RegistryError("world/private 必须是目录且不能是符号链接")
        for owner_dir in sorted(private.iterdir(), key=lambda item: item.name):
            if owner_dir.name.startswith("."):
                continue
            if owner_dir.is_symlink() or not owner_dir.is_dir():
                raise RegistryError(f"world/private/{owner_dir.name} 必须是真实目录")
            read_by = _private_reader(owner_dir.name, groups=groups, agent_names=agent_names)
            for path in _iter_regular_files(owner_dir, f"world/private/{owner_dir.name}"):
                rel = path.relative_to(owner_dir).as_posix()
                file_id = _check_file_id(f"private/{owner_dir.name}/{rel}", "world/private")
                found[file_id] = _readonly_item(
                    src=f"world/private/{owner_dir.name}/{rel}",
                    read_by=read_by,
                    fmt=_discovery_format(path),
                )
    return found


def _discovery_format(path: Path) -> str:
    """Detect text vs binary for a convention file."""
    try:
        data = _read_file_bytes(path, label=f"world/{path.name}", max_bytes=HARD_MAX_BYTES)
    except RegistryError:
        raise
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return "binary"
    return _format_for_path(path)


def _max_bytes(raw: Any, label: str, *, default: int = DEFAULT_MAX_BYTES) -> int:
    if raw is None:
        return default
    if type(raw) is not int or not 1 <= raw <= HARD_MAX_BYTES:
        raise RegistryError(f"{label} 必须是 1 到 {HARD_MAX_BYTES} 之间的整数")
    return raw


def _max_files(raw: Any, label: str) -> int:
    if raw is None:
        return DEFAULT_MAX_FILES
    if type(raw) is not int or not 1 <= raw <= HARD_MAX_FILES:
        raise RegistryError(f"{label} 必须是 1 到 {HARD_MAX_FILES} 之间的整数")
    return raw


def _concurrency(raw: Any, label: str) -> dict[str, str]:
    if raw is None:
        return {"mode": "none"}
    if not isinstance(raw, dict) or set(raw) - {"mode"}:
        raise RegistryError(f"{label} 仅允许 mode")
    mode = raw.get("mode", "none")
    if mode not in {"none", "optimistic"}:
        raise RegistryError(f"{label}.mode 仅支持 none 或 optimistic")
    return {"mode": mode}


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


def _validate_prefix(prefix: Any, label: str) -> str:
    if not isinstance(prefix, str) or not prefix.endswith("/") or prefix.startswith("/") or "\\" in prefix or "\x00" in prefix:
        raise RegistryError(f"{label} 必须是以 / 结尾的相对目录前缀")
    parts = prefix.split("/")[:-1]
    if not parts or any(part in {"", ".", ".."} or part.startswith(".") for part in parts):
        raise RegistryError(f"{label} 不允许空段、隐藏段或路径穿越: {prefix}")
    return prefix


def _read_file_bytes(path: Path, *, label: str, max_bytes: int) -> bytes:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise RegistryError(f"{label} 必须是普通文件")
    if info.st_size > max_bytes:
        raise RegistryError(f"{label} 超过 max_bytes ({max_bytes})")
    return path.read_bytes()


def _read_text_file(path: Path, *, label: str, max_bytes: int) -> str:
    data = _read_file_bytes(path, label=label, max_bytes=max_bytes)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RegistryError(f"{label} 必须是 UTF-8 文本") from exc


def _dynamic_read_by(raw: Any) -> list[str]:
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise WorldError("VALIDATION_ERROR", "read_by 必须是选择器列表", details={"rule": "read_by"})
    out: list[str] = []
    for item in raw:
        if not _DYNAMIC_SELECTOR_RE.fullmatch(item):
            raise WorldError(
                "VALIDATION_ERROR",
                f"read_by 选择器不合法: {item!r}",
                details={"rule": "read_by"},
            )
        if item not in out:
            out.append(item)
    return out


def _ensure_json_text(content: str, label: str) -> None:
    if not content.strip():
        return
    try:
        json.loads(content)
    except ValueError as exc:
        raise RegistryError(f"{label} 不是合法 JSON: {exc}") from exc


def _owner_policy(
    raw: Any,
    *,
    groups: set[str] | None,
    agent_names: set[str] | None,
    label: str,
) -> dict[str, Any]:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict) or set(raw) - _OWNER_POLICY_KEYS:
        raise RegistryError(f"{label} 字段不合法")
    read_scope = raw.get("read_scope", "all")
    write_scope = raw.get("write_scope", "any")
    delete_scope = raw.get("delete_scope", "any")
    if read_scope not in _READ_SCOPES:
        raise RegistryError(f"{label}.read_scope 仅支持 all 或 owner_only")
    if write_scope not in _WRITE_SCOPES or delete_scope not in _WRITE_SCOPES:
        raise RegistryError(f"{label} 的 write_scope/delete_scope 不合法")
    return {
        "read_scope": read_scope,
        "write_scope": write_scope,
        "write_bypass_roles": _selectors(
            raw.get("write_bypass_roles", []),
            groups=groups,
            agent_names=agent_names,
            label=f"{label}.write_bypass_roles",
        ),
        "delete_scope": delete_scope,
        "delete_bypass_roles": _selectors(
            raw.get("delete_bypass_roles", []),
            groups=groups,
            agent_names=agent_names,
            label=f"{label}.delete_bypass_roles",
        ),
    }


def validate_files_config(
    raw: Any,
    template: Path,
    *,
    groups: set[str] | None = None,
    agent_names: set[str] | None = None,
) -> dict[str, Any] | None:
    """Validate ``world.files`` items and collections."""
    explicit = raw is not None
    if raw is None:
        raw = {}
    if not isinstance(raw, dict) or set(raw) - {"items", "collections"}:
        raise RegistryError("world.files 字段不合法")
    if "items" in raw and not isinstance(raw.get("items"), dict):
        raise RegistryError("world.files.items 必须是对象")
    if "collections" in raw and not isinstance(raw.get("collections"), dict):
        raise RegistryError("world.files.collections 必须是对象")
    raw_items = raw.get("items") or {}
    raw_collections = raw.get("collections") or {}
    discovered = discover_convention_files(template, groups=groups, agent_names=agent_names)

    items: dict[str, dict[str, Any]] = {}
    for file_id, spec in raw_items.items():
        label = f"world.files.items.{file_id}"
        file_id = _check_file_id(file_id, "world.files.items")
        if not isinstance(spec, dict) or set(spec) - _ITEM_KEYS:
            if isinstance(spec, dict) and "doc_id" in spec:
                raise RegistryError(f"{label}.doc_id 已移除；请改用 file_id")
            raise RegistryError(f"{label} 字段不合法")
        if "doc_id" in spec:
            raise RegistryError(f"{label}.doc_id 已移除；请改用 file_id")
        if "src" in spec and "initial_content" in spec:
            raise RegistryError(f"{label} 不能同时指定 src 与 initial_content")
        fmt = spec.get("format", "markdown")
        if fmt not in FILE_FORMATS:
            raise RegistryError(f"{label}.format 不合法")
        max_bytes = _max_bytes(spec.get("max_bytes"), f"{label}.max_bytes")
        title = spec.get("title", "")
        if not isinstance(title, str):
            raise RegistryError(f"{label}.title 必须是字符串")
        initial = ""
        src_rel = None
        if "src" in spec and spec["src"] is not None:
            rel = safe_world_rel(spec["src"], f"{label}.src")
            path = template / rel
            check_under(path, template / WORLD_DIR)
            if not path.exists():
                raise RegistryError(f"{label}.src 文件不存在: {spec['src']}")
            if fmt == "binary":
                _read_file_bytes(path, label=f"{label}.src", max_bytes=max_bytes)
            else:
                initial = _read_text_file(path, label=f"{label}.src", max_bytes=max_bytes)
            src_rel = rel.as_posix()
        elif "initial_content" in spec and spec["initial_content"] is not None:
            if not isinstance(spec["initial_content"], str):
                raise RegistryError(f"{label}.initial_content 必须是字符串")
            initial = spec["initial_content"]
            if len(initial.encode("utf-8")) > max_bytes:
                raise RegistryError(f"{label}.initial_content 超过 max_bytes")
        if fmt == "json":
            _ensure_json_text(initial, f"{label} 初始内容")
        stamp = spec.get("auto_stamp_actor", False)
        if not isinstance(stamp, bool):
            raise RegistryError(f"{label}.auto_stamp_actor 必须是布尔值")
        immutable = spec.get("immutable", False)
        if not isinstance(immutable, bool):
            raise RegistryError(f"{label}.immutable 必须是布尔值")
        items[file_id] = {
            "title": title,
            "format": fmt,
            "max_bytes": max_bytes,
            "read_by": _selectors(spec.get("read_by", []), groups=groups, agent_names=agent_names, label=f"{label}.read_by"),
            "write_by": _selectors(spec.get("write_by", []), groups=groups, agent_names=agent_names, label=f"{label}.write_by"),
            "append_by": _selectors(spec.get("append_by", []), groups=groups, agent_names=agent_names, label=f"{label}.append_by"),
            "auto_stamp_actor": stamp,
            "concurrency": _concurrency(spec.get("concurrency"), f"{label}.concurrency"),
            "immutable": immutable,
        }
        if src_rel is not None:
            items[file_id]["src"] = src_rel
        else:
            items[file_id]["initial_content"] = initial

    collections: dict[str, dict[str, Any]] = {}
    for col_id, spec in raw_collections.items():
        label = f"world.files.collections.{col_id}"
        if not isinstance(col_id, str) or not COLLECTION_ID_RE.fullmatch(col_id):
            raise RegistryError(f"world.files.collections ID 不合法: {col_id!r}")
        if not isinstance(spec, dict) or set(spec) - _COLLECTION_KEYS:
            if isinstance(spec, dict) and "max_docs" in spec:
                raise RegistryError(f"{label}.max_docs 已移除；请改用 max_files")
            raise RegistryError(f"{label} 字段不合法")
        if "max_docs" in spec:
            raise RegistryError(f"{label}.max_docs 已移除；请改用 max_files")
        prefix = _validate_prefix(spec.get("prefix"), f"{label}.prefix")
        description = spec.get("description", "")
        if not isinstance(description, str):
            raise RegistryError(f"{label}.description 必须是字符串")
        formats = spec.get("allowed_formats", sorted(FILE_FORMATS))
        if (
            not isinstance(formats, list)
            or not formats
            or any(item not in FILE_FORMATS for item in formats)
            or len(set(formats)) != len(formats)
        ):
            raise RegistryError(f"{label}.allowed_formats 必须是 markdown/text/json/yaml/binary 的非空子集")
        stamp = spec.get("auto_stamp_actor", False)
        if not isinstance(stamp, bool):
            raise RegistryError(f"{label}.auto_stamp_actor 必须是布尔值")
        collections[col_id] = {
            "prefix": prefix,
            "description": description,
            "allowed_formats": list(formats),
            "allowed_extensions": _extensions(spec.get("allowed_extensions"), f"{label}.allowed_extensions"),
            "max_bytes": _max_bytes(spec.get("max_bytes"), f"{label}.max_bytes"),
            "max_files": _max_files(spec.get("max_files"), f"{label}.max_files"),
            "read_by": _selectors(spec.get("read_by", []), groups=groups, agent_names=agent_names, label=f"{label}.read_by"),
            "create_by": _selectors(spec.get("create_by", []), groups=groups, agent_names=agent_names, label=f"{label}.create_by"),
            "write_by": _selectors(spec.get("write_by", []), groups=groups, agent_names=agent_names, label=f"{label}.write_by"),
            "append_by": _selectors(spec.get("append_by", []), groups=groups, agent_names=agent_names, label=f"{label}.append_by"),
            "delete_by": _selectors(spec.get("delete_by", []), groups=groups, agent_names=agent_names, label=f"{label}.delete_by"),
            "owner_policy": _owner_policy(
                spec.get("owner_policy"),
                groups=groups,
                agent_names=agent_names,
                label=f"{label}.owner_policy",
            ),
            "auto_stamp_actor": stamp,
            "concurrency": _concurrency(spec.get("concurrency"), f"{label}.concurrency"),
        }

    merged = dict(discovered)
    merged.update(items)
    items = merged
    if not items and not collections:
        if explicit:
            raise RegistryError("world.files 至少需要声明非空的 items 或 collections")
        return None

    prefixes = [(col_id, spec["prefix"]) for col_id, spec in collections.items()]
    for index, (left_id, left) in enumerate(prefixes):
        for right_id, right in prefixes[index + 1 :]:
            if left.startswith(right) or right.startswith(left):
                raise RegistryError(f"world.files.collections 前缀重叠: {left_id} 与 {right_id}")
    for file_id in items:
        for col_id, prefix in prefixes:
            if file_id.startswith(prefix) or prefix.startswith(file_id + "/"):
                raise RegistryError(f"world.files 文件 {file_id} 与集合 {col_id} 的前缀重叠")
    return {"items": items, "collections": collections}


class FileStore:
    """ACID file metadata store at ``runs/<Run>/world/.files.sqlite`` plus ``world/blobs/``."""

    def __init__(
        self,
        run_dir: Path,
        files: dict[str, Any],
        *,
        invariant_runner: Callable[[], None] | None = None,
    ) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.world_dir = self.run_dir / WORLD_DIR
        self.path = self.world_dir / ".files.sqlite"
        self.blobs_dir = self.world_dir / "blobs"
        self.config = files
        self.items: dict[str, dict[str, Any]] = dict(files.get("items") or {})
        self.collections: dict[str, dict[str, Any]] = dict(files.get("collections") or {})
        self.invariant_runner = invariant_runner
        self._ready = False

    def _private_file(self, path: Path) -> None:
        if path.is_symlink() or path.resolve() != path or not path.is_relative_to(self.world_dir):
            raise RegistryError("受控文件数据库必须位于私有 world 目录内且不能是符号链接")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RegistryError("受控文件数据库必须是没有额外硬链接的普通文件")

    def _open(self, *, read_only: bool) -> sqlite3.Connection:
        self._private_file(self.path)
        if stat.S_IMODE(self.world_dir.stat().st_mode) != 0o700 or stat.S_IMODE(self.path.stat().st_mode) != 0o600:
            raise RegistryError("受控文件存储需要 0700 world 目录和 0600 数据库文件")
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
            if is_read_only_world_call():
                conn.set_authorizer(readonly_sql_authorizer)
        except BaseException:
            conn.close()
            raise
        return conn

    def initialize(self) -> None:
        """Create the private database and seed static items once."""
        if self.world_dir.is_symlink():
            raise RegistryError("Run world 目录不能是符号链接")
        self.world_dir.mkdir(mode=0o700, exist_ok=True)
        try:
            fd = os.open(self.world_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fchmod(fd, 0o700)
                fcntl.flock(fd, fcntl.LOCK_EX)
                self.blobs_dir.mkdir(mode=0o700, exist_ok=True)
                if self.blobs_dir.is_symlink() or not self.blobs_dir.is_dir():
                    raise RegistryError("world/blobs 必须是目录且不能是符号链接")
                os.chmod(self.blobs_dir, 0o700)
                if not os.path.lexists(self.path):
                    self.path.touch(mode=0o600)
                else:
                    self._private_file(self.path)
                self.path.chmod(0o600)
                with closing(self._open(read_only=False)) as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        for statement in _SCHEMA_STATEMENTS:
                            conn.execute(statement)
                        self._seed_items(conn)
                        self._hydrate_dynamic(conn)
                        conn.execute("COMMIT")
                    except BaseException:
                        if conn.in_transaction:
                            conn.execute("ROLLBACK")
                        raise
            finally:
                os.close(fd)
        except (OSError, UnicodeError, sqlite3.Error) as exc:
            raise RegistryError(f"无法初始化受控文件存储: {exc}") from exc
        self._ready = True

    def _initial_payload(self, file_id: str, spec: dict[str, Any]) -> tuple[str, bytes | None]:
        fmt = spec["format"]
        if spec.get("src"):
            path = self.run_dir / spec["src"]
            check_under(path, self.world_dir)
            if fmt == "binary":
                return "", _read_file_bytes(path, label=f"files.items.{file_id}.src", max_bytes=spec["max_bytes"])
            text = _read_text_file(path, label=f"files.items.{file_id}.src", max_bytes=spec["max_bytes"])
        else:
            text = spec.get("initial_content") or ""
        if fmt == "binary":
            return "", text.encode("utf-8")
        if fmt == "json" and text.strip():
            try:
                json.loads(text)
            except ValueError as exc:
                raise RegistryError(f"文件 {file_id} 的初始内容不是合法 JSON") from exc
        return text, None

    def _seed_items(self, conn: sqlite3.Connection) -> None:
        now = _now_iso()
        for file_id, spec in self.items.items():
            exists = conn.execute("SELECT 1 FROM files WHERE file_id = ?", (file_id,)).fetchone()
            if exists is not None:
                continue
            content, blob = self._initial_payload(file_id, spec)
            raw = blob if blob is not None else content.encode("utf-8")
            digest, size = _digest_bytes(raw)
            rel_blob = None
            if blob is not None:
                rel_blob = str(PurePosixPath("blobs") / digest)
                self._write_blob(digest, blob)
            conn.execute(
                """
                INSERT INTO files (
                    file_id, collection_id, title, format, content, rel_blob_path, owner, rev,
                    sha256, size_bytes, created_at, updated_at, updated_by
                ) VALUES (?, NULL, ?, ?, ?, ?, 'system', 1, ?, ?, ?, ?, 'system')
                """,
                (
                    file_id,
                    spec.get("title") or file_id,
                    spec["format"],
                    content,
                    rel_blob,
                    digest,
                    size,
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO file_revisions (file_id, rev, actor, op, summary, sha256, size_bytes, created_at)
                VALUES (?, 1, 'system', 'init', 'seed item', ?, ?, ?)
                """,
                (file_id, digest, size, now),
            )

    def _hydrate_dynamic(self, conn: sqlite3.Connection) -> None:
        rows = conn.execute("SELECT file_id, spec_json FROM file_dynamic").fetchall()
        for row in rows:
            try:
                spec = json.loads(row["spec_json"])
            except ValueError:
                continue
            if isinstance(spec, dict) and isinstance(row["file_id"], str):
                self.items[row["file_id"]] = spec

    def _require_ready(self) -> None:
        if self._ready:
            return
        if not self.path.exists():
            raise WorldError("BAD_REQUEST", "受控文件存储尚未初始化")
        try:
            with closing(self._open(read_only=True)) as conn:
                row = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'files'"
                ).fetchone()
        except (OSError, sqlite3.Error, RegistryError) as exc:
            raise WorldError("BAD_REQUEST", f"受控文件存储尚未初始化: {exc}") from exc
        if row is None:
            raise WorldError("BAD_REQUEST", "受控文件存储尚未初始化")
        self._ready = True

    @contextmanager
    def _read_conn(self) -> Iterator[sqlite3.Connection]:
        self._require_ready()
        conn = self._open(read_only=True)
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _write_conn(self, *, dry_run: bool) -> Iterator[sqlite3.Connection]:
        self._require_ready()
        if is_read_only_world_call():
            raise WorldError(
                "FORBIDDEN",
                "只读操作不能修改受控文件",
                details={"reason": "read_only_violation"},
            )
        conn = self._open(read_only=False)
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            if self.invariant_runner is not None:
                self.invariant_runner()
            if conn.in_transaction:
                conn.execute("ROLLBACK" if dry_run else "COMMIT")
        except BaseException:
            if conn.in_transaction:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            raise
        finally:
            conn.close()

    def _match(self, actor: dict[str, Any], selectors: list[str] | None) -> bool:
        if actor.get("is_system"):
            return True
        if not selectors:
            return False
        return authorize_actor(list(selectors), actor, default_allow=False)

    def _spec_for_id(self, file_id: str, collection_id: str | None) -> tuple[str, dict[str, Any]]:
        if collection_id:
            spec = self.collections.get(collection_id)
            if spec is None:
                raise WorldError("NOT_FOUND", f"文件集合不存在: {collection_id}")
            return "collection", spec
        spec = self.items.get(file_id)
        if spec is None:
            raise WorldError("NOT_FOUND", f"文件不存在: {file_id}")
        return "item", spec

    def _collection_for_file(self, file_id: str) -> tuple[str, dict[str, Any]] | None:
        matches = [
            (col_id, spec)
            for col_id, spec in self.collections.items()
            if file_id.startswith(spec["prefix"])
        ]
        if not matches:
            return None
        matches.sort(key=lambda item: len(item[1]["prefix"]), reverse=True)
        return matches[0]

    def _can(self, actor: dict[str, Any], kind: str, spec: dict[str, Any], op: str) -> bool:
        if spec.get("immutable") and op != "read":
            return False
        if op == "read":
            return self._match(actor, spec.get("read_by"))
        if op == "write":
            return self._match(actor, spec.get("write_by"))
        if op == "append":
            return self._match(actor, spec.get("append_by")) or self._match(actor, spec.get("write_by"))
        if op == "delete":
            return kind == "collection" and self._match(actor, spec.get("delete_by"))
        if op == "create":
            return kind == "collection" and self._match(actor, spec.get("create_by"))
        return False

    def _any_access(self, actor: dict[str, Any], kind: str, spec: dict[str, Any]) -> bool:
        return any(self._can(actor, kind, spec, op) for op in ("read", "write", "append", "delete", "create"))

    def _readable(self, actor: dict[str, Any], kind: str, spec: dict[str, Any], row: sqlite3.Row) -> bool:
        if not self._can(actor, kind, spec, "read"):
            return False
        return not self._owner_denied(actor, spec, row, scope_key="read_scope")

    def _owner_denied(
        self,
        actor: dict[str, Any],
        spec: dict[str, Any],
        row: sqlite3.Row,
        *,
        scope_key: str,
    ) -> bool:
        if actor.get("is_system") or "owner_policy" not in spec:
            return False
        policy = spec.get("owner_policy") or {}
        scope = policy.get(scope_key, "all" if scope_key == "read_scope" else "any")
        if scope in {"all", "any", None}:
            return False
        is_owner = row["owner"] == actor.get("name")
        bypass_key = "write_bypass_roles" if scope_key == "write_scope" else "delete_bypass_roles"
        if scope_key == "read_scope":
            return scope == "owner_only" and not is_owner
        bypass = list(policy.get(bypass_key) or [])
        bypass_ok = bool(bypass) and self._match(actor, bypass) and not actor.get("is_system")
        if scope == "owner_only":
            return not is_owner
        if scope == "owner_or_roles":
            return not is_owner and not bypass_ok
        if scope == "not_owner":
            return is_owner
        return False

    def _owner_reason(self, scope: str) -> str:
        return {
            "owner_only": "file_owner_only",
            "owner_or_roles": "file_owner_or_roles",
            "not_owner": "file_not_owner",
        }.get(scope, "file_owner_only")

    def _enforce_owner(
        self,
        actor: dict[str, Any],
        spec: dict[str, Any],
        row: sqlite3.Row,
        *,
        scope_key: str,
    ) -> None:
        if not self._owner_denied(actor, spec, row, scope_key=scope_key):
            return
        policy = spec.get("owner_policy") or {}
        scope = policy.get(scope_key, "any")
        bypass_key = "write_bypass_roles" if scope_key == "write_scope" else "delete_bypass_roles"
        raise WorldError(
            "FORBIDDEN",
            f"角色 {_actor_name(actor)} 不满足文件 {row['file_id']} 的所有权策略 {scope}",
            details={
                "reason": self._owner_reason(str(scope)),
                "file_id": row["file_id"],
                "owner": row["owner"],
                "bypass_roles": list(policy.get(bypass_key) or []),
            },
        )

    def _fetch(self, conn: sqlite3.Connection, file_id: str) -> sqlite3.Row | None:
        return conn.execute("SELECT * FROM files WHERE file_id = ?", (file_id,)).fetchone()

    def _meta(self, actor: dict[str, Any], row: sqlite3.Row, kind: str, spec: dict[str, Any]) -> dict[str, Any]:
        return {
            "file_id": row["file_id"],
            "collection": row["collection_id"],
            "title": row["title"] or "",
            "format": row["format"],
            "binary": row["format"] == "binary",
            "owner": row["owner"],
            "rev": int(row["rev"]),
            "sha256": row["sha256"],
            "size_bytes": int(row["size_bytes"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "updated_by": row["updated_by"],
            "can_read": self._readable(actor, kind, spec, row),
            "can_write": self._can(actor, kind, spec, "write")
            and not self._owner_denied(actor, spec, row, scope_key="write_scope"),
            "can_append": self._can_append_row(actor, kind, spec, row),
            "can_delete": self._can(actor, kind, spec, "delete")
            and not self._owner_denied(actor, spec, row, scope_key="delete_scope"),
        }

    def _can_append_row(self, actor: dict[str, Any], kind: str, spec: dict[str, Any], row: sqlite3.Row) -> bool:
        if spec.get("immutable"):
            return False
        if actor.get("is_system") or self._match(actor, spec.get("append_by")):
            return True
        if self._match(actor, spec.get("write_by")):
            return not self._owner_denied(actor, spec, row, scope_key="write_scope")
        return False

    def _require_file(self, conn: sqlite3.Connection, file_id: str) -> tuple[sqlite3.Row, str, dict[str, Any]]:
        row = self._fetch(conn, file_id)
        if row is None:
            raise WorldError("NOT_FOUND", f"文件不存在: {file_id}", details={"file_id": file_id})
        kind, spec = self._spec_for_id(file_id, row["collection_id"])
        return row, kind, spec

    def _check_rev(self, spec: dict[str, Any], row: sqlite3.Row, expected_rev: Any, *, required: bool) -> None:
        mode = (spec.get("concurrency") or {}).get("mode", "none")
        file_id = row["file_id"]
        actual = int(row["rev"])
        target = f"file:{file_id}"
        if mode == "optimistic" and required and expected_rev is None:
            raise WorldError(
                "CONFLICT",
                "An integer expected_rev is required",
                details={"file_id": file_id, "target_key": target, "expected_rev": expected_rev, "actual_rev": actual},
            )
        if expected_rev is None:
            return
        if type(expected_rev) is not int or not (-(2**63) <= expected_rev < 2**63):
            code = "CONFLICT" if mode == "optimistic" and required else "VALIDATION_ERROR"
            message = "An integer expected_rev is required" if code == "CONFLICT" else "expected_rev 必须是整数"
            raise WorldError(
                code,
                message,
                details={"file_id": file_id, "target_key": target, "expected_rev": expected_rev, "actual_rev": actual},
            )
        if expected_rev != actual:
            raise WorldError(
                "CONFLICT",
                f"Version conflict on {target}: expected {expected_rev}, actual {actual}",
                details={"file_id": file_id, "target_key": target, "expected_rev": expected_rev, "actual_rev": actual},
            )
        if required and actual >= 2**63 - 1:
            raise WorldError(
                "CONFLICT",
                "Revision cannot be incremented",
                details={"file_id": file_id, "target_key": target, "expected_rev": expected_rev, "actual_rev": actual},
            )

    def _validate_text(self, spec: dict[str, Any], content: str, fmt: str) -> tuple[str, int]:
        if not isinstance(content, str):
            raise WorldError("VALIDATION_ERROR", "文件内容必须是字符串", details={"rule": "content"})
        raw = content.encode("utf-8")
        digest, size = _digest_bytes(raw)
        max_bytes = int(spec["max_bytes"])
        if size > max_bytes:
            raise WorldError(
                "VALIDATION_ERROR",
                f"文件超过 max_bytes ({max_bytes})",
                details={"rule": "max_bytes", "size_bytes": size, "max_bytes": max_bytes},
            )
        if fmt == "json" and content.strip():
            try:
                json.loads(content)
            except ValueError as exc:
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"文件内容不是合法 JSON: {exc}",
                    details={"rule": "json"},
                ) from exc
        return digest, size

    def _record_revision(
        self,
        conn: sqlite3.Connection,
        *,
        file_id: str,
        rev: int,
        actor_name: str,
        op: str,
        summary: str,
        digest: str,
        size: int,
        now: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO file_revisions (file_id, rev, actor, op, summary, sha256, size_bytes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (file_id, rev, actor_name, op, summary or "", digest, size, now),
        )

    def _save_content(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        content: str,
        *,
        actor_name: str,
        op: str,
        summary: str,
        spec: dict[str, Any],
    ) -> dict[str, Any]:
        fmt = row["format"]
        if fmt == "binary":
            raise WorldError(
                "VALIDATION_ERROR",
                "二进制文件请使用 file.upload 更新",
                details={"rule": "binary", "file_id": row["file_id"]},
            )
        digest, size = self._validate_text(spec, content, fmt)
        new_rev = int(row["rev"]) + 1
        now = _now_iso()
        conn.execute(
            """
            UPDATE files
               SET content = ?, rel_blob_path = NULL, rev = ?, sha256 = ?, size_bytes = ?,
                   updated_at = ?, updated_by = ?
             WHERE file_id = ?
            """,
            (content, new_rev, digest, size, now, actor_name, row["file_id"]),
        )
        self._record_revision(
            conn,
            file_id=row["file_id"],
            rev=new_rev,
            actor_name=actor_name,
            op=op,
            summary=summary,
            digest=digest,
            size=size,
            now=now,
        )
        return {"file_id": row["file_id"], "rev": new_rev, "sha256": digest, "size_bytes": size, "updated_at": now}

    def _stamp(self, fmt: str, existing: str, addition: str, actor_name: str, enabled: bool) -> str:
        if not enabled:
            return existing + addition
        now = _now_iso()
        if fmt in {"markdown", "text"}:
            header = f"<!-- actor: {actor_name} | at: {now} -->\n"
            if existing:
                header = "\n" + header
            return existing + header + addition
        if fmt == "yaml":
            header = f"# actor: {actor_name} | at: {now}\n"
            if existing and not existing.endswith("\n"):
                header = "\n" + header
            return existing + header + addition
        if fmt == "json":
            base: Any = []
            if existing.strip():
                try:
                    base = json.loads(existing)
                except ValueError as exc:
                    raise WorldError("VALIDATION_ERROR", "现有 JSON 文件无法解析", details={"rule": "json"}) from exc
            if not isinstance(base, list):
                raise WorldError(
                    "VALIDATION_ERROR",
                    "带 auto_stamp_actor 的 JSON 文件必须是数组才能追加",
                    details={"rule": "json"},
                )
            entry: Any = addition
            if addition.strip():
                try:
                    entry = json.loads(addition)
                except ValueError:
                    entry = addition
            base.append({"actor": actor_name, "at": now, "content": entry})
            return json.dumps(base, ensure_ascii=False, indent=2)
        return existing + addition

    def list_files(
        self,
        actor: dict[str, Any],
        *,
        collection: str | None = None,
        owner: str | None = None,
        prefix: str | None = None,
    ) -> dict[str, Any]:
        if collection is not None and collection not in self.collections:
            raise WorldError("VALIDATION_ERROR", f"未知文件集合: {collection}", details={"collection": collection})
        if owner is not None and not isinstance(owner, str):
            raise WorldError("BAD_REQUEST", "owner 必须是字符串")
        if prefix is not None and (not isinstance(prefix, str) or ".." in prefix.split("/") or "\\" in prefix):
            raise WorldError("BAD_REQUEST", "prefix 不合法")
        files: list[dict[str, Any]] = []
        with self._read_conn() as conn:
            rows = conn.execute("SELECT * FROM files ORDER BY file_id").fetchall()
        for row in rows:
            kind, spec = self._spec_for_id(row["file_id"], row["collection_id"])
            if not self._any_access(actor, kind, spec):
                continue
            if collection is not None and row["collection_id"] != collection:
                continue
            if owner is not None and row["owner"] != owner:
                continue
            if prefix is not None and not str(row["file_id"]).startswith(prefix):
                continue
            meta = self._meta(actor, row, kind, spec)
            if not (meta["can_read"] or meta["can_write"] or meta["can_append"] or meta["can_delete"]):
                continue
            files.append(meta)
        collections = []
        for col_id, spec in sorted(self.collections.items()):
            if collection is not None and col_id != collection:
                continue
            if not self._any_access(actor, "collection", spec):
                continue
            collections.append(
                {
                    "id": col_id,
                    "prefix": spec["prefix"],
                    "description": spec.get("description") or "",
                    "allowed_formats": list(spec["allowed_formats"]),
                    "allowed_extensions": spec.get("allowed_extensions"),
                    "can_create": self._can(actor, "collection", spec, "create"),
                    "can_read": self._can(actor, "collection", spec, "read"),
                    "can_write": self._can(actor, "collection", spec, "write"),
                    "can_append": self._can(actor, "collection", spec, "append"),
                    "can_delete": self._can(actor, "collection", spec, "delete"),
                }
            )
        return {"files": files, "collections": collections, "matched": bool(files)}

    def read_file(
        self,
        actor: dict[str, Any],
        file_id: str,
        *,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> dict[str, Any]:
        with self._read_conn() as conn:
            row, kind, spec = self._require_file(conn, file_id)
            if not self._can(actor, kind, spec, "read"):
                raise WorldError(
                    "FORBIDDEN",
                    f"角色 {_actor_name(actor)} 不能读取文件 {file_id}",
                    details={"reason": "op_denied", "file_id": file_id, "op": "file.read"},
                )
            if self._owner_denied(actor, spec, row, scope_key="read_scope"):
                raise WorldError("NOT_FOUND", f"文件不存在: {file_id}", details={"file_id": file_id})
            payload = self._meta(actor, row, kind, spec)
            if row["format"] == "binary":
                payload.update(
                    {
                        "content": "",
                        "total_lines": 0,
                        "start_line": 0,
                        "end_line": 0,
                        "binary": True,
                        "note": "二进制文件请使用 file.download 获取原始字节",
                        "matched": True,
                    }
                )
                return payload
            content = row["content"] or ""
            lines = content.splitlines()
            total = len(lines)
            if start_line is None and end_line is None:
                sliced = content
                start = 1 if total else 0
                end = total
            else:
                if start_line is None:
                    start_line = 1
                if end_line is None:
                    end_line = total or start_line
                if type(start_line) is not int or type(end_line) is not int or start_line < 1 or end_line < start_line:
                    raise WorldError("VALIDATION_ERROR", "行号范围不合法", details={"rule": "line_range"})
                sliced = "\n".join(lines[start_line - 1 : end_line])
                start, end = start_line, end_line
            payload.update(
                {
                    "content": sliced,
                    "total_lines": total,
                    "start_line": start,
                    "end_line": end,
                    "matched": True,
                }
            )
            return payload

    def search_files(
        self,
        actor: dict[str, Any],
        query: str,
        *,
        file_id: str | None = None,
        collection: str | None = None,
        regex: bool = False,
        limit: int = 50,
    ) -> dict[str, Any]:
        if not isinstance(query, str) or not query:
            raise WorldError("VALIDATION_ERROR", "query 必须是非空字符串", details={"rule": "query"})
        if type(regex) is not bool:
            raise WorldError("VALIDATION_ERROR", "regex 必须是布尔值")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise WorldError("VALIDATION_ERROR", "limit 必须是 1 到 200 的整数")
        pattern = None
        if regex:
            if len(query) > 256:
                raise WorldError("VALIDATION_ERROR", "正则过长", details={"rule": "regex"})
            try:
                pattern = re.compile(query)
            except re.error as exc:
                raise WorldError("VALIDATION_ERROR", f"正则不合法: {exc}", details={"rule": "regex"}) from exc
        hits: list[dict[str, Any]] = []
        seen: list[str] = []
        with self._read_conn() as conn:
            rows = conn.execute("SELECT * FROM files ORDER BY file_id").fetchall()
            for row in rows:
                if file_id is not None and row["file_id"] != file_id:
                    continue
                if collection is not None and row["collection_id"] != collection:
                    continue
                kind, spec = self._spec_for_id(row["file_id"], row["collection_id"])
                if not self._readable(actor, kind, spec, row):
                    continue
                if row["format"] == "binary":
                    continue
                lines = (row["content"] or "").splitlines()
                for number, line in enumerate(lines, start=1):
                    matched = pattern.search(line) is not None if pattern is not None else query in line
                    if not matched:
                        continue
                    hits.append(
                        {
                            "file_id": row["file_id"],
                            "line": number,
                            "text": line[:500],
                        }
                    )
                    if row["file_id"] not in seen:
                        seen.append(row["file_id"])
                    if len(hits) >= limit:
                        break
                if len(hits) >= limit:
                    break
        return {"hits": hits, "matched": bool(hits), "count": len(hits), "file_ids": seen}

    def exists_file(
        self,
        actor: dict[str, Any],
        file_id: str,
        *,
        contains: str | None = None,
        regex: str | None = None,
        min_bytes: int | None = None,
    ) -> dict[str, Any]:
        if contains is not None and not isinstance(contains, str):
            raise WorldError("VALIDATION_ERROR", "contains 必须是字符串")
        if regex is not None:
            if not isinstance(regex, str):
                raise WorldError("VALIDATION_ERROR", "regex 必须是字符串")
            try:
                compiled = re.compile(regex)
            except re.error as exc:
                raise WorldError("VALIDATION_ERROR", f"正则不合法: {exc}", details={"rule": "regex"}) from exc
        else:
            compiled = None
        if min_bytes is not None and (type(min_bytes) is not int or min_bytes < 0):
            raise WorldError("VALIDATION_ERROR", "min_bytes 必须是非负整数")
        with self._read_conn() as conn:
            row = self._fetch(conn, file_id)
            if row is None:
                return {"exists": False, "matched": False}
            kind, spec = self._spec_for_id(file_id, row["collection_id"])
            if not self._readable(actor, kind, spec, row):
                return {"exists": False, "matched": False}
            content = row["content"] or ""
            ok = True
            if row["format"] == "binary" and (contains is not None or compiled is not None):
                ok = False
            else:
                if contains is not None and contains not in content:
                    ok = False
                if compiled is not None and compiled.search(content) is None:
                    ok = False
            if min_bytes is not None and int(row["size_bytes"]) < min_bytes:
                ok = False
            return {
                "exists": True,
                "matched": ok,
                "rev": int(row["rev"]),
                "size_bytes": int(row["size_bytes"]),
                "sha256": row["sha256"],
                "format": row["format"],
            }

    def history_file(self, actor: dict[str, Any], file_id: str, *, limit: int = 20) -> dict[str, Any]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise WorldError("VALIDATION_ERROR", "limit 必须是 1 到 100 的整数")
        with self._read_conn() as conn:
            row, kind, spec = self._require_file(conn, file_id)
            if not self._can(actor, kind, spec, "read") or self._owner_denied(actor, spec, row, scope_key="read_scope"):
                if not self._can(actor, kind, spec, "read"):
                    raise WorldError(
                        "FORBIDDEN",
                        f"角色 {_actor_name(actor)} 不能读取文件 {file_id} 的历史",
                        details={"reason": "op_denied", "file_id": file_id, "op": "file.history"},
                    )
                raise WorldError("NOT_FOUND", f"文件不存在: {file_id}", details={"file_id": file_id})
            revisions = conn.execute(
                """
                SELECT seq, file_id, rev, actor, op, summary, sha256, size_bytes, created_at
                  FROM file_revisions WHERE file_id = ? ORDER BY seq DESC LIMIT ?
                """,
                (file_id, limit),
            ).fetchall()
        items = [
            {
                "seq": int(item["seq"]),
                "rev": int(item["rev"]),
                "actor": item["actor"],
                "op": item["op"],
                "summary": item["summary"],
                "sha256": item["sha256"],
                "size_bytes": int(item["size_bytes"]),
                "created_at": item["created_at"],
            }
            for item in revisions
        ]
        return {"file_id": file_id, "revisions": items, "matched": True}

    def meta_file(self, actor: dict[str, Any], file_id: str) -> dict[str, Any] | None:
        validate_file_id(file_id)
        with self._read_conn() as conn:
            row = self._fetch(conn, file_id)
            if row is None:
                return None
            kind, spec = self._spec_for_id(file_id, row["collection_id"])
            if not self._readable(actor, kind, spec, row):
                return None
            return self._meta(actor, row, kind, spec)

    def read_bytes(self, actor: dict[str, Any], file_id: str) -> bytes:
        validate_file_id(file_id)
        with self._read_conn() as conn:
            row, kind, spec = self._require_file(conn, file_id)
            if not self._can(actor, kind, spec, "read"):
                raise WorldError(
                    "FORBIDDEN",
                    f"角色 {_actor_name(actor)} 不能读取文件 {file_id}",
                    details={"reason": "op_denied", "file_id": file_id, "op": "file.download"},
                )
            if self._owner_denied(actor, spec, row, scope_key="read_scope"):
                raise WorldError("NOT_FOUND", f"文件不存在: {file_id}", details={"file_id": file_id})
            return self._row_bytes(row)

    def _row_bytes(self, row: sqlite3.Row) -> bytes:
        if row["format"] == "binary":
            return self._read_blob(row["rel_blob_path"] or "")
        return (row["content"] or "").encode("utf-8")

    def _blob_path(self, rel_blob: str) -> Path:
        path = self.world_dir / rel_blob
        try:
            check_under(path, self.blobs_dir)
        except RegistryError as exc:
            raise WorldError("FORBIDDEN", str(exc), details={"reason": "blob_path"}) from exc
        return path

    def _read_blob(self, rel_blob: str) -> bytes:
        path = self._blob_path(rel_blob)
        if path.is_symlink() or not path.is_file():
            raise WorldError("NOT_FOUND", "二进制文件缺失", details={"path": rel_blob})
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise WorldError("NOT_FOUND", "二进制文件缺失", details={"path": rel_blob})
        return path.read_bytes()

    def _write_blob(self, digest: str, data: bytes) -> str:
        rel = str(PurePosixPath("blobs") / digest)
        path = self._blob_path(rel)
        if path.is_symlink():
            raise WorldError("FORBIDDEN", "文件块路径不能是符号链接", details={"reason": "symlink"})
        self.blobs_dir.mkdir(mode=0o700, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".file-", dir=self.blobs_dir)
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
        return rel

    def create_dynamic_file(
        self,
        actor: dict[str, Any],
        file_id: str,
        content: str,
        *,
        fmt: str | None = None,
        title: str = "",
        read_by: Any = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """System-only create of a read-only ``public/`` or ``private/<owner>/`` file."""
        if not actor.get("is_system"):
            raise WorldError(
                "FORBIDDEN",
                "只有系统调用可以按 file_id 创建公共或私有文件",
                details={"reason": "system_file", "op": "file.create"},
            )
        try:
            file_id = _check_file_id(file_id, "file_id")
        except RegistryError as exc:
            raise WorldError("VALIDATION_ERROR", str(exc), details={"rule": "file_id"}) from exc
        parts = file_id.split("/")
        if parts[0] == "public" and len(parts) >= 2:
            default_read = ["*"]
        elif parts[0] == "private" and len(parts) >= 3:
            default_read = [f"agent:{parts[1]}"]
        else:
            raise WorldError(
                "VALIDATION_ERROR",
                "动态文件仅支持 public/<path> 或 private/<owner>/<path>",
                details={"rule": "file_id", "file_id": file_id},
            )
        if read_by is None:
            selectors = default_read
        else:
            selectors = _dynamic_read_by(read_by)
        if not isinstance(title, str):
            raise WorldError("VALIDATION_ERROR", "title 必须是字符串")
        chosen = fmt or "markdown"
        if chosen not in FILE_FORMATS:
            raise WorldError("VALIDATION_ERROR", f"文件格式不合法: {chosen}", details={"rule": "format"})
        if chosen == "binary":
            raise WorldError(
                "VALIDATION_ERROR",
                "二进制文件请使用 file.upload 创建",
                details={"rule": "binary"},
            )
        spec = {
            "title": title,
            "format": chosen,
            "max_bytes": DEFAULT_MAX_BYTES,
            "read_by": selectors,
            "write_by": [],
            "append_by": [],
            "auto_stamp_actor": False,
            "concurrency": {"mode": "none"},
            "immutable": True,
            "initial_content": content if isinstance(content, str) else "",
        }
        digest, size = self._validate_text(spec, content, chosen)
        actor_name = _actor_name(actor)
        now = _now_iso()
        with self._write_conn(dry_run=dry_run) as conn:
            if self._fetch(conn, file_id) is not None or file_id in self.items:
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"文件已存在: {file_id}",
                    details={"rule": "unique", "file_id": file_id},
                )
            conn.execute(
                """
                INSERT INTO files (
                    file_id, collection_id, title, format, content, rel_blob_path, owner, rev,
                    sha256, size_bytes, created_at, updated_at, updated_by
                ) VALUES (?, NULL, ?, ?, ?, NULL, ?, 1, ?, ?, ?, ?, ?)
                """,
                (file_id, title, chosen, content, actor_name, digest, size, now, now, actor_name),
            )
            self._record_revision(
                conn,
                file_id=file_id,
                rev=1,
                actor_name=actor_name,
                op="create",
                summary="create",
                digest=digest,
                size=size,
                now=now,
            )
            conn.execute(
                "INSERT INTO file_dynamic (file_id, spec_json) VALUES (?, ?)",
                (file_id, json.dumps(spec, ensure_ascii=False, sort_keys=True)),
            )
        if not dry_run:
            self.items[file_id] = spec
        result = {
            "file_id": file_id,
            "collection": None,
            "rev": 1,
            "owner": actor_name,
            "format": chosen,
            "sha256": digest,
            "size_bytes": size,
            "read_by": selectors,
            "matched": True,
        }
        if dry_run:
            result["dry_run"] = True
        return result

    def create_file(
        self,
        actor: dict[str, Any],
        collection: str,
        name: str,
        content: str,
        *,
        fmt: str | None = None,
        title: str = "",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        spec = self.collections.get(collection)
        if spec is None:
            raise WorldError("VALIDATION_ERROR", f"未知文件集合: {collection}", details={"collection": collection})
        if not self._can(actor, "collection", spec, "create"):
            raise WorldError(
                "FORBIDDEN",
                f"角色 {_actor_name(actor)} 不能在集合 {collection} 中创建文件",
                details={"reason": "op_denied", "op": "file.create", "collection": collection},
            )
        if not isinstance(name, str) or not FILE_NAME_RE.fullmatch(name):
            raise WorldError("VALIDATION_ERROR", "文件名称不合法", details={"rule": "name"})
        if not isinstance(title, str):
            raise WorldError("VALIDATION_ERROR", "title 必须是字符串")
        chosen = fmt or "markdown"
        if chosen not in spec["allowed_formats"]:
            raise WorldError(
                "VALIDATION_ERROR",
                f"集合 {collection} 不允许格式 {chosen}",
                details={"rule": "format", "allowed": list(spec["allowed_formats"])},
            )
        if chosen == "binary":
            raise WorldError(
                "VALIDATION_ERROR",
                "二进制文件请使用 file.upload 创建",
                details={"rule": "binary"},
            )
        file_id = f"{spec['prefix']}{name}"
        extensions = spec.get("allowed_extensions")
        if extensions is not None:
            ext = _file_extension(file_id)
            if ext not in extensions:
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"文件扩展名 {ext or '(无)'} 不在允许列表中",
                    details={"rule": "allowed_extensions", "extension": ext},
                )
        digest, size = self._validate_text(spec, content, chosen)
        actor_name = _actor_name(actor)
        now = _now_iso()
        with self._write_conn(dry_run=dry_run) as conn:
            count = int(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM files WHERE collection_id = ?",
                    (collection,),
                ).fetchone()["n"]
            )
            if count >= int(spec["max_files"]):
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"集合 {collection} 已达到 max_files",
                    details={"rule": "max_files", "max_files": spec["max_files"]},
                )
            if self._fetch(conn, file_id) is not None or file_id in self.items:
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"文件已存在: {file_id}",
                    details={"rule": "unique", "file_id": file_id},
                )
            conn.execute(
                """
                INSERT INTO files (
                    file_id, collection_id, title, format, content, rel_blob_path, owner, rev,
                    sha256, size_bytes, created_at, updated_at, updated_by
                ) VALUES (?, ?, ?, ?, ?, NULL, ?, 1, ?, ?, ?, ?, ?)
                """,
                (file_id, collection, title, chosen, content, actor_name, digest, size, now, now, actor_name),
            )
            self._record_revision(
                conn,
                file_id=file_id,
                rev=1,
                actor_name=actor_name,
                op="create",
                summary="create",
                digest=digest,
                size=size,
                now=now,
            )
        result = {
            "file_id": file_id,
            "collection": collection,
            "rev": 1,
            "owner": actor_name,
            "format": chosen,
            "sha256": digest,
            "size_bytes": size,
            "matched": True,
        }
        if dry_run:
            result["dry_run"] = True
        return result

    def write_file(
        self,
        actor: dict[str, Any],
        file_id: str,
        content: str,
        *,
        expected_rev: Any = None,
        summary: str = "",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(summary, str):
            raise WorldError("VALIDATION_ERROR", "summary 必须是字符串")
        with self._write_conn(dry_run=dry_run) as conn:
            row, kind, spec = self._require_file(conn, file_id)
            if not self._can(actor, kind, spec, "write"):
                raise WorldError(
                    "FORBIDDEN",
                    f"角色 {_actor_name(actor)} 不能改写文件 {file_id}",
                    details={"reason": "op_denied", "file_id": file_id, "op": "file.write"},
                )
            self._enforce_owner(actor, spec, row, scope_key="write_scope")
            self._check_rev(spec, row, expected_rev, required=True)
            saved = self._save_content(
                conn, row, content, actor_name=_actor_name(actor), op="write", summary=summary, spec=spec
            )
        if dry_run:
            saved["dry_run"] = True
        return saved

    def patch_file(
        self,
        actor: dict[str, Any],
        file_id: str,
        target: str,
        replacement: str,
        *,
        expected_rev: Any = None,
        replace_all: bool = False,
        summary: str = "",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(target, str) or not target:
            raise WorldError("VALIDATION_ERROR", "target 必须是非空字符串", details={"rule": "target"})
        if not isinstance(replacement, str):
            raise WorldError("VALIDATION_ERROR", "replacement 必须是字符串", details={"rule": "replacement"})
        if type(replace_all) is not bool:
            raise WorldError("VALIDATION_ERROR", "replace_all 必须是布尔值")
        with self._write_conn(dry_run=dry_run) as conn:
            row, kind, spec = self._require_file(conn, file_id)
            if not self._can(actor, kind, spec, "write"):
                raise WorldError(
                    "FORBIDDEN",
                    f"角色 {_actor_name(actor)} 不能修改文件 {file_id}",
                    details={"reason": "op_denied", "file_id": file_id, "op": "file.patch"},
                )
            self._enforce_owner(actor, spec, row, scope_key="write_scope")
            self._check_rev(spec, row, expected_rev, required=True)
            if row["format"] == "binary":
                raise WorldError("VALIDATION_ERROR", "二进制文件请使用 file.upload 更新", details={"rule": "binary"})
            content = row["content"] or ""
            found = content.count(target)
            if found == 0:
                raise WorldError(
                    "VALIDATION_ERROR",
                    "目标文本未出现",
                    details={"rule": "target", "file_id": file_id},
                )
            if found > 1 and not replace_all:
                raise WorldError(
                    "VALIDATION_ERROR",
                    "目标文本出现多次；请设置 replace_all 或提供更精确的 target",
                    details={"rule": "target_ambiguous", "file_id": file_id, "count": found},
                )
            updated = content.replace(target, replacement) if replace_all else content.replace(target, replacement, 1)
            saved = self._save_content(
                conn,
                row,
                updated,
                actor_name=_actor_name(actor),
                op="patch",
                summary=summary or "",
                spec=spec,
            )
        if dry_run:
            saved["dry_run"] = True
        return saved

    def append_file(
        self,
        actor: dict[str, Any],
        file_id: str,
        content: str,
        *,
        expected_rev: Any = None,
        summary: str = "",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(content, str):
            raise WorldError("VALIDATION_ERROR", "追加内容必须是字符串", details={"rule": "content"})
        with self._write_conn(dry_run=dry_run) as conn:
            row, kind, spec = self._require_file(conn, file_id)
            if not self._can(actor, kind, spec, "append"):
                raise WorldError(
                    "FORBIDDEN",
                    f"角色 {_actor_name(actor)} 不能向文件 {file_id} 追加内容",
                    details={"reason": "op_denied", "file_id": file_id, "op": "file.append"},
                )
            if row["format"] == "binary":
                raise WorldError("VALIDATION_ERROR", "二进制文件请使用 file.upload 更新", details={"rule": "binary"})
            if not actor.get("is_system") and not self._match(actor, spec.get("append_by")):
                self._enforce_owner(actor, spec, row, scope_key="write_scope")
            self._check_rev(spec, row, expected_rev, required=False)
            stamped = self._stamp(
                row["format"],
                row["content"] or "",
                content,
                _actor_name(actor),
                bool(spec.get("auto_stamp_actor")),
            )
            if stamped == (row["content"] or "") and not content and not spec.get("auto_stamp_actor"):
                raise WorldError("VALIDATION_ERROR", "追加内容不能为空", details={"rule": "content"})
            saved = self._save_content(
                conn,
                row,
                stamped,
                actor_name=_actor_name(actor),
                op="append",
                summary=summary or "",
                spec=spec,
            )
        if dry_run:
            saved["dry_run"] = True
        return saved

    def delete_file(
        self,
        actor: dict[str, Any],
        file_id: str,
        *,
        expected_rev: Any = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        with self._write_conn(dry_run=dry_run) as conn:
            row, kind, spec = self._require_file(conn, file_id)
            if kind != "collection":
                raise WorldError(
                    "FORBIDDEN",
                    f"静态文件 {file_id} 不能删除",
                    details={"reason": "file_static", "file_id": file_id},
                )
            if not self._can(actor, kind, spec, "delete"):
                raise WorldError(
                    "FORBIDDEN",
                    f"角色 {_actor_name(actor)} 不能删除文件 {file_id}",
                    details={"reason": "op_denied", "file_id": file_id, "op": "file.delete"},
                )
            self._enforce_owner(actor, spec, row, scope_key="delete_scope")
            self._check_rev(spec, row, expected_rev, required=True)
            now = _now_iso()
            self._record_revision(
                conn,
                file_id=file_id,
                rev=int(row["rev"]),
                actor_name=_actor_name(actor),
                op="delete",
                summary="delete",
                digest=row["sha256"],
                size=int(row["size_bytes"]),
                now=now,
            )
            conn.execute("DELETE FROM files WHERE file_id = ?", (file_id,))
            result = {"file_id": file_id, "deleted": True, "rev": int(row["rev"])}
        if dry_run:
            result["dry_run"] = True
        return result

    def _detect_upload_format(self, file_id: str, data: bytes) -> str:
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            return "binary"
        return _text_format_for_suffix(PurePosixPath(file_id).suffix.lower())

    def upload_file(
        self,
        actor: dict[str, Any],
        file_id: str,
        data: bytes,
        *,
        collection: str | None = None,
        summary: str = "",
        fmt: str | None = None,
        expected_rev: Any = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(summary, str):
            raise WorldError("VALIDATION_ERROR", "summary 必须是字符串")
        try:
            file_id = _check_file_id(file_id, "file_id")
        except RegistryError as exc:
            raise WorldError("VALIDATION_ERROR", str(exc), details={"rule": "file_id"}) from exc
        if not isinstance(data, (bytes, bytearray)):
            raise WorldError("VALIDATION_ERROR", "文件内容必须是字节")
        data = bytes(data)
        chosen = fmt or self._detect_upload_format(file_id, data)
        if chosen not in FILE_FORMATS:
            raise WorldError("VALIDATION_ERROR", f"文件格式不合法: {chosen}", details={"rule": "format"})
        actor_name = _actor_name(actor)
        digest, size = _digest_bytes(data)
        new_rel = ""
        blob_existed = False
        with self._write_conn(dry_run=dry_run) as conn:
            row = self._fetch(conn, file_id)
            if row is not None:
                kind, spec = self._spec_for_id(file_id, row["collection_id"])
            elif collection is not None:
                spec = self.collections.get(collection)
                if spec is None:
                    raise WorldError("VALIDATION_ERROR", f"未知文件集合: {collection}", details={"collection": collection})
                if not file_id.startswith(spec["prefix"]):
                    raise WorldError(
                        "VALIDATION_ERROR",
                        f"文件 {file_id} 不在集合 {collection} 的前缀 {spec['prefix']} 下",
                        details={"rule": "collection_prefix", "collection": collection},
                    )
                kind = "collection"
            else:
                match = self._collection_for_file(file_id)
                if match is None:
                    raise WorldError(
                        "NOT_FOUND",
                        f"文件 {file_id} 不存在且不属于任何可上传集合",
                        details={"file_id": file_id},
                    )
                kind, spec = "collection", match[1]
            if collection is not None and kind == "collection":
                declared = self.collections.get(collection)
                if declared is None:
                    raise WorldError("VALIDATION_ERROR", f"未知文件集合: {collection}", details={"collection": collection})
                if not file_id.startswith(declared["prefix"]):
                    raise WorldError(
                        "VALIDATION_ERROR",
                        f"文件 {file_id} 不在集合 {collection} 的前缀 {declared['prefix']} 下",
                        details={"rule": "collection_prefix", "collection": collection},
                    )
                spec = declared
            if collection is not None and row is not None and row["collection_id"] != collection:
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"文件 {file_id} 不属于集合 {collection}",
                    details={"rule": "collection_mismatch", "collection": collection, "file_id": file_id},
                )
            if row is not None:
                if spec.get("immutable"):
                    raise WorldError(
                        "FORBIDDEN",
                        f"文件 {file_id} 不可修改",
                        details={"reason": "file_immutable", "file_id": file_id},
                    )
                if not self._can(actor, kind, spec, "write"):
                    raise WorldError(
                        "FORBIDDEN",
                        f"角色 {actor_name} 不能改写文件 {file_id}",
                        details={"reason": "op_denied", "file_id": file_id, "op": "file.upload"},
                    )
                self._enforce_owner(actor, spec, row, scope_key="write_scope")
                self._check_rev(spec, row, expected_rev, required=True)
                rev = int(row["rev"]) + 1
                created_at = row["created_at"]
                owner = row["owner"]
            else:
                if kind != "collection":
                    raise WorldError(
                        "NOT_FOUND",
                        f"文件 {file_id} 不存在",
                        details={"file_id": file_id},
                    )
                if not self._can(actor, kind, spec, "create"):
                    raise WorldError(
                        "FORBIDDEN",
                        f"角色 {actor_name} 不能在集合中创建文件 {file_id}",
                        details={"reason": "op_denied", "file_id": file_id, "op": "file.upload"},
                    )
                count = int(
                    conn.execute(
                        "SELECT COUNT(*) AS n FROM files WHERE collection_id = ?",
                        (row["collection_id"] if row is not None else self._collection_id_for(file_id, spec),),
                    ).fetchone()["n"]
                )
                if count >= int(spec["max_files"]):
                    raise WorldError(
                        "VALIDATION_ERROR",
                        f"集合已达到 max_files",
                        details={"rule": "max_files", "max_files": spec["max_files"]},
                    )
                if expected_rev not in (None, 0):
                    raise WorldError(
                        "CONFLICT",
                        f"Version conflict on file:{file_id}: expected {expected_rev}, actual None",
                        details={"file_id": file_id, "target_key": f"file:{file_id}", "expected_rev": expected_rev, "actual_rev": None},
                    )
                rev = 1
                created_at = _now_iso()
                owner = actor_name
            if kind == "collection":
                allowed_formats = list(spec["allowed_formats"])
                extensions = spec.get("allowed_extensions")
            else:
                allowed_formats = sorted(FILE_FORMATS)
                extensions = None
            if chosen not in allowed_formats:
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"不允许格式 {chosen}",
                    details={"rule": "format", "allowed": allowed_formats},
                )
            if extensions is not None:
                ext = _file_extension(file_id)
                if ext not in extensions:
                    raise WorldError(
                        "VALIDATION_ERROR",
                        f"文件扩展名 {ext or '(无)'} 不在允许列表中",
                        details={"rule": "allowed_extensions", "extension": ext},
                    )
            max_bytes = int(spec["max_bytes"])
            if size > max_bytes:
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"文件超过 max_bytes ({max_bytes})",
                    details={"rule": "max_bytes", "size_bytes": size, "max_bytes": max_bytes},
                )
            if chosen == "binary":
                content = ""
                new_rel = str(PurePosixPath("blobs") / digest)
            else:
                try:
                    content = data.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise WorldError(
                        "VALIDATION_ERROR",
                        "文本文件必须是 UTF-8",
                        details={"rule": "format"},
                    ) from exc
                if chosen == "json" and content.strip():
                    try:
                        json.loads(content)
                    except ValueError as exc:
                        raise WorldError(
                            "VALIDATION_ERROR",
                            f"文件内容不是合法 JSON: {exc}",
                            details={"rule": "json"},
                        ) from exc
                new_rel = ""
            if rev >= 2**63:
                raise WorldError("CONFLICT", "Revision cannot be incremented", details={"target_key": f"file:{file_id}"})
            target_collection = row["collection_id"] if row is not None else self._collection_id_for(file_id, spec)
            result = {
                "file_id": file_id,
                "collection": target_collection,
                "owner": owner,
                "rev": rev,
                "format": chosen,
                "binary": chosen == "binary",
                "size_bytes": size,
                "sha256": digest,
                "summary": summary,
            }
            if dry_run:
                result["dry_run"] = True
                result["matched"] = True
                return result
            if chosen == "binary":
                self._write_blob(digest, data)
            now = _now_iso()
            if row is None:
                collection_id = target_collection
                conn.execute(
                    """
                    INSERT INTO files (
                        file_id, collection_id, title, format, content, rel_blob_path, owner, rev,
                        sha256, size_bytes, created_at, updated_at, updated_by
                    ) VALUES (?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        file_id,
                        collection_id,
                        chosen,
                        content,
                        new_rel or None,
                        owner,
                        rev,
                        digest,
                        size,
                        created_at,
                        now,
                        actor_name,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE files
                       SET format = ?, content = ?, rel_blob_path = ?, rev = ?, sha256 = ?,
                           size_bytes = ?, updated_at = ?, updated_by = ?
                     WHERE file_id = ?
                    """,
                    (chosen, content, new_rel or None, rev, digest, size, now, actor_name, file_id),
                )
            self._record_revision(
                conn,
                file_id=file_id,
                rev=rev,
                actor_name=actor_name,
                op="upload",
                summary=summary,
                digest=digest,
                size=size,
                now=now,
            )
            result["updated_at"] = now
            result["matched"] = True
            return result

    def _collection_id_for(self, file_id: str, spec: dict[str, Any]) -> str | None:
        for col_id, col in self.collections.items():
            if col is spec or (col_id and file_id.startswith(col["prefix"])):
                return col_id
        return None


def validate_file_id(value: Any) -> str:
    """Reject traversal, absolute paths, and hidden segments in a file id."""
    try:
        return _check_file_id(value, "file_id")
    except RegistryError as exc:
        raise WorldError("VALIDATION_ERROR", str(exc), details={"rule": "file_id"}) from exc


# ---------------------------------------------------------------------------
# Sandbox file access (O_NOFOLLOW / openat) ported from the old workspace store
# ---------------------------------------------------------------------------

def _safe_segments(value: str, label: str) -> list[str]:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value or value.startswith("/"):
        raise RegistryError(f"{label} 路径不合法: {value!r}")
    parts = value.split("/")
    if any(part in {"", ".", ".."} or part.startswith(".") for part in parts):
        raise RegistryError(f"{label} 不允许空段、隐藏段或路径穿越: {value}")
    return parts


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
                f"文件超过 max_bytes ({max_bytes})",
                details={"rule": "max_bytes", "size_bytes": int(info.st_size), "max_bytes": max_bytes},
            )
        with os.fdopen(file_fd, "rb", closefd=False) as handle:
            data = handle.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise WorldError(
                "VALIDATION_ERROR",
                f"文件超过 max_bytes ({max_bytes})",
                details={"rule": "max_bytes", "size_bytes": len(data), "max_bytes": max_bytes},
            )
        return data
    finally:
        _close_quiet(file_fd)
        _close_quiet(dir_fd)
        _close_quiet(root_fd)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    written = 0
    while written < len(view):
        written += os.write(fd, view[written:])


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
        _write_all(file_fd, data)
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


class FileProvider:
    """L1 ``file.*`` provider over a :class:`FileStore`."""

    name: str = "files"
    namespace: str | None = "file"
    concurrency: Literal["serialized", "concurrent"] = "serialized"
    read_only: bool = False

    def __init__(
        self,
        store: FileStore,
        *,
        sandbox_root_resolver: Callable[[str], Path | None] | None = None,
    ) -> None:
        self.store = store
        self.sandbox_root_resolver = sandbox_root_resolver

    def initialize(self) -> None:
        return None

    def close(self) -> None:
        return None

    def _visible_names(self, actor: dict[str, Any] | None) -> list[str]:
        names: list[str] = []
        if actor is None:
            names.extend(self.store.items.keys())
            names.extend(col["prefix"].rstrip("/") for col in self.store.collections.values())
            return sorted(set(names))
        for file_id, spec in self.store.items.items():
            if self.store._any_access(actor, "item", spec):
                names.append(file_id)
        for spec in self.store.collections.values():
            if self.store._any_access(actor, "collection", spec):
                names.append(spec["prefix"].rstrip("/"))
        return sorted(set(names))

    def prompt_summary(self, actor: dict[str, Any] | None = None) -> str:
        names = self._visible_names(actor)
        if actor is None:
            labels = list(self.store.items) + [spec["prefix"] for spec in self.store.collections.values()]
            return "可用受控文件: " + ", ".join(sorted(labels)) if labels else ""
        return "可用受控文件: " + ", ".join(names) if names else ""

    def _help_ops(self, actor: dict[str, Any]) -> list[str]:
        if actor.get("is_system"):
            return list(_FILE_PARAMS)
        ops: set[str] = set()
        readable = False
        writable = False
        for file_id, spec in self.store.items.items():
            if self.store._can(actor, "item", spec, "read"):
                readable = True
            if self.store._can(actor, "item", spec, "write"):
                writable = True
            if self.store._can(actor, "item", spec, "append"):
                ops.add("file.append")
        for spec in self.store.collections.values():
            if self.store._can(actor, "collection", spec, "read"):
                readable = True
            if self.store._can(actor, "collection", spec, "create"):
                ops.add("file.create")
                ops.add("file.upload")
            if self.store._can(actor, "collection", spec, "write"):
                writable = True
            if self.store._can(actor, "collection", spec, "append"):
                ops.add("file.append")
            if self.store._can(actor, "collection", spec, "delete"):
                ops.add("file.delete")
        if readable or writable or ops:
            ops.update({"file.list", "file.read", "file.search", "file.exists", "file.history", "file.download"})
        if writable:
            ops.update({"file.write", "file.patch", "file.upload"})
        return sorted(ops)

    def help(self, actor: dict[str, Any]) -> dict[str, Any] | None:
        ops = self._help_ops(actor)
        if not ops:
            return None
        return fit_world_response(
            {
                "type": "files",
                "ops": ops,
                "op_params": {op: sorted(_FILE_PARAMS[op]) for op in ops},
                "items": sorted(
                    file_id
                    for file_id, spec in self.store.items.items()
                    if self.store._any_access(actor, "item", spec)
                ),
                "collections": {
                    col_id: {"prefix": spec["prefix"], "description": spec.get("description") or ""}
                    for col_id, spec in sorted(self.store.collections.items())
                    if self.store._any_access(actor, "collection", spec)
                },
            }
        )

    def _dry_run(self, params: dict[str, Any]) -> bool:
        if "dry_run" not in params:
            return False
        if type(params["dry_run"]) is not bool:
            raise WorldError("VALIDATION_ERROR", "dry_run 必须是布尔值")
        return params["dry_run"]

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
        if has_content or has_b64:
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
        if not has_src:
            raise WorldError("VALIDATION_ERROR", "缺少参数 src_path")
        rel = _request_segments(params.get("src_path"), "src_path")
        try:
            return _read_sandbox_bytes(self._sandbox(actor), rel, max_bytes)
        except RegistryError as exc:
            raise WorldError("VALIDATION_ERROR", str(exc), details={"param": "src_path"}) from exc

    def execute(
        self,
        actor: dict[str, Any],
        op: str,
        params: dict[str, Any],
        *,
        read_only_check: bool = False,
    ) -> OpResult:
        full_op = op if op.startswith("file.") else f"file.{op}"
        if full_op not in _FILE_PARAMS:
            raise WorldError("UNKNOWN_OP", f"未知文件操作: {full_op}")
        if not isinstance(params, dict):
            raise WorldError("BAD_REQUEST", f"{full_op} 参数必须是 JSON 对象")
        extra = set(params) - _FILE_PARAMS[full_op]
        if extra:
            raise WorldError(
                "BAD_REQUEST",
                f"{full_op} 参数不合法: 未知参数 {sorted(extra)}（仅支持 {sorted(_FILE_PARAMS[full_op])}）",
            )
        if read_only_check and full_op in _MUTATING:
            raise WorldError("FORBIDDEN", "只读世界检查不能修改文件")
        dry_run = self._dry_run(params) if full_op in _MUTATING else False
        if full_op == "file.list":
            data = self.store.list_files(
                actor,
                collection=params.get("collection"),
                owner=params.get("owner"),
                prefix=params.get("prefix"),
            )
            keys = [f"file:{item['file_id']}" for item in data["files"][:MAX_READ_TARGET_KEYS]]
            return OpResult(data=fit_world_response(data), mutated=False, target_keys=keys)
        if full_op == "file.read":
            file_id = params.get("file_id")
            if not isinstance(file_id, str) or not file_id:
                raise WorldError("BAD_REQUEST", "file_id 不能为空")
            data = self.store.read_file(
                actor,
                file_id,
                start_line=params.get("start_line"),
                end_line=params.get("end_line"),
            )
            return OpResult(data=fit_world_response(data), mutated=False, target_keys=[f"file:{file_id}"])
        if full_op == "file.search":
            data = self.store.search_files(
                actor,
                params.get("query"),
                file_id=params.get("file_id"),
                collection=params.get("collection"),
                regex=params.get("regex", False),
                limit=params.get("limit", 50),
            )
            keys = [f"file:{item}" for item in data.get("file_ids", [])[:MAX_READ_TARGET_KEYS]]
            public = {key: value for key, value in data.items() if key != "file_ids"}
            return OpResult(data=fit_world_response(public), mutated=False, target_keys=keys)
        if full_op == "file.exists":
            file_id = params.get("file_id")
            if not isinstance(file_id, str) or not file_id:
                raise WorldError("BAD_REQUEST", "file_id 不能为空")
            data = self.store.exists_file(
                actor,
                file_id,
                contains=params.get("contains"),
                regex=params.get("regex"),
                min_bytes=params.get("min_bytes"),
            )
            keys = [f"file:{file_id}"] if data.get("exists") else []
            return OpResult(data=fit_world_response(data), mutated=False, target_keys=keys)
        if full_op == "file.history":
            file_id = params.get("file_id")
            if not isinstance(file_id, str) or not file_id:
                raise WorldError("BAD_REQUEST", "file_id 不能为空")
            data = self.store.history_file(actor, file_id, limit=params.get("limit", 20))
            return OpResult(data=fit_world_response(data), mutated=False, target_keys=[f"file:{file_id}"])
        if full_op == "file.download":
            file_id = params.get("file_id")
            if not isinstance(file_id, str) or not file_id:
                raise WorldError("BAD_REQUEST", "file_id 不能为空")
            dst = _request_segments(params.get("dst_path"), "dst_path")
            data = self.store.read_bytes(actor, file_id)
            _write_sandbox_bytes(self._sandbox(actor), dst, data)
            return OpResult(
                data=fit_world_response(
                    {
                        "file_id": file_id,
                        "dst_path": dst,
                        "size_bytes": len(data),
                        "matched": True,
                    }
                ),
                mutated=False,
                target_keys=[f"file:{file_id}"],
            )
        if full_op == "file.upload":
            file_id = params.get("file_id")
            if not isinstance(file_id, str) or not file_id:
                raise WorldError("BAD_REQUEST", "file_id 不能为空")
            collection = params.get("collection")
            if collection is not None and not isinstance(collection, str):
                raise WorldError("VALIDATION_ERROR", "collection 必须是字符串")
            fmt = params.get("format")
            if fmt is not None and fmt not in FILE_FORMATS:
                raise WorldError("VALIDATION_ERROR", f"文件格式不合法: {fmt}", details={"rule": "format"})
            data = self._payload_bytes(actor, params, HARD_MAX_BYTES)
            result = self.store.upload_file(
                actor,
                file_id,
                data,
                collection=collection,
                summary=params.get("summary", ""),
                fmt=fmt,
                expected_rev=params.get("expected_rev"),
                dry_run=dry_run,
            )
            return OpResult(
                data=fit_world_response(result),
                mutated=not dry_run,
                target_keys=[f"file:{file_id}"],
            )
        if full_op == "file.create":
            if "file_id" in params:
                if "collection" in params or "name" in params:
                    raise WorldError("VALIDATION_ERROR", "file_id 不能与 collection 或 name 同时使用")
                if "content" not in params:
                    raise WorldError("VALIDATION_ERROR", "缺少参数 content")
                data = self.store.create_dynamic_file(
                    actor,
                    params["file_id"],
                    params["content"],
                    fmt=params.get("format"),
                    title=params.get("title", ""),
                    read_by=params.get("read_by"),
                    dry_run=dry_run,
                )
            else:
                for key in ("collection", "name", "content"):
                    if key not in params:
                        raise WorldError("VALIDATION_ERROR", f"缺少参数 {key}")
                data = self.store.create_file(
                    actor,
                    params["collection"],
                    params["name"],
                    params["content"],
                    fmt=params.get("format"),
                    title=params.get("title", ""),
                    dry_run=dry_run,
                )
            return OpResult(
                data=fit_world_response(data),
                mutated=not dry_run,
                target_keys=[f"file:{data['file_id']}"],
            )
        file_id = params.get("file_id")
        if not isinstance(file_id, str) or not file_id:
            raise WorldError("BAD_REQUEST", "file_id 不能为空")
        if full_op == "file.write":
            if "content" not in params:
                raise WorldError("VALIDATION_ERROR", "缺少参数 content")
            data = self.store.write_file(
                actor,
                file_id,
                params["content"],
                expected_rev=params.get("expected_rev"),
                summary=params.get("summary", ""),
                dry_run=dry_run,
            )
        elif full_op == "file.patch":
            if "target" not in params or "replacement" not in params:
                raise WorldError("VALIDATION_ERROR", "patch 需要 target 与 replacement")
            data = self.store.patch_file(
                actor,
                file_id,
                params["target"],
                params["replacement"],
                expected_rev=params.get("expected_rev"),
                replace_all=params.get("replace_all", False),
                summary=params.get("summary", ""),
                dry_run=dry_run,
            )
        elif full_op == "file.append":
            if "content" not in params:
                raise WorldError("VALIDATION_ERROR", "缺少参数 content")
            data = self.store.append_file(
                actor,
                file_id,
                params["content"],
                expected_rev=params.get("expected_rev"),
                summary=params.get("summary", ""),
                dry_run=dry_run,
            )
        else:
            data = self.store.delete_file(
                actor,
                file_id,
                expected_rev=params.get("expected_rev"),
                dry_run=dry_run,
            )
        return OpResult(
            data=fit_world_response(data),
            mutated=not dry_run,
            target_keys=[f"file:{file_id}"],
        )
