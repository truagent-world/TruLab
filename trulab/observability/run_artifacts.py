"""Per-Run artifact bundles: standalone chat workspace, trace viewer, and file index.

Everything in this module is read-only with respect to a Run's source records.
It only reads ``state.json`` and the exported trace/event logs and then writes
two self-contained HTML views under ``runs/<run_id>/artifacts/``.  The same
helpers also power the CLI and the loopback Web API, so a Run produced by
either entry point is inspectable with the same rules.

Layer: observability (L2). It imports the standard library and
``trulab.observability`` only; it never imports engine, cli, or scenario.
"""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from trulab.observability.format import channel_catalog

RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SCENARIO_REF_RE = re.compile(
    r"^[A-Za-z][A-Za-z0-9_-]{0,63}(?:/[A-Za-z][A-Za-z0-9_-]{0,63})?$"
)
TERMINAL_STATUSES = frozenset(
    {"done", "completed", "closed", "cancelled", "canceled", "failed", "resolved", "terminal"}
)
ACTIVE_STATUSES = frozenset({"queued", "initializing", "running", "finalizing", "stopping"})
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
VIEWER_ASSETS = ("styles.css", "trace-model.js", "app.js")
VIEWER_DIR_NAME = "trace-viewer"
_EVENT_SOURCES = (
    "trace/merged.json",
    "trace/controller.events.jsonl",
    "events.jsonl",
)

_GENERATED: dict[tuple[str, str], tuple[tuple, Path]] = {}


# ---------------------------------------------------------------------------
# Small, safe file helpers
# ---------------------------------------------------------------------------
def _is_symlink_chain(path: Path) -> bool:
    """True when ``path`` or one of its parents is a user-controlled symlink.

    macOS ships direct OS aliases under ``/`` (``/var``, ``/tmp``, ``/etc``);
    those are not user-controlled and must not reject ordinary temp paths.
    """
    absolute = path if path.is_absolute() else path.absolute()
    anchor = Path(absolute.anchor)
    cursor = absolute
    while cursor != anchor:
        try:
            if cursor.is_symlink():
                if not (
                    sys.platform == "darwin"
                    and cursor.parent == anchor
                    and cursor.name in {"var", "tmp", "etc"}
                ):
                    return True
        except OSError:
            return True
        parent = cursor.parent
        if parent == cursor:
            return False
        cursor = parent
    return False


def _regular_file(path: Path) -> bool:
    path = Path(path)
    try:
        return path.is_file() and not _is_symlink_chain(path)
    except OSError:
        return False


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    return value if isinstance(value, dict) else None


