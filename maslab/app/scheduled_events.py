"""Declarative scheduled external events for reproducible experiments."""
from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
import time

from maslab.app.registry import RegistryError


EVENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ALLOWED_EVENT_KEYS = {"id", "at_seconds", "action", "channel", "title", "instruction", "body", "files", "world_calls"}
ALLOWED_FILE_KEYS = {"src", "dst", "mode"}
ALLOWED_WORLD_CALL_KEYS = {"op", "params", "payload_src"}
MAX_EVENTS = 256
STAGING_DIR = ".scheduled_events"


def _safe_rel_path(value, label, *, package_limits=False):
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value or ":" in value or len(value) > 1024:
        raise RegistryError(f"{label} 必须是相对 POSIX 路径")
    parts = value.split("/")
    if any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        raise RegistryError(f"{label} 不允许绝对路径、隐藏文件或路径穿越: {value}")
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value:
        raise RegistryError(f"{label} 路径不规范: {value}")
    if package_limits:
        from maslab.app.scenario_package import FORBIDDEN_NAMES
        if path.name.lower() in FORBIDDEN_NAMES:
            raise RegistryError(f"{label} 不允许使用凭据或运行态文件名: {value}")
    return path


def _parse_dst_scope(dst: PurePosixPath, *, groups, channel_names, agent_names):
    parts = dst.parts
    bucket = parts[0]
    if bucket == "public":
        if len(parts) < 2:
            raise RegistryError(f"事件目标路径缺少文件名: {dst}")
        return ("public", None, PurePosixPath(*parts[1:]).as_posix())
    if bucket == "groups":
        if len(parts) < 3 or parts[1] not in groups:
            raise RegistryError(f"事件目标引用了未知 Group: {dst}")
        return ("group", parts[1], PurePosixPath(*parts[2:]).as_posix())
    if bucket == "channels":
        if len(parts) < 3 or parts[1] not in channel_names:
            raise RegistryError(f"事件目标引用了未知 Channel: {dst}")
        return ("channel", parts[1], PurePosixPath(*parts[2:]).as_posix())
    if bucket == "sources":
        if len(parts) < 3 or parts[1] not in agent_names:
            raise RegistryError(f"事件目标引用了未知 Agent: {dst}")
        return ("source", parts[1], PurePosixPath(*parts[2:]).as_posix())
    raise RegistryError(f"事件目标必须在 public/、groups/、channels/ 或 sources/ 内: {dst}")


