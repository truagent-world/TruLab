"""Declarative event validation and normalization."""
from __future__ import annotations

from pathlib import Path, PurePosixPath
import re
from typing import Any

from maslab.protocol.errors import RegistryError
from maslab.protocol.scenario_package import FORBIDDEN_NAMES
from maslab.protocol.task_machine import PHASES
from maslab.protocol.task_templates import expand_task, validate_task


EVENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ALLOWED_EVENT_KEYS = {"id", "trigger", "actions", "max_fires", "blocking", "cooldown_seconds"}
MAX_EVENTS = 256
DEFAULT_MESSAGE_MAX_BYTES = 32_000


def _safe_rel_path(value: Any, label: str, *, package_limits: bool = False) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value or ":" in value or len(value) > 1024:
        raise RegistryError(f"{label} 必须是相对 POSIX 路径")
    parts = value.split("/")
    if any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        raise RegistryError(f"{label} 不允许绝对路径、隐藏文件或路径穿越: {value}")
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value:
        raise RegistryError(f"{label} 路径不规范: {value}")
    if package_limits:
        if path.name.lower() in FORBIDDEN_NAMES:
            raise RegistryError(f"{label} 不允许使用凭据或运行态文件名: {value}")
    return path


def _parse_dst_scope(dst: PurePosixPath, *, channel_names: set[str], agent_names: set[str]) -> tuple[str, str | None, str]:
    parts = dst.parts
    bucket = parts[0]
    if bucket == "public":
        if len(parts) < 2:
            raise RegistryError(f"事件目标路径缺少文件名: {dst}")
        return ("public", None, PurePosixPath(*parts[1:]).as_posix())
    if bucket == "channels":
        if len(parts) < 3 or parts[1] not in channel_names:
            raise RegistryError(f"事件目标引用了未知 Channel: {dst}")
        return ("channel", parts[1], PurePosixPath(*parts[2:]).as_posix())
    if bucket == "sources":
        if len(parts) < 3 or parts[1] not in agent_names:
            raise RegistryError(f"事件目标引用了未知 Agent: {dst}")
        return ("source", parts[1], PurePosixPath(*parts[2:]).as_posix())
    raise RegistryError(f"事件目标必须在 public/、channels/ 或 sources/ 内: {dst}")


def _validate_trigger(
    eid: str,
    trigger: Any,
    *,
    channel_names: set[str],
    task_states: set[str] | None,
    has_world: bool,
) -> bool:
    if not isinstance(trigger, dict):
        raise RegistryError(f"Event {eid} 的 trigger 必须是对象")
    ttype = trigger.get("type")
    if ttype == "at":
        if set(trigger) - {"type", "seconds"}:
            raise RegistryError(f"Event {eid} 的 at trigger 包含未知字段")
        sec = trigger.get("seconds")
        if isinstance(sec, bool) or not isinstance(sec, (int, float)) or sec < 0:
            raise RegistryError(f"Event {eid} 的 trigger.seconds 必须是非负数字")
        return True
    if ttype == "task":
        if set(trigger) - {"type", "channel", "title_contains", "state", "phase", "count_gte"}:
            raise RegistryError(f"Event {eid} 的 task trigger 包含未知字段")
        if trigger.get("channel") is not None and trigger["channel"] not in channel_names:
            raise RegistryError(f"Event {eid} 的 task trigger 引用了未知 Channel")
        if trigger.get("title_contains") is not None and (not isinstance(trigger["title_contains"], str) or not trigger["title_contains"].strip()):
            raise RegistryError(f"Event {eid} 的 title_contains 必须是非空字符串")
        state_name = trigger.get("state")
        phase_name = trigger.get("phase")
        if state_name is None and phase_name is None:
            raise RegistryError(f"Event {eid} 的 task trigger 至少需要指定 state 或 phase")
        if state_name is not None:
            if not isinstance(state_name, str) or (task_states is not None and state_name not in task_states):
                raise RegistryError(f"Event {eid} 的 task trigger 引用了未知状态: {state_name!r}")
        if phase_name is not None and phase_name not in PHASES:
            raise RegistryError(f"Event {eid} 的 task trigger phase 不合法: {phase_name!r}")
        count_gte = trigger.get("count_gte", 1)
        if type(count_gte) is not int or count_gte < 1:
            raise RegistryError(f"Event {eid} 的 count_gte 必须是正整数")
        return False
    if ttype == "world":
        if set(trigger) - {"type", "op", "params"}:
            raise RegistryError(f"Event {eid} 的 world trigger 包含未知字段")
        if not has_world:
            raise RegistryError(f"Event {eid} 配置了 world trigger，但场景未声明 config.world")
        op_name = trigger.get("op")
        if not isinstance(op_name, str) or not op_name.strip():
            raise RegistryError(f"Event {eid} 的 world trigger 缺少有效 op")
        params = trigger.get("params", {})
        if not isinstance(params, dict):
            raise RegistryError(f"Event {eid} 的 world trigger params 必须是对象")
        return False
    raise RegistryError(f"Event {eid} 的 trigger.type 不支持: {ttype!r}")


