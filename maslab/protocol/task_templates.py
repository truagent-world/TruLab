from __future__ import annotations

"""Expand named task parameters. Tasks are not owned by a channel."""

import json
import re

from maslab.protocol.agents import normalize_selectors
from maslab.protocol.errors import RegistryError


TEXT_LIMITS = {"title": 256, "instruction": 64 * 1024}
_TEMPLATE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")
_FIELD = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}|[{}]")
_TAG_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
_TASK_FIELDS = frozenset({"title", "instruction", "assignee", "eligible", "tags", "template", "ref"})
_TEMPLATE_FIELDS = frozenset({"title", "instruction", "assignee", "eligible", "tags"})
_INSTANCE_FIELDS = frozenset({"template", "params", "assignee", "eligible", "tags", "ref"})
_REMOVED_ASSIGNEE = frozenset({"*", "assignee", "eligible", "system", "board", "member"})


def task_ref_key(ref: str) -> str:
    return f"scenario-task:{ref}"


def _render(text, params, required, field):
    if not isinstance(text, str) or not text.strip():
        raise RegistryError(f"Task {field} 必须是非空字符串")
    chunks = []
    used_bytes = 0
    end = 0
    for token in _FIELD.finditer(text):
        name = token.group(1)
        if name is None:
            raise RegistryError(f"Task {field} 仅允许 {{param_name}} 形式的占位符")
        required.add(name)
        value = "" if params is None else params.get(name)
        if value is None:
            raise RegistryError(f"Task 缺少模板参数 {name}")
        literal = text[end:token.start()]
        used_bytes += len(literal.encode()) + len(value.encode())
        if used_bytes > TEXT_LIMITS[field]:
            raise RegistryError(f"Task {field} 超过 {TEXT_LIMITS[field]} 字节")
        chunks.extend((literal, value))
        end = token.end()
    tail = text[end:]
    if used_bytes + len(tail.encode()) > TEXT_LIMITS[field]:
        raise RegistryError(f"Task {field} 超过 {TEXT_LIMITS[field]} 字节")
    chunks.append(tail)
    return "".join(chunks)


def _reject_channel(container: dict, label: str) -> None:
    if "channel" in container:
        raise RegistryError(f"{label} 不再支持 channel 字段")


def _normalize_tags(raw: object, label: str) -> list[str]:
    if not isinstance(raw, list):
        raise RegistryError(f"{label} 必须是字符串列表")
    tags: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not _TAG_RE.fullmatch(item):
            raise RegistryError(f"{label} 包含非法标签: {item!r}")
        if item not in tags:
            tags.append(item)
    return tags


def _normalize_assignee(raw: object, *, groups: set[str], agent_names: set[str], label: str) -> str:
    if not isinstance(raw, str) or not raw or raw != raw.strip() or raw in _REMOVED_ASSIGNEE:
        raise RegistryError(f"{label} 必须是具体 Agent 名称: {raw!r}")
    names = set(agent_names)
    group_names = set(groups)
    if raw.startswith("group:") or raw in group_names:
        shown = raw[len("group:"):] if raw.startswith("group:") else raw
        raise RegistryError(f"{label} 必须是具体 Agent，不能是 Group 或同质池: {shown}")
    if raw.startswith("agent:"):
        name = raw[len("agent:"):]
    elif ":" in raw:
        raise RegistryError(f"{label} 不支持的选择器前缀: {raw!r}")
    else:
        name = raw
    if name not in names:
        if name in group_names:
            raise RegistryError(f"{label} 必须是具体 Agent，不能是 Group 或同质池: {name}")
        raise RegistryError(f"{label} 引用了未知 Agent: {name}")
    return name


def _check_assignment_shape(container: dict, label: str) -> None:
    _reject_channel(container, label)
    if "assignee" in container and "eligible" in container:
        raise RegistryError(f"{label} 不能同时指定 assignee 与 eligible")
    if "assignee" in container and (not isinstance(container["assignee"], str) or not container["assignee"].strip()):
        raise RegistryError(f"{label} 的 assignee 必须是具体 Agent 名称")
    if "eligible" in container:
        eligible = container["eligible"]
        if not isinstance(eligible, list) or not eligible or any(not isinstance(item, str) or not item.strip() for item in eligible):
            raise RegistryError(f"{label} 的 eligible 必须是非空字符串列表")
    if "tags" in container:
        _normalize_tags(container["tags"], f"{label} tags")


def validate_template_definitions(templates, *, groups=None, agent_names=None):
    if not isinstance(templates, dict):
        raise RegistryError("config.task_templates 必须是对象")
    for name, definition in templates.items():
        if not isinstance(name, str) or not _TEMPLATE_NAME.fullmatch(name):
            raise RegistryError("Task 模板名称不合法")
        if not isinstance(definition, dict):
            raise RegistryError(f"Task 模板 {name} 字段不合法")
        label = f"Task 模板 {name}"
        _check_assignment_shape(definition, label)
        if set(definition) - _TEMPLATE_FIELDS:
            raise RegistryError(f"{label} 字段不合法")
        for field in TEXT_LIMITS:
            _render(definition.get(field), None, set(), field)
        if groups is not None and agent_names is not None:
            if "assignee" in definition:
                definition["assignee"] = _normalize_assignee(
                    definition["assignee"],
                    groups=groups,
                    agent_names=agent_names,
                    label=f"{label} assignee",
                )
            elif "eligible" in definition:
                definition["eligible"] = normalize_selectors(
                    definition["eligible"],
                    groups=groups,
                    agent_names=agent_names,
                    allow_wildcard=True,
                    label=f"{label} eligible",
                )
        if "tags" in definition:
            definition["tags"] = _normalize_tags(definition["tags"], f"{label} tags")


