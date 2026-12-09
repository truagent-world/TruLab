"""Bounded preparation-time resource versions and honest native event observation."""
from __future__ import annotations

from pathlib import Path
import hashlib
import os
from datetime import datetime, timezone

NATIVE_TYPES = {'turn/start':'agent.turn_started','turn/end':'agent.turn_ended',
    'step/start':'step.started','step/end':'step.ended','tool/call':'tool.called',
    'tool/result':'tool.returned','job/registered':'job.started','job/settled':'job.ended',
    'user/message':'message.input','assistant/message':'message.output'}


def resource_manifest(roots, *, max_files=256, max_bytes=64*1024*1024):
    """Available versions, NOT a read audit; never persist file contents or follow symlinks."""
    entries = []
    started_at = datetime.now(timezone.utc).isoformat(timespec='microseconds')
    remaining = max_bytes
    visited = set()
    incomplete = False
    excluded = 0
    errors = []
    def secret(name):
        lower = name.lower()
        return name.startswith('.') or any(x in lower for x in ('credential', 'secret', 'password', 'token', 'api-key', 'api_key')) or lower.endswith(('.pem', '.key')) or lower in {'key', 'keys', '__pycache__', 'node_modules'}
    for raw in roots:
        root = Path(raw).absolute()
        if root.is_symlink():
            incomplete = True
            continue
        def walk_error(error):
            errors.append(type(error).__name__)
        for directory, dirs, files in os.walk(root, followlinks=False, onerror=walk_error):
            allowed = sorted(d for d in dirs if not secret(d) and not (Path(directory)/d).is_symlink())
            excluded += len(dirs)-len(allowed)
            dirs[:] = allowed
            for name in sorted(files):
                path = Path(directory)/name
                if secret(name) or path.is_symlink():
                    excluded += 1
                    continue
                if str(path) in visited:
                    continue
                visited.add(str(path))
                if len(entries) >= max_files:
                    incomplete = True
                    break
                entry = {'path': str(path), 'version': None}
                try:
                    # O_NOFOLLOW protects final-component symlink swaps as well.
                    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | os.O_NONBLOCK)
                    with os.fdopen(fd, 'rb') as handle:
                        import stat
                        before = os.fstat(handle.fileno())
                        if not stat.S_ISREG(before.st_mode):
                            entry['status'] = 'not_regular_file'
                        elif before.st_size > remaining:
                            entry['status'] = 'byte_budget_exceeded'
                            incomplete = True
                        else:
                            digest = hashlib.sha256()
                            read = 0
                            while read <= before.st_size:
                                block = handle.read(min(1024*1024, before.st_size+1-read))
                                if not block: break
                                digest.update(block)
                                read += len(block)
                            remaining -= read
                            after = os.fstat(handle.fileno())
                            stable = ((before.st_size,before.st_mtime_ns,before.st_ctime_ns) ==
                                      (after.st_size,after.st_mtime_ns,after.st_ctime_ns)) and read == before.st_size
                            entry.update(size_bytes=before.st_size, status='hashed' if stable else 'changed_during_capture',
                                         version='sha256:'+digest.hexdigest() if stable else None)
                            incomplete |= not stable
                except OSError as exc:
                    entry['status'] = type(exc).__name__
                    incomplete = True
                entries.append(entry)
            if len(entries) >= max_files:
                break
    return {'captured_started_at': started_at,
            'captured_finished_at': datetime.now(timezone.utc).isoformat(timespec='microseconds'),
            'entries': entries, 'complete': not incomplete and not errors and not excluded,
            'excluded_sensitive_or_hidden': excluded, 'walk_errors': errors,
            'semantics': 'bounded_available_file_versions_not_actual_reads',
            'limits': {'max_files':max_files, 'max_bytes':max_bytes}}


def resource_kind_for(op, explicit=None):
    """Classify a WorldGateway op. ``explicit`` wins when it is one of the v3 kinds."""
    kinds = ("database", "document", "workspace", "mount", "handler")
    if explicit in kinds:
        return explicit
    if not isinstance(op, str) or not op:
        return None
    if op.startswith("db."):
        return "database"
    if op.startswith("doc."):
        return "document"
    if op.startswith("ws."):
        return "workspace"
    if op == "mounts" or op.startswith("mount.") or op.startswith("mounts."):
        return "mount"
    return "handler"


def observe_dsh_event(trace, raw, meta, attempt_id, fallback_session=None):
    if raw.get('type') == 'observer/stream_ended':
        trace.emit('harness.stream_ended', **meta, session_id=fallback_session,
                   data={**raw['data'], 'attempt_id':attempt_id, 'semantics':'transport_integrity_not_task_success'})
        return
    kind = NATIVE_TYPES.get(raw.get('type'))
    if not kind:
        return
    occurred = None
    native = raw.get('time')
    if isinstance(native, (int, float)):
        try:
            occurred = datetime.fromtimestamp(native/1000, timezone.utc).isoformat(timespec='milliseconds')
        except (ValueError, OverflowError, OSError):
            pass
    trace.emit(kind, **meta, source='dsh', session_id=raw.get('sessionId') or fallback_session,
        turn_id=str(raw['data']['turn']) if isinstance(raw.get('data'), dict) and 'turn' in raw['data'] else None,
        source_seq=raw.get('seq'), occurred_at=occurred, clock_id=raw.get('clock_id'),
        monotonic_ns=raw.get('monotonic_ns'), time_semantics='native_time_adapter_receipt_observation',
        data={**(raw.get('data') or {}), 'attempt_id':attempt_id,
              'observation_semantics':'stdout_line_received_not_producer_internal_clock'})
