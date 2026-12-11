from __future__ import annotations

"""Control-plane events: at / world / task triggers and system actions."""

import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import time
from typing import Any

from maslab.protocol.agents import FORBIDDEN_NAMES
from maslab.protocol.errors import RegistryError
from maslab.protocol.task_machine import PHASES
from maslab.protocol.task_templates import expand_task, validate_task


EVENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ALLOWED_EVENT_KEYS = {"id", "trigger", "actions", "max_fires", "blocking", "cooldown_seconds"}
MAX_EVENTS = 256
STAGING_DIR = ".events"
PAYLOAD_FORMATS = ("jsonl", "json", "text")
_TASK_FILTERS = ("template", "tag", "state", "phase")


def _safe_rel_path(value: Any, label: str, *, package_limits: bool = False) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value or ":" in value or len(value) > 1024:
        raise RegistryError(f"{label} 必须是相对 POSIX 路径")
    parts = value.split("/")
    if any(part in ("", ".", "..") or part.startswith(".") for part in parts):
        raise RegistryError(f"{label} 不允许绝对路径、隐藏文件或路径穿越: {value}")
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value:
        raise RegistryError(f"{label} 路径不规范: {value}")
    if package_limits and path.name.lower() in FORBIDDEN_NAMES:
        raise RegistryError(f"{label} 不允许使用凭据或运行态文件名: {value}")
    return path


def _check_under(path: Path, root: Path) -> None:
    resolved_root = root.resolve()
    abs_root = root.absolute()
    abs_path = path.absolute()
    if not path.resolve().is_relative_to(resolved_root):
        raise RegistryError("事件文件路径越出授权目录")
    for part in [abs_path, *abs_path.parents]:
        if part == abs_root or part == resolved_root:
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


def _default_payload_format(path: str) -> str:
    lower = path.lower()
    if lower.endswith(".jsonl"):
        return "jsonl"
    if lower.endswith(".json"):
        return "json"
    return "text"


def _validate_trigger(
    eid: str,
    trigger: Any,
    *,
    task_states: set | None,
    has_world: bool,
) -> bool:
    if not isinstance(trigger, dict):
        raise RegistryError(f"Event {eid} 的 trigger 必须是对象")
    ttype = trigger.get("type")
    if ttype == "file":
        raise RegistryError(f"Event {eid} 不再支持 file 触发器")
    if ttype == "observer":
        raise RegistryError(f"Event {eid} 不再支持 observer 触发器")
    if ttype == "at":
        if set(trigger) - {"type", "seconds"}:
            raise RegistryError(f"Event {eid} 的 at trigger 包含未知字段")
        sec = trigger.get("seconds")
        if isinstance(sec, bool) or not isinstance(sec, (int, float)) or sec < 0:
            raise RegistryError(f"Event {eid} 的 trigger.seconds 必须是非负数字")
        return True
    if ttype == "task":
        if "title_contains" in trigger:
            raise RegistryError(f"Event {eid} 的 task trigger 不再支持 title_contains")
        if "channel" in trigger or "channel_id" in trigger:
            raise RegistryError(f"Event {eid} 的 task trigger 不再支持 channel 过滤")
        unknown = set(trigger) - {"type", "template", "tag", "state", "phase", "count_gte"}
        if unknown:
            raise RegistryError(f"Event {eid} 的 task trigger 包含未知字段: {sorted(unknown)}")
        state_name = trigger.get("state")
        phase_name = trigger.get("phase")
        if state_name is None and phase_name is None:
            raise RegistryError(f"Event {eid} 的 task trigger 至少需要指定 state 或 phase")
        if "template" in trigger and (not isinstance(trigger["template"], str) or not trigger["template"].strip()):
            raise RegistryError(f"Event {eid} 的 task trigger template 不合法")
        if "tag" in trigger and (not isinstance(trigger["tag"], str) or not trigger["tag"].strip()):
            raise RegistryError(f"Event {eid} 的 task trigger tag 不合法")
        if state_name is not None:
            if not isinstance(state_name, str) or not state_name or (task_states is not None and state_name not in task_states):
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


