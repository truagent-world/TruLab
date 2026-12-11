from __future__ import annotations

"""Canonical v3 Core IR produced by scenario desugaring."""

import copy
import re
from dataclasses import dataclass

from maslab.protocol.agents import normalize_selectors, validate_names
from maslab.protocol.errors import RegistryError
from maslab.protocol.task_machine import validate_task_machine
from maslab.protocol.task_templates import validate_task, validate_template_definitions


SCHEMA_VERSION = "3.0"
ADHOC_CHANNEL_MODES = frozenset({"off", "shared_peers", "any"})
MEMBER_POLICIES = frozenset({"retain", "strict_replace"})
WAKE_MODES = frozenset({"all", "mention_only", "none"})

_IDENT_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
_TOP_FIELDS = frozenset({
    "schema_version",
    "briefing",
    "groups",
    "agents",
    "channels",
    "adhoc_channels",
    "task_machine",
    "task_templates",
    "tasks",
    "events",
    "world",
    "warnings",
})
_AGENT_FIELDS = frozenset({"name", "base_name", "role", "groups", "enabled"})
_CHANNEL_FIELDS = frozenset({"name", "members", "wake_mode", "task_id", "description"})


def _as_list(value: object, label: str) -> list:
    if isinstance(value, tuple):
        value = list(value)
    if not isinstance(value, list):
        raise RegistryError(f"{label} 必须是列表")
    return value


def _ident(value: object, label: str) -> str:
    if not isinstance(value, str) or not _IDENT_RE.fullmatch(value):
        raise RegistryError(f"{label} 不合法: {value!r}")
    return value


def _normalize_agents(raw: object) -> tuple[list[dict], set[str]]:
    items = _as_list(raw, "agents")
    if not items:
        raise RegistryError("agents 不能为空")
    agents: list[dict] = []
    names: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            raise RegistryError("agent 必须是对象")
        unknown = set(item) - _AGENT_FIELDS
        if unknown:
            raise RegistryError(f"agent 包含未知字段: {sorted(unknown)}")
        name = _ident(item.get("name"), "Agent 名称")
        base_name = _ident(item.get("base_name", name), "Agent base_name")
        role = item.get("role", "")
        if not isinstance(role, str):
            raise RegistryError("Agent role 必须是字符串")
        memberships = item.get("groups", [])
        if not isinstance(memberships, list):
            raise RegistryError(f"Agent {name} 的 groups 必须是列表")
        groups: list[str] = []
        for group_name in memberships:
            checked = _ident(group_name, "Group 名称")
            if checked not in groups:
                groups.append(checked)
        agent = {"name": name, "base_name": base_name, "role": role, "groups": groups}
        if not isinstance(item.get("enabled", True), bool):
            raise RegistryError("Agent enabled 必须是布尔值")
        if item.get("enabled") is False:
            agent["enabled"] = False
        agents.append(agent)
        names.append(name)
    return agents, validate_names(names, "Agent")


def _normalize_groups(raw: object, agents: list[dict], agent_names: set[str]) -> tuple[list[str], set[str]]:
    declared = [] if raw is None else _as_list(raw, "groups")
    ordered: list[str] = []
    for name in declared:
        checked = _ident(name, "Group 名称")
        if checked not in ordered:
            ordered.append(checked)
    for agent in agents:
        for group_name in agent["groups"]:
            if group_name not in ordered:
                ordered.append(group_name)
    collided = sorted(set(ordered) & set(agent_names))
    if collided:
        raise RegistryError("Group 与 Agent 名称冲突: %s" % ", ".join(collided))
    return ordered, set(ordered)


def _normalize_channels(raw: object, groups: set[str], agent_names: set[str]) -> list[dict]:
    channels: list[dict] = []
    seen: list[str] = []
    for item in _as_list([] if raw is None else raw, "channels"):
        if not isinstance(item, dict):
            raise RegistryError("Channel 必须是对象")
        if "task_id" in item and item["task_id"] is not None:
            raise RegistryError("Core IR channels 只收录协作频道（task_id 必须为 null）")
        unknown = set(item) - _CHANNEL_FIELDS
        if unknown:
            raise RegistryError(f"Channel 包含未知字段: {sorted(unknown)}")
        name = _ident(item.get("name"), "Channel 名称")
        if name in seen:
            raise RegistryError(f"Channel 名称重复: {name}")
        wake_mode = item.get("wake_mode", "all")
        if wake_mode not in WAKE_MODES:
            raise RegistryError(f"Channel wake_mode 仅支持 {sorted(WAKE_MODES)}")
        members = normalize_selectors(
            item.get("members"),
            groups=groups,
            agent_names=agent_names,
            allow_wildcard=True,
            label=f"Channel {name} members",
        )
        channel = {"name": name, "members": members, "wake_mode": wake_mode, "task_id": None}
        if "description" in item:
            description = item["description"]
            if not isinstance(description, str):
                raise RegistryError(f"Channel {name} 的 description 必须是字符串")
            channel["description"] = description
        channels.append(channel)
        seen.append(name)
    return channels


def _normalize_warnings(raw: object) -> list[dict]:
    warnings: list[dict] = []
    for item in _as_list([] if raw is None else raw, "warnings"):
        if not isinstance(item, dict):
            raise RegistryError("warning 必须是对象")
        code = item.get("code")
        message = item.get("message")
        if not isinstance(code, str) or not code.strip():
            raise RegistryError("warning.code 必须是非空字符串")
        if not isinstance(message, str) or not message.strip():
            raise RegistryError("warning.message 必须是非空字符串")
        warnings.append(copy.deepcopy(item))
    return warnings


