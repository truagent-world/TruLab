"""Offline snapshot report. No credentials, network, or model imports."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile

from trulab.runtime.registry import RunRegistry
from trulab.observability.resources import resource_kind_for
from trulab.observability.trace import read_trace, service_op
from trulab.observability.usage import save_usage


_FILE_READS = {"file.list", "file.read", "file.search", "file.exists", "file.history", "file.download"}
_FILE_WRITES = {"file.create", "file.write", "file.patch", "file.append", "file.delete", "file.upload"}


def _json_objects(path: Path):
    if not path.is_file():
        return []
    rows = []
    raw = path.read_bytes()
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _file_visibility(call):
    blobs = []
    keys = call.get("target_keys") or []
    if isinstance(keys, (list, tuple)):
        blobs.extend(str(key) for key in keys)
    details = call.get("details")
    if isinstance(details, dict) and details.get("file_id"):
        blobs.append("file:" + str(details["file_id"]))
    found = set()
    for blob in blobs:
        text = blob[5:] if blob.startswith("file:") else blob
        if text.startswith("private/") or "/private/" in text:
            found.add("private")
        elif text.startswith("public/") or "/public/" in text:
            found.add("public")
    if found == {"private"}:
        return "private"
    if found == {"public"}:
        return "public"
    return "other"


def _file_write(call):
    op = str(call.get("op") or "")
    if op in _FILE_WRITES:
        return True
    if op in _FILE_READS:
        return False
    return call.get("mutated") is True


def _service_calls(directory: Path, operational):
    detailed = []
    for event in _json_objects(directory / "trace" / "controller.events.jsonl"):
        if event.get("type") != "resource.service_called":
            continue
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        if data:
            detailed.append(data)
    if detailed:
        return detailed
    rows = []
    for event in operational:
        op = service_op(event)
        if not op or op == "service_resource_call":
            continue
        rows.append({
            "op": op,
            "ok": event.get("ok"),
            "mutated": event.get("mutated"),
            "error_code": event.get("error_code"),
            "target_keys": event.get("target_keys") or [],
            "details": event.get("details"),
            "concurrency_signals": event.get("concurrency_signals") or [],
            "resource_kind": event.get("resource_kind"),
        })
    return rows


def _resource_rows(calls):
    buckets = {
        "db_read": 0, "db_write": 0,
        "file_public_read": 0, "file_public_write": 0,
        "file_private_read": 0, "file_private_write": 0,
        "file_other_read": 0, "file_other_write": 0,
        "ws_other": 0,
        "mounts": 0, "handler": 0,
    }
    for call in calls:
        op = str(call.get("op") or "")
        kind = call.get("resource_kind") or resource_kind_for(op)
        mutated = call.get("mutated") is True
        if kind == "database" or op.startswith("db."):
            buckets["db_write" if mutated else "db_read"] += 1
        elif kind == "file" or op.startswith("file."):
            vis = _file_visibility(call)
            key = "file_%s_%s" % (vis, "write" if _file_write(call) else "read")
            buckets[key] += 1
        elif kind == "workspace" or op.startswith("ws."):
            buckets["ws_other"] += 1
        elif kind == "mount" or op == "mounts" or op.startswith("mount.") or op.startswith("mounts."):
            buckets["mounts"] += 1
        else:
            buckets["handler"] += 1
    return [
        ("db.* read", buckets["db_read"]),
        ("db.* write", buckets["db_write"]),
        ("file.* public read", buckets["file_public_read"]),
        ("file.* public write", buckets["file_public_write"]),
        ("file.* private read", buckets["file_private_read"]),
        ("file.* private write", buckets["file_private_write"]),
        ("file.* other read", buckets["file_other_read"]),
        ("file.* other write", buckets["file_other_write"]),
        ("ws.* workspace", buckets["ws_other"]),
        ("mounts", buckets["mounts"]),
        ("L2 handler", buckets["handler"]),
    ]


def _channel_form(channel):
    kind = channel.get("kind") or "collab"
    if kind == "task":
        return "Task Channel"
    if channel.get("adhoc") is True:
        return "Ad-hoc Channel"
    return "Collaboration Channel"


def _channel_members(channel):
    members = channel.get("members")
    if not members:
        members = channel.get("agents") or []
    return members


def _usage_snapshot(directory):
    # Keep native-only dsh responses and any controller rows newer than the merge.
    trace = directory / "trace"
    merged = trace / "merged.json"
    rows = []
    partial = False
    if merged.is_file():
        try:
            payload = json.loads(merged.read_text(encoding="utf-8"))
            rows = [row for row in payload["events"] if isinstance(row, dict)]
            partial = payload.get("auto_merge", {}).get("state") == "partial"
        except (ValueError, KeyError, TypeError, OSError):
            partial = True
    known = {(row.get("run_id"), row.get("event_id")) for row in rows}
    controller = trace / "controller.events.jsonl"
    if controller.is_file():
        with controller.open("rb") as stream:
            for line in stream:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    partial = True
                    continue
                if isinstance(row, dict) and (row.get("run_id"), row.get("event_id")) not in known:
                    rows.append(row)
    return save_usage(directory, rows, partial=partial)


def generate_report(directory: Path) -> Path:
    state = RunRegistry(directory).read()  # Existing state only; no lease/writes.
    events, notes, _ = read_trace(directory / "events.jsonl")
    collected = datetime.now(timezone.utc).isoformat()
    def cell(value):
        return str(value if value is not None else "—").replace("|", "\\|").replace("\n", " ").replace("\r", " ")
    def named(bucket, key):
        item = state[bucket].get(key, {})
        return f"{item.get('name', key)} ({key})" if key else "—"
    lines = [f"# Run {cell(state['id'])}", "", f"Collected at: {collected}",
             f"Scenario: {cell(state.get('scenario', 'not collected'))}", "",
             "This report is a locally collected snapshot; state and events are not a cross-file transactional snapshot.", ""]
    def table(title, headers, rows):
        lines.extend([f"## {title}", "", "| " + " | ".join(headers) + " |",
                      "| " + " | ".join("---" for _ in headers) + " |"])
        lines.extend("| " + " | ".join(cell(v) for v in row) + " |" for row in rows)
        lines.append("")
    table("Agent", ["Name / ID", "Role", "Group"],
          [(named('agents', aid), a.get('role', ''), ', '.join(named('groups', g) for g in a.get('groups', []))) for aid, a in state['agents'].items()])
    usage = _usage_snapshot(directory)
    def usage_row(label, item):
        return [label, f"{item['metered']}/{item['records']}",
                item["missing_attempts"], item["input_tokens"], item["cache_read_tokens"],
                item["cache_write_tokens"], item["output_tokens"], item["total_tokens"]]
    rows = [usage_row("Run", usage)]
    for dimension, label in (("agent", "Agent"), ("model", "Model"), ("task", "Task")):
        for key, item in usage["by_" + dimension].items():
            name = named("agents", key) if dimension == "agent" else key
            if dimension == "task" and key == "unknown":
                name = "Unbound Task"
            rows.append(usage_row(f"{label} · {name}", item))
    table("Token Usage", ["Scope", "Metered / Total Records", "Missing Attempts", "Uncached Input", "Cache Read",
                       "Cache Write", "Output", "Total Tokens"], rows)
    lines.extend(["Each dimension is summarized independently; dashes mean unknown. Total Tokens includes uncached input, cache read, cache write, and output.", ""])
    if usage["partial"]:
        notes.append("Token usage records are incomplete; only collected data is shown.")
    group_members = {gid: [named('agents', aid) for aid, a in state['agents'].items() if gid in (a.get('groups') or [])] for gid in state['groups']}
    table("Group", ["Name / ID", "Members"],
          [(named('groups', gid), ', '.join(group_members.get(gid, [])) or '—') for gid in state['groups']])
    forms = [_channel_form(c) for c in state['channels'].values()]
    lines.extend(["Channels: " + ' · '.join(f"{label} {forms.count(label)}" for label in ('Collaboration Channel', 'Task Channel', 'Ad-hoc Channel')), ""])
    table("Channel", ["Name / ID", "Form", "Bound Task", "Bound Group", "Wake Mode", "Members"],
          [(named('channels', cid), _channel_form(c), c.get('task_id') or '—', ', '.join(named('groups', g) for g in c.get('groups', [])) or '—', c.get('wake_mode', 'all'), ', '.join(named('agents', a) for a in _channel_members(c)) or '—') for cid, c in state['channels'].items()])
    phase_counts = Counter(t.get('phase') or t.get('status') for t in state['tasks'].values())
    status_counts = Counter(t.get('status') for t in state['tasks'].values())
    lines.extend(["Task phases: " + ' · '.join(f"{p} {phase_counts[p]}" for p in ('unassigned', 'active', 'terminal')) + "; statuses: " + ' · '.join(f"{k} {v}" for k, v in sorted(status_counts.items())), ""])
    def task_tags(task):
        tags = task.get('tags') or []
        if isinstance(tags, (list, tuple)) and tags:
            return ', '.join(str(tag) for tag in tags)
        return '—'
    table("Task", ["ID", "Title", "Status", "Phase", "Assignee", "Channel", "Template", "Tags"],
          [(t['id'], t.get('title', '—'), t.get('status', '—'), t.get('phase', '—'), named('agents', t.get('assignee_agent_id')), named('channels', t.get('channel_id')), t.get('template') or '—', task_tags(t)) for t in state['tasks'].values()])
    def pending_label(pending):
        if isinstance(pending, dict) and pending.get('held'):
            return 'Held'
        return 'Yes' if pending else 'No'
    table("Session Links", ["Agent", "Target", "Session ID", "Processed seq", "Pending Result"],
          [(named('agents', key.split(':', 1)[0]), key.split(':', 1)[-1], p.get('id'), p.get('seen', 0), pending_label(p.get('pending'))) for key, p in state['sessions'].items()])
    new = [e for e in events if e.get('event_version') == 2]
    ops = Counter(e.get('op') for e in new)
    delivered = {e['result_id']: e for e in new if e.get('op') == 'delivered' and e.get('result_id')}
    tool_sent = {e['result_id']: e for e in new if e.get('op') == 'message_tool_sent' and e.get('result_id')}
    held_ids = {e['result_id'] for e in new if e.get('op') in {'result_held', 'tool_send_held'} and e.get('result_id')}
    processed_ids = set(delivered) | set(tool_sent)
    public_sent_ids = {rid for rid, e in delivered.items() if e.get('published') is True} | set(tool_sent)
    work_cancelled = sum(1 for e in new if e.get('op') == 'work_failed' and e.get('error_type') == 'HarnessStopped')
    model_cancelled = sum(1 for e in new if e.get('op') == 'model_failed' and e.get('error_type') == 'HarnessStopped')
    cancelled_turns = work_cancelled or model_cancelled
    real_failures = sum(1 for e in new if str(e.get('op', '')).endswith('_failed') and e.get('error_type') != 'HarnessStopped')
    service_calls = [e for e in new if e.get('op') == 'service_resource_call']
    service_writes_ok = sum(1 for e in service_calls if e.get('ok') is True and e.get('mutated') is True)
    service_denied = Counter(e.get('error_code') or 'ERROR' for e in service_calls if e.get('ok') is False)
    activity_rows = [
        ("Model call attempts (including Session rebuild retries)", ops['model_start'] if new else 'not collected'),
        ("Actual Task state changes", ops['task_changed'] if new else 'not collected'),
        ("Processed results (deduplicated by result_id)", len(processed_ids) if new else 'not collected'),
        ("Confirmed public posts (deduplicated by result_id)", len(public_sent_ids) if new else 'not collected'),
        ("  of which sent by collaboration tools (deduplicated by result_id)", len(tool_sent) if new else 'not collected'),
        ("Results without public reply", sum(e.get('published') is False for e in delivered.values()) if new else 'not collected'),
        ("Held results (send_held, deduplicated by result_id)", len(held_ids) if new else 'not collected'),
        ("Failed events", real_failures if new else 'not collected'),
        ("Turns interrupted by manual stop", cancelled_turns if new else 'not collected'),
    ]
    if service_calls:
        denied_summary = f"{sum(service_denied.values())} (" + ", ".join(f"{k}:{v}" for k, v in sorted(service_denied.items())) + ")" if service_denied else "0"
        activity_rows.extend([
            ("Service resource calls total", len(service_calls)),
            ("Successful service resource writes", service_writes_ok),
            ("Service resource denials / conflicts", denied_summary),
        ])
    table("Recorded Activity", ["Metric", "Count"], activity_rows)
    world_calls = _service_calls(directory, new)
    if world_calls:
        table("Resources / World", ["Category", "Count"], _resource_rows(world_calls))
    if len(new) != len(events):
        notes.append("Legacy events lack complete semantics and are excluded from v2 activity counts; historical totals were not collected")
    lines.extend(["## Collection Limits", ""] + [f"- {n}" for n in notes] + [
        "- Counts cover only persisted events; no guarantee of a complete business audit or exactly-once counting.",
        "- done only means an explicit completion operation; it does not imply the outcome is correct.",
        "- Runtime duration was not collected.",
        "- Private Session contents were not read; no credentials or pending message bodies are output.", ""])
    output = directory / "report.md"
    fd, temporary = tempfile.mkstemp(prefix=".report-", dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as writer:
            writer.write('\n'.join(lines))
            writer.flush()
            os.fsync(writer.fileno())
        os.replace(temporary, output)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return output
