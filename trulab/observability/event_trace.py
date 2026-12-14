from __future__ import annotations

import json
import threading
from pathlib import Path



class EventTrace:
    """Append-only controller events. A run is one controller process/session."""
    def __init__(self, path: Path, *, task_id=None, experiment_id=None) -> None:
        import os
        import socket
        import uuid
        self.path = path
        self.run_id = str(uuid.uuid4())
        self.task_id = task_id
        self.scenario_id = None
        self.scenario_version = None
        self.experiment_id = experiment_id or str(uuid.uuid4())
        self.clock_id = f"{socket.gethostname()}:{os.getpid()}:{self.run_id}"
        self._lock = threading.RLock()
        self._seq = 0
        self._secrets: set[str] = set()
        self._closed = False
        self._active = set()
        self._close_reason = None
        self.emit("run.started", data={"scope": "controller_session", "schema_version": "trulab-events-v3"})

    def register_secret(self, value: str) -> None:
        if value:
            with self._lock:
                self._secrets.add(value)

    def _clean(self, value):
        import re
        if isinstance(value, dict):
            return {k: ("[REDACTED]" if k.lower() in {"api_key", "password", "authorization", "token", "secret"} else self._clean(v)) for k, v in value.items()}
        if isinstance(value, (tuple, list)):
            return [self._clean(v) for v in value]
        if isinstance(value, str):
            for secret in self._secrets:
                value = value.replace(secret, "[REDACTED]")
            return re.sub(r"\bsk-[A-Za-z0-9_-]{6,}", "[REDACTED]", value)
        return value

    def emit(self, kind: str, *, data=None, agent_id=None, channel_id=None,
             session_id=None, turn_id=None, invocation_id=None, occurred_at=None,
             source="controller", source_seq=None, clock_id=None, monotonic_ns=None,
             platform_task_id=None, channel_kind=None, channel_name=None,
             time_semantics=None) -> dict:
        import os
        import time
        import uuid
        from datetime import datetime, timezone
        with self._lock:
            if self._closed:
                return {}
            now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
            self._seq += 1
            event = self._clean({"event_id": str(uuid.uuid4()), "run_id": self.run_id,
                "task_id": self.task_id, "platform_task_id": platform_task_id,
                "scenario_id": self.scenario_id, "scenario_version": self.scenario_version, "experiment_id": self.experiment_id,
                "type": kind, "occurred_at": (occurred_at if source != "controller" else occurred_at or now), "observed_at": now,
                "source": source, "source_seq": self._seq if source == "controller" else source_seq,
                "record_seq": self._seq, "clock_id": self.clock_id if source == "controller" else clock_id,
                "monotonic_ns": time.monotonic_ns() if source == "controller" else monotonic_ns,
                "observer_clock_id": self.clock_id, "observed_monotonic_ns": time.monotonic_ns(),
                "time_semantics": time_semantics or "controller_record_time", "agent_id": agent_id,
                "channel_id": channel_id, "session_id": session_id, "turn_id": turn_id,
                "invocation_id": invocation_id, "data": data or {}})
            if channel_kind in ("task", "collab"):
                event["channel_kind"] = channel_kind
            if channel_name:
                event["channel_name"] = channel_name
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")
            return event

    def begin_invocation(self, **meta):
        with self._lock:
            self._active.add(meta["invocation_id"])
            self.emit("invocation.started", **meta)

    def end_invocation(self, outcome, *, details=None, **meta):
        with self._lock:
            self.emit("invocation.ended", **meta, data={"outcome": outcome, **(details or {})})
            self._active.discard(meta["invocation_id"])
            if self._close_reason and not self._active:
                self.close(self._close_reason)

    def close(self, reason="controller_exit") -> None:
        with self._lock:
            if self._closed:
                return
            if self._active:
                self._close_reason = reason
                self.emit("run.stop_requested", data={"reason": reason, "active_invocations": len(self._active)})
                return
            self.emit("run.ended", data={"reason": reason})
            self._closed = True
