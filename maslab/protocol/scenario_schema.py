"""Load and validate declarative v2 scenario packages."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re

from maslab.protocol.errors import RegistryError
from maslab.protocol.event_schema import validate_events
from maslab.protocol.scenario_package import validate_package
from maslab.protocol.task_machine import TaskStateMachine, validate_selectors, validate_task_machine
from maslab.protocol.task_templates import assignment_action, expand_task, validate_task
from maslab.protocol.world_schema import validate_world_config


_NO_OVERLAY = object()


ALLOWED_CONFIG_KEYS = {
    "briefing",
    "groups",
    "agents",
    "channels",
    "tasks",
    "task_templates",
    "task_machine",
    "events",
    "world",
}
WAKE_MODES = {"all", "mention_only", "none"}


def scenario_path(name: str, root: Path = Path("scenarios")) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
        raise RegistryError("场景名只允许字母、数字、下划线和短横线")
    path = root / name
    if path.is_symlink() or not path.is_dir() or not (path / "scenario.json").is_file():
        raise RegistryError(f"找不到 v2 场景: {name}")
    if not path.resolve().is_relative_to(root.resolve()):
        raise RegistryError("场景必须位于 scenarios 内")
    return path


def _validate_names(values: list, label: str) -> set[str]:
    if any(not isinstance(n, str) or not n.strip() or n in (".", "..") or "/" in n or "\\" in n or "\0" in n for n in values):
        raise RegistryError(f"{label} 名称不合法")
    if len(set(values)) != len(values):
        raise RegistryError(f"{label} 名称重复")
    return set(values)


def _expand_agents(raw_agents: list[dict], groups: set[str]) -> tuple[list[dict], set[str], set[str]]:
    expanded: list[dict] = []
    raw_names: set[str] = set()
    for item in raw_agents:
        if not isinstance(item, dict) or set(item) - {"name", "role", "groups", "count"}:
            raise RegistryError("Agent 字段不合法")
        base_name = item.get("name")
        if not isinstance(base_name, str) or not base_name.strip():
            raise RegistryError("Agent 名称不能为空")
        if base_name in raw_names:
            raise RegistryError(f"Agent 名称重复: {base_name}")
        raw_names.add(base_name)
        memberships = item.get("groups", [])
        role = item.get("role", "")
        if not isinstance(role, str) or not isinstance(memberships, list):
            raise RegistryError("Agent role/groups 类型错误")
        if not _validate_names(memberships, "Agent groups") <= groups:
            raise RegistryError("Agent 引用了不存在的 Group")
        count = item.get("count")
        if count is None:
            expanded.append(
                {
                    "name": base_name,
                    "base_name": base_name,
                    "role": role,
                    "groups": list(memberships),
                }
            )
        else:
            if type(count) is not int or count < 1 or count > 50:
                raise RegistryError("Agent count 必须是 1–50 的正整数")
            for idx in range(1, count + 1):
                inst = f"{base_name}_{idx}"
                if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", inst):
                    raise RegistryError(f"展开后的 Agent 名称过长或不合法: {inst}")
                expanded.append(
                    {
                        "name": inst,
                        "base_name": base_name,
                        "role": role,
                        "groups": list(memberships),
                    }
                )
    if len(expanded) > 50:
        raise RegistryError("展开后的 Agent 总数不能超过 50")
    agent_names = _validate_names([a["name"] for a in expanded], "Agent")
    return expanded, agent_names, raw_names


def _with_tasks_overlay(config: dict, overlay: object) -> dict:
    if not isinstance(overlay, dict) or overlay.keys() - {"mode", "tasks", "events"}:
        raise RegistryError("tasks-file 仅支持 mode、tasks、events")
    mode = overlay.get("mode", "append")
    if mode not in ("append", "replace") or not overlay.keys() & {"tasks", "events"}:
        raise RegistryError("tasks-file 需要 tasks 或 events，mode 仅支持 append 或 replace")
    result = dict(config)
    for key in ("tasks", "events"):
        if key in overlay:
            if not isinstance(overlay[key], list):
                raise RegistryError(f"tasks-file {key} 必须是列表")
            result[key] = overlay[key] if mode == "replace" else config.get(key, []) + overlay[key]
    if len(result.get("tasks", [])) > 256:
        raise RegistryError("本次 Run 的初始任务超过 256 项")
    return result


def load_scenario(template: Path, *, tasks_overlay=_NO_OVERLAY) -> tuple[dict, str]:
    config, fingerprint, _ = load_template(template, tasks_overlay=tasks_overlay)
    return config, fingerprint


def load_template(template: Path, *, tasks_overlay=_NO_OVERLAY) -> tuple[dict, str, dict]:
    """Validate a package, optionally applying a decoded per-Run tasks document."""
    template = Path(template)
    for entry in [template, *template.rglob("*")]:
        if entry.is_symlink():
            raise RegistryError(f"场景模板不允许符号链接: {entry.name}")
    manifest = validate_package(template)
    config = manifest["config"]
    if tasks_overlay is not _NO_OVERLAY:
        config = _with_tasks_overlay(config, tasks_overlay)
    if not isinstance(config, dict) or set(config) - ALLOWED_CONFIG_KEYS:
        raise RegistryError("SCENARIO 字段不合法")
    if "briefing" in config and not isinstance(config["briefing"], str):
        raise RegistryError("briefing 必须是字符串")
    for key in ("groups", "agents", "channels", "tasks", "events"):
        if not isinstance(config.get(key, []), list):
            raise RegistryError(f"{key} 必须是列表")

    groups = _validate_names(config.get("groups", []), "Group")
    expanded_agents, agent_names, raw_agent_names = _expand_agents(config.get("agents", []), groups)
    validate_world_config(config.get("world"), template, groups=groups, agent_names=agent_names)

    channels = config.get("channels", [])
    for ch in channels:
        if not isinstance(ch, dict) or set(ch) - {"name", "groups", "agents", "wake_mode"}:
            raise RegistryError("Channel 字段不合法")
    channel_names = _validate_names([c.get("name") for c in channels], "Channel")
    for ch in channels:
        ch_groups = ch.get("groups", [])
        ch_agents = ch.get("agents", [])
        wake_mode = ch.get("wake_mode", "all")
        if not isinstance(ch_groups, list) or not _validate_names(ch_groups, "Channel groups") <= groups:
            raise RegistryError("Channel 引用了不存在的 Group")
        if not isinstance(ch_agents, list) or not _validate_names(ch_agents, "Channel agents") <= agent_names:
            raise RegistryError("Channel 引用了不存在的 Agent")
        if wake_mode not in WAKE_MODES:
            raise RegistryError(f"Channel wake_mode 仅支持 {sorted(WAKE_MODES)}")

    norm_tm = validate_task_machine(
        config.get("task_machine"),
        groups=groups,
        agent_names=agent_names,
        has_world=bool(config.get("world")),
    )

    templates = config.get("task_templates", {})
    for name, definition in templates.items():
        if "channel" in definition:
            channel = definition["channel"]
            if not isinstance(channel, str) or channel not in channel_names:
                raise RegistryError(f"Task 模板 {name} 引用了未知 Channel")
        validate_selectors(definition.get("eligible"), groups=groups,
                           agent_names=agent_names, label=f"Task 模板 {name} eligible")
    tasks = [expand_task(task, templates) for task in config.get("tasks", [])]
    for task in tasks:
        validate_task(task, groups=groups, channel_names=channel_names, agent_names=agent_names)

    if (template / "groups").exists():
        raise RegistryError("v2 场景已移除 groups/ 目录，请将共享文件放入 channels/<name>/")
    for bucket, allowed in [("channels", channel_names), ("sources", agent_names | raw_agent_names)]:
        folder = template / bucket
        if folder.exists():
            if not folder.is_dir():
                raise RegistryError(f"{bucket} 必须是目录")
            for entry in folder.iterdir():
                if not entry.is_dir() or entry.name not in allowed:
                    raise RegistryError(f"未知的资料范围目录: {bucket}/{entry.name}")
    if (template / "public").exists() and not (template / "public").is_dir():
        raise RegistryError("public 必须是目录")
    if (template / "events").exists() and not (template / "events").is_dir():
        raise RegistryError("events 必须是目录")

    events = validate_events(
        config.get("events", []),
        template,
        groups=groups,
        channel_names=channel_names,
        agent_names=agent_names,
        task_states=set(norm_tm["states"]),
        package_limits=True,
        has_world=bool(config.get("world")),
        task_templates=templates,
    )
    channel_specs = {channel["name"]: channel for channel in channels}
    actors = {agent["name"]: {"name": agent["name"], "group_names": agent["groups"]} for agent in expanded_agents}
    fsm = TaskStateMachine(norm_tm)
    event_tasks = [a for event in events for a in event["actions"] if a["type"] == "task_create"]
    for task in [*tasks, *event_tasks]:
        if task.get("assignee") is not None:
            actor = actors[task["assignee"]]
            channel = channel_specs[task["channel"]]
            via_group = set(actor["group_names"]).intersection(channel.get("groups", []))
            if actor["name"] not in channel.get("agents", []) and not via_group:
                raise RegistryError("Task assignee 必须是目标 Channel 的成员")
            assignment_action(fsm, actor, {**task, "status": fsm.initial})

    fingerprint = sha256(json.dumps(config, ensure_ascii=False, sort_keys=True).encode())
    for file in sorted(template.rglob("*")):
        if file.is_file() and "__pycache__" not in file.parts and file.suffix != ".pyc" and file.name != ".DS_Store":
            fingerprint.update(str(file.relative_to(template)).encode())
            with file.open("rb") as reader:
                for block in iter(lambda: reader.read(1024 * 1024), b""):
                    fingerprint.update(block)

    normalized_config = {
        **config,
        "tasks": tasks,
        "events": events,
        "expanded_agents": expanded_agents,
        "task_machine": norm_tm,
    }
    return normalized_config, fingerprint.hexdigest(), manifest


def check_binding(state: dict, name: str) -> None:
    if state.get("scenario") not in (None, name):
        raise RegistryError("Run 已绑定其他场景，拒绝恢复或覆盖")