def validate_events(events, template: Path, *, groups, channel_names, agent_names, package_limits=False, has_world=False):
    if not isinstance(events, list):
        raise RegistryError("events 必须是列表")
    if package_limits and len(events) > MAX_EVENTS:
        raise RegistryError(f"场景定时事件数量超过上限 ({MAX_EVENTS})")
    seen_ids = set()
    valid_channels = set(groups) | set(channel_names)
    for event in events:
        if not isinstance(event, dict) or set(event) - ALLOWED_EVENT_KEYS:
            raise RegistryError("Event 字段不合法")
        eid = event.get("id")
        if not isinstance(eid, str) or not EVENT_ID_RE.fullmatch(eid):
            raise RegistryError("Event id 必须为 1–64 位字母、数字、下划线或短横线")
        if eid in seen_ids:
            raise RegistryError(f"Event id 重复: {eid}")
        seen_ids.add(eid)
        at = event.get("at_seconds")
        if isinstance(at, bool) or not isinstance(at, (int, float)) or at < 0:
            raise RegistryError(f"Event {eid} 的 at_seconds 必须是非负数字")
        action = event.get("action")
        if action not in {"task_create", "send"}:
            raise RegistryError(f"Event {eid} 的 action 仅支持 task_create 或 send")
        channel = event.get("channel")
        if not isinstance(channel, str) or channel not in valid_channels:
            raise RegistryError(f"Event {eid} 引用了不存在的 Channel/Group")
        if action == "task_create":
            if "body" in event:
                raise RegistryError(f"task_create 事件 {eid} 不支持 body 字段")
            title, instruction = event.get("title"), event.get("instruction")
            if not isinstance(title, str) or not title.strip() or not isinstance(instruction, str) or not instruction.strip():
                raise RegistryError(f"task_create 事件 {eid} 的 title 和 instruction 不能为空")
            if package_limits and len(title.encode("utf-8")) > 256:
                raise RegistryError(f"Event {eid} 的 title 不能超过 256 字节")
            if package_limits and len(instruction.encode("utf-8")) > 64 * 1024:
                raise RegistryError(f"Event {eid} 的 instruction 不能超过 64 KiB")
        else:
            if "title" in event or "instruction" in event:
                raise RegistryError(f"send 事件 {eid} 不支持 title/instruction 字段")
            body = event.get("body")
            if not isinstance(body, str) or not body.strip():
                raise RegistryError(f"send 事件 {eid} 的 body 不能为空")
            if len(body.encode("utf-8")) > 32000:
                raise RegistryError(f"Event {eid} 的 body 不能超过 32000 字节")
        files = event.get("files", [])
        if not isinstance(files, list):
            raise RegistryError(f"Event {eid} 的 files 必须是列表")
        for item in files:
            if not isinstance(item, dict) or set(item) - ALLOWED_FILE_KEYS:
                raise RegistryError(f"Event {eid} 的 file 项字段不合法")
            mode = item.get("mode", "copy")
            if mode not in {"copy", "append"}:
                raise RegistryError(f"Event {eid} 的 file mode 仅支持 copy 或 append")
            src = _safe_rel_path(item.get("src"), f"Event {eid} src", package_limits=package_limits)
            if src.parts[0] != "events" or len(src.parts) < 2:
                raise RegistryError(f"Event {eid} src 必须位于 events/ 目录内: {src}")
            source_file = template / src
            if source_file.is_symlink() or not source_file.is_file():
                raise RegistryError(f"Event {eid} 引用的载荷文件不存在: {src}")
            dst = _safe_rel_path(item.get("dst"), f"Event {eid} dst", package_limits=package_limits)
            _parse_dst_scope(dst, groups=groups, channel_names=channel_names, agent_names=agent_names)
        world_calls = event.get("world_calls", [])
        if not isinstance(world_calls, list):
            raise RegistryError(f"Event {eid} 的 world_calls 必须是列表")
        if world_calls and not has_world:
            raise RegistryError(f"Event {eid} 配置了 world_calls，但场景未声明 config.world")
        for wc in world_calls:
            if not isinstance(wc, dict) or set(wc) - ALLOWED_WORLD_CALL_KEYS:
                raise RegistryError(f"Event {eid} 的 world_calls 项字段不合法")
            op_name = wc.get("op")
            if not isinstance(op_name, str) or not op_name.strip():
                raise RegistryError(f"Event {eid} 的 world_calls 缺少有效的 op")
            params = wc.get("params", {})
            if not isinstance(params, dict):
                raise RegistryError(f"Event {eid} 的 world_calls params 必须是对象")
            if wc.get("payload_src") is not None:
                psrc = _safe_rel_path(wc["payload_src"], f"Event {eid} payload_src", package_limits=package_limits)
                if psrc.parts[0] != "events" or len(psrc.parts) < 2:
                    raise RegistryError(f"Event {eid} payload_src 必须位于 events/ 目录内: {psrc}")
                pfile = template / psrc
                if pfile.is_symlink() or not pfile.is_file():
                    raise RegistryError(f"Event {eid} 引用的 world 载荷文件不存在: {psrc}")


def _check_under(path: Path, root: Path) -> None:
    root = root.resolve()
    if not path.resolve().is_relative_to(root):
        raise RegistryError("事件文件路径越出 Run 目录")
    for part in [path, *path.parents]:
        if part == root:
            break
        if part.is_symlink():
            raise RegistryError("事件文件路径不允许符号链接")


