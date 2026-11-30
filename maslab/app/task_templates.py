"""Expand named task parameters once, before staging any Run resources."""
from __future__ import annotations

import json
import re

from maslab.app.registry import RegistryError
from maslab.app.task_machine import validate_selectors


TEXT_LIMITS = {"title": 256, "instruction": 64 * 1024}
_TEMPLATE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")
_FIELD = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}|[{}]")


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


def validate_template_definitions(templates):
    if not isinstance(templates, dict):
        raise RegistryError("config.task_templates 必须是对象")
    for name, definition in templates.items():
        if not isinstance(name, str) or not _TEMPLATE_NAME.fullmatch(name):
            raise RegistryError("Task 模板名称不合法")
        if not isinstance(definition, dict) or definition.keys() - {"channel", "eligible", *TEXT_LIMITS}:
            raise RegistryError(f"Task 模板 {name} 字段不合法")
        for field in TEXT_LIMITS:
            _render(definition.get(field), None, set(), field)


def expand_task(spec, templates):
    if not isinstance(spec, dict):
        raise RegistryError("Task 必须是对象")
    overrides = {"channel", "eligible", "assignee"}
    if "template" not in spec:
        if spec.keys() - (overrides | TEXT_LIMITS.keys()):
            raise RegistryError("Task 包含未知字段")
        return dict(spec)
    if spec.keys() - (overrides | {"template", "params"}):
        raise RegistryError("模板 Task 仅支持 params、channel、eligible、assignee")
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
    task = {**templates[name], **{k: spec[k] for k in overrides if k in spec}}
    required = set()
    for field in TEXT_LIMITS:
        task[field] = _render(task.get(field), values, required, field)
        if any(token.group(1) for token in _FIELD.finditer(task[field])):
            raise RegistryError("Task 展开后仍含未替换占位符")
        if not task[field].strip():
            raise RegistryError(f"Task {field} 展开后不能为空")
    if values.keys() != required:
        raise RegistryError("Task params 含模板未使用的参数")
    return task


def validate_task(task, *, groups, channel_names, agent_names, package_limits=True):
    channel = task.get("channel")
    if not isinstance(channel, str) or channel not in channel_names:
        raise RegistryError("Task 引用了不存在的 Channel")
    for field, limit in TEXT_LIMITS.items():
        value = task.get(field)
        if not isinstance(value, str) or not value.strip():
            raise RegistryError(f"Task {field} 必须是非空字符串")
        if package_limits and len(value.encode()) > limit:
            raise RegistryError(f"Task {field} 不能超过 {limit} 字节")
    validate_selectors(task.get("eligible"), groups=groups, agent_names=agent_names, label="Task eligible")
    assignee = task.get("assignee")
    if assignee is not None and (not isinstance(assignee, str) or assignee not in agent_names):
        raise RegistryError("Task assignee 引用了未知 Agent")


def assignment_action(fsm, actor, task):
    """Find an authorized transition from the initial state for a named assignee."""
    if not fsm.is_eligible(actor, task):
        raise RegistryError("Task assignee 不符合 eligible")
    for name, transition in fsm.transitions.items():
        if fsm.phase_of(transition["to"]) != "active":
            continue
        rule = transition["assignee"]
        if rule not in ("set_caller", "set_target"):
            continue
        principal = actor if rule == "set_caller" else {"is_system": True}
        if fsm.can_transition(name, actor=principal, task=task)[0]:
            return name, rule == "set_target"
    raise RegistryError("Task assignee 没有可用的初始分配转换")