def _validate_action(
    eid: str,
    idx: int,
    action: Any,
    template: Path,
    *,
    groups: set[str],
    channel_names: set[str],
    agent_names: set[str],
    has_world: bool,
    package_limits: bool,
    message_max_bytes: int,
    task_templates: dict,
) -> dict | None:
    if not isinstance(action, dict):
        raise RegistryError(f"Event {eid} actions[{idx}] 必须是对象")
    atype = action.get("type")
    if atype == "file_write":
        if set(action) - {"type", "src", "dst", "mode"}:
            raise RegistryError(f"Event {eid} actions[{idx}] file_write 包含未知字段")
        mode = action.get("mode", "copy")
        if mode not in {"copy", "append"}:
            raise RegistryError(f"Event {eid} actions[{idx}] mode 仅支持 copy 或 append")
        src = _safe_rel_path(action.get("src"), f"Event {eid} src", package_limits=package_limits)
        if src.parts[0] != "events" or len(src.parts) < 2:
            raise RegistryError(f"Event {eid} src 必须位于 events/ 目录内: {src}")
        source_file = template / src
        if source_file.is_symlink() or not source_file.is_file():
            raise RegistryError(f"Event {eid} 引用的载荷文件不存在: {src}")
        dst = _safe_rel_path(action.get("dst"), f"Event {eid} dst", package_limits=package_limits)
        _parse_dst_scope(dst, channel_names=channel_names, agent_names=agent_names)
        return
    if atype == "world_call":
        if set(action) - {"type", "op", "params", "payload_src"}:
            raise RegistryError(f"Event {eid} actions[{idx}] world_call 包含未知字段")
        if not has_world:
            raise RegistryError(f"Event {eid} 配置了 world_call，但场景未声明 config.world")
        op_name = action.get("op")
        if not isinstance(op_name, str) or not op_name.strip():
            raise RegistryError(f"Event {eid} actions[{idx}] world_call 缺少有效 op")
        params = action.get("params", {})
        if not isinstance(params, dict):
            raise RegistryError(f"Event {eid} actions[{idx}] world_call params 必须是对象")
        if action.get("payload_src") is not None:
            psrc = _safe_rel_path(action["payload_src"], f"Event {eid} payload_src", package_limits=package_limits)
            if psrc.parts[0] != "events" or len(psrc.parts) < 2:
                raise RegistryError(f"Event {eid} payload_src 必须位于 events/ 目录内: {psrc}")
            pfile = template / psrc
            if pfile.is_symlink() or not pfile.is_file():
                raise RegistryError(f"Event {eid} 引用的 world 载荷文件不存在: {psrc}")
        return
    if atype == "message_send":
        if set(action) - {"type", "channel", "body"}:
            raise RegistryError(f"Event {eid} actions[{idx}] message_send 包含未知字段")
        channel = action.get("channel")
        if not isinstance(channel, str) or channel not in channel_names:
            raise RegistryError(f"Event {eid} actions[{idx}] 引用了不存在的 Channel")
        body = action.get("body")
        if not isinstance(body, str) or not body.strip():
            raise RegistryError(f"Event {eid} actions[{idx}] message_send body 不能为空")
        if len(body.encode("utf-8")) > message_max_bytes:
            raise RegistryError(f"Event {eid} actions[{idx}] body 超过 {message_max_bytes} 字节")
        return
    if atype == "task_create":
        spec = {key: value for key, value in action.items() if key != "type"}
        task = expand_task(spec, task_templates)
        validate_task(task, groups=groups, channel_names=channel_names, agent_names=agent_names,
                      package_limits=package_limits)
        return {"type": "task_create", **task}
    raise RegistryError(f"Event {eid} actions[{idx}] 不支持的动作类型: {atype!r}")


