from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from uuid import uuid4
from pathlib import Path
from typing import Any


def service_op(event):
    """World op on an operational service_resource_call row, when that row recorded one."""
    if not isinstance(event, dict) or event.get("op") != "service_resource_call":
        return None
    op = event.get("world_op") or event.get("op")
    return op if isinstance(op, str) and op else None


def read_trace(path: Path, *, strict=False):
    """Read complete records; reports never repair their source."""
    if not path.exists():
        return [], ["Event log is missing; activity was not collected"], b""
    raw = path.read_bytes()
    boundary = raw.rfind(b"\n") + 1
    tail = raw[boundary:]
    events, notes = [], []
    for number, line in enumerate(raw[:boundary].splitlines(), 1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError("event must be an object")
            events.append(event)
        except (ValueError, UnicodeError):
            message = f"Event log line {number} is corrupted"
            if strict:
                raise ValueError(message) from None
            notes.append(message + "; skipped, so counts are incomplete")
    if tail:
        notes.append("The log ends with an incomplete fragment; it is excluded from counts")
    if not events:
        notes.append("No complete event records; activity was not collected")
    if any(not e.get("timestamp") for e in events):
        notes.append("Includes legacy events without timestamps; runtime duration cannot be computed")
    return events, notes, tail


class Trace:
    def __init__(self, path: Path, *, recover=False) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.events, self.notes, tail = read_trace(path, strict=True)
        self._incomplete = bool(tail)
        if tail and recover:
            # Caller must hold the Run controller lease. Preserve bytes first.
            backup = path.with_name(f"{path.name}.tail-{uuid4().hex}")
            fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as writer:
                writer.write(tail)
                writer.flush()
                os.fsync(writer.fileno())
            with path.open("r+b") as writer:
                writer.truncate(path.stat().st_size - len(tail))
                writer.flush()
                os.fsync(writer.fileno())
            self._incomplete = False

    def append(self, event: dict[str, Any]) -> None:
        event = dict(event, timestamp=datetime.now(timezone.utc).isoformat(), event_version=2)
        line = json.dumps(event, ensure_ascii=False) + "\n"
        with self._lock:
            if self._incomplete:
                raise ValueError("Log tail is incomplete; acquire the Run controller lock to recover")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(line)
                handle.flush()
            self.events.append(event)
        if getattr(self,"on_append",None):self.on_append(event)
