"""Controlled collaborative documents: configuration, store, and ``doc.*`` provider."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from typing import Any, Iterator, Literal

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
DEFAULT_MAX_BYTES = 131072
HARD_MAX_BYTES = 196608
DEFAULT_MAX_DOCS = 200
HARD_MAX_DOCS = 1000
DOC_FORMATS = frozenset({"markdown", "text", "json", "yaml"})
ITEM_ID_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}(?:/[A-Za-z0-9][A-Za-z0-9_.-]{0,127})*$"
)
COLLECTION_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
DOC_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}$")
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
        "max_bytes",
        "max_docs",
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
_MUTATING = frozenset({"doc.create", "doc.write", "doc.patch", "doc.append", "doc.delete"})
_DOC_PARAMS: dict[str, set[str]] = {
    "doc.list": {"collection", "owner", "prefix"},
    "doc.read": {"doc_id", "start_line", "end_line"},
    "doc.search": {"query", "doc_id", "collection", "regex", "limit"},
    "doc.exists": {"doc_id", "contains", "regex", "min_bytes"},
    "doc.history": {"doc_id", "limit"},
    "doc.create": {"collection", "name", "content", "format", "title", "dry_run", "doc_id", "read_by"},
    "doc.write": {"doc_id", "content", "expected_rev", "summary", "dry_run"},
    "doc.patch": {"doc_id", "target", "replacement", "expected_rev", "replace_all", "summary", "dry_run"},
    "doc.append": {"doc_id", "content", "expected_rev", "summary", "dry_run"},
    "doc.delete": {"doc_id", "expected_rev", "dry_run"},
}

_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS documents (
        doc_id TEXT PRIMARY KEY,
        collection_id TEXT,
        title TEXT,
        format TEXT,
        content TEXT NOT NULL,
        owner TEXT,
        rev INTEGER NOT NULL DEFAULT 1,
        locked INTEGER NOT NULL DEFAULT 0,
        lock_reason TEXT,
        sha256 TEXT NOT NULL,
        size_bytes INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        updated_by TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS doc_revisions (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        doc_id TEXT NOT NULL,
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
    CREATE TABLE IF NOT EXISTS doc_dynamic (
        doc_id TEXT PRIMARY KEY,
        spec_json TEXT NOT NULL
    )
    """,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _digest(content: str) -> tuple[str, int]:
    raw = content.encode("utf-8")
    return hashlib.sha256(raw).hexdigest(), len(raw)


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


def _check_doc_id(doc_id: Any, label: str) -> str:
    if not isinstance(doc_id, str) or not doc_id or len(doc_id) > 256 or not ITEM_ID_RE.fullmatch(doc_id):
        raise RegistryError(f"{label} 文档 ID 不合法: {doc_id!r}")
    return doc_id