def _normalize_events(raw: object) -> list[dict]:
    events: list[dict] = []
    for item in _as_list([] if raw is None else raw, "events"):
        if not isinstance(item, dict):
            raise RegistryError("event 必须是对象")
        events.append(copy.deepcopy(item))
    return events


def _canonicalize(
    *,
    schema_version: object,
    briefing: object,
    groups: object,
    agents: object,
    channels: object,
    adhoc_channels: object,
    task_machine: object,
    task_templates: object,
    tasks: object,
    events: object,
    world: object,
    warnings: object,
) -> dict:
    if schema_version != SCHEMA_VERSION:
        raise RegistryError(f"schema_version 必须是 {SCHEMA_VERSION!r}")
    if not isinstance(briefing, str):
        raise RegistryError("briefing 必须是字符串")
    if not isinstance(adhoc_channels, str) or adhoc_channels not in ADHOC_CHANNEL_MODES:
        raise RegistryError("adhoc_channels 仅支持 off、shared_peers、any")
    if world is None:
        world_value = None
    elif isinstance(world, dict):
        world_value = copy.deepcopy(world)
    else:
        raise RegistryError("world 必须是对象或 null")

    agent_rows, agent_names = _normalize_agents(agents)
    group_rows, group_names = _normalize_groups(groups, agent_rows, agent_names)
    channel_rows = _normalize_channels(channels, group_names, agent_names)
    machine = validate_task_machine(
        None if task_machine is None else copy.deepcopy(task_machine),
        groups=group_names,
        agent_names=agent_names,
        has_world=world_value is not None,
    )
    if machine.get("member_policy") not in MEMBER_POLICIES:
        raise RegistryError("task_machine.member_policy 不在 Core IR 允许范围内")
    templates = copy.deepcopy(task_templates if task_templates is not None else {})
    validate_template_definitions(templates, groups=group_names, agent_names=agent_names)
    task_rows = []
    for item in _as_list([] if tasks is None else tasks, "tasks"):
        task = copy.deepcopy(item)
        validate_task(
            task,
            groups=group_names,
            agent_names=agent_names,
            apply_defaults=True,
        )
        task_rows.append(task)
    return {
        "schema_version": SCHEMA_VERSION,
        "briefing": briefing,
        "groups": tuple(group_rows),
        "agents": tuple(agent_rows),
        "channels": tuple(channel_rows),
        "adhoc_channels": adhoc_channels,
        "task_machine": machine,
        "task_templates": templates,
        "tasks": tuple(task_rows),
        "events": tuple(_normalize_events(events)),
        "world": world_value,
        "warnings": tuple(_normalize_warnings(warnings)),
    }


@dataclass(frozen=True)
class CoreIR:
    """Normalized v3 core: agents, collaboration channels, tasks, and the task machine."""

    schema_version: str
    briefing: str
    groups: tuple[str, ...]
    agents: tuple[dict, ...]
    channels: tuple[dict, ...]
    adhoc_channels: str
    task_machine: dict
    task_templates: dict
    tasks: tuple[dict, ...]
    events: tuple[dict, ...]
    world: dict | None
    warnings: tuple[dict, ...]

    def __post_init__(self) -> None:
        canonical = _canonicalize(
            schema_version=self.schema_version,
            briefing=self.briefing,
            groups=self.groups,
            agents=self.agents,
            channels=self.channels,
            adhoc_channels=self.adhoc_channels,
            task_machine=self.task_machine,
            task_templates=self.task_templates,
            tasks=self.tasks,
            events=self.events,
            world=self.world,
            warnings=self.warnings,
        )
        for key, value in canonical.items():
            object.__setattr__(self, key, value)

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "briefing": self.briefing,
            "groups": list(self.groups),
            "agents": copy.deepcopy(list(self.agents)),
            "channels": copy.deepcopy(list(self.channels)),
            "adhoc_channels": self.adhoc_channels,
            "task_machine": copy.deepcopy(self.task_machine),
            "task_templates": copy.deepcopy(self.task_templates),
            "tasks": copy.deepcopy(list(self.tasks)),
            "events": copy.deepcopy(list(self.events)),
            "world": copy.deepcopy(self.world),
            "warnings": copy.deepcopy(list(self.warnings)),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "CoreIR":
        if not isinstance(data, dict):
            raise RegistryError("Core IR 必须是对象")
        unknown = set(data) - _TOP_FIELDS
        if unknown:
            raise RegistryError(f"Core IR 包含未知字段: {sorted(unknown)}")
        if "schema_version" not in data:
            raise RegistryError("Core IR 缺少 schema_version")
        if "agents" not in data:
            raise RegistryError("Core IR 缺少 agents")
        return cls(
            schema_version=data["schema_version"],
            briefing=data.get("briefing", ""),
            groups=tuple(data.get("groups", ())),
            agents=tuple(data["agents"]),
            channels=tuple(data.get("channels", ())),
            adhoc_channels=data.get("adhoc_channels", "off"),
            task_machine=data.get("task_machine"),
            task_templates=data.get("task_templates", {}),
            tasks=tuple(data.get("tasks", ())),
            events=tuple(data.get("events", ())),
            world=data.get("world"),
            warnings=tuple(data.get("warnings", ())),
        )