def stage_events(template: Path, run_root: Path, events: list[dict], *, groups: dict, channels: dict, agents: dict) -> list[dict]:
    if not events:
        return []
    run_root = run_root.resolve()
    staging = run_root / STAGING_DIR
    if staging.is_symlink():
        raise RegistryError("事件暂存目录不能是符号链接")
    staging.mkdir(mode=0o700, exist_ok=True)
    os.chmod(staging, 0o700)
    resolved = []
    for index, event in enumerate(events):
        staged_files = []
        for item in event.get("files", []):
            src_rel = PurePosixPath(item["src"])
            src_file = template / src_rel
            if src_file.is_symlink() or not src_file.is_file():
                raise RegistryError(f"事件载荷文件不存在或非法: {src_rel}")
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
            dst_rel = PurePosixPath(item["dst"])
            scope, target_name, rel = _parse_dst_scope(
                dst_rel, groups=set(groups), channel_names=set(channels), agent_names=set(agents)
            )
            target_id = (
                None if scope == "public"
                else groups[target_name] if scope == "group"
                else channels[target_name] if scope == "channel"
                else agents[target_name]
            )
            staged_files.append({
                "staged": inner.as_posix(),
                "scope": scope,
                "target_id": target_id,
                "target_name": target_name,
                "rel": rel,
                "dst": dst_rel.as_posix(),
                "mode": item.get("mode", "copy"),
            })
        staged_world_calls = []
        for wc in event.get("world_calls", []):
            staged_payload = None
            if wc.get("payload_src"):
                src_rel = PurePosixPath(wc["payload_src"])
                src_file = template / src_rel
                if src_file.is_symlink() or not src_file.is_file():
                    raise RegistryError(f"事件 world 载荷文件不存在或非法: {src_rel}")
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
                staged_payload = inner.as_posix()
            staged_world_calls.append({
                "op": wc["op"].strip(),
                "params": dict(wc.get("params") or {}),
                "staged_payload": staged_payload,
            })
        record = {
            "id": event["id"],
            "order": index,
            "at_seconds": float(event["at_seconds"]),
            "action": event["action"],
            "channel": event["channel"],
            "channel_id": channels[event["channel"]],
            "files": staged_files,
        }
        if staged_world_calls:
            record["world_calls"] = staged_world_calls
        if event["action"] == "task_create":
            record["title"] = event["title"]
            record["instruction"] = event["instruction"]
        else:
            record["body"] = event["body"]
        resolved.append(record)
    resolved.sort(key=lambda item: (item["at_seconds"], item["order"]))
    return resolved


def _resolve_target_path(controller, file_spec: dict) -> tuple[Path, bool]:
    scope = file_spec["scope"]
    rel = PurePosixPath(file_spec["rel"])
    if scope == "public":
        base = controller.env.data_root / "public"
        personal = False
    elif scope == "group":
        base = controller.env.group_path(file_spec["target_id"])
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


def persist_clock(controller) -> None:
    elapsed = getattr(controller, "_schedule_elapsed", None)
    if elapsed is None:
        return
    state = controller.registry.read()
    if not state.get("config", {}).get("scheduled_events"):
        return
    saved = float(state.get("schedule", {}).get("elapsed_seconds", 0.0))
    if abs(elapsed - saved) < 0.05:
        return
    with controller.registry.transaction() as data:
        schedule = data.setdefault("schedule", {"elapsed_seconds": 0.0, "fired": {}})
        schedule["elapsed_seconds"] = round(float(elapsed), 3)


def format_schedule(controller) -> str:
    state = controller.registry.read()
    events = state.get("config", {}).get("scheduled_events") or []
    if not events:
        return "当前场景没有配置定时事件。"
    schedule = state.get("schedule") or {}
    elapsed = getattr(controller, "_schedule_elapsed", None)
    if elapsed is None:
        elapsed = float(schedule.get("elapsed_seconds", 0.0))
    fired = schedule.get("fired") or {}
    status_label = "运行中" if _clock_active(controller, state) else "暂停"
    lines = [f"实验时钟：T+{elapsed:.1f}s（{status_label}）"]
    for event in events:
        rec = fired.get(event["id"])
        tag = f"fired @T+{rec['fired_at_elapsed']:.1f}s" if rec else "pending"
        lines.append(f"- [{tag}] T+{event['at_seconds']:.0f}s  {event['id']}  {event['action']} → {event['channel']}")
    return "\n".join(lines)


