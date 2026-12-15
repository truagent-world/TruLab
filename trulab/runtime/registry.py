"""Atomic Run state and exclusive controller lease."""
from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import tempfile
import threading

from trulab.protocol.errors import RegistryError


STATE_VERSION = 2


class RunRegistry:
    """One controller per Run; all state mutations pass through transaction()."""

    def __init__(self, directory: Path, *, create: bool = False) -> None:
        self.directory = directory.resolve()
        self.path = self.directory / "state.json"
        self.lock = threading.RLock()
        self._channel_locks = defaultdict(threading.Lock)
        self._lease = None
        if not self.path.exists():
            if not create:
                raise RegistryError(f"Run does not exist: {self.directory.name}")
            self.directory.mkdir(parents=True, exist_ok=True)
            with self.transaction(create=True) as state:
                if not state:
                    state.update(version=STATE_VERSION, id=self.directory.name,
                                 agents={}, groups={}, channels={}, tasks={},
                                 sessions={}, operations={},
                                 config={})
        self.read()

    def channel_lock(self, *, task_id, channel_id=None):
        """Task IDs are stable before the first claim creates a channel."""
        key = ("task", task_id) if task_id is not None else ("channel", channel_id)
        # Return the lock without waiting for a sender inside the registry lock.
        with self.lock:
            return self._channel_locks[key]

    def acquire_controller(self) -> None:
        self._lease = open(self.directory / ".controller.lock", "a+b")
        os.chmod(self._lease.name, 0o600)
        try:
            fcntl.flock(self._lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._lease.close()
            self._lease = None
            raise RegistryError("This Run already has a controller running") from None

    def close(self) -> None:
        if self._lease is not None:
            self._lease.close()
            self._lease = None

    def _read(self) -> dict:
        try:
            state = json.loads(self.path.read_text(encoding="utf-8"))
            if state.get("version") != STATE_VERSION or state.get("id") != self.directory.name:
                raise ValueError("State version or Run ID does not match")
            for name in ("agents", "groups", "channels", "tasks", "sessions", "operations", "config"):
                if not isinstance(state[name], dict):
                    raise ValueError(f"{name} must be an object")
            return state
        except (OSError, ValueError, KeyError, AttributeError) as exc:
            raise RegistryError(f"Run state is corrupted; refusing to overwrite on init: {self.path}: {exc}") from exc

    def read(self) -> dict:
        with self.lock:
            return self._read()

    @contextmanager
    def transaction(self, *, create=False):
        with self.lock:
            lock_path = self.directory / ".state.lock"
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                state = {} if create and not self.path.exists() else self._read()
                yield state
                handle, temporary = tempfile.mkstemp(prefix=".state-", dir=self.directory)
                try:
                    with os.fdopen(handle, "w", encoding="utf-8") as writer:
                        json.dump(state, writer, ensure_ascii=False, indent=2)
                        writer.flush()
                        os.fsync(writer.fileno())
                    os.replace(temporary, self.path)
                    folder = os.open(self.directory, os.O_RDONLY)
                    try:
                        os.fsync(folder)
                    finally:
                        os.close(folder)
                finally:
                    Path(temporary).unlink(missing_ok=True)
            finally:
                os.close(fd)
        if getattr(self,"on_commit",None):self.on_commit()

    def progress(self, agent_id: str, target_id: str) -> dict:
        return self.read()["sessions"].get(f"{agent_id}:{target_id}", {})

    def update_progress(self, agent_id: str, target_id: str, **changes) -> None:
        with self.transaction() as state:
            record = state["sessions"].setdefault(f"{agent_id}:{target_id}", {})
            record.update(changes)
