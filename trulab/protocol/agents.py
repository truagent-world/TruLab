from __future__ import annotations

"""Pure in-memory agent namespace and prefix-free selector rules."""

import re

from trulab.protocol.errors import RegistryError


FORBIDDEN_NAMES = frozenset({".env", "credentials.json", "agent-keys.json", "state.json", "tools.sock"})
_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,31}")
_AGENT_FIELDS = frozenset({"name", "role", "groups", "count", "enabled"})
_MAX_AGENTS = 50
_MAX_COUNT = 50


def validate_names(values: list, label: str) -> set[str]:
    """Reject blank, path-like, or duplicate names and return the unique set."""
    if isinstance(values, (str, bytes)) or values is None:
        raise RegistryError(f"{label} must be a list")
    try:
        names = list(values)
    except TypeError:
        raise RegistryError(f"{label} must be a list") from None
    if any(
        not isinstance(name, str)
        or not name.strip()
        or name in (".", "..")
        or "/" in name
        or "\\" in name
        or "\0" in name
        for name in names
    ):
        raise RegistryError(f"{label} contains an invalid name")
    if len(set(names)) != len(names):
        raise RegistryError(f"{label} contains duplicate names")
    return set(names)


def _ident(name: object, label: str) -> str:
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name) or name in FORBIDDEN_NAMES:
        raise RegistryError(f"{label} has an invalid name: {name!r}")
    return name


def collect_and_expand_agents(
    raw_agents: list,
) -> tuple[list[dict], set[str], set[str], set[str]]:
    """Expand homogeneous pools and collect implicit groups.

    There is no top-level ``groups`` input. Group names come from each
    agent's ``groups`` list. A template with ``count > 1`` expands to
    ``Name_1`` .. ``Name_n`` and adds an implicit group ``Name`` on every
    instance. ``count == 1`` (or omitted) stays one concrete agent and does
    not create a pool group.

    Returns ``(expanded_agents, agent_names, pool_names, all_groups)``.
    Agent names, pool names, and group names share one namespace.
    """
    if not isinstance(raw_agents, list):
        raise RegistryError("agents must be a list")

    parsed: list[tuple[str, str, list[str], int | None, bool]] = []
    template_names: list[str] = []
    for item in raw_agents:
        if not isinstance(item, dict) or set(item) - _AGENT_FIELDS:
            raise RegistryError("Invalid Agent fields")
        base_name = _ident(item.get("name"), "Agent")
        template_names.append(base_name)
        role = item.get("role", "")
        if not isinstance(role, str):
            raise RegistryError("Agent role must be a string")
        memberships = item.get("groups", [])
        if not isinstance(memberships, list):
            raise RegistryError("Agent groups must be a list")
        groups: list[str] = []
        for group_name in memberships:
            checked = _ident(group_name, "Group")
            if checked not in groups:
                groups.append(checked)
        count = item.get("count", None)
        if count is not None and (type(count) is not int or count < 1 or count > _MAX_COUNT):
            raise RegistryError("Agent count must be an integer from 1 to 50")
        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            raise RegistryError("Agent enabled must be a boolean")
        parsed.append((base_name, role, groups, count, enabled))
    if len(set(template_names)) != len(template_names):
        raise RegistryError("Duplicate Agent names: %s" % ", ".join(
            sorted({name for name in template_names if template_names.count(name) > 1})
        ))

    expanded: list[dict] = []
    pool_names: set[str] = set()
    single_names: set[str] = set()
    for base_name, role, groups, count, enabled in parsed:
        if count is None or count == 1:
            single_names.add(base_name)
            expanded.append(
                {
                    "name": base_name,
                    "base_name": base_name,
                    "role": role,
                    **({} if enabled else {"enabled": False}),
                    "groups": list(groups),
                }
            )
            continue
        pool_names.add(base_name)
        member_groups = list(groups)
        if base_name not in member_groups:
            member_groups.append(base_name)
        for index in range(1, count + 1):
            instance = "%s_%s" % (base_name, index)
            if not _NAME_RE.fullmatch(instance):
                raise RegistryError(f"Expanded Agent name is too long or invalid: {instance}")
            expanded.append(
                {
                    "name": instance,
                    "base_name": base_name,
                    "role": role,
                    **({} if enabled else {"enabled": False}),
                    "groups": list(member_groups),
                }
            )

    if len(expanded) > _MAX_AGENTS:
        raise RegistryError("Expanded Agents cannot exceed 50")
    if not expanded:
        raise RegistryError("agents cannot be empty")
    agent_names = validate_names([agent["name"] for agent in expanded], "Agent")

    all_groups: set[str] = set()
    for agent in expanded:
        all_groups.update(agent["groups"])

    # count == 1 names must not collide with a group or with another template.
    for name in sorted(single_names):
        if name in all_groups:
            raise RegistryError(f"Agent name conflicts with a Group name: {name}")
        if name in pool_names:
            raise RegistryError(f"Agent name conflicts with a homogeneous pool name: {name}")

    # Explicit groups must not match an agent. The auto pool group (Support)
    # is not one of Support_1..Support_n, so it is not in agent_names.
    collided = sorted((all_groups & agent_names) - pool_names)
    if collided:
        raise RegistryError("Group name conflicts with an Agent name: %s" % ", ".join(collided))
    pool_hit = sorted(pool_names & agent_names)
    if pool_hit:
        raise RegistryError("Homogeneous pool name conflicts with an Agent name: %s" % ", ".join(pool_hit))
    return expanded, agent_names, pool_names, all_groups