def validate_events(
    events: Any,
    template: Path,
    *,
    groups: set[str],
    channel_names: set[str],
    agent_names: set[str],
    task_states: set[str] | None = None,
    package_limits: bool = True,
    has_world: bool = False,
    message_max_bytes: int = DEFAULT_MESSAGE_MAX_BYTES,
    task_templates: dict | None = None,
) -> list[dict]:
    if not isinstance(events, list):
        raise RegistryError("events 必须是列表")
    if package_limits and len(events) > MAX_EVENTS:
        raise RegistryError(f"场景事件规则数量超过上限 ({MAX_EVENTS})")
    seen_ids: set[str] = set()
    normalized = []
    for event in events:
        if not isinstance(event, dict) or set(event) - ALLOWED_EVENT_KEYS:
            raise RegistryError("Event 字段不合法")
        eid = event.get("id")
        if not isinstance(eid, str) or not EVENT_ID_RE.fullmatch(eid):
            raise RegistryError("Event id 必须为 1–64 位字母、数字、下划线或短横线")
        if eid in seen_ids:
            raise RegistryError(f"Event id 重复: {eid}")
        seen_ids.add(eid)
        default_blocking = _validate_trigger(
            eid,
            event.get("trigger"),
            channel_names=channel_names,
            task_states=task_states,
            has_world=has_world,
        )
        ttype = event["trigger"]["type"]
        max_fires = event.get("max_fires", 1)
        if max_fires is not None and (type(max_fires) is not int or max_fires < 1):
            raise RegistryError(f"Event {eid} 的 max_fires 必须是正整数或 null")
        if ttype == "at" and max_fires != 1:
            raise RegistryError(f"Event {eid} 使用 at 触发器时 max_fires 必须为 1")
        cooldown = event.get("cooldown_seconds", 0.0)
        if isinstance(cooldown, bool) or not isinstance(cooldown, (int, float)) or cooldown < 0:
            raise RegistryError(f"Event {eid} 的 cooldown_seconds 必须是非负数字")
        if "blocking" in event and not isinstance(event["blocking"], bool):
            raise RegistryError(f"Event {eid} 的 blocking 必须是布尔值")
        _ = default_blocking
        actions = event.get("actions")
        if not isinstance(actions, list) or not actions:
            raise RegistryError(f"Event {eid} 的 actions 必须是非空列表")
        normalized_actions = []
        for idx, action in enumerate(actions):
            resolved = _validate_action(
                eid,
                idx,
                action,
                template,
                groups=groups,
                channel_names=channel_names,
                agent_names=agent_names,
                has_world=has_world,
                package_limits=package_limits,
                message_max_bytes=message_max_bytes,
                task_templates=task_templates or {},
            )
            normalized_actions.append(resolved if resolved is not None else action)
        normalized.append({**event, "actions": normalized_actions})
    return normalized
