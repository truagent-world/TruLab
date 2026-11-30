"""Stage event payloads and execute scheduled event actions."""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile
import time
from typing import Any

from maslab.protocol.errors import RegistryError
# Preserve validation imports from the legacy app.events entry point.
from maslab.protocol.event_schema import (
    ALLOWED_EVENT_KEYS,
    EVENT_ID_RE,
    MAX_EVENTS,
    _parse_dst_scope,
    _safe_rel_path,
    _validate_action,
    _validate_trigger,
    validate_events,
)
from maslab.protocol.task_machine import PHASES
from maslab.protocol.task_templates import expand_task, validate_task


STAGING_DIR = ".events"


def _check_under(path: Path, root: Path) -> None:
    root = root.resolve()
    if not path.resolve().is_relative_to(root):
        raise RegistryError("事件文件路径越出授权目录")
    for part in [path, *path.parents]:
        if part == root:
            break
        if part.is_symlink():
            raise RegistryError("事件文件路径不允许符号链接")


def _stage_payload_file(template: Path, staging: Path, src_rel: PurePosixPath, label: str) -> str:
    src_file = template / src_rel
    if src_file.is_symlink() or not src_file.is_file():
        raise RegistryError(f"事件 {label} 文件不存在或非法: {src_rel}")
    inner = PurePosixPath(*src_rel.parts[1:])
    staged_target = staging / inner
    _check_under(staged_target, staging)
    if not staged_target.exists():
        staged_target.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(staged_target.parent, 0o700)
        fd, temporary = tempfile.mkstemp(prefix=".ev-", dir=staged_target.parent)
        try:
            with os.fdopen(fd, "wb") as output, src_file.open("rb") as reader:
                shutil.copyfileobj(reader, output)
                output.flush()
                os.fsync(output.fileno())
                os.fchmod(output.fileno(), 0o600)
            try:
                os.link(temporary, staged_target)
            except FileExistsError:
                pass
        finally:
            Path(temporary).unlink(missing_ok=True)
    return inner.as_posix()


def stage_events(
    template: Path,
    run_root: Path,
    events: list[dict],
    *,
    channels: dict[str, str],
    agents: dict[str, str],
) -> list[dict]:
    if not events:
        return []
    run_root = run_root.resolve()
    staging = run_root / STAGING_DIR
    if staging.is_symlink():
        raise RegistryError("事件暂存目录不能是符号链接")
    staging.mkdir(mode=0o700, exist_ok=True)
    os.chmod(staging, 0o700)

    resolved: list[dict] = []
    for index, event in enumerate(events):
        trigger = dict(event["trigger"])
        ttype = trigger["type"]
        if ttype == "task" and trigger.get("channel"):
            trigger["channel_id"] = channels[trigger["channel"]]
        default_blocking = ttype == "at"
        blocking = bool(event.get("blocking", default_blocking))

        staged_actions: list[dict] = []
        for action in event["actions"]:
            atype = action["type"]
            if atype == "file_write":
                staged_rel = _stage_payload_file(template, staging, PurePosixPath(action["src"]), "载荷")
                dst_rel = PurePosixPath(action["dst"])
                scope, target_name, rel = _parse_dst_scope(
                    dst_rel, channel_names=set(channels), agent_names=set(agents)
                )
                target_id = None if scope == "public" else channels[target_name] if scope == "channel" else agents[target_name]
                staged_actions.append(
                    {
                        "type": "file_write",
                        "staged": staged_rel,
                        "scope": scope,
                        "target_id": target_id,
                        "target_name": target_name,
                        "rel": rel,
                        "dst": dst_rel.as_posix(),
                        "mode": action.get("mode", "copy"),
                    }
                )
            elif atype == "world_call":
                staged_payload = None
                if action.get("payload_src"):
                    staged_payload = _stage_payload_file(template, staging, PurePosixPath(action["payload_src"]), "world 载荷")
                staged_actions.append(
                    {
                        "type": "world_call",
                        "op": action["op"].strip(),
                        "params": dict(action.get("params") or {}),
                        "staged_payload": staged_payload,
                    }
                )
            elif atype == "message_send":
                staged_actions.append(
                    {
                        "type": "message_send",
                        "channel": action["channel"],
                        "channel_id": channels[action["channel"]],
                        "body": action["body"],
                    }
                )
            elif atype == "task_create":
                item: dict[str, Any] = {
                    "type": "task_create",
                    "channel": action["channel"],
                    "channel_id": channels[action["channel"]],
                    "title": action["title"],
                    "instruction": action["instruction"],
                    "eligible": list(action["eligible"]) if action.get("eligible") else None,
                }
                if action.get("assignee"):
                    item["assignee_agent_id"] = agents[action["assignee"]]
                staged_actions.append(item)

        resolved.append(
            {
                "id": event["id"],
                "order": index,
                "trigger": trigger,
                "actions": staged_actions,
                "max_fires": event.get("max_fires", 1),
                "blocking": blocking,
                "cooldown_seconds": float(event.get("cooldown_seconds", 0.0)),
            }
        )

    resolved.sort(key=lambda item: (0 if item["trigger"]["type"] == "at" else 1, float(item["trigger"].get("seconds", 0.0)), item["order"]))
    return resolved