def normalize_selector(
    raw: str,
    *,
    groups: set[str],
    agent_names: set[str],
    allow_wildcard: bool = True,
    allow_special: set[str] = frozenset(),
    label: str = "selector",
) -> str:
    """Normalize one selector to ``*``, a special token, ``agent:<name>``, or ``group:<name>``."""
    if not isinstance(raw, str) or not raw or raw != raw.strip():
        raise RegistryError(f"{label} must be a non-empty string: {raw!r}")
    group_names = set(groups)
    names = set(agent_names)
    specials = set(allow_special)
    if raw == "*":
        if not allow_wildcard:
            raise RegistryError(f"{label} does not allow the wildcard *")
        return "*"
    if raw in specials:
        return raw
    if raw.startswith("agent:"):
        name = raw[len("agent:"):]
        if not name or name not in names:
            raise RegistryError(f"{label} references an unknown Agent: {name}")
        return "agent:" + name
    if raw.startswith("group:"):
        name = raw[len("group:"):]
        if not name or name not in group_names:
            raise RegistryError(f"{label} references an unknown Group: {name}")
        return "group:" + name
    if ":" in raw:
        raise RegistryError(f"{label} has an unsupported selector prefix: {raw!r}")
    in_agents = raw in names
    in_groups = raw in group_names
    if in_agents and in_groups:
        raise RegistryError(f"{label} name {raw} is both an Agent and a Group")
    if in_agents:
        return "agent:" + raw
    if in_groups:
        return "group:" + raw
    raise RegistryError(f"{label} references an unknown name: {raw}")


def normalize_selectors(
    raw_list: list,
    *,
    groups: set[str],
    agent_names: set[str],
    allow_wildcard: bool = True,
    allow_special: set[str] = frozenset(),
    label: str = "selector",
) -> list[str]:
    """Normalize a selector list and drop duplicates, preserving order."""
    if not isinstance(raw_list, list) or not raw_list:
        raise RegistryError(f"{label} must be a non-empty list of strings")
    normalized: list[str] = []
    for raw in raw_list:
        item = normalize_selector(
            raw,
            groups=groups,
            agent_names=agent_names,
            allow_wildcard=allow_wildcard,
            allow_special=allow_special,
            label=label,
        )
        if item not in normalized:
            normalized.append(item)
    return normalized