def _validate_task_transition(eid: str, idx: int, action: dict) -> dict:
    if set(action) - {"type", "task_id", "match", "transition", "note"}:
        raise RegistryError(f"Event {eid} actions[{idx}] task_transition 包含未知字段")
    transition = action.get("transition")
    if not isinstance(transition, str) or not transition.strip():
        raise RegistryError(f"Event {eid} actions[{idx}] task_transition 缺少 transition")
    task_id = action.get("task_id")
    match = action.get("match")
    if task_id is None and match is None:
        raise RegistryError(f"Event {eid} actions[{idx}] task_transition 需要 task_id 或 match")
    normalized: dict[str, Any] = {"type": "task_transition", "transition": transition.strip()}
    if task_id is not None:
        if not isinstance(task_id, str) or not task_id.strip():
            raise RegistryError(f"Event {eid} actions[{idx}] task_id 不合法")
        normalized["task_id"] = task_id
    if match is not None:
        if not isinstance(match, dict) or not match:
            raise RegistryError(f"Event {eid} actions[{idx}] match 必须是非空对象")
        unknown = set(match) - set(_TASK_FILTERS)
        if unknown:
            raise RegistryError(f"Event {eid} actions[{idx}] match 包含未知字段: {sorted(unknown)}")
        if not any(key in match for key in _TASK_FILTERS):
            raise RegistryError(f"Event {eid} actions[{idx}] match 至少需要一个过滤条件")
        cleaned = {}
        for key in _TASK_FILTERS:
            if key not in match:
                continue
            value = match[key]
            if key == "phase":
                if value not in PHASES:
                    raise RegistryError(f"Event {eid} actions[{idx}] match.phase 不合法")
            elif not isinstance(value, str) or not value.strip():
                raise RegistryError(f"Event {eid} actions[{idx}] match.{key} 不合法")
            cleaned[key] = value
        normalized["match"] = cleaned
    if "note" in action:
        note = action["note"]
        if not isinstance(note, str):
            raise RegistryError(f"Event {eid} actions[{idx}] note 必须是字符串")
        normalized["note"] = note
    return normalized