def _format_for_path(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".md":
        return "markdown"
    if suffix == ".json":
        return "json"
    if suffix in {".yaml", ".yml"}:
        return "yaml"
    return "text"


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


def discover_convention_documents(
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
            doc_id = _check_doc_id(f"public/{rel}", "world/public")
            found[doc_id] = _readonly_item(src=f"world/public/{rel}", read_by=["*"], fmt=_format_for_path(path))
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
                doc_id = _check_doc_id(f"private/{owner_dir.name}/{rel}", "world/private")
                found[doc_id] = _readonly_item(
                    src=f"world/private/{owner_dir.name}/{rel}",
                    read_by=read_by,
                    fmt=_format_for_path(path),
                )
    return found


def _max_bytes(raw: Any, label: str) -> int:
    if raw is None:
        return DEFAULT_MAX_BYTES
    if type(raw) is not int or not 1 <= raw <= HARD_MAX_BYTES:
        raise RegistryError(f"{label} 必须是 1 到 {HARD_MAX_BYTES} 之间的整数")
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


def _validate_prefix(prefix: Any, label: str) -> str:
    if not isinstance(prefix, str) or not prefix.endswith("/") or prefix.startswith("/") or "\\" in prefix or "\x00" in prefix:
        raise RegistryError(f"{label} 必须是以 / 结尾的相对目录前缀")
    parts = prefix.split("/")[:-1]
    if not parts or any(part in {"", ".", ".."} or part.startswith(".") for part in parts):
        raise RegistryError(f"{label} 不允许空段、隐藏段或路径穿越: {prefix}")
    return prefix


def _read_text_file(path: Path, *, label: str, max_bytes: int) -> str:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise RegistryError(f"{label} 必须是普通文件")
    if info.st_size > max_bytes:
        raise RegistryError(f"{label} 超过 max_bytes ({max_bytes})")
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeError as exc:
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


def validate_documents_config(
    raw: Any,
    template: Path,
    *,
    groups: set[str] | None = None,
    agent_names: set[str] | None = None,
) -> dict[str, Any] | None:
    """Validate ``world.documents`` items and collections.

    ``None`` discovers convention files only. An explicit empty declaration still
    requires items, collections, or auto-discovered ``world/public`` / ``world/private`` files.
    """
    explicit = raw is not None
    if raw is None:
        raw = {}
    if not isinstance(raw, dict) or set(raw) - {"items", "collections"}:
        raise RegistryError("world.documents 字段不合法")
    if "items" in raw and not isinstance(raw.get("items"), dict):
        raise RegistryError("world.documents.items 必须是对象")
    if "collections" in raw and not isinstance(raw.get("collections"), dict):
        raise RegistryError("world.documents.collections 必须是对象")
    raw_items = raw.get("items") or {}
    raw_collections = raw.get("collections") or {}
    discovered = discover_convention_documents(template, groups=groups, agent_names=agent_names)

    items: dict[str, dict[str, Any]] = {}
    for doc_id, spec in raw_items.items():
        label = f"world.documents.items.{doc_id}"
        doc_id = _check_doc_id(doc_id, "world.documents.items")
        if not isinstance(spec, dict) or set(spec) - _ITEM_KEYS:
            raise RegistryError(f"{label} 字段不合法")
        if "src" in spec and "initial_content" in spec:
            raise RegistryError(f"{label} 不能同时指定 src 与 initial_content")
        fmt = spec.get("format", "markdown")
        if fmt not in DOC_FORMATS:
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
        items[doc_id] = {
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
        # Keep src and initial_content mutually exclusive so Run revalidation stays idempotent.
        if src_rel is not None:
            items[doc_id]["src"] = src_rel
        else:
            items[doc_id]["initial_content"] = initial

    collections: dict[str, dict[str, Any]] = {}
    for col_id, spec in raw_collections.items():
        label = f"world.documents.collections.{col_id}"
        if not isinstance(col_id, str) or not COLLECTION_ID_RE.fullmatch(col_id):
            raise RegistryError(f"world.documents.collections ID 不合法: {col_id!r}")
        if not isinstance(spec, dict) or set(spec) - _COLLECTION_KEYS:
            raise RegistryError(f"{label} 字段不合法")
        prefix = _validate_prefix(spec.get("prefix"), f"{label}.prefix")
        description = spec.get("description", "")
        if not isinstance(description, str):
            raise RegistryError(f"{label}.description 必须是字符串")
        formats = spec.get("allowed_formats", ["markdown", "text", "json"])
        if (
            not isinstance(formats, list)
            or not formats
            or any(item not in DOC_FORMATS for item in formats)
            or len(set(formats)) != len(formats)
        ):
            raise RegistryError(f"{label}.allowed_formats 必须是 markdown/text/json/yaml 的非空子集")
        max_docs = spec.get("max_docs", DEFAULT_MAX_DOCS)
        if type(max_docs) is not int or not 1 <= max_docs <= HARD_MAX_DOCS:
            raise RegistryError(f"{label}.max_docs 必须是 1 到 {HARD_MAX_DOCS} 之间的整数")
        stamp = spec.get("auto_stamp_actor", False)
        if not isinstance(stamp, bool):
            raise RegistryError(f"{label}.auto_stamp_actor 必须是布尔值")
        collections[col_id] = {
            "prefix": prefix,
            "description": description,
            "allowed_formats": list(formats),
            "max_bytes": _max_bytes(spec.get("max_bytes"), f"{label}.max_bytes"),
            "max_docs": max_docs,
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

    # Explicit items replace auto-discovered entries with the same doc_id.
    merged = dict(discovered)
    merged.update(items)
    items = merged
    if not items and not collections:
        if explicit:
            raise RegistryError("world.documents 至少需要声明非空的 items 或 collections")
        return None

    prefixes = [(col_id, spec["prefix"]) for col_id, spec in collections.items()]
    for index, (left_id, left) in enumerate(prefixes):
        for right_id, right in prefixes[index + 1 :]:
            if left.startswith(right) or right.startswith(left):
                raise RegistryError(f"world.documents.collections 前缀重叠: {left_id} 与 {right_id}")
    for doc_id in items:
        for col_id, prefix in prefixes:
            if doc_id.startswith(prefix) or prefix.startswith(doc_id + "/"):
                raise RegistryError(f"world.documents 文档 {doc_id} 与集合 {col_id} 的前缀重叠")
    return {"items": items, "collections": collections}


class DocumentStore:
    """ACID document store at ``runs/<Run>/world/.documents.sqlite``."""

    def __init__(self, run_dir: Path, documents: dict[str, Any]) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.world_dir = self.run_dir / WORLD_DIR
        self.path = self.world_dir / ".documents.sqlite"
        self.config = documents
        self.items: dict[str, dict[str, Any]] = dict(documents.get("items") or {})
        self.collections: dict[str, dict[str, Any]] = dict(documents.get("collections") or {})
        self._ready = False

    def _private_file(self, path: Path) -> None:
        if path.is_symlink() or path.resolve() != path or not path.is_relative_to(self.world_dir):
            raise RegistryError("受控文档数据库必须位于私有 world 目录内且不能是符号链接")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RegistryError("受控文档数据库必须是没有额外硬链接的普通文件")

    def _open(self, *, read_only: bool) -> sqlite3.Connection:
        self._private_file(self.path)
        if stat.S_IMODE(self.world_dir.stat().st_mode) != 0o700 or stat.S_IMODE(self.path.stat().st_mode) != 0o600:
            raise RegistryError("受控文档存储需要 0700 world 目录和 0600 数据库文件")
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
                if not os.path.lexists(self.path):
                    self.path.touch(mode=0o600)
                else:
                    self._private_file(self.path)
                self.path.chmod(0o600)
                with closing(self._open(read_only=False)) as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        # execute() stays inside the open transaction. executescript()
                        # would COMMIT first and break the seed's all-or-nothing resume.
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
            raise RegistryError(f"无法初始化受控文档存储: {exc}") from exc
        self._ready = True

    def _initial_text(self, doc_id: str, spec: dict[str, Any]) -> str:
        if spec.get("src"):
            path = self.run_dir / spec["src"]
            check_under(path, self.world_dir)
            text = _read_text_file(path, label=f"documents.items.{doc_id}.src", max_bytes=spec["max_bytes"])
        else:
            text = spec.get("initial_content") or ""
        if spec.get("format") == "json" and text.strip():
            try:
                json.loads(text)
            except ValueError as exc:
                raise RegistryError(f"文档 {doc_id} 的初始内容不是合法 JSON") from exc
        return text

    def _seed_items(self, conn: sqlite3.Connection) -> None:
        now = _now_iso()
        for doc_id, spec in self.items.items():
            exists = conn.execute("SELECT 1 FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
            if exists is not None:
                continue
            content = self._initial_text(doc_id, spec)
            digest, size = _digest(content)
            conn.execute(
                """
                INSERT INTO documents (
                    doc_id, collection_id, title, format, content, owner, rev, locked, lock_reason,
                    sha256, size_bytes, created_at, updated_at, updated_by
                ) VALUES (?, NULL, ?, ?, ?, 'system', 1, 0, NULL, ?, ?, ?, ?, 'system')
                """,
                (doc_id, spec.get("title") or doc_id, spec["format"], content, digest, size, now, now),
            )
            conn.execute(
                """
                INSERT INTO doc_revisions (doc_id, rev, actor, op, summary, sha256, size_bytes, created_at)
                VALUES (?, 1, 'system', 'init', 'seed item', ?, ?, ?)
                """,
                (doc_id, digest, size, now),
            )

    def _hydrate_dynamic(self, conn: sqlite3.Connection) -> None:
        rows = conn.execute("SELECT doc_id, spec_json FROM doc_dynamic").fetchall()
        for row in rows:
            try:
                spec = json.loads(row["spec_json"])
            except ValueError:
                continue
            if isinstance(spec, dict) and isinstance(row["doc_id"], str):
                self.items[row["doc_id"]] = spec

    def _require_ready(self) -> None:
        if self._ready:
            return
        if not self.path.exists():
            raise WorldError("BAD_REQUEST", "受控文档存储尚未初始化")
        try:
            with closing(self._open(read_only=True)) as conn:
                row = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'documents'"
                ).fetchone()
        except (OSError, sqlite3.Error, RegistryError) as exc:
            raise WorldError("BAD_REQUEST", f"受控文档存储尚未初始化: {exc}") from exc
        if row is None:
            raise WorldError("BAD_REQUEST", "受控文档存储尚未初始化")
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
                "只读操作不能修改受控文档",
                details={"reason": "read_only_violation"},
            )
        conn = self._open(read_only=False)
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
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

    def _spec_for_id(self, doc_id: str, collection_id: str | None) -> tuple[str, dict[str, Any]]:
        if collection_id:
            spec = self.collections.get(collection_id)
            if spec is None:
                raise WorldError("NOT_FOUND", f"文档集合不存在: {collection_id}")
            return "collection", spec
        spec = self.items.get(doc_id)
        if spec is None:
            raise WorldError("NOT_FOUND", f"文档不存在: {doc_id}")
        return "item", spec

    def _collection_for_doc(self, doc_id: str) -> tuple[str, dict[str, Any]] | None:
        matches = [
            (col_id, spec)
            for col_id, spec in self.collections.items()
            if doc_id.startswith(spec["prefix"])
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
            "owner_only": "doc_owner_only",
            "owner_or_roles": "doc_owner_or_roles",
            "not_owner": "doc_not_owner",
        }.get(scope, "doc_owner_only")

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
            f"角色 {_actor_name(actor)} 不满足文档 {row['doc_id']} 的所有权策略 {scope}",
            details={
                "reason": self._owner_reason(str(scope)),
                "doc_id": row["doc_id"],
                "owner": row["owner"],
                "bypass_roles": list(policy.get(bypass_key) or []),
            },
        )

    def _fetch(self, conn: sqlite3.Connection, doc_id: str) -> sqlite3.Row | None:
        return conn.execute("SELECT * FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()

    def _can_append_row(self, actor: dict[str, Any], kind: str, spec: dict[str, Any], row: sqlite3.Row) -> bool:
        if spec.get("immutable"):
            return False
        if actor.get("is_system") or self._match(actor, spec.get("append_by")):
            return True
        if self._match(actor, spec.get("write_by")):
            return not self._owner_denied(actor, spec, row, scope_key="write_scope")
        return False

    def _meta(self, actor: dict[str, Any], row: sqlite3.Row, kind: str, spec: dict[str, Any]) -> dict[str, Any]:
        return {
            "doc_id": row["doc_id"],
            "collection": row["collection_id"],
            "title": row["title"] or "",
            "format": row["format"],
            "owner": row["owner"],
            "rev": int(row["rev"]),
            "locked": bool(row["locked"]),
            "lock_reason": row["lock_reason"] or "",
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

    def _require_doc(self, conn: sqlite3.Connection, doc_id: str) -> tuple[sqlite3.Row, str, dict[str, Any]]:
        row = self._fetch(conn, doc_id)
        if row is None:
            raise WorldError("NOT_FOUND", f"文档不存在: {doc_id}", details={"doc_id": doc_id})
        kind, spec = self._spec_for_id(doc_id, row["collection_id"])
        return row, kind, spec

    def _ensure_unlocked(self, row: sqlite3.Row) -> None:
        if int(row["locked"] or 0) != 0:
            raise WorldError(
                "FORBIDDEN",
                f"文档 {row['doc_id']} 已锁定，不能修改",
                details={
                    "reason": "doc_locked",
                    "doc_id": row["doc_id"],
                    "lock_reason": row["lock_reason"] or "",
                },
            )

    def _check_rev(self, spec: dict[str, Any], row: sqlite3.Row, expected_rev: Any, *, required: bool) -> None:
        mode = (spec.get("concurrency") or {}).get("mode", "none")
        doc_id = row["doc_id"]
        actual = int(row["rev"])
        target = f"doc:{doc_id}"
        if mode == "optimistic" and required and expected_rev is None:
            raise WorldError(
                "CONFLICT",
                "An integer expected_rev is required",
                details={"doc_id": doc_id, "target_key": target, "expected_rev": expected_rev, "actual_rev": actual},
            )
        if expected_rev is None:
            return
        if type(expected_rev) is not int or not (-(2**63) <= expected_rev < 2**63):
            code = "CONFLICT" if mode == "optimistic" and required else "VALIDATION_ERROR"
            message = "An integer expected_rev is required" if code == "CONFLICT" else "expected_rev 必须是整数"
            raise WorldError(
                code,
                message,
                details={"doc_id": doc_id, "target_key": target, "expected_rev": expected_rev, "actual_rev": actual},
            )
        if expected_rev != actual:
            raise WorldError(
                "CONFLICT",
                f"Version conflict on {target}: expected {expected_rev}, actual {actual}",
                details={"doc_id": doc_id, "target_key": target, "expected_rev": expected_rev, "actual_rev": actual},
            )
        if required and actual >= 2**63 - 1:
            raise WorldError(
                "CONFLICT",
                "Revision cannot be incremented",
                details={"doc_id": doc_id, "target_key": target, "expected_rev": expected_rev, "actual_rev": actual},
            )

    def _validate_content(self, spec: dict[str, Any], content: str, fmt: str) -> tuple[str, int]:
        if not isinstance(content, str):
            raise WorldError("VALIDATION_ERROR", "文档内容必须是字符串", details={"rule": "content"})
        digest, size = _digest(content)
        max_bytes = int(spec["max_bytes"])
        if size > max_bytes:
            raise WorldError(
                "VALIDATION_ERROR",
                f"文档超过 max_bytes ({max_bytes})",
                details={"rule": "max_bytes", "size_bytes": size, "max_bytes": max_bytes},
            )
        if fmt == "json" and content.strip():
            try:
                json.loads(content)
            except ValueError as exc:
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"文档内容不是合法 JSON: {exc}",
                    details={"rule": "json"},
                ) from exc
        return digest, size

    def _record_revision(
        self,
        conn: sqlite3.Connection,
        *,
        doc_id: str,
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
            INSERT INTO doc_revisions (doc_id, rev, actor, op, summary, sha256, size_bytes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (doc_id, rev, actor_name, op, summary or "", digest, size, now),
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
        digest, size = self._validate_content(spec, content, fmt)
        new_rev = int(row["rev"]) + 1
        now = _now_iso()
        conn.execute(
            """
            UPDATE documents
               SET content = ?, rev = ?, sha256 = ?, size_bytes = ?, updated_at = ?, updated_by = ?
             WHERE doc_id = ?
            """,
            (content, new_rev, digest, size, now, actor_name, row["doc_id"]),
        )
        self._record_revision(
            conn,
            doc_id=row["doc_id"],
            rev=new_rev,
            actor_name=actor_name,
            op=op,
            summary=summary,
            digest=digest,
            size=size,
            now=now,
        )
        return {"doc_id": row["doc_id"], "rev": new_rev, "sha256": digest, "size_bytes": size, "updated_at": now}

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
                    raise WorldError("VALIDATION_ERROR", "现有 JSON 文档无法解析", details={"rule": "json"}) from exc
            if not isinstance(base, list):
                raise WorldError(
                    "VALIDATION_ERROR",
                    "带 auto_stamp_actor 的 JSON 文档必须是数组才能追加",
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

    def list_docs(
        self,
        actor: dict[str, Any],
        *,
        collection: str | None = None,
        owner: str | None = None,
        prefix: str | None = None,
    ) -> dict[str, Any]:
        if collection is not None and collection not in self.collections:
            raise WorldError("VALIDATION_ERROR", f"未知文档集合: {collection}", details={"collection": collection})
        if owner is not None and not isinstance(owner, str):
            raise WorldError("BAD_REQUEST", "owner 必须是字符串")
        if prefix is not None and (not isinstance(prefix, str) or ".." in prefix.split("/") or "\\" in prefix):
            raise WorldError("BAD_REQUEST", "prefix 不合法")
        documents: list[dict[str, Any]] = []
        with self._read_conn() as conn:
            rows = conn.execute("SELECT * FROM documents ORDER BY doc_id").fetchall()
        for row in rows:
            kind, spec = self._spec_for_id(row["doc_id"], row["collection_id"])
            if not self._any_access(actor, kind, spec):
                continue
            if collection is not None and row["collection_id"] != collection:
                continue
            if owner is not None and row["owner"] != owner:
                continue
            if prefix is not None and not str(row["doc_id"]).startswith(prefix):
                continue
            meta = self._meta(actor, row, kind, spec)
            if not (meta["can_read"] or meta["can_write"] or meta["can_append"] or meta["can_delete"]):
                continue
            documents.append(meta)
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
                    "can_create": self._can(actor, "collection", spec, "create"),
                    "can_read": self._can(actor, "collection", spec, "read"),
                    "can_write": self._can(actor, "collection", spec, "write"),
                    "can_append": self._can(actor, "collection", spec, "append"),
                    "can_delete": self._can(actor, "collection", spec, "delete"),
                }
            )
        return {"documents": documents, "collections": collections, "matched": bool(documents)}

    def read_doc(
        self,
        actor: dict[str, Any],
        doc_id: str,
        *,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> dict[str, Any]:
        with self._read_conn() as conn:
            row, kind, spec = self._require_doc(conn, doc_id)
            if not self._can(actor, kind, spec, "read"):
                raise WorldError(
                    "FORBIDDEN",
                    f"角色 {_actor_name(actor)} 不能读取文档 {doc_id}",
                    details={"reason": "op_denied", "doc_id": doc_id, "op": "doc.read"},
                )
            if self._owner_denied(actor, spec, row, scope_key="read_scope"):
                raise WorldError("NOT_FOUND", f"文档不存在: {doc_id}", details={"doc_id": doc_id})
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
            payload = self._meta(actor, row, kind, spec)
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

    def search_docs(
        self,
        actor: dict[str, Any],
        query: str,
        *,
        doc_id: str | None = None,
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
            rows = conn.execute("SELECT * FROM documents ORDER BY doc_id").fetchall()
            for row in rows:
                if doc_id is not None and row["doc_id"] != doc_id:
                    continue
                if collection is not None and row["collection_id"] != collection:
                    continue
                kind, spec = self._spec_for_id(row["doc_id"], row["collection_id"])
                if not self._readable(actor, kind, spec, row):
                    continue
                lines = (row["content"] or "").splitlines()
                for number, line in enumerate(lines, start=1):
                    matched = pattern.search(line) is not None if pattern is not None else query in line
                    if not matched:
                        continue
                    hits.append(
                        {
                            "doc_id": row["doc_id"],
                            "line": number,
                            "text": line[:500],
                        }
                    )
                    if row["doc_id"] not in seen:
                        seen.append(row["doc_id"])
                    if len(hits) >= limit:
                        break
                if len(hits) >= limit:
                    break
        return {"hits": hits, "matched": bool(hits), "count": len(hits), "doc_ids": seen}

    def exists_doc(
        self,
        actor: dict[str, Any],
        doc_id: str,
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
            row = self._fetch(conn, doc_id)
            if row is None:
                return {"exists": False, "matched": False}
            kind, spec = self._spec_for_id(doc_id, row["collection_id"])
            if not self._readable(actor, kind, spec, row):
                return {"exists": False, "matched": False}
            content = row["content"] or ""
            ok = True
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
            }

    def history_doc(self, actor: dict[str, Any], doc_id: str, *, limit: int = 20) -> dict[str, Any]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise WorldError("VALIDATION_ERROR", "limit 必须是 1 到 100 的整数")
        with self._read_conn() as conn:
            row, kind, spec = self._require_doc(conn, doc_id)
            if not self._can(actor, kind, spec, "read") or self._owner_denied(actor, spec, row, scope_key="read_scope"):
                if not self._can(actor, kind, spec, "read"):
                    raise WorldError(
                        "FORBIDDEN",
                        f"角色 {_actor_name(actor)} 不能读取文档 {doc_id} 的历史",
                        details={"reason": "op_denied", "doc_id": doc_id, "op": "doc.history"},
                    )
                raise WorldError("NOT_FOUND", f"文档不存在: {doc_id}", details={"doc_id": doc_id})
            revisions = conn.execute(
                """
                SELECT seq, doc_id, rev, actor, op, summary, sha256, size_bytes, created_at
                  FROM doc_revisions WHERE doc_id = ? ORDER BY seq DESC LIMIT ?
                """,
                (doc_id, limit),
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
        return {"doc_id": doc_id, "revisions": items, "matched": True}

    def create_dynamic_doc(
        self,
        actor: dict[str, Any],
        doc_id: str,
        content: str,
        *,
        fmt: str | None = None,
        title: str = "",
        read_by: Any = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """System-only create of a read-only ``public/`` or ``private/<owner>/`` document."""
        if not actor.get("is_system"):
            raise WorldError(
                "FORBIDDEN",
                "只有系统调用可以按 doc_id 创建公共或私有文档",
                details={"reason": "system_doc", "op": "doc.create"},
            )
        try:
            doc_id = _check_doc_id(doc_id, "doc_id")
        except RegistryError as exc:
            raise WorldError("VALIDATION_ERROR", str(exc), details={"rule": "doc_id"}) from exc
        parts = doc_id.split("/")
        if parts[0] == "public" and len(parts) >= 2:
            default_read = ["*"]
        elif parts[0] == "private" and len(parts) >= 3:
            default_read = [f"agent:{parts[1]}"]
        else:
            raise WorldError(
                "VALIDATION_ERROR",
                "动态文档仅支持 public/<path> 或 private/<owner>/<path>",
                details={"rule": "doc_id", "doc_id": doc_id},
            )
        if read_by is None:
            selectors = default_read
        else:
            selectors = _dynamic_read_by(read_by)
        if not isinstance(title, str):
            raise WorldError("VALIDATION_ERROR", "title 必须是字符串")
        chosen = fmt or "markdown"
        if chosen not in DOC_FORMATS:
            raise WorldError("VALIDATION_ERROR", f"文档格式不合法: {chosen}", details={"rule": "format"})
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
        digest, size = self._validate_content(spec, content, chosen)
        actor_name = _actor_name(actor)
        now = _now_iso()
        with self._write_conn(dry_run=dry_run) as conn:
            if self._fetch(conn, doc_id) is not None or doc_id in self.items:
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"文档已存在: {doc_id}",
                    details={"rule": "unique", "doc_id": doc_id},
                )
            conn.execute(
                """
                INSERT INTO documents (
                    doc_id, collection_id, title, format, content, owner, rev, locked, lock_reason,
                    sha256, size_bytes, created_at, updated_at, updated_by
                ) VALUES (?, NULL, ?, ?, ?, ?, 1, 0, NULL, ?, ?, ?, ?, ?)
                """,
                (doc_id, title, chosen, content, actor_name, digest, size, now, now, actor_name),
            )
            self._record_revision(
                conn,
                doc_id=doc_id,
                rev=1,
                actor_name=actor_name,
                op="create",
                summary="create",
                digest=digest,
                size=size,
                now=now,
            )
            conn.execute(
                "INSERT INTO doc_dynamic (doc_id, spec_json) VALUES (?, ?)",
                (doc_id, json.dumps(spec, ensure_ascii=False, sort_keys=True)),
            )
        if not dry_run:
            self.items[doc_id] = spec
        result = {
            "doc_id": doc_id,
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

    def create_doc(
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
            raise WorldError("VALIDATION_ERROR", f"未知文档集合: {collection}", details={"collection": collection})
        if not self._can(actor, "collection", spec, "create"):
            raise WorldError(
                "FORBIDDEN",
                f"角色 {_actor_name(actor)} 不能在集合 {collection} 中创建文档",
                details={"reason": "op_denied", "op": "doc.create", "collection": collection},
            )
        if not isinstance(name, str) or not DOC_NAME_RE.fullmatch(name):
            raise WorldError("VALIDATION_ERROR", "文档名称不合法", details={"rule": "name"})
        if not isinstance(title, str):
            raise WorldError("VALIDATION_ERROR", "title 必须是字符串")
        chosen = fmt or "markdown"
        if chosen not in spec["allowed_formats"]:
            raise WorldError(
                "VALIDATION_ERROR",
                f"集合 {collection} 不允许格式 {chosen}",
                details={"rule": "format", "allowed": list(spec["allowed_formats"])},
            )
        doc_id = f"{spec['prefix']}{name}"
        digest, size = self._validate_content(spec, content, chosen)
        actor_name = _actor_name(actor)
        now = _now_iso()
        with self._write_conn(dry_run=dry_run) as conn:
            count = int(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM documents WHERE collection_id = ?",
                    (collection,),
                ).fetchone()["n"]
            )
            if count >= int(spec["max_docs"]):
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"集合 {collection} 已达到 max_docs",
                    details={"rule": "max_docs", "max_docs": spec["max_docs"]},
                )
            if self._fetch(conn, doc_id) is not None or doc_id in self.items:
                raise WorldError(
                    "VALIDATION_ERROR",
                    f"文档已存在: {doc_id}",
                    details={"rule": "unique", "doc_id": doc_id},
                )
            conn.execute(
                """
                INSERT INTO documents (
                    doc_id, collection_id, title, format, content, owner, rev, locked, lock_reason,
                    sha256, size_bytes, created_at, updated_at, updated_by
                ) VALUES (?, ?, ?, ?, ?, ?, 1, 0, NULL, ?, ?, ?, ?, ?)
                """,
                (doc_id, collection, title, chosen, content, actor_name, digest, size, now, now, actor_name),
            )
            self._record_revision(
                conn,
                doc_id=doc_id,
                rev=1,
                actor_name=actor_name,
                op="create",
                summary="create",
                digest=digest,
                size=size,
                now=now,
            )
        result = {
            "doc_id": doc_id,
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

    def write_doc(
        self,
        actor: dict[str, Any],
        doc_id: str,
        content: str,
        *,
        expected_rev: Any = None,
        summary: str = "",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(summary, str):
            raise WorldError("VALIDATION_ERROR", "summary 必须是字符串")
        with self._write_conn(dry_run=dry_run) as conn:
            row, kind, spec = self._require_doc(conn, doc_id)
            if not self._can(actor, kind, spec, "write"):
                raise WorldError(
                    "FORBIDDEN",
                    f"角色 {_actor_name(actor)} 不能改写文档 {doc_id}",
                    details={"reason": "op_denied", "doc_id": doc_id, "op": "doc.write"},
                )
            self._ensure_unlocked(row)
            self._enforce_owner(actor, spec, row, scope_key="write_scope")
            self._check_rev(spec, row, expected_rev, required=True)
            saved = self._save_content(
                conn, row, content, actor_name=_actor_name(actor), op="write", summary=summary, spec=spec
            )
        if dry_run:
            saved["dry_run"] = True
        return saved

    def patch_doc(
        self,
        actor: dict[str, Any],
        doc_id: str,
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
            row, kind, spec = self._require_doc(conn, doc_id)
            if not self._can(actor, kind, spec, "write"):
                raise WorldError(
                    "FORBIDDEN",
                    f"角色 {_actor_name(actor)} 不能修改文档 {doc_id}",
                    details={"reason": "op_denied", "doc_id": doc_id, "op": "doc.patch"},
                )
            self._ensure_unlocked(row)
            self._enforce_owner(actor, spec, row, scope_key="write_scope")
            self._check_rev(spec, row, expected_rev, required=True)
            content = row["content"] or ""
            found = content.count(target)
            if found == 0:
                raise WorldError(
                    "VALIDATION_ERROR",
                    "目标文本未出现",
                    details={"rule": "target", "doc_id": doc_id},
                )
            if found > 1 and not replace_all:
                raise WorldError(
                    "VALIDATION_ERROR",
                    "目标文本出现多次；请设置 replace_all 或提供更精确的 target",
                    details={"rule": "target_ambiguous", "doc_id": doc_id, "count": found},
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

    def append_doc(
        self,
        actor: dict[str, Any],
        doc_id: str,
        content: str,
        *,
        expected_rev: Any = None,
        summary: str = "",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(content, str):
            raise WorldError("VALIDATION_ERROR", "追加内容必须是字符串", details={"rule": "content"})
        with self._write_conn(dry_run=dry_run) as conn:
            row, kind, spec = self._require_doc(conn, doc_id)
            if not self._can(actor, kind, spec, "append"):
                raise WorldError(
                    "FORBIDDEN",
                    f"角色 {_actor_name(actor)} 不能向文档 {doc_id} 追加内容",
                    details={"reason": "op_denied", "doc_id": doc_id, "op": "doc.append"},
                )
            self._ensure_unlocked(row)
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

    def delete_doc(
        self,
        actor: dict[str, Any],
        doc_id: str,
        *,
        expected_rev: Any = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        with self._write_conn(dry_run=dry_run) as conn:
            row, kind, spec = self._require_doc(conn, doc_id)
            if kind != "collection":
                raise WorldError(
                    "FORBIDDEN",
                    f"静态文档 {doc_id} 不能删除",
                    details={"reason": "doc_static", "doc_id": doc_id},
                )
            if not self._can(actor, kind, spec, "delete"):
                raise WorldError(
                    "FORBIDDEN",
                    f"角色 {_actor_name(actor)} 不能删除文档 {doc_id}",
                    details={"reason": "op_denied", "doc_id": doc_id, "op": "doc.delete"},
                )
            self._ensure_unlocked(row)
            self._enforce_owner(actor, spec, row, scope_key="delete_scope")
            self._check_rev(spec, row, expected_rev, required=True)
            now = _now_iso()
            self._record_revision(
                conn,
                doc_id=doc_id,
                rev=int(row["rev"]),
                actor_name=_actor_name(actor),
                op="delete",
                summary="delete",
                digest=row["sha256"],
                size=int(row["size_bytes"]),
                now=now,
            )
            conn.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))
            result = {"doc_id": doc_id, "deleted": True, "rev": int(row["rev"])}
        if dry_run:
            result["dry_run"] = True
        return result

    def lock_doc(
        self,
        doc_id: str,
        *,
        actor_name: str = "system",
        reason: str = "",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        return self._set_lock(doc_id, locked=True, actor_name=actor_name, reason=reason, dry_run=dry_run)

    def unlock_doc(
        self,
        doc_id: str,
        *,
        actor_name: str = "system",
        reason: str = "",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        return self._set_lock(doc_id, locked=False, actor_name=actor_name, reason=reason, dry_run=dry_run)

    def _set_lock(
        self,
        doc_id: str,
        *,
        locked: bool,
        actor_name: str,
        reason: str,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        now = _now_iso()
        with self._write_conn(dry_run=dry_run) as conn:
            row = self._fetch(conn, doc_id)
            if row is None:
                raise WorldError("NOT_FOUND", f"文档不存在: {doc_id}", details={"doc_id": doc_id})
            conn.execute(
                """
                UPDATE documents
                   SET locked = ?, lock_reason = ?, updated_at = ?, updated_by = ?
                 WHERE doc_id = ?
                """,
                (1 if locked else 0, reason or "", now, actor_name, doc_id),
            )
            self._record_revision(
                conn,
                doc_id=doc_id,
                rev=int(row["rev"]),
                actor_name=actor_name,
                op="lock" if locked else "unlock",
                summary=reason or "",
                digest=row["sha256"],
                size=int(row["size_bytes"]),
                now=now,
            )
            result = {"doc_id": doc_id, "locked": locked, "rev": int(row["rev"]), "lock_reason": reason or ""}
        if dry_run:
            result["dry_run"] = True
        return result


class DocumentProvider:
    """L1 ``doc.*`` provider over a :class:`DocumentStore`."""

    name: str = "doc"
    namespace: str | None = "doc"
    concurrency: Literal["serialized", "concurrent"] = "serialized"
    read_only: bool = False

    def __init__(self, store: DocumentStore) -> None:
        self.store = store

    def initialize(self) -> None:
        return None

    def close(self) -> None:
        return None

    def _visible_names(self, actor: dict[str, Any] | None) -> list[str]:
        names: list[str] = []
        probe = actor or {"name": "catalog", "is_system": False, "group_names": ["*"]}
        if actor is None:
            names.extend(self.store.items.keys())
            names.extend(col["prefix"].rstrip("/") for col in self.store.collections.values())
            return sorted(set(names))
        for doc_id, spec in self.store.items.items():
            if self.store._any_access(actor, "item", spec):
                names.append(doc_id)
        for spec in self.store.collections.values():
            if self.store._any_access(actor, "collection", spec):
                names.append(spec["prefix"].rstrip("/"))
        if probe is None:
            return []
        return sorted(set(names))

    def prompt_summary(self, actor: dict[str, Any] | None = None) -> str:
        names = self._visible_names(actor)
        if actor is None:
            labels = list(self.store.items) + [spec["prefix"] for spec in self.store.collections.values()]
            return "可用受控文档: " + ", ".join(sorted(labels)) if labels else ""
        return "可用受控文档: " + ", ".join(names) if names else ""

    def _help_ops(self, actor: dict[str, Any]) -> list[str]:
        if actor.get("is_system"):
            return list(_DOC_PARAMS)
        ops: set[str] = set()
        readable = False
        for doc_id, spec in self.store.items.items():
            if self.store._can(actor, "item", spec, "read"):
                readable = True
            if self.store._can(actor, "item", spec, "write"):
                ops.update({"doc.write", "doc.patch"})
            if self.store._can(actor, "item", spec, "append"):
                ops.add("doc.append")
        for spec in self.store.collections.values():
            if self.store._can(actor, "collection", spec, "read"):
                readable = True
            if self.store._can(actor, "collection", spec, "create"):
                ops.add("doc.create")
            if self.store._can(actor, "collection", spec, "write"):
                ops.update({"doc.write", "doc.patch"})
            if self.store._can(actor, "collection", spec, "append"):
                ops.add("doc.append")
            if self.store._can(actor, "collection", spec, "delete"):
                ops.add("doc.delete")
        if readable or ops:
            ops.update({"doc.list", "doc.read", "doc.search", "doc.exists", "doc.history"})
        return sorted(ops)

    def help(self, actor: dict[str, Any]) -> dict[str, Any] | None:
        ops = self._help_ops(actor)
        if not ops:
            return None
        return fit_world_response(
            {
                "type": "documents",
                "ops": ops,
                "op_params": {op: sorted(_DOC_PARAMS[op]) for op in ops},
                "items": sorted(
                    doc_id
                    for doc_id, spec in self.store.items.items()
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

    def execute(
        self,
        actor: dict[str, Any],
        op: str,
        params: dict[str, Any],
        *,
        read_only_check: bool = False,
    ) -> OpResult:
        full_op = op if op.startswith("doc.") else f"doc.{op}"
        if full_op not in _DOC_PARAMS:
            raise WorldError("UNKNOWN_OP", f"未知文档操作: {full_op}")
        if not isinstance(params, dict):
            raise WorldError("BAD_REQUEST", f"{full_op} 参数必须是 JSON 对象")
        extra = set(params) - _DOC_PARAMS[full_op]
        if extra:
            raise WorldError(
                "BAD_REQUEST",
                f"{full_op} 参数不合法: 未知参数 {sorted(extra)}（仅支持 {sorted(_DOC_PARAMS[full_op])}）",
            )
        if read_only_check and full_op in _MUTATING:
            raise WorldError("FORBIDDEN", "只读世界检查不能修改文档")
        dry_run = self._dry_run(params) if full_op in _MUTATING else False
        if full_op == "doc.list":
            data = self.store.list_docs(
                actor,
                collection=params.get("collection"),
                owner=params.get("owner"),
                prefix=params.get("prefix"),
            )
            keys = [f"doc:{item['doc_id']}" for item in data["documents"][:MAX_READ_TARGET_KEYS]]
            return OpResult(data=fit_world_response(data), mutated=False, target_keys=keys)
        if full_op == "doc.read":
            doc_id = params.get("doc_id")
            if not isinstance(doc_id, str) or not doc_id:
                raise WorldError("BAD_REQUEST", "doc_id 不能为空")
            data = self.store.read_doc(
                actor,
                doc_id,
                start_line=params.get("start_line"),
                end_line=params.get("end_line"),
            )
            return OpResult(data=fit_world_response(data), mutated=False, target_keys=[f"doc:{doc_id}"])
        if full_op == "doc.search":
            data = self.store.search_docs(
                actor,
                params.get("query"),
                doc_id=params.get("doc_id"),
                collection=params.get("collection"),
                regex=params.get("regex", False),
                limit=params.get("limit", 50),
            )
            keys = [f"doc:{item}" for item in data.get("doc_ids", [])[:MAX_READ_TARGET_KEYS]]
            public = {key: value for key, value in data.items() if key != "doc_ids"}
            return OpResult(data=fit_world_response(public), mutated=False, target_keys=keys)
        if full_op == "doc.exists":
            doc_id = params.get("doc_id")
            if not isinstance(doc_id, str) or not doc_id:
                raise WorldError("BAD_REQUEST", "doc_id 不能为空")
            data = self.store.exists_doc(
                actor,
                doc_id,
                contains=params.get("contains"),
                regex=params.get("regex"),
                min_bytes=params.get("min_bytes"),
            )
            keys = [f"doc:{doc_id}"] if data.get("exists") else []
            return OpResult(data=fit_world_response(data), mutated=False, target_keys=keys)
        if full_op == "doc.history":
            doc_id = params.get("doc_id")
            if not isinstance(doc_id, str) or not doc_id:
                raise WorldError("BAD_REQUEST", "doc_id 不能为空")
            data = self.store.history_doc(actor, doc_id, limit=params.get("limit", 20))
            return OpResult(data=fit_world_response(data), mutated=False, target_keys=[f"doc:{doc_id}"])
        if full_op == "doc.create":
            if "doc_id" in params:
                if "collection" in params or "name" in params:
                    raise WorldError("VALIDATION_ERROR", "doc_id 不能与 collection 或 name 同时使用")
                if "content" not in params:
                    raise WorldError("VALIDATION_ERROR", "缺少参数 content")
                data = self.store.create_dynamic_doc(
                    actor,
                    params["doc_id"],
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
                data = self.store.create_doc(
                    actor,
                    params["collection"],
                    params["name"],
                    params["content"],
                    fmt=params.get("format"),
                    title=params.get("title", ""),
                    dry_run=dry_run,
                )
            return OpResult(data=fit_world_response(data), mutated=not dry_run, target_keys=[f"doc:{data['doc_id']}"])
        doc_id = params.get("doc_id")
        if not isinstance(doc_id, str) or not doc_id:
            raise WorldError("BAD_REQUEST", "doc_id 不能为空")
        if full_op == "doc.write":
            if "content" not in params:
                raise WorldError("VALIDATION_ERROR", "缺少参数 content")
            data = self.store.write_doc(
                actor,
                doc_id,
                params["content"],
                expected_rev=params.get("expected_rev"),
                summary=params.get("summary", ""),
                dry_run=dry_run,
            )
        elif full_op == "doc.patch":
            if "target" not in params or "replacement" not in params:
                raise WorldError("VALIDATION_ERROR", "patch 需要 target 与 replacement")
            data = self.store.patch_doc(
                actor,
                doc_id,
                params["target"],
                params["replacement"],
                expected_rev=params.get("expected_rev"),
                replace_all=params.get("replace_all", False),
                summary=params.get("summary", ""),
                dry_run=dry_run,
            )
        elif full_op == "doc.append":
            if "content" not in params:
                raise WorldError("VALIDATION_ERROR", "缺少参数 content")
            data = self.store.append_doc(
                actor,
                doc_id,
                params["content"],
                expected_rev=params.get("expected_rev"),
                summary=params.get("summary", ""),
                dry_run=dry_run,
            )
        else:
            data = self.store.delete_doc(
                actor,
                doc_id,
                expected_rev=params.get("expected_rev"),
                dry_run=dry_run,
            )
        return OpResult(data=fit_world_response(data), mutated=not dry_run, target_keys=[f"doc:{doc_id}"])