def _resolve_target_path(controller, file_spec: dict) -> tuple[Path, bool]:
    scope = file_spec["scope"]
    rel = PurePosixPath(file_spec["rel"])
    if scope == "public":
        base = controller.env.data_root / "public"
        personal = False
    elif scope == "channel":
        base = controller.env.paths(file_spec["target_id"]).channel_dir
        personal = False
    elif scope == "source":
        base = controller.env.source_path(file_spec["target_id"])
        if not base.is_dir():
            base = controller.env.prepare_sources(file_spec["target_id"])
        personal = True
    else:
        raise RegistryError(f"未知事件目标作用域: {scope}")
    target = base / rel
    _check_under(target, controller.registry.directory)
    return target, personal


def _apply_file(controller, file_spec: dict) -> bool:
    staging = controller.registry.directory / STAGING_DIR
    source = staging / PurePosixPath(file_spec["staged"])
    _check_under(source, staging)
    if not source.is_file():
        raise RegistryError(f"缺少已暂存的事件载荷: {file_spec['staged']}")
    target, personal = _resolve_target_path(controller, file_spec)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not personal:
        try:
            os.chmod(target.parent, 0o2770)
        except OSError:
            pass
    mode = file_spec.get("mode", "copy")
    file_mode = 0o644 if personal else 0o660
    payload = source.read_bytes()
    if mode == "append" and target.exists():
        existing = target.read_bytes()
        prefix = b"" if not existing or existing.endswith(b"\n") else b"\n"
        content = existing + prefix + payload
    else:
        content = payload
    fd, temporary = tempfile.mkstemp(prefix=".evpub-", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
            os.fchmod(output.fileno(), file_mode)
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return not personal


def _exec_file_write(controller, event: dict, fire_no: int, step_idx: int, action: dict) -> dict:
    if _apply_file(controller, action) and hasattr(controller.env, "sync_files"):
        controller.env.sync_files()
    return {"type": "file_write", "dst": action["dst"]}


def _exec_world_call(controller, event: dict, fire_no: int, step_idx: int, action: dict) -> dict:
    staging = controller.registry.directory / STAGING_DIR
    call_params = dict(action.get("params") or {})
    if action.get("staged_payload"):
        payload_file = staging / PurePosixPath(action["staged_payload"])
        _check_under(payload_file, staging)
        if not payload_file.is_file():
            raise RegistryError(f"缺少已暂存的事件 world 载荷: {action['staged_payload']}")
        call_params["payload_path"] = str(payload_file)
    controller.dispatch_world(None, action["op"], call_params, is_system=True)
    return {"type": "world_call", "op": action["op"]}


def _exec_message_send(controller, event: dict, fire_no: int, step_idx: int, action: dict) -> dict:
    run_id = controller.registry.read()["id"]
    random_id = f"event-{run_id}-{event['id']}-{fire_no}-{step_idx}"
    receipt = controller.client.post_message(action["channel_id"], action["body"], random_id=random_id)
    observer = getattr(controller, "observer", None)
    if observer and hasattr(observer, "event_message"):
        observer.event_message(
            action["channel_id"],
            action["body"],
            receipt,
            event_id=event["id"],
            fire_no=fire_no,
            elapsed_seconds=round(float(getattr(controller, "_schedule_elapsed", 0.0) or 0.0), 3),
        )
    return {
        "type": "message_send",
        "channel_id": action["channel_id"],
        "message_id": receipt.get("id") or receipt.get("messageId"),
    }


def _exec_task_create(controller, event: dict, fire_no: int, step_idx: int, action: dict) -> dict:
    run_id = controller.registry.read()["id"]
    request_id = f"event-{run_id}-{event['id']}-{fire_no}-{step_idx}"
    task = controller.tasks.create(
        action["channel_id"],
        action["title"],
        action["instruction"],
        request_id=request_id,
        eligible=action.get("eligible"),
    )
    if action.get("assignee_agent_id"):
        controller.tasks.assign_created_task(request_id, task, action["assignee_agent_id"])
    return {
        "type": "task_create",
        "channel_id": action["channel_id"],
        "task_id": task["id"],
        "thread_id": task["thread_id"],
    }


ACTION_EXECUTORS = {
    "file_write": _exec_file_write,
    "world_call": _exec_world_call,
    "message_send": _exec_message_send,
    "task_create": _exec_task_create,
}


def _eval_at_trigger(_controller, _state: dict, event: dict, elapsed: float) -> bool:
    return elapsed >= float(event["trigger"]["seconds"])


def _eval_task_trigger(_controller, state: dict, event: dict, _elapsed: float) -> bool:
    trig = event["trigger"]
    cid = trig.get("channel_id")
    title_sub = trig.get("title_contains")
    want_state = trig.get("state")
    want_phase = trig.get("phase")
    count_gte = int(trig.get("count_gte", 1))
    matched = 0
    for task in (state.get("tasks") or {}).values():
        if cid is not None and task.get("channel_id") != cid:
            continue
        if title_sub is not None and title_sub not in (task.get("title") or ""):
            continue
        if want_state is not None and task.get("status") != want_state:
            continue
        if want_phase is not None and task.get("phase") != want_phase:
            continue
        matched += 1
    return matched >= count_gte


def _eval_world_trigger(controller, _state: dict, event: dict, _elapsed: float) -> bool:
    trig = event["trigger"]
    return bool(controller.check_world(trig["op"], dict(trig.get("params") or {})))


TRIGGER_EVALUATORS = {
    "at": _eval_at_trigger,
    "task": _eval_task_trigger,
    "world": _eval_world_trigger,
}


def _clock_active(controller, state: dict) -> bool:
    if not getattr(controller, "auto_run", False):
        return False
    stop_runs = getattr(controller, "stop_runs", None)
    if stop_runs is not None and stop_runs.is_set():
        return False
    agents = state.get("agents") or {}
    if not agents:
        return True
    keys = getattr(controller, "api_keys", {})
    return all(aid in keys for aid in agents)


def has_pending_blocking_events(state: dict) -> bool:
    events = (state.get("config") or {}).get("events") or []
    fired = (state.get("schedule") or {}).get("fired") or {}
    for event in events:
        if not event.get("blocking", False):
            continue
        max_fires = event.get("max_fires", 1)
        needed = 1 if max_fires is None else int(max_fires)
        count = int((fired.get(event["id"]) or {}).get("count", 0))
        if count < needed:
            return True
    return False


def persist_clock(controller) -> None:
    elapsed = getattr(controller, "_schedule_elapsed", None)
    if elapsed is None:
        return
    state = controller.registry.read()
    if not state.get("config", {}).get("events"):
        return
    saved = float(state.get("schedule", {}).get("elapsed_seconds", 0.0))
    if abs(elapsed - saved) < 0.05:
        return
    with controller.registry.transaction() as data:
        schedule = data.setdefault("schedule", {"elapsed_seconds": 0.0, "fired": {}})
        schedule["elapsed_seconds"] = round(float(elapsed), 3)


def format_events(controller) -> str:
    state = controller.registry.read()
    events = state.get("config", {}).get("events") or []
    if not events:
        return "当前场景没有配置事件规则。"
    schedule = state.get("schedule") or {}
    elapsed = getattr(controller, "_schedule_elapsed", None)
    if elapsed is None:
        elapsed = float(schedule.get("elapsed_seconds", 0.0))
    fired = schedule.get("fired") or {}
    status_label = "运行中" if _clock_active(controller, state) else "暂停"
    lines = [f"实验时钟：T+{elapsed:.1f}s（{status_label}）"]
    for event in events:
        rec = fired.get(event["id"]) or {}
        count = int(rec.get("count", 0))
        trig = event["trigger"]
        trig_desc = (
            f"T+{trig['seconds']:.0f}s" if trig["type"] == "at"
            else f"task({trig.get('state') or trig.get('phase')})" if trig["type"] == "task"
            else f"world({trig['op']})"
        )
        if count:
            at_t = rec.get("last_fired_at_elapsed")
            tag = f"fired x{count} @T+{at_t:.1f}s" if at_t is not None else f"fired x{count}"
        else:
            tag = "pending"
        actions_desc = "+".join(a["type"] for a in event["actions"])
        lines.append(f"- [{tag}] {trig_desc}  {event['id']}  [{actions_desc}]")
    return "\n".join(lines)


def tick_events(controller, *, now: float | None = None) -> list[dict]:
    state = controller.registry.read()
    events = state.get("config", {}).get("events") or []
    if not events:
        return []
    schedule = state.get("schedule") or {}
    clock_now = time.monotonic() if now is None else float(now)
    if getattr(controller, "_schedule_elapsed", None) is None:
        controller._schedule_elapsed = float(schedule.get("elapsed_seconds", 0.0))
    if not _clock_active(controller, state):
        controller._schedule_last_tick = None
        return []
    last = getattr(controller, "_schedule_last_tick", None)
    if last is None:
        controller._schedule_last_tick = clock_now
    else:
        delta = max(0.0, clock_now - last)
        controller._schedule_elapsed += delta
        controller._schedule_last_tick = clock_now
    elapsed = float(controller._schedule_elapsed)

    triggered: list[dict] = []
    for event in events:
        eid = event["id"]
        current = controller.registry.read()
        fired = (current.get("schedule") or {}).get("fired") or {}
        rec = fired.get(eid) or {}
        count = int(rec.get("count", 0))
        max_fires = event.get("max_fires", 1)
        if max_fires is not None and count >= int(max_fires):
            continue
        cooldown = float(event.get("cooldown_seconds", 0.0))
        last_t = rec.get("last_fired_at_elapsed")
        if count > 0 and last_t is not None and (elapsed - float(last_t)) < cooldown:
            continue
        evaluator = TRIGGER_EVALUATORS[event["trigger"]["type"]]
        if not evaluator(controller, current, event, elapsed):
            continue

        fire_no = count + 1
        op_key = f"event:{eid}:{fire_no}"
        op = current["operations"].get(op_key) or {}
        completed_steps = int(op.get("completed_steps", 0))
        step_results = list(op.get("results") or [])
        for step_idx, action in enumerate(event["actions"]):
            if step_idx < completed_steps:
                continue
            res = ACTION_EXECUTORS[action["type"]](controller, event, fire_no, step_idx, action)
            step_results.append(res)
            with controller.registry.transaction() as data:
                entry = data["operations"].setdefault(
                    op_key,
                    {"kind": "event", "event_id": eid, "fire_no": fire_no, "completed_steps": 0, "results": []},
                )
                entry["completed_steps"] = step_idx + 1
                entry["results"] = list(step_results)

        detail = {
            "event_id": eid,
            "fire_no": fire_no,
            "trigger": event["trigger"]["type"],
            "fired_at_elapsed": round(elapsed, 3),
            "actions": step_results,
        }
        with controller.registry.transaction() as data:
            sched = data.setdefault("schedule", {"elapsed_seconds": 0.0, "fired": {}})
            sched["elapsed_seconds"] = round(elapsed, 3)
            ev_rec = sched.setdefault("fired", {}).setdefault(eid, {"count": 0, "history": []})
            ev_rec["count"] = fire_no
            ev_rec["last_fired_at_elapsed"] = round(elapsed, 3)
            ev_rec.setdefault("history", []).append(detail)
            data["operations"].pop(op_key, None)

        if getattr(controller, "trace", None):
            controller.trace.append({"op": "event_fired", **detail})
        observer = getattr(controller, "observer", None)
        if observer and hasattr(observer, "event_fired"):
            observer.event_fired(detail)
        if hasattr(controller, "_note"):
            actions_summary = "+".join(r["type"] for r in step_results)
            controller._note(f"[事件 T+{int(elapsed)}s] {eid} (#{fire_no}, {event['trigger']['type']} → {actions_summary})")
        triggered.append(detail)

    last_saved = getattr(controller, "_schedule_last_saved", 0.0)
    if triggered or (clock_now - last_saved >= 5.0):
        persist_clock(controller)
        controller._schedule_last_saved = clock_now
    return triggered