def _validate_action(
    eid: str,
    idx: int,
    action: Any,
    template: Path,
    *,
    groups: set,
    channel_names: set,
    agent_names: set,
    has_world: bool,
    package_limits: bool,
    message_max_bytes: int,
    task_templates: dict,
) -> dict:
    if not isinstance(action, dict):
        raise RegistryError(f"Event {eid} actions[{idx}] 必须是对象")
    atype = action.get("type")
    if atype == "file_write":
        raise RegistryError(f"Event {eid} actions[{idx}] 不再支持 file_write")
    if atype == "world_call":
        if set(action) - {"type", "op", "params", "payload_src", "payload_param", "payload_format"}:
            raise RegistryError(f"Event {eid} actions[{idx}] world_call 包含未知字段")
        if not has_world:
            raise RegistryError(f"Event {eid} 配置了 world_call，但场景未声明 config.world")
        op_name = action.get("op")
        if not isinstance(op_name, str) or not op_name.strip():
            raise RegistryError(f"Event {eid} actions[{idx}] world_call 缺少有效 op")
        params = action.get("params", {})
        if not isinstance(params, dict):
            raise RegistryError(f"Event {eid} actions[{idx}] world_call params 必须是对象")
        normalized: dict[str, Any] = {"type": "world_call", "op": op_name.strip(), "params": dict(params)}
        if action.get("payload_src") is not None:
            payload_param = action.get("payload_param")
            if not isinstance(payload_param, str) or not payload_param.strip():
                raise RegistryError(f"Event {eid} actions[{idx}] world_call 设置 payload_src 时必须提供 payload_param")
            psrc = _safe_rel_path(action["payload_src"], f"Event {eid} payload_src", package_limits=package_limits)
            if not psrc.parts or psrc.parts[0] != "events" or len(psrc.parts) < 2:
                raise RegistryError(f"Event {eid} payload_src 必须位于 events/ 目录内: {psrc}")
            pfile = template / psrc
            if pfile.is_symlink() or not pfile.is_file():
                raise RegistryError(f"Event {eid} 引用的 world 载荷文件不存在: {psrc}")
            fmt = action.get("payload_format")
            if fmt is None:
                fmt = _default_payload_format(psrc.as_posix())
            elif fmt not in PAYLOAD_FORMATS:
                raise RegistryError(f"Event {eid} actions[{idx}] payload_format 仅支持 jsonl、json、text")
            normalized["payload_src"] = psrc.as_posix()
            normalized["payload_param"] = payload_param
            normalized["payload_format"] = fmt
        elif "payload_param" in action or "payload_format" in action:
            raise RegistryError(f"Event {eid} actions[{idx}] payload_param 仅能与 payload_src 一起使用")
        return normalized
    if atype in ("agent_wake", "agent_suspend"):
        agent = action.get("agent")
        if set(action) != {"type", "agent"} or not isinstance(agent, str) or agent not in agent_names:
            raise RegistryError(f"Event {eid} actions[{idx}] {atype} 需要一个已声明的具体 Agent 名称")
        return {"type": atype, "agent": agent}
    if atype == "task_create":
        spec = {key: value for key, value in action.items() if key != "type"}
        task = expand_task(spec, task_templates)
        validate_task(
            task,
            groups=groups,
            agent_names=agent_names,
            package_limits=package_limits,
            apply_defaults=True,
        )
        created = {"type": "task_create"}
        created.update(task)
        return created
    if atype == "task_transition":
        return _validate_task_transition(eid, idx, action)
    if atype == "channel_send":
        if set(action) - {"type", "channel", "body"}:
            raise RegistryError(f"Event {eid} actions[{idx}] channel_send 包含未知字段")
        channel = action.get("channel")
        body = action.get("body")
        if not isinstance(channel, str) or not channel.strip():
            raise RegistryError(f"Event {eid} actions[{idx}] channel_send 缺少 channel")
        if channel.startswith("task:"):
            ref = channel[len("task:"):]
            if not ref or ref.strip() != ref or "/" in ref:
                raise RegistryError(f"Event {eid} actions[{idx}] task 频道引用不合法")
        elif channel not in channel_names:
            raise RegistryError(f"Event {eid} actions[{idx}] 引用了不存在的协作 Channel")
        if not isinstance(body, str) or not body.strip():
            raise RegistryError(f"Event {eid} actions[{idx}] channel_send body 不能为空")
        if len(body.encode("utf-8")) > message_max_bytes:
            raise RegistryError(f"Event {eid} actions[{idx}] body 超过 {message_max_bytes} 字节")
        return {"type": "channel_send", "channel": channel, "body": body}
    raise RegistryError(f"Event {eid} actions[{idx}] 不支持的动作类型: {atype!r}")