def _assignment_from(source: dict) -> dict:
    if "assignee" in source and "eligible" in source:
        raise RegistryError("Task 不能同时指定 assignee 与 eligible")
    if "assignee" in source:
        return {"assignee": source["assignee"]}
    if "eligible" in source:
        return {"eligible": source["eligible"]}
    return {}


def expand_task(spec, templates):
    if not isinstance(spec, dict):
        raise RegistryError("Task 必须是对象")
    _reject_channel(spec, "Task")
    if "assignee" in spec and "eligible" in spec:
        raise RegistryError("Task 不能同时指定 assignee 与 eligible")
    if "template" not in spec:
        if set(spec) - (_TASK_FIELDS - {"template"}):
            raise RegistryError("Task 包含未知字段")
        task = {key: spec[key] for key in ("title", "instruction", "ref") if key in spec}
        task.update(_assignment_from(spec))
        if "tags" in spec:
            task["tags"] = spec["tags"]
        return task

    if set(spec) - _INSTANCE_FIELDS:
        raise RegistryError("模板 Task 仅支持 template、params、assignee、eligible、tags、ref")
    name = spec["template"]
    if not isinstance(name, str) or name not in templates:
        raise RegistryError("Task 引用了未知模板")
    params = spec.get("params", {})
    if not isinstance(params, dict):
        raise RegistryError("Task params 必须是具名参数对象")
    values = {}
    for key, val in params.items():
        if isinstance(val, (list, dict)):
            raise RegistryError("Task params 值必须是 JSON 标量")
        try:
            value = val if isinstance(val, str) else json.dumps(val, allow_nan=False)
        except (TypeError, ValueError):
            raise RegistryError("Task params 值必须是有限 JSON 标量") from None
        values[key] = value
    template = templates[name]
    if not isinstance(template, dict):
        raise RegistryError(f"Task 模板 {name} 字段不合法")
    _reject_channel(template, f"Task 模板 {name}")
    if "assignee" in template and "eligible" in template:
        raise RegistryError(f"Task 模板 {name} 不能同时指定 assignee 与 eligible")
    task = {
        "title": template.get("title"),
        "instruction": template.get("instruction"),
        "template": name,
    }
    if "ref" in spec:
        task["ref"] = spec["ref"]
    if "assignee" in spec or "eligible" in spec:
        task.update(_assignment_from(spec))
    else:
        task.update(_assignment_from(template))
    if "tags" in spec:
        task["tags"] = spec["tags"]
    elif "tags" in template:
        task["tags"] = list(template["tags"]) if isinstance(template["tags"], list) else template["tags"]
    required: set[str] = set()
    for field in TEXT_LIMITS:
        task[field] = _render(task.get(field), values, required, field)
        if not task[field].strip():
            raise RegistryError(f"Task {field} 展开后不能为空")
    if values.keys() != required:
        raise RegistryError("Task params 含模板未使用的参数")
    return task


def validate_task(
    task,
    *,
    groups,
    agent_names,
    package_limits=True,
    channel_names=None,
    apply_defaults=True,
):
    """Normalize one task. ``assignee`` and ``eligible`` are mutually exclusive and channel-free."""
    del channel_names
    if not isinstance(task, dict):
        raise RegistryError("Task 必须是对象")
    _reject_channel(task, "Task")
    if set(task) - _TASK_FIELDS:
        raise RegistryError("Task 包含未知字段")
    if "ref" in task and (not isinstance(task["ref"], str) or not _TAG_RE.fullmatch(task["ref"])):
        raise RegistryError("Task ref 必须为 1–64 位字母、数字、点、冒号、下划线或短横线")
    if "template" in task:
        template_name = task["template"]
        if not isinstance(template_name, str) or not _TEMPLATE_NAME.fullmatch(template_name):
            raise RegistryError("Task template 名称不合法")
    for field, limit in TEXT_LIMITS.items():
        value = task.get(field)
        if not isinstance(value, str) or not value.strip():
            raise RegistryError(f"Task {field} 必须是非空字符串")
        if package_limits and len(value.encode()) > limit:
            raise RegistryError(f"Task {field} 不能超过 {limit} 字节")
    if "tags" in task:
        task["tags"] = _normalize_tags(task["tags"], "Task tags")
    if "assignee" in task and "eligible" in task:
        raise RegistryError("Task 不能同时指定 assignee 与 eligible")
    if "assignee" in task:
        task["assignee"] = _normalize_assignee(
            task["assignee"],
            groups=groups,
            agent_names=agent_names,
            label="Task assignee",
        )
        task.pop("eligible", None)
    elif "eligible" in task:
        task["eligible"] = normalize_selectors(
            task["eligible"],
            groups=groups,
            agent_names=agent_names,
            allow_wildcard=True,
            label="Task eligible",
        )
        task.pop("assignee", None)
    elif apply_defaults:
        names = set(agent_names)
        if len(names) == 1:
            task["assignee"] = next(iter(names))
        elif len(names) >= 2:
            task["eligible"] = ["*"]
        else:
            raise RegistryError("没有可用 Agent，无法默认指派任务")
    else:
        raise RegistryError("Task 必须指定 assignee 或 eligible")
    return task
