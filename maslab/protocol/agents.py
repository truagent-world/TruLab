"""Pure in-memory agent name rules shared by scenario loading and world tooling."""
from __future__ import annotations

import re

from maslab.protocol.errors import RegistryError


FORBIDDEN_NAMES = frozenset({".env", "credentials.json", "agent-keys.json", "state.json", "tools.sock"})


def validate_names(values: list, label: str) -> set[str]:
    if any(not isinstance(n, str) or not n.strip() or n in (".", "..") or "/" in n or "\\" in n or "\0" in n for n in values):
        raise RegistryError(f"{label} 名称不合法")
    if len(set(values)) != len(values):
        raise RegistryError(f"{label} 名称重复")
    return set(values)


def expand_agents(raw_agents: list[dict], groups: set[str]) -> tuple[list[dict], set[str], set[str]]:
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
        if not validate_names(memberships, "Agent groups") <= groups:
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
    agent_names = validate_names([a["name"] for a in expanded], "Agent")
    return expanded, agent_names, raw_names