def tick_scheduled_events(controller, *, now: float | None = None) -> list[dict]:
    state = controller.registry.read()
    events = state.get("config", {}).get("scheduled_events") or []
    if not events:
        return []
    schedule = state.get("schedule") or {}
    fired = schedule.get("fired") or {}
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
    if len(fired) >= len(events):
        last_saved = getattr(controller, "_schedule_last_saved", 0.0)
        if clock_now - last_saved >= 5.0:
            persist_clock(controller)
            controller._schedule_last_saved = clock_now
        return []
    due = [e for e in events if e["id"] not in fired and elapsed >= float(e["at_seconds"])]
    triggered = []
    run_id = state["id"]
    for event in due:
        op_key = f"scheduled_event:{event['id']}"
        current = controller.registry.read()
        if event["id"] in (current.get("schedule") or {}).get("fired", {}):
            continue
        op = current["operations"].get(op_key) or {}
        if not op.get("files_applied"):
            need_sync = False
            for file_spec in event.get("files", []):
                if _apply_file(controller, file_spec):
                    need_sync = True
            if need_sync and hasattr(controller.env, "sync_files"):
                controller.env.sync_files()
            with controller.registry.transaction() as data:
                data["operations"].setdefault(op_key, {"kind": "scheduled_event", "event_id": event["id"]})["files_applied"] = True
        if event.get("world_calls") and not op.get("world_applied"):
            staging = controller.registry.directory / STAGING_DIR
            for wc in event.get("world_calls", []):
                call_params = dict(wc.get("params") or {})
                if wc.get("staged_payload"):
                    payload_file = staging / PurePosixPath(wc["staged_payload"])
                    _check_under(payload_file, staging)
                    if not payload_file.is_file():
                        raise RegistryError(f"缺少已暂存的事件 world 载荷: {wc['staged_payload']}")
                    call_params["payload_path"] = str(payload_file)
                controller.dispatch_world(None, wc["op"], call_params, is_system=True)
            with controller.registry.transaction() as data:
                data["operations"].setdefault(op_key, {"kind": "scheduled_event", "event_id": event["id"]})["world_applied"] = True
        request_id = f"event-{run_id}-{event['id']}"
        detail = {"event_id": event["id"], "at_seconds": event["at_seconds"], "fired_at_elapsed": round(elapsed, 3),
                  "action": event["action"], "channel": event["channel"], "channel_id": event["channel_id"],
                  "files": [f["dst"] for f in event.get("files", [])],
                  "world_calls": [wc["op"] for wc in event.get("world_calls", [])]}
        if event["action"] == "task_create":
            task = controller.tasks.create(event["channel_id"], event["title"], event["instruction"], request_id=request_id)
            detail["task_id"] = task["id"]
            detail["thread_id"] = task["thread_id"]
        else:
            receipt = controller.client.post_message(event["channel_id"], event["body"], random_id=request_id)
            detail["message_id"] = receipt.get("id") or receipt.get("messageId")
            observer = getattr(controller, "observer", None)
            if observer and hasattr(observer, "scheduled_event_message"):
                observer.scheduled_event_message(event["channel_id"], event["body"], receipt, event_id=event["id"],
                                                 at_seconds=event["at_seconds"], elapsed_seconds=detail["fired_at_elapsed"])
        with controller.registry.transaction() as data:
            sched = data.setdefault("schedule", {"elapsed_seconds": 0.0, "fired": {}})
            sched["elapsed_seconds"] = round(elapsed, 3)
            sched.setdefault("fired", {})[event["id"]] = detail
            data["operations"].pop(op_key, None)
        if getattr(controller, "trace", None):
            controller.trace.append({"op": "scheduled_event_fired", **detail})
        observer = getattr(controller, "observer", None)
        if observer and hasattr(observer, "scheduled_event_fired"):
            observer.scheduled_event_fired(detail)
        if hasattr(controller, "_note"):
            controller._note(f"[定时事件 T+{int(elapsed)}s] {event['id']} 已触发 ({event['action']} → {event['channel']})")
        triggered.append(detail)
    last_saved = getattr(controller, "_schedule_last_saved", 0.0)
    if triggered or (clock_now - last_saved >= 5.0):
        persist_clock(controller)
        controller._schedule_last_saved = clock_now
    return triggered
