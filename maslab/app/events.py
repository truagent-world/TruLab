"""Unified Trigger x Action[] event engine with active-clock and idempotent checkpoints."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import threading
import time
from typing import Any
from uuid import uuid4

from maslab.protocol.errors import RegistryError
from maslab.protocol.task_machine import PHASES
from maslab.protocol.task_templates import expand_task, validate_task


EVENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ALLOWED_EVENT_KEYS = {"id", "trigger", "actions", "max_fires", "blocking", "cooldown_seconds"}
MAX_EVENTS = 256
STAGING_DIR = ".events"
FILE_TRIGGER_MAX_BYTES = 1024 * 1024
REGEX_FLAGS = {
    "ignorecase": re.IGNORECASE,
    "multiline": re.MULTILINE,
    "dotall": re.DOTALL,
}
ALLOWED_FILE_TRIGGER_KEYS = {
    "type",
    "path",
    "exists",
    "contains",
    "regex",
    "regex_flags",
    "min_bytes",
    "count_gte",
}
ALLOWED_OBSERVER_TRIGGER_KEYS = {"type", "script", "op", "params"}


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
        from maslab.app.scenario_package import FORBIDDEN_NAMES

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


def _validate_trigger(
    eid: str,
    trigger: Any,
    *,
    template: Path,
    channel_names: set[str],
    agent_names: set[str],
    task_states: set[str] | None,
    has_world: bool,
    package_limits: bool,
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
    if ttype == "file":
        if set(trigger) - ALLOWED_FILE_TRIGGER_KEYS:
            raise RegistryError(f"Event {eid} 的 file trigger 包含未知字段")
        path = _safe_rel_path(trigger.get("path"), f"Event {eid} file trigger path", package_limits=package_limits)
        _parse_dst_scope(path, channel_names=channel_names, agent_names=agent_names)
        if "exists" in trigger and not isinstance(trigger["exists"], bool):
            raise RegistryError(f"Event {eid} 的 file trigger exists 必须是布尔值")
        if "contains" in trigger:
            contains = trigger["contains"]
            if not isinstance(contains, str) or not contains:
                raise RegistryError(f"Event {eid} 的 file trigger contains 必须是非空字符串")
            if len(contains.encode("utf-8")) > 4096:
                raise RegistryError(f"Event {eid} 的 file trigger contains 不能超过 4096 字节")
        if "regex" in trigger:
            pattern = trigger["regex"]
            if not isinstance(pattern, str) or not pattern:
                raise RegistryError(f"Event {eid} 的 file trigger regex 必须是非空字符串")
            if len(pattern) > 1024:
                raise RegistryError(f"Event {eid} 的 file trigger regex 长度不能超过 1024")
        if "regex_flags" in trigger:
            if "regex" not in trigger:
                raise RegistryError(f"Event {eid} 的 file trigger regex_flags 必须与 regex 同时使用")
            raw_flags = trigger["regex_flags"]
            if not isinstance(raw_flags, list):
                raise RegistryError(f"Event {eid} 的 file trigger regex_flags 必须是列表")
            seen_flags: set[str] = set()
            flags = 0
            for flag in raw_flags:
                if not isinstance(flag, str) or flag not in REGEX_FLAGS:
                    raise RegistryError(f"Event {eid} 的 file trigger regex_flags 不支持: {flag!r}")
                if flag in seen_flags:
                    raise RegistryError(f"Event {eid} 的 file trigger regex_flags 存在重复: {flag!r}")
                seen_flags.add(flag)
                flags |= REGEX_FLAGS[flag]
        else:
            flags = 0
        if "regex" in trigger:
            try:
                re.compile(trigger["regex"], flags)
            except re.error as exc:
                raise RegistryError(f"Event {eid} 的 file trigger regex 无效: {exc}") from exc
        if "min_bytes" in trigger:
            min_bytes = trigger["min_bytes"]
            if type(min_bytes) is not int or min_bytes < 0:
                raise RegistryError(f"Event {eid} 的 file trigger min_bytes 必须是非负整数")
        if "count_gte" in trigger:
            if "contains" not in trigger and "regex" not in trigger:
                raise RegistryError(f"Event {eid} 的 file trigger count_gte 必须配合 contains 或 regex 使用")
            count_gte = trigger["count_gte"]
            if type(count_gte) is not int or count_gte < 1:
                raise RegistryError(f"Event {eid} 的 file trigger count_gte 必须是正整数")
        if trigger.get("exists") is False and (set(trigger) & {"contains", "regex", "min_bytes", "count_gte"}):
            raise RegistryError(f"Event {eid} 的 file trigger exists=false 不能与内容或大小条件同用")
        return False
    if ttype == "observer":
        if set(trigger) - ALLOWED_OBSERVER_TRIGGER_KEYS:
            raise RegistryError(f"Event {eid} 的 observer trigger 包含未知字段")
        script = _safe_rel_path(trigger.get("script"), f"Event {eid} observer script", package_limits=package_limits)
        if script.parts[0] != "events" or len(script.parts) < 2 or script.suffix != ".py":
            raise RegistryError(f"Event {eid} observer script 必须是 events/ 目录内的 .py 文件: {script}")
        script_file = template / script
        if script_file.is_symlink():
            raise RegistryError(f"Event {eid} observer script 不允许符号链接: {script}")
        _check_under(script_file, template / "events")
        if not script_file.is_file():
            raise RegistryError(f"Event {eid} 引用的 observer script 不存在: {script}")
        op_name = trigger.get("op")
        if not isinstance(op_name, str) or not op_name.strip():
            raise RegistryError(f"Event {eid} 的 observer trigger 缺少有效 op")
        params = trigger.get("params", {})
        if not isinstance(params, dict):
            raise RegistryError(f"Event {eid} 的 observer trigger params 必须是对象")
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
    message_max_bytes: int = 32_000,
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
            template=template,
            channel_names=channel_names,
            agent_names=agent_names,
            task_states=task_states,
            has_world=has_world,
            package_limits=package_limits,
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
        elif ttype == "file":
            path_rel = PurePosixPath(trigger["path"])
            scope, target_name, rel = _parse_dst_scope(
                path_rel, channel_names=set(channels), agent_names=set(agents)
            )
            target_id = None if scope == "public" else channels[target_name] if scope == "channel" else agents[target_name]
            trigger.update(
                scope=scope,
                target_id=target_id,
                target_name=target_name,
                rel=rel,
                path=path_rel.as_posix(),
            )
            if not any(k in trigger for k in ("exists", "contains", "regex", "min_bytes")):
                trigger["exists"] = True
        elif ttype == "observer":
            staged_script = _stage_payload_file(
                template, staging, PurePosixPath(trigger["script"]), "观测器脚本"
            )
            trigger = {
                "type": "observer",
                "script": trigger["script"],
                "staged_script": staged_script,
                "op": trigger["op"].strip(),
                "params": dict(trigger.get("params") or {}),
            }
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


def _resolve_target_path(controller, file_spec: dict, *, create_source: bool = True) -> tuple[Path, bool]:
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
        if create_source and not base.is_dir():
            base = controller.env.prepare_sources(file_spec["target_id"])
        personal = True
    else:
        raise RegistryError(f"未知事件目标作用域: {scope}")
    target = base / rel
    _check_under(target, controller.registry.directory)
    return target, personal


def _open_regular_under_run(path: Path, run_root: Path) -> tuple[str, int | None]:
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


def _eval_file_trigger(controller, _state: dict, event: dict, _elapsed: float) -> bool:
    trig = event["trigger"]
    run_root = controller.registry.directory.resolve()
    try:
        target, _ = _resolve_target_path(controller, trig, create_source=False)
    except RegistryError:
        return False
    status, fd = _open_regular_under_run(target, run_root)
    if status != "ok" or fd is None:
        return status == "missing" and trig.get("exists") is False
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return False
        if trig.get("exists") is False:
            return False
        if trig.get("min_bytes") is not None and info.st_size < int(trig["min_bytes"]):
            return False
        if "contains" in trig or "regex" in trig:
            chunks: list[bytes] = []
            remaining = FILE_TRIGGER_MAX_BYTES
            with os.fdopen(fd, "rb", closefd=False) as reader:
                while remaining > 0:
                    block = reader.read(min(65536, remaining))
                    if not block:
                        break
                    chunks.append(block)
                    remaining -= len(block)
            try:
                text = b"".join(chunks).decode("utf-8")
            except UnicodeDecodeError:
                return False
            count_gte = int(trig.get("count_gte", 1))
            if "contains" in trig and text.count(trig["contains"]) < count_gte:
                return False
            if "regex" in trig:
                flags = 0
                for name in trig.get("regex_flags") or []:
                    flags |= REGEX_FLAGS[name]
                if len(re.findall(trig["regex"], text, flags)) < count_gte:
                    return False
        return True
    finally:
        os.close(fd)


class _CallableObserverAdapter:
    def __init__(self, run_dir: Path, fn) -> None:
        self._run_dir = run_dir
        self._fn = fn

    def check(self, op: str, params: dict) -> Any:
        return self._fn(self._run_dir, op, params)


def _observer_cache(controller) -> tuple[threading.RLock, dict[str, Any]]:
    lock = getattr(controller, "_event_observer_lock", None)
    if lock is None:
        lock = threading.RLock()
        setattr(controller, "_event_observer_lock", lock)
    cache = getattr(controller, "_event_observers", None)
    if cache is None:
        cache = {}
        setattr(controller, "_event_observers", cache)
    return lock, cache


def _load_event_observer(controller, staged_script: str):
    lock, cache = _observer_cache(controller)
    with lock:
        if staged_script in cache:
            return cache[staged_script]
        run_dir = controller.registry.directory.resolve()
        staging = run_dir / STAGING_DIR
        script_path = staging / PurePosixPath(staged_script)
        _check_under(script_path, staging)
        if script_path.is_symlink() or not script_path.is_file():
            raise RegistryError(f"缺少已暂存的事件观测器脚本: {staged_script}")
        mod_name = f"_maslab_ev_obs_{uuid4().hex}"
        spec = importlib.util.spec_from_file_location(mod_name, script_path)
        if spec is None or spec.loader is None:
            raise RegistryError(f"无法加载事件观测器脚本: {staged_script}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        config = dict((controller.registry.read().get("config") or {}))
        factory = getattr(module, "create_observer", None)
        if callable(factory):
            instance = factory(run_dir=run_dir, config=config)
        elif hasattr(module, "EventObserver"):
            instance = module.EventObserver(run_dir=run_dir, config=config)
        elif callable(getattr(module, "check", None)):
            instance = _CallableObserverAdapter(run_dir, module.check)
        else:
            raise RegistryError(
                "事件观测器脚本必须提供 create_observer(...)、EventObserver 类或 check(run_dir, op, params) 函数"
            )
        if not callable(getattr(instance, "check", None)) and not callable(instance):
            raise RegistryError("事件观测器对象必须提供 check(op, params) 方法或可调用对象")
        cache[staged_script] = instance
        return instance


def close_event_observers(controller) -> None:
    lock = getattr(controller, "_event_observer_lock", None)
    cache = getattr(controller, "_event_observers", None)
    if not cache:
        return
    ctx = lock if lock is not None else threading.RLock()
    with ctx:
        items = list(cache.values())
        cache.clear()
    for obs in items:
        for attr in ("on_close", "close"):
            hook = getattr(obs, attr, None)
            if callable(hook):
                try:
                    hook()
                except Exception:
                    pass
                break


def _eval_observer_trigger(controller, _state: dict, event: dict, _elapsed: float) -> bool:
    trig = event["trigger"]
    observer = _load_event_observer(controller, trig["staged_script"])
    params = dict(trig.get("params") or {})
    check_fn = getattr(observer, "check", None)
    raw = check_fn(trig["op"], params) if callable(check_fn) else observer(trig["op"], params)
    if isinstance(raw, dict):
        if "matched" in raw:
            return bool(raw["matched"])
        if "ok" in raw:
            return bool(raw["ok"])
        return bool(raw.get("value"))
    return bool(raw)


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
    "file": _eval_file_trigger,
    "observer": _eval_observer_trigger,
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
            else f"file({trig['path']})" if trig["type"] == "file"
            else f"observer({trig['op']})" if trig["type"] == "observer"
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