def validate_events(
    events: Any,
    template: Path,
    *,
    groups: set,
    channel_names: set,
    agent_names: set,
    task_states: set | None = None,
    package_limits: bool = True,
    has_world: bool = False,
    message_max_bytes: int = 32_000,
    task_templates: dict | None = None,
) -> list:
    if not isinstance(events, list):
        raise RegistryError("events 必须是列表")
    if package_limits and len(events) > MAX_EVENTS:
        raise RegistryError(f"场景事件规则数量超过上限 ({MAX_EVENTS})")
    seen_ids: set = set()
    normalized = []
    templates = task_templates or {}
    for event in events:
        if not isinstance(event, dict) or set(event) - ALLOWED_EVENT_KEYS:
            raise RegistryError("Event 字段不合法")
        eid = event.get("id")
        if not isinstance(eid, str) or not EVENT_ID_RE.fullmatch(eid):
            raise RegistryError("Event id 必须为 1–64 位字母、数字、下划线或短横线")
        if eid in seen_ids:
            raise RegistryError(f"Event id 重复: {eid}")
        seen_ids.add(eid)
        _validate_trigger(
            eid,
            event.get("trigger"),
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
        actions = event.get("actions")
        if not isinstance(actions, list) or not actions:
            raise RegistryError(f"Event {eid} 的 actions 必须是非空列表")
        normalized_actions = []
        for idx, action in enumerate(actions):
            normalized_actions.append(
                _validate_action(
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
                    task_templates=templates,
                )
            )
        stored = dict(event)
        stored["actions"] = normalized_actions
        if ttype == "task":
            trigger = dict(event["trigger"])
            trigger["count_gte"] = int(trigger.get("count_gte", 1))
            stored["trigger"] = trigger
        normalized.append(stored)
    return normalized


def stage_events(
    template: Path,
    run_root: Path,
    events: list,
    *,
    channels: dict,
    agents: dict,
) -> list:
    if agents is not None and not isinstance(agents, dict):
        raise RegistryError("stage_events agents 必须是对象")
    if channels is not None and not isinstance(channels, dict):
        raise RegistryError("stage_events channels 必须是对象")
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
        trigger = dict(event["trigger"])
        ttype = trigger["type"]
        if ttype in ("file", "observer"):
            raise RegistryError(f"Event {event['id']} 不再支持 {ttype} 触发器")
        if ttype == "task":
            trigger.pop("channel", None)
            trigger.pop("channel_id", None)
            trigger["count_gte"] = int(trigger.get("count_gte", 1))
        blocking = bool(event.get("blocking", ttype == "at"))
        staged_actions = []
        for action in event["actions"]:
            atype = action["type"]
            if atype == "file_write":
                raise RegistryError(f"Event {event['id']} 不再支持 file_write")
            if atype == "world_call":
                staged_payload = None
                if action.get("payload_src"):
                    staged_payload = _stage_payload_file(
                        template,
                        staging,
                        PurePosixPath(action["payload_src"]),
                        "world 载荷",
                    )
                staged = {
                    "type": "world_call",
                    "op": action["op"].strip(),
                    "params": dict(action.get("params") or {}),
                    "staged_payload": staged_payload,
                    "payload_param": action.get("payload_param"),
                    "payload_format": action.get("payload_format"),
                }
                if staged_payload and not staged["payload_format"]:
                    staged["payload_format"] = _default_payload_format(action["payload_src"])
                staged_actions.append(staged)
            elif atype in ("agent_wake", "agent_suspend"):
                staged_actions.append({**action, "agent_id": agents[action["agent"]]})
            elif atype == "task_create":
                item = {"type": "task_create", "title": action["title"], "instruction": action["instruction"]}
                for key in ("assignee", "eligible", "template", "tags"):
                    if key in action and action[key] is not None:
                        item[key] = list(action[key]) if key in ("eligible", "tags") and isinstance(action[key], list) else action[key]
                staged_actions.append(item)
            elif atype == "task_transition":
                staged_actions.append(dict(action))
            elif atype == "channel_send":
                item = {"type": "channel_send", "channel": action["channel"], "body": action["body"]}
                if not action["channel"].startswith("task:"):
                    if action["channel"] not in channels:
                        raise RegistryError(f"Event {event['id']} 引用了未知协作 Channel: {action['channel']}")
                    item["channel_id"] = channels[action["channel"]]
                staged_actions.append(item)
            else:
                raise RegistryError(f"Event {event['id']} 不支持的动作类型: {atype!r}")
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


def _open_regular_under_run(path: Path, run_root: Path):
    """Open a regular file inside `run_root` without following any symlinks."""
    resolved_root = run_root.resolve()
    abs_root = run_root.absolute()
    abs_target = path.absolute()
    if abs_target.is_relative_to(resolved_root):
        rel_parts = abs_target.relative_to(resolved_root).parts
        open_root = resolved_root
    elif abs_target.is_relative_to(abs_root):
        rel_parts = abs_target.relative_to(abs_root).parts
        open_root = resolved_root
    else:
        return "unsafe", None
    if not rel_parts:
        return "unsafe", None
    dir_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_DIRECTORY", 0)
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        parent = os.open(open_root, dir_flags)
    except (FileNotFoundError, NotADirectoryError):
        return "missing", None
    except OSError:
        return "unsafe", None
    try:
        for part in rel_parts[:-1]:
            child = os.open(part, dir_flags, dir_fd=parent)
            os.close(parent)
            parent = child
        fd = os.open(rel_parts[-1], file_flags, dir_fd=parent)
        return "ok", fd
    except (FileNotFoundError, NotADirectoryError):
        return "missing", None
    except OSError:
        return "unsafe", None
    finally:
        os.close(parent)


def _read_regular_bytes_under(path: Path, root: Path) -> tuple:
    status, fd = _open_regular_under_run(path, root)
    if status != "ok" or fd is None:
        return status, b""
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return "unsafe", b""
        with os.fdopen(fd, "rb", closefd=False) as reader:
            data = reader.read()
        return "ok", data
    finally:
        os.close(fd)


def _read_staged_payload(controller, staged_rel: str) -> bytes:
    directory = Path(controller.registry.directory)
    staging = directory / STAGING_DIR
    if staging.is_symlink():
        raise RegistryError("事件暂存目录不能是符号链接")
    rel = PurePosixPath(staged_rel)
    if rel.is_absolute() or ".." in rel.parts or not staged_rel:
        raise RegistryError("事件载荷路径不合法")
    target = staging / rel
    status, data = _read_regular_bytes_under(target, staging)
    if status != "ok":
        raise RegistryError(f"缺少已暂存的事件 world 载荷: {staged_rel}")
    return data


def _parse_payload(data: bytes, fmt: str):
    if fmt not in PAYLOAD_FORMATS:
        raise RegistryError(f"不支持的 payload_format: {fmt}")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise RegistryError("事件载荷必须是 UTF-8 文本") from None
    if fmt == "text":
        return text
    try:
        if fmt == "json":
            return json.loads(text)
        rows = []
        for line in text.splitlines():
            if not line.strip():
                continue
            rows.append(json.loads(line))
        return rows
    except json.JSONDecodeError:
        raise RegistryError("事件载荷无法按 %s 解析" % fmt) from None


def _agent_id_by_name(state: dict, name: str) -> str:
    for aid, agent in (state.get("agents") or {}).items():
        if isinstance(agent, dict) and agent.get("name") == name:
            return aid
    raise RegistryError(f"事件任务负责人不存在: {name}")


def _task_matches(task: dict, filt: dict | None) -> bool:
    if not filt:
        return True
    if "template" in filt and task.get("template") != filt["template"]:
        return False
    if "tag" in filt and filt["tag"] not in (task.get("tags") or []):
        return False
    if "state" in filt and task.get("status") != filt["state"]:
        return False
    if "phase" in filt and task.get("phase") != filt["phase"]:
        return False
    return True


def _exec_world_call(controller, event: dict, fire_no: int, step_idx: int, action: dict) -> dict:
    del event, fire_no, step_idx
    params = dict(action.get("params") or {})
    staged = action.get("staged_payload")
    if staged:
        param = action.get("payload_param")
        if not isinstance(param, str) or not param:
            raise RegistryError("world_call payload_src 需要 payload_param")
        fmt = action.get("payload_format") or _default_payload_format(str(staged))
        params[param] = _parse_payload(_read_staged_payload(controller, staged), fmt)
    elif action.get("payload_src"):
        raise RegistryError("world_call 载荷尚未暂存")
    controller.dispatch_world(None, action["op"], params, is_system=True)
    return {"type": "world_call", "op": action["op"]}


def _exec_task_create(controller, event: dict, fire_no: int, step_idx: int, action: dict) -> dict:
    state = controller.registry.read()
    run_id = state.get("id") or Path(controller.registry.directory).name
    request_id = f"event-{run_id}-{event['id']}-{fire_no}-{step_idx}"
    assignee_agent_id = None
    eligible = action.get("eligible")
    if action.get("assignee"):
        assignee_agent_id = _agent_id_by_name(state, action["assignee"])
        eligible = None
    task = controller.tasks.create(
        action["title"],
        action["instruction"],
        request_id=request_id,
        assignee_agent_id=assignee_agent_id,
        eligible=list(eligible) if eligible else None,
        template=action.get("template"),
        tags=tuple(action.get("tags") or ()),
    )
    return {"type": "task_create", "task_id": task["id"], "phase": task["phase"], "channel_id": task["channel_id"]}


def _exec_task_transition(controller, event: dict, fire_no: int, step_idx: int, action: dict) -> dict:
    del event, fire_no, step_idx
    state = controller.registry.read()
    tasks = [item for item in (state.get("tasks") or {}).values() if isinstance(item, dict)]
    tasks.sort(key=lambda item: item.get("id") or "")
    task_id = action.get("task_id")
    match = action.get("match")
    if task_id:
        chosen = [item for item in tasks if item.get("id") == task_id]
        if not chosen:
            raise RegistryError(f"没有这个 Task: {task_id}")
    else:
        chosen = [item for item in tasks if _task_matches(item, match)]
    transitioned = []
    for task in chosen:
        updated = controller.tasks.transition(
            task["id"],
            None,
            action["transition"],
            note=action.get("note"),
            is_system=True,
        )
        transitioned.append(updated["id"])
    return {"type": "task_transition", "task_ids": transitioned}


def _exec_channel_send(controller, event: dict, fire_no: int, step_idx: int, action: dict) -> dict:
    state = controller.registry.read()
    run_id = state.get("id") or Path(controller.registry.directory).name
    channel_name = action["channel"]
    if channel_name.startswith("task:"):
        task_id = channel_name[len("task:"):]
        task = (state.get("tasks") or {}).get(task_id)
        if not isinstance(task, dict) or not task.get("channel_id"):
            raise RegistryError(f"Task Channel 尚未激活: {task_id}")
        channel_id = task["channel_id"]
    else:
        channel_id = action.get("channel_id")
        if not channel_id:
            for cid, info in (state.get("channels") or {}).items():
                if isinstance(info, dict) and info.get("name") == channel_name and info.get("task_id") in (None, ""):
                    channel_id = cid
                    break
        if not channel_id:
            raise RegistryError(f"协作 Channel 不存在: {channel_name}")
    random_id = f"event-{run_id}-{event['id']}-{fire_no}-{step_idx}"
    receipt = controller.client.post_message(channel_id, action["body"], random_id=random_id)
    observer = getattr(controller, "observer", None)
    if observer and hasattr(observer, "event_message"):
        observer.event_message(
            channel_id,
            action["body"],
            receipt,
            event_id=event["id"],
            fire_no=fire_no,
            elapsed_seconds=round(float(getattr(controller, "_schedule_elapsed", 0.0) or 0.0), 3),
        )
    return {
        "type": "channel_send",
        "channel_id": channel_id,
        "message_id": receipt.get("id") or receipt.get("messageId"),
    }


def _exec_agent_enabled(controller, event: dict, fire_no: int, step_idx: int, action: dict) -> dict:
    controller.set_agent_enabled(action["agent_id"], action["type"] == "agent_wake")
    return {"type": action["type"], "agent_id": action["agent_id"]}


ACTION_EXECUTORS = {
    "agent_wake": _exec_agent_enabled,
    "agent_suspend": _exec_agent_enabled,
    "world_call": _exec_world_call,
    "task_create": _exec_task_create,
    "task_transition": _exec_task_transition,
    "channel_send": _exec_channel_send,
}


def _eval_at_trigger(_controller, _state: dict, event: dict, elapsed: float) -> bool:
    return elapsed >= float(event["trigger"]["seconds"])


def _eval_task_trigger(_controller, state: dict, event: dict, _elapsed: float) -> bool:
    trig = event["trigger"]
    if "channel" in trig or "channel_id" in trig:
        raise RegistryError("task 触发器不再支持 channel 过滤")
    count_gte = int(trig.get("count_gte", 1))
    matched = 0
    for task in (state.get("tasks") or {}).values():
        if not isinstance(task, dict):
            continue
        if not _task_matches(
            task,
            {
                key: trig[key]
                for key in _TASK_FILTERS
                if key in trig and trig[key] is not None
            },
        ):
            continue
        matched += 1
    return matched >= count_gte


def _eval_world_trigger(controller, _state: dict, event: dict, _elapsed: float) -> bool:
    trig = event["trigger"]
    return bool(controller.check_world(trig["op"], dict(trig.get("params") or {})))


TRIGGER_EVALUATORS = {
    "at": _eval_at_trigger,
    "world": _eval_world_trigger,
    "task": _eval_task_trigger,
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
    return all(controller.runtime_ready(aid) for aid, agent in agents.items() if agent.get("enabled", True))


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


def _trigger_desc(trig: dict) -> str:
    ttype = trig.get("type")
    if ttype == "at":
        return f"T+{float(trig['seconds']):.0f}s"
    if ttype == "task":
        bits = []
        for key in ("template", "tag", "state", "phase"):
            if trig.get(key):
                bits.append(f"{key}={trig[key]}")
        if trig.get("count_gte"):
            bits.append(f"count_gte={trig['count_gte']}")
        return "task(" + ",".join(bits) + ")"
    if ttype == "world":
        return f"world({trig.get('op')})"
    return str(ttype)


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
        trig_desc = _trigger_desc(event["trigger"])
        if count:
            at_t = rec.get("last_fired_at_elapsed")
            tag = f"fired x{count} @T+{at_t:.1f}s" if at_t is not None else f"fired x{count}"
        else:
            tag = "pending"
        actions_desc = "+".join(item["type"] for item in event["actions"])
        lines.append(f"- [{tag}] {trig_desc}  {event['id']}  [{actions_desc}]")
    return "\n".join(lines)


def tick_events(controller, *, now: float | None = None) -> list:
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
    triggered = []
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
        evaluator = TRIGGER_EVALUATORS.get(event["trigger"]["type"])
        if evaluator is None:
            raise RegistryError(f"不支持的事件触发器: {event['trigger'].get('type')!r}")
        if not evaluator(controller, current, event, elapsed):
            continue
        fire_no = count + 1
        op_key = f"event:{eid}:{fire_no}"
        op = (current.get("operations") or {}).get(op_key) or {}
        completed_steps = int(op.get("completed_steps", 0))
        step_results = list(op.get("results") or [])
        for step_idx, action in enumerate(event["actions"]):
            if step_idx < completed_steps:
                continue
            executor = ACTION_EXECUTORS.get(action["type"])
            if executor is None:
                raise RegistryError(f"不支持的事件动作: {action.get('type')!r}")
            res = executor(controller, event, fire_no, step_idx, action)
            step_results.append(res)
            with controller.registry.transaction() as data:
                entry = data.setdefault("operations", {}).setdefault(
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
            actions_summary = "+".join(item["type"] for item in step_results)
            controller._note(f"[事件 T+{int(elapsed)}s] {eid} (#{fire_no}, {event['trigger']['type']} → {actions_summary})")
        triggered.append(detail)
    last_saved = getattr(controller, "_schedule_last_saved", 0.0)
    if triggered or (clock_now - last_saved >= 5.0):
        persist_clock(controller)
        controller._schedule_last_saved = clock_now
    return triggered