def _atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name("." + path.name + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except OSError:
            pass


def _artifacts_dir(run_dir: Path) -> Path:
    """Return the Run's artifacts directory without traversing a symlink."""
    directory = Path(run_dir) / "artifacts"
    if directory.is_symlink():
        raise ValueError("The Run artifacts directory must not be a symbolic link.")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if _is_symlink_chain(directory):
        raise ValueError("The Run artifacts directory escapes the Run bundle.")
    directory.chmod(0o700)
    return directory


def _normalize_scenario(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or value.lower() in {"none", "null"}:
        return None
    if SCENARIO_REF_RE.fullmatch(value):
        return value
    return None


def validate_run_id(run_id: Any) -> str:
    """Return a strict Run ID or raise ``ValueError``."""
    if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
        raise ValueError("Invalid run ID.")
    return run_id


def _event_source(run_dir: Path) -> Path | None:
    for relative in _EVENT_SOURCES:
        candidate = Path(run_dir) / relative
        if _regular_file(candidate):
            return candidate
    return None


def _load_events(path: Path | None) -> list[dict[str, Any]]:
    if path is None:
        return []
    path = Path(path)
    events: list[dict[str, Any]] = []
    if path.suffix.lower() == ".json":
        data = _read_json(path)
        rows = data.get("events") if data else None
        if isinstance(rows, list):
            events = [row for row in rows if isinstance(row, dict)]
        return events
    try:
        handle = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return []
    with handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                events.append(row)
    return events


def _kind(event: dict[str, Any]) -> str:
    value = event.get("type") or event.get("op") or ""
    return value if isinstance(value, str) else ""


def _data(event: dict[str, Any]) -> dict[str, Any]:
    payload = event.get("data")
    if isinstance(payload, dict):
        return payload
    # Historical operational records keep their fields at the top level.
    return event


def _timestamp(event: dict[str, Any]) -> str:
    for key in ("occurred_at", "timestamp", "observed_at"):
        value = event.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _epoch(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _display_time(value: Any) -> str:
    if not isinstance(value, str) or not value:
        return ""
    moment = _epoch(value)
    if moment is None:
        return value[:19]
    return (
        datetime.fromtimestamp(moment, timezone.utc)
        .strftime("%Y-%m-%d %H:%M:%S UTC")
    )


# ---------------------------------------------------------------------------
# Run bundle addressing
# ---------------------------------------------------------------------------
def _bundle_directories(
    run_id: str,
    runs_root: Path,
    state_root: Path,
) -> tuple[Path, Path]:
    """Return ``(run_dir, state_dir)`` after strict containment and symlink checks."""
    validate_run_id(run_id)
    runs_root = Path(runs_root)
    state_root = Path(state_root)
    run_dir = runs_root / run_id
    state_dir = state_root / run_id
    for root, target in ((runs_root, run_dir), (state_root, state_dir)):
        try:
            if target.is_symlink():
                raise ValueError(
                    f"Run '{run_id}' contains a symbolic link; refusing the operation."
                )
            root_resolved = root.resolve()
            target_resolved = target.resolve()
        except OSError:
            raise ValueError(f"Run '{run_id}' cannot be resolved safely.") from None
        if target_resolved.parent != root_resolved and target_resolved != root_resolved:
            raise ValueError(f"Run '{run_id}' escapes its bundle root.")
    return run_dir, state_dir


def _disk_size(path: Path) -> int:
    """Total size of regular files below ``path`` without following symlinks."""
    path = Path(path)
    total = 0
    try:
        entries = os.scandir(path)
    except OSError:
        return 0
    with entries:
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                if entry.is_file(follow_symlinks=False):
                    total += entry.stat(follow_symlinks=False).st_size
                elif entry.is_dir(follow_symlinks=False):
                    total += _disk_size(Path(entry.path))
            except OSError:
                continue
    return total


def _sqlite_rows(path: Path, query: str, params: tuple = ()) -> list[tuple]:
    try:
        connection = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error:
        return []
    try:
        connection.execute("PRAGMA trusted_schema=OFF")
        return list(connection.execute(query, params))
    except sqlite3.Error:
        return []
    finally:
        try:
            connection.close()
        except sqlite3.Error:
            pass


def _task_phase(task: dict[str, Any], states: Any) -> str | None:
    phase = task.get("phase")
    if isinstance(phase, str) and phase:
        return phase
    status = task.get("status")
    if isinstance(states, dict):
        spec = states.get(status)
        if isinstance(spec, str):
            return spec
        if isinstance(spec, dict) and isinstance(spec.get("phase"), str):
            return spec["phase"]
    if isinstance(status, str) and status.lower() in TERMINAL_STATUSES:
        return "terminal"
    return None


def _task_states(state: dict[str, Any]) -> Any:
    config = state.get("config") if isinstance(state.get("config"), dict) else {}
    machine = config.get("task_machine") if isinstance(config.get("task_machine"), dict) else {}
    return machine.get("states")


def _task_summary_from_state(state: dict[str, Any]) -> dict[str, int]:
    tasks = state.get("tasks") if isinstance(state.get("tasks"), dict) else {}
    states = _task_states(state)
    done = 0
    for task in tasks.values():
        if isinstance(task, dict) and _task_phase(task, states) == "terminal":
            done += 1
    return {"done": done, "total": len(tasks)}


def selected_task_summary(state: dict[str, Any]) -> dict[str, int]:
    """Count scenario work, including future deliveries, separate from agent follow-ups."""
    delegated = {op['id'] for op in state.get('operations', {}).values()
                 if op.get('kind') == 'create_task' and op.get('requester_agent_id') and op.get('id')}
    tasks = [task for tid, task in state.get('tasks', {}).items() if tid not in delegated]
    done = sum(task.get('phase') == 'terminal' for task in tasks)
    fired = state.get('schedule', {}).get('fired', {})
    pending = 0
    for event in state.get('config', {}).get('events', []):
        if event['trigger']['type'] != 'at' or fired.get(event['id'], {}).get('count'):
            continue
        # Event actions can commit before the scheduler records the firing.
        offset = state.get('operations', {}).get(f"event:{event['id']}:1", {}).get('completed_steps', 0)
        pending += sum(a['type'] == 'task_create' for a in event['actions'][offset:])
    return {"done": done, "total": len(tasks) + pending}


def _controlled_file_rows(run_dir: Path, *, include_content: bool = False) -> list[dict[str, Any]]:
    """Rows of agent-written controlled files, without following symlinks."""
    database = Path(run_dir) / "world" / ".files.sqlite"
    if not _regular_file(database):
        return []
    columns = {
        row[1]
        for row in _sqlite_rows(database, "PRAGMA table_info(files)")
        if len(row) > 1 and isinstance(row[1], str)
    }
    if "file_id" not in columns:
        return []
    parts = [
        column if column in columns else f"NULL AS {column}"
        for column in ("file_id", "updated_by", "rel_blob_path", "format", "size_bytes")
    ]
    if include_content:
        parts.append("content" if "content" in columns else "NULL AS content")
    elif "content" in columns:
        parts.append("length(CAST(content AS BLOB)) AS content_length")
    else:
        parts.append("NULL AS content_length")
    rows = _sqlite_rows(
        database,
        f"SELECT {', '.join(parts)} FROM files ORDER BY file_id LIMIT 500",
    )
    found: list[dict[str, Any]] = []
    for file_id, updated_by, rel_blob, fmt, size_bytes, content_value in rows:
        if not isinstance(file_id, str) or not file_id:
            continue
        if isinstance(updated_by, str) and updated_by == "system":
            continue
        if isinstance(size_bytes, int) and size_bytes >= 0:
            size = size_bytes
        elif isinstance(rel_blob, str) and rel_blob:
            blob = Path(rel_blob)
            target = Path(run_dir) / "world" / blob
            size = target.stat().st_size if _regular_file(target) else 0
        elif isinstance(content_value, int):
            size = content_value
        else:
            size = len(str(content_value or "").encode("utf-8"))
        entry = {
            "file_id": file_id,
            "rel_blob_path": rel_blob,
            "format": fmt,
            "size_bytes": size,
        }
        if include_content:
            entry["content"] = content_value
        found.append(entry)
    return found


def _run_file_url(run_id: str, name: str) -> str:
    return f"/api/runs/{run_id}/artifact?path=" + quote(name, safe="")


def list_run_files(run_dir: Path, run_id: str) -> list[dict[str, Any]]:
    """Index viewable/downloadable artifacts in one Run bundle.

    Every entry is ``{name, category, size_bytes, url}``. Symbolic links are
    never followed or listed.
    """
    validate_run_id(run_id)
    run_dir = Path(run_dir)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(name: str, category: str, size_bytes: int, url: str | None = None) -> None:
        if name in seen:
            return
        seen.add(name)
        items.append(
            {
                "name": name,
                "category": category,
                "size_bytes": int(size_bytes),
                "url": url or _run_file_url(run_id, name),
            }
        )

    chat = run_dir / "artifacts" / "chat.html"
    if _regular_file(chat):
        add("artifacts/chat.html", "html", chat.stat().st_size, f"/runs/{run_id}/chat.html")
    trace = run_dir / "artifacts" / "trace.html"
    if _regular_file(trace):
        add(
            "artifacts/trace.html",
            "html",
            trace.stat().st_size,
            f"/runs/{run_id}/trace.html",
        )

    for row in _controlled_file_rows(run_dir):
        name = "files/" + row["file_id"]
        add(name, "file", row["size_bytes"])

    channels = run_dir / "channels"
    if channels.is_dir() and not channels.is_symlink():
        for output in sorted(channels.glob("*/output")):
            if output.is_symlink() or not output.is_dir():
                continue
            for path in sorted(output.rglob("*")):
                if not _regular_file(path):
                    continue
                try:
                    name = path.relative_to(run_dir).as_posix()
                except ValueError:
                    continue
                add(name, "file", path.stat().st_size)

    report = run_dir / "report.md"
    if _regular_file(report):
        add("report.md", "report", report.stat().st_size)

    for name in ("usage.json", "trace/merged.json", "events.jsonl", "state.json"):
        path = run_dir / name
        if _regular_file(path):
            add(name, "data", path.stat().st_size)

    return items


def read_usage(run_dir: Path):
    path = Path(run_dir) / "usage.json"
    return _read_json(path) if _regular_file(path) else None


def _read_controlled_file(run_dir: Path, file_id: str) -> bytes:
    row = next(
        (
            item
            for item in _controlled_file_rows(run_dir, include_content=True)
            if item["file_id"] == file_id
        ),
        None,
    )
    if row is None:
        raise FileNotFoundError(file_id)
    rel_blob = row.get("rel_blob_path")
    if isinstance(rel_blob, str) and rel_blob:
        blob = Path(rel_blob)
        if blob.parts[:1] != ("blobs",) or ".." in blob.parts or blob.is_absolute():
            raise FileNotFoundError(file_id)
        target = Path(run_dir) / "world" / blob
        if not _regular_file(target):
            raise FileNotFoundError(file_id)
        if target.stat().st_size > MAX_DOWNLOAD_BYTES:
            raise ValueError("The file exceeds the download limit.")
        return target.read_bytes()
    content = row.get("content") or ""
    return str(content).encode("utf-8")


def read_run_artifact(
    run_id: str,
    name: str,
    *,
    runs_root: Path = Path("runs"),
    state_root: Path = Path("state/web-runs"),
) -> bytes:
    """Read one indexed artifact by its bundle-relative name.

    The name must already be part of :func:`list_run_files`, which keeps every
    path contained and prevents symlink traversal. Raises ``FileNotFoundError``
    for anything else and ``ValueError`` when a download exceeds the limit.
    """
    run_dir, _state_dir = _bundle_directories(run_id, runs_root, state_root)
    if not isinstance(name, str) or not name:
        raise FileNotFoundError(name)
    if name not in {item["name"] for item in list_run_files(run_dir, run_id)}:
        raise FileNotFoundError(name)
    if name.startswith("files/"):
        return _read_controlled_file(run_dir, name[len("files/") :])
    path = run_dir / name
    if not _regular_file(path):
        raise FileNotFoundError(name)
    if path.stat().st_size > MAX_DOWNLOAD_BYTES:
        raise ValueError("The file exceeds the download limit.")
    return path.read_bytes()


# ---------------------------------------------------------------------------
# Chat workspace data reconstruction
# ---------------------------------------------------------------------------
def _handle(name: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")
    return value or "agent"


def _initials(name: str) -> str:
    words = [word for word in re.split(r"[\s_\-.]+", str(name or "").strip()) if word]
    if not words:
        return "?"
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[1][0]).upper()


def _avatar_hue(name: str) -> int:
    total = sum(ord(char) for char in str(name or ""))
    return total % 360


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list)):
        try:
            return json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def _status_from_run(run_dir: Path, task_summary: dict[str, int]) -> str:
    web_status = (
        _read_json(Path(run_dir).parent.parent / "state" / "web-runs" / Path(run_dir).name / "status.json")
        or {}
    )
    value = web_status.get("status")
    if isinstance(value, str) and value:
        return value
    total = task_summary.get("total", 0)
    if total:
        return "completed" if task_summary.get("done", 0) == total else "incomplete"
    return "unknown"


def _chat_payload(run_dir: Path) -> dict[str, Any]:
    run_dir = Path(run_dir)
    state = _read_json(run_dir / "state.json") or {}
    events = _load_events(_event_source(run_dir))

    snapshot: dict[str, Any] = {}
    for event in events:
        if _kind(event) == "registry.snapshot":
            candidate = _data(event).get("snapshot")
            if isinstance(candidate, dict):
                snapshot = candidate
                break

    def bucket(name: str) -> dict[str, Any]:
        value = state.get(name)
        if isinstance(value, dict) and value:
            return value
        value = snapshot.get(name)
        return value if isinstance(value, dict) else {}

    agents_raw = bucket("agents")
    groups_raw = bucket("groups")
    channels_raw = bucket("channels")
    tasks_raw = bucket("tasks")
    config = state.get("config") if isinstance(state.get("config"), dict) else {}
    fsm_states = _task_states(state)

    group_names: dict[str, str] = {}
    for group_id, group in groups_raw.items():
        if isinstance(group, dict) and isinstance(group.get("name"), str):
            group_names[str(group_id)] = group["name"]

    agent_names: dict[str, str] = {}
    agent_groups: dict[str, list[str]] = {}
    for agent_id, agent in agents_raw.items():
        if not isinstance(agent_id, str) or not isinstance(agent, dict):
            continue
        name = agent.get("name") if isinstance(agent.get("name"), str) else agent_id
        agent_names[agent_id] = name
        names: list[str] = []
        for group in agent.get("groups") or []:
            if not isinstance(group, str):
                continue
            label = group_names.get(group, group)
            if label not in names:
                names.append(label)
        agent_groups[agent_id] = names

    # Agent identities can also be recovered from event payloads.
    for event in events:
        data = _data(event)
        agent_id = event.get("agent_id")
        if isinstance(agent_id, str) and isinstance(data.get("agent_name"), str):
            agent_names.setdefault(agent_id, data["agent_name"])

    def agent_name(agent_id: Any) -> str | None:
        if not isinstance(agent_id, str) or not agent_id:
            return None
        return agent_names.get(agent_id)

    def agent_meta(agent_id: str) -> dict[str, Any]:
        name = agent_names.get(agent_id) or f"Agent {agent_id[:8]}"
        return {
            "id": agent_id,
            "name": name,
            "handle": _handle(name),
            "initials": _initials(name),
            "hue": _avatar_hue(name),
            "groups": list(agent_groups.get(agent_id, [])),
        }

    channels: dict[str, dict[str, Any]] = {}

    def ensure_channel(channel_id: str, **meta: Any) -> dict[str, Any]:
        entry = channels.get(channel_id)
        if entry is None:
            entry = {
                "id": channel_id,
                "name": channel_id,
                "kind": "collab",
                "task_id": None,
                "members": [],
                "items": [],
                "message_count": 0,
                "synthetic": False,
            }
            channels[channel_id] = entry
        for key, value in meta.items():
            if value:
                entry[key] = value
        return entry

    for channel_id, channel in channels_raw.items():
        if not isinstance(channel_id, str) or not isinstance(channel, dict):
            continue
        raw_kind = channel.get("kind")
        task_id = channel.get("task_id")
        kind = "task" if raw_kind == "task" else "collab"
        member_ids: list[str] = []
        for key in ("agents", "members"):
            values = channel.get(key)
            if isinstance(values, list):
                for value in values:
                    if isinstance(value, str) and value not in member_ids:
                        member_ids.append(value)
        members = [agent_meta(value)["name"] for value in member_ids]
        ensure_channel(
            channel_id,
            name=channel.get("name") if isinstance(channel.get("name"), str) else None,
            kind=kind,
            task_id=task_id if isinstance(task_id, str) else None,
            members=members,
        )
        channels[channel_id]["kind_confirmed"] = bool(raw_kind)

    event_channels: set[str] = set()
    for event in events:
        if isinstance(event.get("channel_id"), str) and event["channel_id"]:
            event_channels.add(event["channel_id"])

    for slot in channel_catalog(events):
        channel_id = slot.get("channel_id")
        if not isinstance(channel_id, str) or not channel_id:
            continue
        if channel_id not in channels and channel_id not in event_channels:
            # registry.changed payloads carry arbitrary ``after.id`` values
            # (tasks, agents), which are not channels.
            continue
        kind = slot.get("channel_kind")
        meta: dict[str, Any] = {}
        if isinstance(slot.get("channel_name"), str) and slot["channel_name"]:
            meta["name"] = slot["channel_name"]
        if kind in ("task", "collab"):
            meta["kind"] = kind
        if isinstance(slot.get("platform_task_id"), str) and slot["platform_task_id"]:
            meta["task_id"] = slot["platform_task_id"]
        ensure_channel(channel_id, **meta)
        if kind in ("task", "collab"):
            channels[channel_id]["kind_confirmed"] = True

    tasks: dict[str, dict[str, Any]] = {}
    for task_id, task in tasks_raw.items():
        if isinstance(task_id, str) and isinstance(task, dict):
            tasks[task_id] = dict(task)
            tasks[task_id].setdefault("id", task_id)

    # Fill tasks from registry changes and transitions for runs without a snapshot.
    for event in events:
        kind = _kind(event)
        data = _data(event)
        if kind == "registry.changed" and data.get("bucket") == "tasks":
            after = data.get("after")
            if isinstance(after, dict) and isinstance(after.get("id"), str):
                tasks.setdefault(after["id"], {}).update(after)
        elif kind in ("task.state_changed", "task_changed"):
            task_id = data.get("task_id") or event.get("platform_task_id")
            if isinstance(task_id, str) and task_id and task_id not in tasks:
                tasks[task_id] = {"id": task_id}

    for task_id, task in tasks.items():
        title = task.get("title")
        task["title"] = title if isinstance(title, str) and title else f"Task {task_id[:12]}"
        status = task.get("status")
        task["status"] = status if isinstance(status, str) and status else "unknown"
        task["phase"] = _task_phase(task, fsm_states) or "unknown"
        assignee = task.get("assignee_agent_id")
        task["assignee"] = agent_name(assignee) or (assignee if isinstance(assignee, str) else None)
        if not task.get("channel_id"):
            match = next(
                (
                    channel["id"]
                    for channel in channels.values()
                    if channel.get("kind") == "task" and channel.get("task_id") == task_id
                ),
                None,
            )
            if match:
                task["channel_id"] = match
        channel_id = task.get("channel_id")
        if isinstance(channel_id, str) and channel_id in channels:
            target = channels[channel_id]
            if not target.get("kind_confirmed"):
                target["kind"] = "task"
                target["task_id"] = task_id
                target["kind_confirmed"] = True

    def task_notice_text(task_id: str, from_status: Any, to_status: Any, action: Any, actor: Any) -> str:
        task = tasks.get(task_id, {})
        title = str(task.get("title") or task_id)[:120]
        actor_name = agent_name(actor) or (actor if isinstance(actor, str) and actor else None)
        if from_status and to_status:
            text = f'Task "{title}" moved from {from_status} to {to_status}'
        elif to_status:
            text = f'Task "{title}" moved to {to_status}'
        elif from_status:
            text = f'Task "{title}" left {from_status}'
        else:
            text = f'Task "{title}" was updated'
        if isinstance(action, str) and action:
            text += f" ({action})"
        if actor_name:
            text += f" by {actor_name}"
        return text + "."

    message_slots: dict[Any, dict[str, Any]] = {}
    transition_keys: set[tuple] = set()

    def add_item(channel_id: str | None, item: dict[str, Any], sequence: int) -> None:
        target = ensure_channel(channel_id) if isinstance(channel_id, str) and channel_id else None
        if target is None:
            target = ensure_channel("__run__", name="run-activity", synthetic=True)
        item["_sequence"] = sequence
        target["items"].append(item)
        if item.get("kind") == "message":
            target["message_count"] += 1

    for sequence, event in enumerate(events):
        kind = _kind(event)
        data = _data(event)
        timestamp = _timestamp(event)
        channel_id = event.get("channel_id")
        if not isinstance(channel_id, str) or not channel_id:
            candidate = data.get("channel_id") or data.get("target_id")
            channel_id = candidate if isinstance(candidate, str) else None

        if kind in ("message.sent", "message.received"):
            content = data.get("content")
            if content is None:
                content = data.get("text") or data.get("body")
            content = _clean_text(content)
            receipt = data.get("receipt") if isinstance(data.get("receipt"), dict) else {}
            message_id = (
                receipt.get("messageId")
                or receipt.get("id")
                or data.get("message_id")
                or data.get("messageId")
            )
            sender_type = data.get("sender_type")
            if sender_type not in ("agent", "human", "system", "scheduled_event"):
                sender_type = "system" if data.get("sender") == "system" else "agent"
            sender_id = event.get("agent_id")
            sender_name = None
            if sender_type == "system":
                sender_name = "System"
            elif sender_type == "scheduled_event":
                sender_name = "Scheduled event"
            elif sender_type == "human":
                sender_name = "Human"
            else:
                sender_name = data.get("agent_name") or agent_name(sender_id)
                if not sender_name and isinstance(data.get("sender"), str):
                    sender_name = agent_name(data["sender"]) or data["sender"]
                sender_name = sender_name or "Agent"
            if sender_type == "system" and data.get("system_kind") == "task_status":
                sender_type = "system"
            key = ("id", str(message_id)) if message_id else (
                "raw",
                channel_id or "",
                sender_id or "",
                content,
                timestamp,
            )
            existing = message_slots.get(key)
            if existing is not None:
                if not existing.get("content") and content:
                    existing["content"] = content
                if existing.get("sender_name") in (None, "", "Agent") and sender_name != "Agent":
                    existing["sender_name"] = sender_name
                continue
            item = {
                "kind": "message",
                "id": str(message_id) if message_id else None,
                "sender_id": sender_id if isinstance(sender_id, str) else None,
                "sender_name": sender_name,
                "sender_type": sender_type,
                "handle": _handle(sender_name),
                "initials": _initials(sender_name),
                "hue": _avatar_hue(sender_name),
                "content": content,
                "timestamp": timestamp,
                "channel_id": channel_id,
                "system_kind": data.get("system_kind"),
                "action": data.get("action"),
            }
            message_slots[key] = item
            add_item(channel_id, item, sequence)
            continue

        if kind in ("task.state_changed", "task_changed"):
            task_id = data.get("task_id") or event.get("platform_task_id")
            if not isinstance(task_id, str) or not task_id:
                continue
            from_status = data.get("from_status") or data.get("from")
            to_status = data.get("to_status") or data.get("to")
            action = data.get("action")
            actor = data.get("agent_id") or event.get("agent_id")
            key = (task_id, str(from_status), str(to_status), str(action), timestamp)
            if key in transition_keys:
                continue
            transition_keys.add(key)
            task = tasks.setdefault(task_id, {"id": task_id})
            if to_status and to_status != task.get("status"):
                task["status"] = to_status
                task["phase"] = _task_phase({"status": to_status}, fsm_states) or task.get("phase") or "unknown"
            if from_status and not task.get("status"):
                task["status"] = from_status
            task.setdefault("title", f"Task {task_id[:12]}")
            actor_id = actor if isinstance(actor, str) else None
            if actor_id and actor_id not in agent_names:
                agent_names[actor_id] = f"Agent {actor_id[:8]}"
            text = task_notice_text(task_id, from_status, to_status, action, actor_id)
            real_channel = task.get("channel_id")
            if not (isinstance(real_channel, str) and channels.get(real_channel, {}).get("kind") == "task"):
                real_channel = f"task:{task_id}"
                ensure_channel(
                    real_channel,
                    name=f"task-{task_id[:12].lower()}",
                    kind="task",
                    task_id=task_id,
                )
            add_item(
                real_channel,
                {
                    "kind": "system",
                    "text": text,
                    "timestamp": timestamp,
                    "task_id": task_id,
                    "action": action,
                    "from_status": from_status,
                    "to_status": to_status,
                },
                sequence,
            )
            continue

        if kind in ("resource.service_called", "world.tool_called", "world_tool_call"):
            if kind == "resource.service_called":
                op = data.get("op") or data.get("world_op")
            else:
                op = data.get("world_op") or event.get("world_op") or data.get("op")
            if not isinstance(op, str) or not op:
                continue
            ok = data.get("ok")
            mutated = bool(data.get("mutated"))
            actor = event.get("agent_id")
            actor_name = data.get("actor") if isinstance(data.get("actor"), str) else None
            actor_name = actor_name or agent_name(actor)
            if actor_name is None and isinstance(actor, str):
                actor_name = f"Agent {actor[:8]}"
            if ok is False:
                text = f"World tool {op} failed"
            elif mutated:
                text = f"World tool {op} completed (data changed)"
            else:
                text = f"World tool {op} completed"
            if actor_name:
                text += f" by {actor_name}"
            targets = data.get("target_keys")
            if isinstance(targets, list) and targets:
                labels = ", ".join(str(target) for target in targets[:4])
                text += f" · targets: {labels}"
            text += "."
            add_item(
                channel_id,
                {
                    "kind": "world",
                    "text": text,
                    "op": op,
                    "ok": ok is not False,
                    "mutated": mutated,
                    "agent_name": actor_name,
                    "timestamp": timestamp,
                },
                sequence,
            )
            continue

    # Fallback task notices when only raw registry snapshots were exported.
    if not transition_keys:
        for sequence, event in enumerate(events):
            if _kind(event) != "registry.changed":
                continue
            data = _data(event)
            if data.get("bucket") != "tasks":
                continue
            after = data.get("after")
            before = data.get("before")
            if not isinstance(after, dict) or not isinstance(after.get("id"), str):
                continue
            task_id = after["id"]
            from_status = (before or {}).get("status") if isinstance(before, dict) else None
            to_status = after.get("status")
            if from_status == to_status:
                continue
            task = tasks.setdefault(task_id, {"id": task_id})
            task.update({key: value for key, value in after.items() if value is not None})
            task["title"] = task.get("title") or f"Task {task_id[:12]}"
            if to_status:
                task["phase"] = _task_phase({"status": to_status}, fsm_states) or task.get("phase") or "unknown"
            text = task_notice_text(task_id, from_status, to_status, "updated", None)
            channel_id = task.get("channel_id")
            if not (isinstance(channel_id, str) and channels.get(channel_id, {}).get("kind") == "task"):
                channel_id = f"task:{task_id}"
                ensure_channel(
                    channel_id,
                    name=f"task-{task_id[:12].lower()}",
                    kind="task",
                    task_id=task_id,
                )
            add_item(
                channel_id,
                {
                    "kind": "system",
                    "text": text,
                    "timestamp": _timestamp(event),
                    "task_id": task_id,
                    "action": "updated",
                    "from_status": from_status,
                    "to_status": to_status,
                },
                sequence,
            )

    # Drop the empty synthetic channel unless events actually landed in it.
    if "__run__" in channels and not channels["__run__"]["items"]:
        del channels["__run__"]

    collab_channels: list[dict[str, Any]] = []
    task_channel_entries: list[dict[str, Any]] = []
    for channel in channels.values():
        channel.pop("kind_confirmed", None)
        items = sorted(
            channel.pop("items"),
            key=lambda item: (
                _epoch(item.get("timestamp")) if _epoch(item.get("timestamp")) is not None else 10**18,
                item.pop("_sequence", 0),
            ),
        )
        channel["messages"] = items
        channel["message_count"] = sum(1 for item in items if item.get("kind") == "message")
        channel["member_details"] = [
            agent_meta(agent_id)
            for agent_id in agents_raw
            if isinstance(agents_raw.get(agent_id), dict)
            and (agents_raw[agent_id].get("name") in channel.get("members", []))
        ]
        if channel.get("kind") == "task":
            task = tasks.get(channel.get("task_id") or "")
            channel["task_title"] = (task or {}).get("title") or channel.get("name")
            channel["task_status"] = (task or {}).get("status") or "unknown"
            channel["task_phase"] = (task or {}).get("phase") or "unknown"
            channel["assignee"] = (task or {}).get("assignee")
            task_channel_entries.append(channel)
        else:
            bound = tasks.get(channel.get("task_id") or "")
            if bound:
                channel["bound_task"] = {
                    "id": bound.get("id"),
                    "title": bound.get("title"),
                    "status": bound.get("status"),
                    "assignee": bound.get("assignee"),
                }
            collab_channels.append(channel)

    # Tasks without a real task channel still get a compact task panel.
    real_task_ids = {entry.get("task_id") for entry in task_channel_entries}
    for task_id, task in sorted(tasks.items(), key=lambda pair: str(pair[1].get("title", ""))):
        if task_id in real_task_ids:
            continue
        panel_id = f"task:{task_id}"
        panel = channels.get(panel_id)
        items = []
        if panel is not None:
            items = sorted(
                panel.pop("items"),
                key=lambda item: (
                    _epoch(item.get("timestamp")) if _epoch(item.get("timestamp")) is not None else 10**18,
                    item.pop("_sequence", 0),
                ),
            )
            channels.pop(panel_id, None)
        task_channel_entries.append(
            {
                "id": panel_id,
                "name": f"task-{task_id[:12].lower()}",
                "kind": "task",
                "task_id": task_id,
                "task_title": task.get("title"),
                "task_status": task.get("status"),
                "task_phase": task.get("phase"),
                "assignee": task.get("assignee"),
                "members": [],
                "member_details": [],
                "messages": items,
                "message_count": sum(1 for item in items if item.get("kind") == "message"),
                "synthetic": True,
            }
        )

    collab_channels.sort(key=lambda channel: (bool(channel.get("synthetic")), str(channel.get("name")).lower()))
    task_channel_entries.sort(key=lambda channel: (str(channel.get("name")).lower(), str(channel.get("task_id"))))

    all_messages = [
        message
        for channel in collab_channels + task_channel_entries
        for message in channel["messages"]
        if message.get("kind") == "message"
    ]
    all_messages.sort(
        key=lambda message: (
            _epoch(message.get("timestamp")) if _epoch(message.get("timestamp")) is not None else 10**18,
            str(message.get("id") or ""),
        )
    )

    task_rows = sorted(
        (
            {
                "id": task_id,
                "title": task.get("title"),
                "status": task.get("status"),
                "phase": task.get("phase"),
                "assignee": task.get("assignee"),
                "channel_id": task.get("channel_id"),
            }
            for task_id, task in tasks.items()
        ),
        key=lambda row: str(row.get("title")).lower(),
    )
    task_summary = {
        "done": sum(1 for row in task_rows if row.get("phase") == "terminal"),
        "total": len(task_rows),
    }

    scenario = _normalize_scenario(state.get("scenario"))
    if scenario is None:
        for event in events:
            if isinstance(event.get("scenario_id"), str) and event["scenario_id"]:
                scenario = _normalize_scenario(event["scenario_id"])
                if scenario:
                    break
    agents = [
        agent_meta(agent_id)
        for agent_id in sorted(set(agent_names) | set(agent_groups), key=lambda value: agent_names.get(value, value).lower())
    ]

    return {
        "schema_version": "trulab-chat-v1",
        "run_id": run_dir.name,
        "scenario": scenario,
        "status": _status_from_run(run_dir, task_summary),
        "generated_at": _now(),
        "summary": {
            "agents": len(agents),
            "channels": len(collab_channels),
            "task_channels": len(task_channel_entries),
            "messages": len(all_messages),
            "tasks_done": task_summary["done"],
            "tasks_total": task_summary["total"],
        },
        "task_summary": task_summary,
        "channels": collab_channels,
        "task_channels": task_channel_entries,
        "agents": agents,
        "messages": all_messages,
        "tasks": task_rows,
        "config": {
            "briefing": config.get("briefing") if isinstance(config.get("briefing"), str) else None,
        },
    }


# ---------------------------------------------------------------------------
# HTML rendering helpers
# ---------------------------------------------------------------------------
def _esc(value: Any) -> str:
    return html.escape(_clean_text(value), quote=True)


_FENCE_RE = re.compile(r"```[ \t]*([A-Za-z0-9_+.#-]*)[ \t]*\r?\n(.*?)```", re.S)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")


def _render_inline(text: str) -> str:
    return _INLINE_CODE_RE.sub(lambda match: f"<code>{match.group(1)}</code>", text)


def _render_body(value: Any) -> str:
    escaped = html.escape(_clean_text(value), quote=True)
    parts: list[str] = []
    position = 0
    for match in _FENCE_RE.finditer(escaped):
        parts.append(_render_inline(escaped[position : match.start()]))
        language = match.group(1)
        class_attr = f' class="language-{language}"' if language else ""
        parts.append(
            f'<pre class="code-block"><code{class_attr}>{match.group(2)}</code></pre>'
        )
        position = match.end()
    parts.append(_render_inline(escaped[position:]))
    return "".join(parts)


def _embed_payload(payload: dict[str, Any]) -> str:
    """Serialize JSON that is safe inside a ``<script type="application/json">`` tag.

    ``</`` becomes ``<\\/`` and any remaining ``<`` is emitted as the JSON
    escape ``\\u003c`` so no HTML parser can see a closing script tag or an
    HTML comment opener. The result is still valid JSON.
    """
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    text = text.replace("<!--", "\\u003c!--")
    text = text.replace("</", "<\\/")
    text = re.sub(r"<(?!\\)", lambda _match: "\\u003c", text)
    return text


_CSS = """
:root{--ink:#15202b;--muted:#617184;--line:#dbe3ec;--paper:#faf9f6;--sidebar:#14212e;--sidebar-soft:#1c2d3f;--accent:#256351;--accent-soft:#e9efeb;--notice:#f2f5f9;--world:#eef6f2;--ok:#18794e;--warn:#a15c07;--bad:#b42318}
*{box-sizing:border-box}
html,body{margin:0;height:100%}
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;color:var(--ink);background:var(--paper);font-size:14px;line-height:1.5}
a{color:inherit;text-decoration:none}
.app{display:flex;min-height:100vh}
.sidebar{width:288px;min-width:288px;background:var(--sidebar);color:#dce7f1;display:flex;flex-direction:column}
.run-head{padding:20px 18px 16px;border-bottom:1px solid #293d50}
.run-back{display:inline-block;margin-bottom:12px;color:#dce7f1;font-size:16px;font-weight:600}
.run-back:hover,.run-back:focus-visible{color:white;text-decoration:underline}
.run-head .trace-link + .trace-link{margin-left:8px}
.side-scroll{min-height:0;overflow-y:auto;overscroll-behavior-y:contain;scrollbar-gutter:stable;scrollbar-width:thin;scrollbar-color:#58738d var(--sidebar);padding:16px 10px 24px 14px;display:grid;gap:20px;align-content:start}
.side-scroll::-webkit-scrollbar{width:8px}
.side-scroll::-webkit-scrollbar-thumb{background:#58738d;border:2px solid var(--sidebar);border-radius:8px}
.side-scroll:focus-visible{outline:2px solid #8fa6bc;outline-offset:-2px}
@media(min-width:761px){
  .app{height:100vh;height:100dvh;min-height:0}
  .workspace{overflow-y:auto;overscroll-behavior-y:contain}
  .side-scroll{flex:1}
}
@media(min-width:761px) and (max-height:380px){
  .sidebar{overflow-y:auto;overscroll-behavior:contain}
  .side-scroll{flex:none;overflow:visible}
}
.run-id-label{font-size:10px;letter-spacing:.14em;text-transform:uppercase;color:#8fa6bc}
.run-id{margin:2px 0 10px;font-size:18px;line-height:1.25;word-break:break-all;color:#fff;font-weight:650}
.run-meta{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.badge,.pill{display:inline-flex;align-items:center;border-radius:999px;padding:1px 9px;font-size:11px;font-weight:600;line-height:18px;white-space:nowrap}
.badge-scenario{background:#24384e;color:#cfe1f4;border:1px solid #35506c}
.pill{background:#e8eef5;color:#33475c}
.status-running,.status-queued,.status-initializing{background:#fff2d6;color:#8a5a00}
.status-completed{background:#dff3e8;color:var(--ok)}
.status-incomplete{background:#fff0dc;color:var(--warn)}
.status-failed{background:#fde7e5;color:var(--bad)}
.status-cancelled,.status-stopping{background:#eceff3;color:#4c5d70}
.trace-link{margin-top:12px;display:inline-flex;align-items:center;gap:6px;background:var(--sidebar-soft);border:1px solid #2d4359;color:#cfe1f4;border-radius:8px;padding:6px 10px;font-size:12px}
.trace-link:hover{background:#243a50}
.side-block{min-width:0;display:flex;flex-direction:column;gap:6px}
.side-block h2{margin:0;padding:0 6px;font-size:10px;letter-spacing:.14em;text-transform:uppercase;color:#8fa6bc;display:flex;justify-content:space-between;align-items:center}
.side-count{font-size:10px;color:#6f88a0}
.side-list{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:1px}
.side-link{display:flex;align-items:center;gap:8px;width:100%;padding:5px 7px;border-radius:6px;color:#c9d8e6;font-size:13px;text-align:left}
.side-link:hover{background:var(--sidebar-soft)}
.side-link.active{background:#27425c;color:#fff}
.side-link .hash{color:#7e9ab4;font-weight:700}
.side-link .label{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.side-link .count{font-size:11px;color:#8fa6bc}
.task-link{display:grid;grid-template-columns:1fr auto;gap:2px 8px;width:100%;padding:6px 7px;border-radius:6px;text-align:left;color:#c9d8e6}
.task-link:hover{background:var(--sidebar-soft)}
.task-link.active{background:#27425c}
.task-link .task-title{grid-column:1/-1;font-size:12.5px;line-height:1.35;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.task-link .task-id{font-size:10px;color:#8fa6bc;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.task-link .assignee{font-size:10.5px;color:#9db4c8;white-space:nowrap}
.agent-row{display:flex;align-items:center;gap:8px;padding:4px 7px;border-radius:6px}
.avatar{display:inline-flex;align-items:center;justify-content:center;border-radius:50%;background:hsl(var(--hue,210) 55% 82%);color:hsl(var(--hue,210) 45% 25%);font-size:11px;font-weight:700;flex:none}
.agent-row .avatar,.avatar-sm{width:24px;height:24px}
.agent-name{overflow-wrap:anywhere;font-size:12.5px;color:#dce7f1}
.agent-groups{font-size:10.5px;color:#8fa6bc;margin-left:auto;max-width:110px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.empty{padding:2px 7px;margin:0;font-size:11.5px;color:#7e94a9}
.workspace{flex:1;min-width:0;display:flex;flex-direction:column;background:var(--paper)}
.workspace-topbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;padding:12px 20px;background:#fff;border-bottom:1px solid var(--line);position:sticky;top:0;z-index:2}
.search{flex:1;min-width:200px;max-width:420px;border:1px solid var(--line);border-radius:8px;padding:7px 11px;font-size:13px;color:var(--ink);background:#fbfcfe}
.search:focus{outline:2px solid var(--accent-soft);border-color:var(--accent)}
select{border:1px solid var(--line);border-radius:8px;padding:7px 9px;font-size:13px;background:#fff;color:var(--ink)}
.check{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;color:var(--muted);white-space:nowrap}
.hint{font-size:12px;color:var(--muted)}
.channel-panel{padding:0 0 40px}
.channel-panel[hidden]{display:none!important}
.channel-header{padding:18px 20px 14px;background:#fff;border-bottom:1px solid var(--line)}
.channel-title{display:flex;align-items:center;gap:9px;flex-wrap:wrap}
.channel-title h2{margin:0;font-size:19px;line-height:1.25}
.channel-title .hash{color:#8a9bb0;font-size:19px}
.badge-kind{background:#eef3f8;color:#3c5168;border:1px solid #d8e2ec}
.task-meta{margin-top:6px;display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:12.5px;color:var(--muted)}
.task-meta code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11.5px;background:#f1f5f9;border-radius:5px;padding:1px 5px;color:#41556b}
.members{margin-top:10px;display:flex;flex-wrap:wrap;gap:5px}
.chip{display:inline-flex;align-items:center;gap:5px;background:#f2f6fb;border:1px solid #e1e9f2;border-radius:999px;padding:2px 8px 2px 4px;font-size:11.5px;color:#3d5167}
.chip .avatar{width:17px;height:17px;font-size:8.5px}
.message-list{list-style:none;margin:0;padding:18px 20px 0;display:flex;flex-direction:column;gap:2px}
.message{display:flex;align-items:flex-start;gap:12px;padding:8px}
.message[hidden],.notice[hidden]{display:none!important}
.message .avatar{width:40px;height:40px;background:#e8e9e6;color:#555b58}
.agent-icon,.message .agent-icon{border-radius:34%;background:hsl(var(--hue) 34% 90%);color:hsl(var(--hue) 32% 31%)}
.agent-icon svg{width:72%;height:72%;overflow:visible}
.message-main{min-width:0;max-width:min(82%,780px)}
.message-head{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;margin:0 2px 5px}
.sender{font-weight:650;color:#232825;font-size:14px;overflow-wrap:anywhere}
.message-head time,.notice time{font-size:11px;color:#67716d;white-space:nowrap}
.message-body{padding:10px 15px;color:#262a28;white-space:pre-wrap;overflow-wrap:anywhere;font-size:15px;line-height:1.56;background:#fff;border:1px solid #e5e6e1;border-radius:4px 16px 16px 16px}
@media (prefers-reduced-motion:no-preference){
  .channel-panel:not([hidden]) .message-list{animation:arrive .24s ease-out}
  .message .agent-icon{transition:transform .2s}
  .message:hover .agent-icon{transform:translateY(-2px) rotate(-5deg)}
  .message:hover .eyes{transform-origin:center;animation:blink .42s ease}
  @keyframes blink{0%,100%{transform:scaleY(1)}45%,55%{transform:scaleY(.08)}}
  @keyframes arrive{from{opacity:0;transform:translateY(5px)}}
}
.message-body code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;background:#eef2f7;border:1px solid #e0e7ef;border-radius:4px;padding:0 4px}
.message-body .code-block{margin:8px 0;padding:10px 12px;background:#15212e;color:#e7eef6;border-radius:8px;overflow:auto;white-space:pre;font-size:12px;line-height:1.5}
.message-body .code-block code{background:none;border:0;padding:0;color:inherit;font-size:12px}
.notice{display:flex;align-items:flex-start;gap:8px;margin:2px 8px;padding:5px 9px;background:var(--notice);border:1px solid #e6edf5;border-radius:7px;font-size:12px;color:#4b6075}
.notice.world{background:var(--world);border-color:#dcece4}
.notice .notice-icon{flex:none;color:#7d91a6;font-size:11px;line-height:18px}
.notice .notice-text{flex:1;min-width:0;overflow-wrap:anywhere}
.notice time{margin-left:auto}
.empty-state{margin:36px 20px;padding:22px;border:1px dashed #cfdae6;border-radius:10px;text-align:center;color:var(--muted)}
@media (max-width:760px){.app{flex-direction:column}.sidebar{width:100%;min-width:0}.side-scroll{max-height:42vh;max-height:42dvh;grid-template-columns:repeat(auto-fit,minmax(200px,1fr))}.workspace-topbar{position:static}.message-list{padding:10px 6px}.message-main{max-width:calc(100% - 52px)}.channel-title h2{overflow-wrap:anywhere}.check{max-width:100%}.check select{min-width:0}.run-head{width:100%}}
"""

_CHAT_JS = r"""
(function () {
  if (location.protocol === 'file:') document.querySelector('.run-back').remove();
  var dataElement = document.getElementById('chat-data');
  if (!dataElement) { return; }
  var payload;
  try { payload = JSON.parse(dataElement.textContent); } catch (error) { return; }
  var panels = Array.prototype.slice.call(document.querySelectorAll('.channel-panel'));
  var links = Array.prototype.slice.call(document.querySelectorAll('[data-channel-target]'));
  var search = document.getElementById('search');
  var agentFilter = document.getElementById('agent-filter');
  var showSystem = document.getElementById('show-system');
  var resultCount = document.getElementById('result-count');
  var noResults = document.getElementById('no-results');

  function panelFor(channelId) {
    return panels.filter(function (panel) { return panel.getAttribute('data-channel') === channelId; })[0] || null;
  }
  function activate(channelId, updateHash) {
    var target = panelFor(channelId) || panels[0];
    if (!target) { return; }
    panels.forEach(function (panel) { panel.hidden = panel !== target; });
    links.forEach(function (link) {
      var active = link.getAttribute('data-channel-target') === target.getAttribute('data-channel');
      link.classList.toggle('active', active);
      if (active) { link.setAttribute('aria-current', 'page'); } else { link.removeAttribute('aria-current'); }
    });
    if (updateHash && history.replaceState) {
      history.replaceState(null, '', '#' + target.id);
      document.querySelector('.workspace').scrollTop = 0;
    }
    applyFilters();
  }
  links.forEach(function (link) {
    link.addEventListener('click', function (event) {
      event.preventDefault();
      activate(link.getAttribute('data-channel-target'), true);
      if (window.matchMedia('(max-width:760px)').matches) { document.querySelector('.workspace').scrollIntoView(); }
    });
  });

  function applyFilters() {
    var query = search ? search.value.trim().toLowerCase() : '';
    var who = agentFilter ? agentFilter.value : '';
    var visible = 0;
    panels.forEach(function (panel) {
      Array.prototype.slice.call(panel.querySelectorAll('.message,.notice')).forEach(function (item) {
        var kind = item.getAttribute('data-kind');
        var show = true;
        if (kind !== 'message' && showSystem && !showSystem.checked) { show = false; }
        if (show && who && kind === 'message' && item.getAttribute('data-sender') !== who) { show = false; }
        if (show && query && (item.getAttribute('data-search') || '').indexOf(query) === -1) { show = false; }
        item.hidden = !show;
        if (!panel.hidden && show && kind === 'message') { visible += 1; }
      });
    });
    if (resultCount) {
      resultCount.textContent = (query || who) ? visible + ' messages shown' : '';
    }
    if (noResults) {
      noResults.hidden = !((query || who) && visible === 0);
    }
  }
  if (search) { search.addEventListener('input', applyFilters); }
  if (agentFilter) { agentFilter.addEventListener('change', applyFilters); }
  if (showSystem) { showSystem.addEventListener('change', applyFilters); }

  var initial = (location.hash || '').replace(/^#/, '');
  if (initial) {
    var match = panels.filter(function (panel) { return panel.id === initial; })[0];
    if (match) { activate(match.getAttribute('data-channel'), false); return; }
  }
  if (panels.length) { activate(panels[0].getAttribute('data-channel'), false); }
  applyFilters();
})();
"""


def _panel_slug(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", str(value)).strip("-")
    return slug or "channel"


_LIBRARY_ROLES = {
    "Contributor": "Catalog Editor", "LIT": "Librarian", "SuperLib": "Lead Librarian",
    "ImportOp": "Import Analyst", "Maintainer": "Data Engineer",
}


def _chat_name(scenario: str, name: str) -> str:
    if str(scenario).split("/")[0] == "openlibrary_sampled":
        return _LIBRARY_ROLES.get(name, name)
    return name


def _agent_icon(name: str) -> str:
    """Keep each agent recognizable across channels and messages."""
    hue = _avatar_hue(name)
    smile = ("M9 15 Q12 18 15 15", "M10 15 Q12 17 14 15", "M9 15 Q12 16 15 14")[hue % 3]
    return (
        f'<span class="avatar agent-icon" style="--hue:{hue}" aria-hidden="true">'
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.6">'
        '<rect x="3" y="5" width="18" height="15" rx="6"/>'
        '<path d="M12 5V2M1 11v3M23 11v3"/>'
        '<path class="eyes" d="M9 10v2M15 10v2" stroke-width="2.2"/>'
        f'<path d="{smile}"/></svg></span>'
    )


def _render_message_item(item: dict[str, Any], scenario: str = "") -> str:
    name = str(item.get("sender_name") or "Agent")
    agent = item.get("sender_type") == "agent"
    label = _chat_name(scenario, name) if agent else name
    avatar = _agent_icon(label) if agent else f'<span class="avatar" aria-hidden="true">{_esc(_initials(name))}</span>'
    content = _clean_text(item.get("content"))[:4000]
    searchable = _esc(f"{name} {label} {content}".lower())
    return (
        '<li class="message" data-kind="message" '
        f'data-sender="{_esc(item.get("sender_id") or "")}" '
        f'data-search="{searchable}">'
        f'{avatar}'
        '<div class="message-main">'
        '<div class="message-head">'
        f'<span class="sender" title="{_esc(name)}">{_esc(label)}</span>'
        f'<time datetime="{_esc(item.get("timestamp") or "")}">{_esc(_display_time(item.get("timestamp")))}</time>'
        "</div>"
        f'<div class="message-body">{_render_body(item.get("content"))}</div>'
        "</div></li>"
    )


def _render_notice_item(item: dict[str, Any]) -> str:
    kind = "world" if item.get("kind") == "world" else "system"
    icon = "◇" if kind == "world" else "⚙"
    text = _clean_text(item.get("text"))
    searchable = html.escape(text[:4000], quote=True).lower()
    return (
        f'<li class="notice {kind}" data-kind="{kind}" data-search="{searchable}">'
        f'<span class="notice-icon" aria-hidden="true">{icon}</span>'
        f'<span class="notice-text">{_esc(text)}</span>'
        f'<time datetime="{_esc(item.get("timestamp") or "")}">{_esc(_display_time(item.get("timestamp")))}</time>'
        "</li>"
    )


def _channel_panel(
    channel: dict[str, Any],
    *,
    active: bool,
    is_task: bool,
    scenario: str = "",
) -> str:
    channel_id = str(channel.get("id") or "")
    name = channel.get("name") or channel_id
    pending = is_task and channel_id.startswith("task:")
    activity = channel_id == "__run__"
    kind = "task" if is_task else "log" if activity else "collab"
    if is_task:
        name = channel.get("task_title") or name
    elif activity:
        name = "Run activity"
    members = channel.get("member_details") or []
    chips = "".join(
        f'<span class="chip">{_agent_icon(label)}{_esc(label)}</span>'
        for member in members
        if isinstance(member, dict)
        for label in [_chat_name(scenario, member.get("name") or "Agent")]
    )
    task_meta = ""
    if is_task:
        status = channel.get("task_status") or "unknown"
        assignee = channel.get("assignee")
        task_meta = (
            '<div class="task-meta">'
            f'<code>{_esc(channel.get("task_id") or "")}</code>'
            f'<span class="pill status-{_panel_slug(str(status)).lower()}">{_esc(status)}</span>'
            + (f"<span>Assignee: {_esc(_chat_name(scenario, assignee))}</span>" if assignee else "")
            + ("<span>Discussion opens when the task starts.</span>" if pending else "")
            + "</div>"
        )
    elif isinstance(channel.get("bound_task"), dict):
        bound = channel["bound_task"]
        status = bound.get("status") or "unknown"
        task_meta = (
            '<div class="task-meta"><span>Bound task:</span>'
            f'<code>{_esc(bound.get("id") or "")}</code>'
            f'<span>{_esc(bound.get("title") or "")}</span>'
            f'<span class="pill status-{_panel_slug(str(status)).lower()}">{_esc(status)}</span>'
            + (f"<span>Assignee: {_esc(_chat_name(scenario, bound.get('assignee')))}</span>" if bound.get("assignee") else "")
            + "</div>"
        )
    items = channel.get("messages") or []
    rendered = "".join(
        _render_message_item(item, scenario) if item.get("kind") == "message" else _render_notice_item(item)
        for item in items
    )
    if not rendered and not pending:
        rendered = '<li class="notice" data-kind="system" data-search=""><span class="notice-icon" aria-hidden="true">⚙</span><span class="notice-text">No messages recorded in this channel.</span></li>'
    classes = "channel-panel"
    hidden = "" if active else " hidden"
    return (
        f'<section class="{classes}" id="panel-{_panel_slug(channel_id)}" '
        f'data-channel="{_esc(channel_id)}" data-name="{_esc(name)}"{hidden}>'
        '<header class="channel-header">'
        '<div class="channel-title">'
        f'<span class="hash" aria-hidden="true">{"▤" if is_task else "#"}</span>'
        f"<h2>{_esc(name)}</h2>"
        f'<span class="badge badge-kind">{kind}</span>'
        "</div>"
        f"{task_meta}"
        + (f'<div class="members">{chips}</div>' if chips else "")
        + "</header>"
        f'<ol class="message-list">{rendered}</ol>'
        "</section>"
    )


def _chat_html(payload: dict[str, Any]) -> str:
    run_id = payload.get("run_id") or ""
    scenario = payload.get("scenario") or "No scenario"
    status = payload.get("status") or "unknown"
    summary = payload.get("summary") or {}
    channels = payload.get("channels") or []
    task_channels = payload.get("task_channels") or []
    agents = payload.get("agents") or []

    channel_links = []
    activity_link = ""
    for index, channel in enumerate(channels):
        if channel.get("id") == "__run__":
            activity_link = '<a class="trace-link" href="#panel-__run__" data-channel-target="__run__">Run activity</a>'
            continue
        channel_links.append(
            f'<li><a class="side-link{" active" if index == 0 else ""}" '
            f'href="#panel-{_panel_slug(str(channel.get("id") or ""))}" '
            f'data-channel-target="{_esc(channel.get("id") or "")}">'
            '<span class="hash" aria-hidden="true">#</span>'
            f'<span class="label">{_esc(channel.get("name") or channel.get("id"))}</span>'
            f'<span class="count">{int(channel.get("message_count") or 0)}</span></a></li>'
        )
    task_links = []
    for channel in task_channels:
        task_status = str(channel.get("task_status") or "unknown")
        count = "" if str(channel.get("id")).startswith("task:") else f' · {int(channel.get("message_count") or 0)} msg'
        task_links.append(
            f'<li><a class="task-link" '
            f'href="#panel-{_panel_slug(str(channel.get("id") or ""))}" '
            f'data-channel-target="{_esc(channel.get("id") or "")}">'
            f'<span class="task-id">{_esc(str(channel.get("task_id") or "")[:14])}</span>'
            f'<span class="pill status-{_panel_slug(task_status).lower()}">{_esc(task_status)}</span>'
            f'<span class="task-title">{_esc(channel.get("task_title") or channel.get("name"))}</span>'
            f'<span class="assignee">{_esc(_chat_name(scenario, channel.get("assignee") or "Unassigned"))}{count}</span></a></li>'
        )
    agent_rows = "".join(
        '<li class="agent-row">'
        f'{_agent_icon(label)}<span class="agent-name">{_esc(label)}</span>'
        f'<span class="agent-groups">{_esc(" · ".join(agent.get("groups") or []) or "No group")}</span>'
        "</li>"
        for agent in agents
        if isinstance(agent, dict)
        for label in [_chat_name(scenario, agent.get("name") or "Agent")]
    )

    panels = []
    for index, channel in enumerate(channels):
        panels.append(_channel_panel(channel, active=index == 0, is_task=False, scenario=scenario))
    for channel in task_channels:
        panels.append(_channel_panel(channel, active=False, is_task=True, scenario=scenario))

    agent_options = "".join(
        f'<option value="{_esc(agent.get("id") or "")}">{_esc(_chat_name(scenario, agent.get("name") or ""))}</option>'
        for agent in agents
        if isinstance(agent, dict)
    )
    empty_channels = '<p class="empty">No collaboration channels recorded.</p>'
    empty_tasks = '<p class="empty">No tasks recorded.</p>'
    empty_agents = '<p class="empty">No agents recorded.</p>'
    sidebar_channels = "".join(channel_links) or empty_channels
    sidebar_tasks = "".join(task_links) or empty_tasks
    sidebar_agents = agent_rows or empty_agents

    return (
        "<!doctype html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{_esc(run_id)} · Chat · TruLab</title>"
        f"<style>{_CSS}</style></head><body>"
        '<div class="app">'
        '<aside class="sidebar">'
        '<div class="run-head">'
        f'<a class="run-back" aria-label="Back to Run" href="/quick-start.html#run/{quote(str(run_id), safe="")}">Back</a>'
        '<div class="run-id-label">Run ID</div>'
        f'<h1 class="run-id">{_esc(run_id)}</h1>'
        '<div class="run-meta">'
        f'<span class="badge badge-scenario" title="Scenario">{_esc(scenario)}</span>'
        f'<span class="pill status-{_panel_slug(str(status)).lower()}">{_esc(status)}</span>'
        "</div>"
        '<a class="trace-link" href="./trace.html">Trace</a>'
        f'{activity_link}'
        "</div>"
        '<nav class="side-scroll" aria-label="Channels, tasks and agents" tabindex="0">'
        f'<section class="side-block"><h2>Channels <span class="side-count">{len(channel_links)}</span></h2>'
        f'<ul class="side-list">{sidebar_channels}</ul></section>'
        f'<section class="side-block"><h2>Tasks <span class="side-count">{len(task_links)}</span></h2>'
        f'<ul class="side-list">{sidebar_tasks}</ul></section>'
        f'<section class="side-block"><h2>Agents <span class="side-count">{int(summary.get("agents") or 0)}</span></h2>'
        f'<ul class="side-list">{sidebar_agents}</ul></section>'
        "</nav>"
        "</aside>"
        '<main class="workspace">'
        '<div class="workspace-topbar">'
        '<input class="search" id="search" type="search" placeholder="Search messages" aria-label="Search messages">'
        f'<label class="check">Agent <select id="agent-filter" aria-label="Filter by agent"><option value="">All agents</option>{agent_options}</select></label>'
        '<label class="check"><input id="show-system" type="checkbox" checked> Show system & world events</label>'
        '<span class="hint" id="result-count" role="status"></span>'
        "</div>"
        '<div class="empty-state" id="no-results" hidden>No messages match the current filters.</div>'
        + "".join(panels)
        + "</main></div>"
        f'<script id="chat-data" type="application/json">{_embed_payload(payload)}</script>'
        f"<script>{_CHAT_JS}</script>"
        "</body></html>"
    )


def generate_chat_html(run_dir: Path) -> Path:
    """Write the standalone Chat page for one run."""
    run_dir = Path(run_dir)
    if not _regular_file(run_dir / "state.json") and _event_source(run_dir) is None:
        raise FileNotFoundError(f"No Run state or events were found in {run_dir}")
    payload = _chat_payload(run_dir)
    output = _artifacts_dir(run_dir) / "chat.html"
    _atomic_write_text(output, _chat_html(payload))
    return output


# ---------------------------------------------------------------------------
# Trace
# ---------------------------------------------------------------------------
def _default_viewer_dir() -> Path:
    from trulab.paths import viewer_dir

    return viewer_dir()


def _copy_viewer_assets(viewer_dir: Path, destination: Path) -> None:
    if destination.is_symlink():
        raise ValueError("The Trace asset directory must not be a symbolic link.")
    destination.mkdir(parents=True, exist_ok=True)
    for name in VIEWER_ASSETS:
        source = viewer_dir / name
        if not _regular_file(source):
            continue
        target = destination / name
        try:
            if (
                target.is_file()
                and not target.is_symlink()
                and target.stat().st_size == source.stat().st_size
                and target.stat().st_mtime_ns >= source.stat().st_mtime_ns
            ):
                continue
        except OSError:
            pass
        temporary = target.with_name("." + target.name + ".tmp")
        shutil.copyfile(source, temporary)
        os.replace(temporary, target)


def _trace_page(template: str, run_dir: Path) -> str:
    local_trace = Path(run_dir) / "artifacts" / "trace.json"
    merged = Path(run_dir) / "trace" / "merged.json"
    if _regular_file(local_trace):
        trace_url = "./trace.json"
    elif _regular_file(merged):
        trace_url = "../trace/merged.json"
    else:
        trace_url = ""
    page = template
    page = page.replace('href="./styles.css"', f'href="./{VIEWER_DIR_NAME}/styles.css"')
    page = page.replace('src="./trace-model.js"', f'src="./{VIEWER_DIR_NAME}/trace-model.js"')
    page = page.replace('src="./app.js"', f'src="./{VIEWER_DIR_NAME}/app.js"')
    if trace_url:
        if "data-trace-url=" in page:
            page = re.sub(r'data-trace-url="[^"]*"', f'data-trace-url="{trace_url}"', page, count=1)
        elif "<html " in page:
            page = page.replace("<html ", f'<html data-trace-url="{trace_url}" ', 1)
        elif "<html>" in page:
            page = page.replace("<html>", f'<html data-trace-url="{trace_url}">', 1)
    return page


def generate_trace_html(run_dir: Path, *, viewer_dir: Path | None = None) -> Path:
    """Write the standalone Trace page for one Run."""
    run_dir = Path(run_dir)
    viewer = Path(viewer_dir) if viewer_dir is not None else _default_viewer_dir()
    index = viewer / "index.html"
    if not _regular_file(index):
        raise FileNotFoundError(f"Trace template not found: {index}")
    template = index.read_text(encoding="utf-8")
    output = _artifacts_dir(run_dir) / "trace.html"
    _copy_viewer_assets(viewer, output.parent / VIEWER_DIR_NAME)
    _atomic_write_text(output, _trace_page(template, run_dir))
    return output


def _signature(paths: list[Path]) -> tuple:
    parts = []
    for path in paths:
        try:
            stat = Path(path).stat()
            parts.append((str(path), stat.st_mtime_ns, stat.st_size))
        except OSError:
            parts.append((str(path), None, None))
    return tuple(parts)


def ensure_run_html_artifacts(
    run_dir: Path,
    *,
    viewer_dir: Path | None = None,
) -> dict[str, Path | None]:
    """Generate the HTML views that the Run bundle can currently support."""
    run_dir = Path(run_dir)
    viewer = Path(viewer_dir) if viewer_dir is not None else _default_viewer_dir()
    result: dict[str, Path | None] = {
        "chat": None,
        "trace": None,
        "chat_html": None,
        "trace_html": None,
    }

    source = _event_source(run_dir)
    state = run_dir / "state.json"
    controller = run_dir / "trace" / "controller.events.jsonl"
    if _regular_file(state) or source is not None:
        # The controller log is the incremental source; using it for the cache
        # signature avoids re-reading a large merged snapshot on every export.
        signature_paths = [state, run_dir.parent.parent / "state" / "web-runs" / run_dir.name / "status.json"]
        if _regular_file(controller):
            signature_paths.append(controller)
        elif source is not None:
            signature_paths.append(source)
        signature = _signature(signature_paths)
        cache_key = (str(run_dir.resolve()), "chat")
        cached = _GENERATED.get(cache_key)
        if cached is not None and cached[0] == signature and cached[1].is_file():
            chat = cached[1]
        else:
            chat = generate_chat_html(run_dir)
            _GENERATED[cache_key] = (signature, chat)
        result["chat"] = chat
        result["chat_html"] = chat

    merged = run_dir / "trace" / "merged.json"
    if (_regular_file(merged) or _regular_file(controller)) and _regular_file(viewer / "index.html"):
        signature = _signature(
            [merged, controller, viewer / "index.html", *(viewer / name for name in VIEWER_ASSETS)]
        )
        cache_key = (str(run_dir.resolve()), "trace")
        cached = _GENERATED.get(cache_key)
        if cached is not None and cached[0] == signature and cached[1].is_file():
            trace = cached[1]
        else:
            trace = generate_trace_html(run_dir, viewer_dir=viewer)
            _GENERATED[cache_key] = (signature, trace)
        result["trace"] = trace
        result["trace_html"] = trace

    return result


# ---------------------------------------------------------------------------
# Bundle inspection, listing, and deletion
# ---------------------------------------------------------------------------
def _status_active(value: Any) -> bool:
    return isinstance(value, str) and value in ACTIVE_STATUSES


def _latest_iso(*values: Any) -> str | None:
    best: tuple[float, str] | None = None
    for value in values:
        if not isinstance(value, str) or not value:
            continue
        moment = _epoch(value)
        if moment is None:
            continue
        if best is None or moment > best[0]:
            best = (moment, value)
    return best[1] if best else None


def _file_updated_at(path: Path) -> str | None:
    try:
        moment = Path(path).stat().st_mtime
    except OSError:
        return None
    return datetime.fromtimestamp(moment, timezone.utc).isoformat(timespec="seconds")


def inspect_run_bundle(
    run_id: str,
    *,
    runs_root: Path = Path("runs"),
    state_root: Path = Path("state/web-runs"),
    active_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Combine registry state, web status, trace status, and bundle files."""
    run_dir, state_dir = _bundle_directories(run_id, runs_root, state_root)
    run_exists = run_dir.is_dir() and not run_dir.is_symlink()
    state_exists = state_dir.is_dir() and not state_dir.is_symlink()
    if not run_exists and not state_exists:
        raise FileNotFoundError(run_id)

    state = _read_json(run_dir / "state.json") if run_exists else None
    state = state or {}
    web_status = _read_json(state_dir / "status.json") if state_exists else None
    web_status = web_status or {}
    trace_status = _read_json(run_dir / "trace" / "status.json") if run_exists else None
    trace_status = trace_status or {}

    scenario = _normalize_scenario(web_status.get("scenario")) or _normalize_scenario(state.get("scenario"))

    agents_raw = state.get("agents") if isinstance(state.get("agents"), dict) else {}
    groups_raw = state.get("groups") if isinstance(state.get("groups"), dict) else {}
    group_names = {
        group_id: group.get("name")
        for group_id, group in groups_raw.items()
        if isinstance(group, dict) and isinstance(group.get("name"), str)
    }
    agents = []
    for agent_id, agent in agents_raw.items():
        if not isinstance(agent_id, str) or not isinstance(agent, dict):
            continue
        groups = []
        for group in agent.get("groups") or []:
            if isinstance(group, str):
                groups.append(group_names.get(group, group))
        agents.append({"id": agent_id, "name": agent.get("name") or agent_id, "groups": groups})
    agents.sort(key=lambda agent: str(agent.get("name")).lower())

    status_value = web_status.get("status")
    if status_value == "running":
        # Live progress is a view of state. It never controls the worker's lifetime.
        task_summary = selected_task_summary(state)
    else:
        task_summary = web_status.get("selected_tasks") or _task_summary_from_state(state)
    if not isinstance(status_value, str) or not status_value:
        total = task_summary["total"]
        if total:
            status_value = "completed" if task_summary["done"] == total else "incomplete"
        else:
            status_value = "unknown"

    if active_ids is not None:
        worker_active = run_id in active_ids
    else:
        worker_active = _status_active(web_status.get("status"))

    chat = run_dir / "artifacts" / "chat.html"
    merged = run_dir / "trace" / "merged.json"
    controller = run_dir / "trace" / "controller.events.jsonl"
    has_chat_html = run_exists and _regular_file(chat)
    has_trace = run_exists and (_regular_file(merged) or _regular_file(controller))

    explicit_updated = web_status.get("updated_at") or trace_status.get("updated_at")
    updated_at = explicit_updated if isinstance(explicit_updated, str) and explicit_updated else _latest_iso(
        _file_updated_at(run_dir / "state.json") if run_exists else None,
        _file_updated_at(run_dir / "trace" / "status.json") if run_exists else None,
        _file_updated_at(state_dir / "status.json") if state_exists else None,
        _file_updated_at(run_dir) if run_exists else None,
    )

    return {
        "run_id": run_id,
        "scenario": scenario,
        "status": status_value,
        "exit_reason": web_status.get("exit_reason"),
        "agents": agents,
        "task_summary": task_summary,
        "usage": read_usage(run_dir) if run_exists else None,
        "updated_at": updated_at,
        "worker_active": bool(worker_active),
        "size_bytes": _disk_size(run_dir) if run_exists else 0,
        "has_chat_html": bool(has_chat_html),
        "has_trace": bool(has_trace),
        "chat_url": f"/runs/{run_id}/chat.html",
        "trace_url": f"/runs/{run_id}/trace.html",
        "files": list_run_files(run_dir, run_id) if run_exists else [],
    }


def list_runs(
    *,
    runs_root: Path = Path("runs"),
    state_root: Path = Path("state/web-runs"),
    scenario: str | None = None,
    active_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """List every valid Run bundle plus queued/active Web Run records."""
    runs_root = Path(runs_root)
    state_root = Path(state_root)
    if scenario is not None and not isinstance(scenario, str):
        raise ValueError("Invalid scenario reference.")
    wanted = scenario.strip() if isinstance(scenario, str) and scenario.strip() else None
    if wanted is not None and not SCENARIO_REF_RE.fullmatch(wanted):
        raise ValueError("Invalid scenario reference.")

    run_ids: set[str] = set()
    if runs_root.is_dir() and not runs_root.is_symlink():
        for child in runs_root.iterdir():
            if child.is_dir() and not child.is_symlink() and RUN_ID_RE.fullmatch(child.name):
                run_ids.add(child.name)
    if state_root.is_dir() and not state_root.is_symlink():
        for child in state_root.iterdir():
            if child.is_dir() and not child.is_symlink() and RUN_ID_RE.fullmatch(child.name):
                run_ids.add(child.name)

    entries: list[dict[str, Any]] = []
    for run_id in run_ids:
        try:
            entry = inspect_run_bundle(
                run_id,
                runs_root=runs_root,
                state_root=state_root,
                active_ids=active_ids,
            )
        except (OSError, ValueError):
            continue
        if wanted is not None and entry.get("scenario") != wanted:
            continue
        entries.append(entry)

    def sort_key(entry: dict[str, Any]) -> tuple[float, str]:
        moment = _epoch(entry.get("updated_at")) if isinstance(entry.get("updated_at"), str) else None
        return (moment if moment is not None else 0.0, str(entry.get("run_id")))

    entries.sort(key=sort_key, reverse=True)
    return entries


def delete_run_bundle(
    run_id: str,
    *,
    runs_root: Path = Path("runs"),
    state_root: Path = Path("state/web-runs"),
    is_active: bool = False,
) -> dict[str, Any]:
    """Delete the complete Run artifact bundle and its Web Run record."""
    validate_run_id(run_id)
    run_dir, state_dir = _bundle_directories(run_id, runs_root, state_root)
    if is_active:
        raise ValueError(f"Run '{run_id}' is currently active; stop it before deleting.")
    run_exists = run_dir.is_dir() and not run_dir.is_symlink()
    state_exists = state_dir.is_dir() and not state_dir.is_symlink()
    if not run_exists and not state_exists:
        raise FileNotFoundError(run_id)
    removed: list[str] = []
    if run_exists:
        shutil.rmtree(run_dir)
        removed.append(str(run_dir))
    if state_exists:
        shutil.rmtree(state_dir)
        removed.append(str(state_dir))
    return {"deleted": True, "run_id": run_id, "removed": removed}


def format_run_chat_cli(
    run_dir: Path,
    *,
    channel: str | None = None,
    limit: int | None = None,
) -> str:
    """Format canonical Run chat history for terminal inspection (same source as artifacts/chat.html)."""
    run_dir = Path(run_dir)
    if not run_dir.is_dir() or run_dir.is_symlink():
        raise FileNotFoundError(str(run_dir))
    payload = _chat_payload(run_dir)
    channels_by_id: dict[str, str] = {}
    for ch in (payload.get("channels") or []) + (payload.get("task_channels") or []):
        cid = ch.get("id")
        cname = ch.get("name") or cid
        if isinstance(cid, str) and isinstance(cname, str):
            channels_by_id[cid] = cname

    messages = list(payload.get("messages") or [])
    if channel:
        wanted = channel.lstrip("#").strip().lower()
        messages = [
            m for m in messages
            if str(m.get("channel_name") or channels_by_id.get(str(m.get("channel_id") or ""), "")).lstrip("#").lower() == wanted
            or str(m.get("channel_id") or "").lower() == wanted
        ]
    if limit is not None and limit > 0 and len(messages) > limit:
        messages = messages[-limit:]

    summary = payload.get("summary") or {}
    lines = [
        f"CHAT {payload.get('run_id')}  scenario={payload.get('scenario') or 'unknown'}  status={payload.get('status')}",
        f"Summary: {summary.get('messages', 0)} messages across {summary.get('channels', 0)} collab + {summary.get('task_channels', 0)} task channels  "
        f"(tasks {summary.get('tasks_done', 0)}/{summary.get('tasks_total', 0)})",
        "-" * 72,
    ]
    if not messages:
        lines.append("(no messages recorded" + (f" matching channel '{channel}'" if channel else "") + ")")
        return "\n".join(lines)

    for msg in messages:
        ch_name = msg.get("channel_name") or channels_by_id.get(str(msg.get("channel_id") or ""), str(msg.get("channel_id") or "channel"))
        sender = msg.get("sender_label") or msg.get("sender") or "system"
        ts = str(msg.get("timestamp") or msg.get("ts") or "")
        if "T" in ts:
            ts = ts.split("T", 1)[1].rstrip("Z")[:8]
        body = str(msg.get("content") or msg.get("body") or msg.get("text") or "").strip()
        prefix = f"[{ts}] " if ts else ""
        lines.append(f"{prefix}#{ch_name}  {sender}:")
        for body_line in (body.splitlines() or ["(empty)"]):
            lines.append(f"  {body_line}")
    return "\n".join(lines)


def format_run_trace_cli(
    run_dir: Path,
    *,
    agent: str | None = None,
    errors_only: bool = False,
    limit: int | None = None,
) -> str:
    """Format canonical Run trace events (trace/merged.json or controller log) for terminal inspection."""
    run_dir = Path(run_dir)
    if not run_dir.is_dir() or run_dir.is_symlink():
        raise FileNotFoundError(str(run_dir))
    source = _event_source(run_dir)
    if source is None:
        raise FileNotFoundError(f"No trace events found under {run_dir}")
    events = _load_events(source)

    t0: float | None = None
    for ev in events:
        ts = _epoch(ev.get("ts") or ev.get("timestamp") or ev.get("observed_at"))
        if ts is not None:
            t0 = ts if t0 is None else min(t0, ts)

    turns = 0
    tool_calls = 0
    failures = 0
    task_changes = 0
    rows: list[str] = []

    for ev in events:
        kind = _kind(ev)
        data = _data(ev)
        actor = str(
            ev.get("actor")
            or ev.get("agent_id")
            or data.get("actor")
            or data.get("agent")
            or data.get("agent_id")
            or "-"
        )
        error_code = data.get("error_code") or ev.get("error_code")
        ok_flag = data.get("ok") if "ok" in data else ev.get("ok")
        is_error = bool(error_code) or ok_flag is False or kind.endswith(".failed") or kind.endswith(".error")

        if kind in ("harness.started", "turn.started"):
            turns += 1
        if kind in ("resource.service_called", "world.called", "tool.called"):
            tool_calls += 1
        if is_error:
            failures += 1
        if kind.startswith("task."):
            task_changes += 1

        if agent and actor.lower() != agent.strip().lower():
            continue
        if errors_only and not is_error:
            continue

        # Keep the terminal timeline focused on meaningful execution/world/task/message events.
        if kind in ("registry.snapshot", "registry.changed") and not errors_only:
            continue

        ts_val = _epoch(ev.get("ts") or ev.get("timestamp") or ev.get("observed_at"))
        offset = f"+{ts_val - t0:6.1f}s" if (ts_val is not None and t0 is not None) else "     - "

        detail_parts: list[str] = []
        op = data.get("op") or data.get("tool") or data.get("action")
        if op:
            detail_parts.append(str(op))
        if kind.startswith("task."):
            tid = data.get("task_id") or ev.get("platform_task_id") or ""
            fr = data.get("from_state") or data.get("from")
            to = data.get("to_state") or data.get("to") or data.get("state")
            if tid:
                detail_parts.append(str(tid))
            if fr and to:
                detail_parts.append(f"{fr}->{to}")
            elif to:
                detail_parts.append(str(to))
        if error_code:
            detail_parts.append(f"ERROR:{error_code}")
        elif ok_flag is False:
            detail_parts.append("FAILED")
        elif kind == "resource.service_called":
            detail_parts.append("OK")
        revs = data.get("revisions")
        if isinstance(revs, list) and revs:
            rev_bits = []
            for r in revs[:2]:
                if not isinstance(r, dict):
                    continue
                rk = r.get("resource_key") or ""
                if "before_rev" in r and "after_rev" in r:
                    rev_bits.append(f"{rk} rev {r['before_rev']}->{r['after_rev']}")
                elif "read_rev" in r:
                    rev_bits.append(f"{rk} read rev {r['read_rev']}")
            if rev_bits:
                detail_parts.append("(" + ", ".join(rev_bits) + ")")
        if kind in ("message.sent", "message.received", "channel.message_sent", "raft.message"):
            ch = data.get("channel_name") or ev.get("channel_name") or ev.get("channel_id") or ""
            body = str(data.get("content") or data.get("body") or data.get("text") or "").strip().splitlines()
            snippet = (body[0][:60] + ("..." if len(body[0]) > 60 else "")) if body else ""
            if ch:
                detail_parts.append(f"#{ch}")
            if snippet:
                detail_parts.append(f'"{snippet}"')

        detail = "  ".join(detail_parts)
        rows.append(f"[{offset}] {actor:<14} {kind:<26} {detail}".rstrip())

    if limit is not None and limit > 0 and len(rows) > limit:
        rows = rows[-limit:]

    lines = [
        f"TRACE {run_dir.name}  source={source.relative_to(run_dir).as_posix()}",
        f"Summary: {len(events)} events · {turns} turns · {tool_calls} world/tool calls · "
        f"{task_changes} task events · {failures} errors/conflicts",
        "-" * 72,
    ]
    if not rows:
        lines.append("(no matching trace events)")
    else:
        lines.extend(rows)
    return "\n".join(lines)
