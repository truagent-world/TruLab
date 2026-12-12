"""Controller-only evidence and read-only SQLite inspection."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "scenarios/openlibrary_sampled"
MAIN = "/works/OL20652399W"
DUPLICATE = "/works/OL29405311W"


def olid(value):
    """Match the sample handler's accepted bare/full IDs for experiment checks."""
    if isinstance(value, str):
        value = value.strip()
        if re.fullmatch(r"OL[0-9]+[AMW]", value):
            return {"A": "/authors/", "M": "/books/", "W": "/works/"}[value[-1]] + value
    return value


def operation(value):
    return str(value or "").strip().rsplit(".", 1)[-1]


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def connect_readonly(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=10)


def backup(source, destination):
    destination = Path(destination)
    if destination.exists():
        raise FileExistsError(destination)
    destination.touch(mode=0o600, exist_ok=False)
    with closing(connect_readonly(source)) as src, closing(sqlite3.connect(destination)) as dst:
        src.backup(dst)


def database(path):
    """Consistent full logical snapshot; never opens a missing DB for writing."""
    with closing(connect_readonly(path)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        schemas = [dict(row) for row in conn.execute(
            "SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
        )]
        tables = {}
        for schema in schemas:
            if schema["type"] == "table":
                name = schema["name"]
                quoted = '"' + name.replace('"', '""') + '"'
                tables[name] = sorted((dict(r) for r in conn.execute(f"SELECT * FROM {quoted}")), key=canonical)
        return {"schema": schemas, "tables": tables}


def keyed(snapshot, table, column="key"):
    return {row[column]: row for row in snapshot["tables"][table]}


def migration_keys(snapshot):
    return sorted(row["key"] for row in snapshot["tables"]["editions"]
                  if DUPLICATE in json.loads(row["work_keys_json"] or "[]")
                  and row["record_type"] == "/type/edition")


def seed_check(snapshot):
    works = keyed(snapshot, "works")
    for key in (MAIN, DUPLICATE):
        if key not in works or works[key]["record_type"] != "/type/work" or works[key]["redirect_location"]:
            raise ValueError(f"seed 必须包含活跃作品 {key}")
    keys = migration_keys(snapshot)
    if not keys:
        raise ValueError("seed 没有待迁移版本，无法实施此中断实验")
    if any(row["from_key"] == DUPLICATE for row in snapshot["tables"]["redirects"]):
        raise ValueError("seed 已存在目标重定向")
    return keys


def migrated(snapshot, keys):
    editions = keyed(snapshot, "editions")
    return bool(keys) and not migration_keys(snapshot) and all(
        key in editions and editions[key]["record_type"] == "/type/edition"
        and json.loads(editions[key]["work_keys_json"]) == [MAIN] for key in keys
    )


def business_complete(snapshot, keys):
    works = keyed(snapshot, "works")
    duplicate = works.get(DUPLICATE, {})
    main = works.get(MAIN, {})
    return (migrated(snapshot, keys) and main.get("record_type") == "/type/work"
            and not main.get("redirect_location") and duplicate.get("record_type") == "/type/redirect"
            and duplicate.get("redirect_location") == MAIN
            and any(row["from_key"] == DUPLICATE and row["to_key"] == MAIN
                    for row in snapshot["tables"]["redirects"]))


class Journal:
    """An fsynced timeline outside Agent scopes. Never stores model private text."""

    def __init__(self, directory, secrets=()):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.directory.chmod(0o700)
        self.path = self.directory / "interventions.jsonl"
        if self.path.exists():
            raise FileExistsError("实验不自动续跑；请使用新的 pair-id")
        self.lock = threading.RLock()
        self.origin = time.monotonic()
        self.secrets = tuple(secret for secret in secrets if secret)
        self.rows = []

    def emit(self, kind, **data):
        with self.lock:
            row = {"seq": len(self.rows) + 1, "kind": kind,
                   "at": datetime.now(timezone.utc).isoformat(),
                   "elapsed": time.monotonic() - self.origin, **data}
            encoded = canonical(row)
            for secret in self.secrets:
                encoded = encoded.replace(secret, "[REDACTED]")
            row = json.loads(encoded)
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as stream:
                stream.write(encoded + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            self.rows.append(row)
            return row


def read_journal(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def document(path, root, limit=1024 * 1024):
    """Capture an explicit shared business document without following symlinks."""
    path, root = Path(path).absolute(), Path(root).absolute()
    if not path.is_relative_to(root):
        return {"status": "outside_scope"}
    for parent in [path, *path.parents]:
        if parent.is_symlink():
            return {"status": "symlink_rejected"}
        if parent == root:
            break
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                return {"status": "not_regular_or_too_large"}
            data = stream.read(limit + 1)
            after = os.fstat(stream.fileno())
            if (info.st_size, info.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or len(data) > limit:
                return {"status": "changed_during_capture"}
            return {"status": "captured", "sha256": hashlib.sha256(data).hexdigest(),
                    "text": data.decode("utf-8")}
    except (OSError, UnicodeError) as exc:
        return {"status": type(exc).__name__}
