from __future__ import annotations

"""Scenario task state machine: three kernel phases, compact edges, world guards."""

from copy import deepcopy
import re
from typing import Any

from trulab.protocol.agents import normalize_selectors
from trulab.protocol.errors import RegistryError


PHASES = ("unassigned", "active", "terminal")
PHASE_TO_NATIVE = {
    "unassigned": "todo",
    "active": "in_progress",
    "terminal": "done",
}
MEMBER_POLICIES = frozenset({"retain", "strict_replace"})
STATE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
ACTION_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_OP_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}(?:\.[A-Za-z_][A-Za-z0-9_]{0,63})*")
_GUARD_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")
BUILTIN_BY = frozenset({"eligible", "assignee"})
BUILTIN_STATE_WAKE = frozenset({"assignee"})
_REMOVED_SELECTORS = frozenset({"board", "member", "system"})
GUARD_TEMPLATE_VARS = frozenset({"$task.id", "$task.title", "$task.status", "$actor"})
_GUARD_TOKENS = ("$task.title", "$task.status", "$task.id", "$actor")
_MAX_GUARD_DEPTH = 4
_TASK_GUARD_FIELDS = ("template", "tag", "state", "phase", "count_gte")

DEFAULT_TASK_MACHINE: dict[str, Any] = {
    "max_claims_per_turn": 1,
    "member_policy": "retain",
    "states": {
        "open": {"phase": "unassigned"},
        "claimed": {"phase": "active"},
        "done": {"phase": "terminal"},
    },
    "transitions": {
        "claim": {"from": ["open"], "to": "claimed", "by": ["eligible"]},
        "release": {"from": ["claimed"], "to": "open", "by": ["assignee"]},
        "complete": {"from": ["claimed"], "to": "done", "by": ["assignee"]},
    },
}


def validate_selectors(
    selectors: Any,
    *,
    groups: set[str],
    agent_names: set[str],
    label: str = "eligible",
    allow_wildcard: bool = True,
    allow_special: set[str] = frozenset(),
) -> list[str] | None:
    """Validate optional selectors, including prefix-free names.

    ``None`` stays ``None``. A present list is normalized to ``agent:`` / ``group:`` / ``*``.
    """
    if selectors is None:
        return None
    return normalize_selectors(
        selectors,
        groups=groups,
        agent_names=agent_names,
        allow_wildcard=allow_wildcard,
        allow_special=allow_special,
        label=label,
    )


def _dedupe(items: list[str]) -> list[str]:
    normalized: list[str] = []
    for item in items:
        if item not in normalized:
            normalized.append(item)
    return normalized


def _normalize_actor_selectors(
    raw: Any,
    *,
    allow_special: set[str],
    groups: set[str],
    agent_names: set[str],
    label: str,
    allow_wildcard: bool,
) -> list[str]:
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and item in _REMOVED_SELECTORS:
                raise RegistryError(f"{label} 不再支持选择器 {item!r}")
    return normalize_selectors(
        raw,
        groups=groups,
        agent_names=agent_names,
        allow_wildcard=allow_wildcard,
        allow_special=allow_special,
        label=label,
    )


def _token_at(text: str, index: int) -> str | None:
    for token in _GUARD_TOKENS:
        end = index + len(token)
        if not text.startswith(token, index):
            continue
        if end >= len(text) or not (text[end].isalnum() or text[end] in "._"):
            return token
    return None


def _reject_unknown_template(value: str, label: str) -> None:
    index = 0
    while index < len(value):
        found = value.find("$", index)
        if found < 0:
            return
        token = _token_at(value, found)
        if token is None:
            raise RegistryError(f"{label} 含有未允许的模板变量: {value!r}")
        index = found + len(token)


def _is_scalar(value: Any) -> bool:
    if value is None or isinstance(value, (str, bool)):
        return True
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return value == value and value not in (float("inf"), float("-inf"))
    return False


def _normalize_param_value(value: Any, label: str, *, depth: int) -> Any:
    if depth > 8:
        raise RegistryError(f"{label} 嵌套层级过深")
    if isinstance(value, str):
        _reject_unknown_template(value, label)
        return value
    if _is_scalar(value):
        return value
    if isinstance(value, list):
        return [_normalize_param_value(item, label, depth=depth + 1) for item in value]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str) or not k:
                raise RegistryError(f"{label} 键必须是非空字符串")
            out[k] = _normalize_param_value(v, label, depth=depth + 1)
        return out
    raise RegistryError(f"{label} 的值必须是合法 JSON 标量、列表或对象")


def _normalize_params(action: str, params: Any) -> dict[str, Any]:
    label = f"Task 转换 {action} 的 guard.params"
    if not isinstance(params, dict):
        raise RegistryError(f"{label} 必须是对象")
    return _normalize_param_value(params, label, depth=0)


def _bind_param_value(value: Any, mapping: dict[str, str], *, depth: int) -> Any:
    if depth > 8:
        raise RegistryError("guard.params 嵌套层级过深")
    if isinstance(value, str):
        if value in mapping:
            return mapping[value]
        parts: list[str] = []
        index = 0
        while index < len(value):
            if value[index] != "$":
                parts.append(value[index])
                index += 1
                continue
            token = _token_at(value, index)
            if token is None:
                raise RegistryError(f"guard.params 含有未允许的模板变量: {value!r}")
            parts.append(mapping[token])
            index += len(token)
        return "".join(parts)
    if _is_scalar(value):
        return value
    if isinstance(value, list):
        return [_bind_param_value(item, mapping, depth=depth + 1) for item in value]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str) or not k:
                raise RegistryError("guard.params 键必须是非空字符串")
            out[k] = _bind_param_value(v, mapping, depth=depth + 1)
        return out
    raise RegistryError("guard.params 值必须是合法 JSON 标量、列表或对象")


def bind_guard_params(
    params: dict,
    *,
    task_id: str,
    task_title: str,
    task_status: str,
    actor_name: str,
) -> dict:
    """Substitute ``$task.id``, ``$task.title``, ``$task.status``, and ``$actor`` in string leaves."""
    if not isinstance(params, dict):
        raise RegistryError("guard.params 必须是对象")
    mapping = {
        "$task.id": "" if task_id is None else str(task_id),
        "$task.title": "" if task_title is None else str(task_title),
        "$task.status": "" if task_status is None else str(task_status),
        "$actor": "" if actor_name is None else str(actor_name),
    }
    return _bind_param_value(params, mapping, depth=0)


def _world_guard(action: str, op: Any, params: Any, has_world: bool) -> dict[str, Any]:
    if not has_world:
        raise RegistryError(f"Task 转换 {action} 配置了 world guard，但场景未声明 config.world")
    if not isinstance(op, str) or not _OP_RE.fullmatch(op):
        raise RegistryError(f"Task 转换 {action} 的 guard.op 不合法: {op!r}")
    return {"type": "world", "op": op, "params": _normalize_params(action, params)}


def _task_guard(action: str, guard: dict) -> dict[str, Any]:
    unknown = set(guard) - {"type", *_TASK_GUARD_FIELDS}
    if unknown:
        raise RegistryError(f"Task 转换 {action} 的 task guard 包含未知字段: {sorted(unknown)}")
    if not any(field in guard for field in _TASK_GUARD_FIELDS):
        raise RegistryError(f"Task 转换 {action} 的 task guard 至少需要一个过滤条件")
    normalized: dict[str, Any] = {"type": "task"}
    for field in ("template", "tag"):
        if field not in guard:
            continue
        value = guard[field]
        if not isinstance(value, str) or not _GUARD_NAME_RE.fullmatch(value):
            raise RegistryError(f"Task 转换 {action} 的 task guard.{field} 不合法")
        normalized[field] = value
    if "state" in guard:
        state_name = guard["state"]
        if not isinstance(state_name, str) or not STATE_NAME_RE.fullmatch(state_name):
            raise RegistryError(f"Task 转换 {action} 的 task guard.state 不合法")
        normalized["state"] = state_name
    if "phase" in guard:
        phase = guard["phase"]
        if phase not in PHASES:
            raise RegistryError(f"Task 转换 {action} 的 task guard.phase 必须是 {PHASES}")
        normalized["phase"] = phase
    if "count_gte" in guard:
        count = guard["count_gte"]
        if type(count) is not int or count < 1:
            raise RegistryError(f"Task 转换 {action} 的 task guard.count_gte 必须是正整数")
        normalized["count_gte"] = count
    return normalized


def _normalize_guard(action: str, guard: Any, *, has_world: bool, depth: int) -> dict[str, Any]:
    if depth > _MAX_GUARD_DEPTH:
        raise RegistryError(f"Task 转换 {action} 的 guard 嵌套超过 {_MAX_GUARD_DEPTH} 层")
    if isinstance(guard, str):
        return _world_guard(action, guard, {}, has_world)
    if not isinstance(guard, dict):
        raise RegistryError(f"Task 转换 {action} 的 guard 必须是操作名或对象")
    if "all_of" in guard or "any_of" in guard:
        if "all_of" in guard and "any_of" in guard:
            raise RegistryError(f"Task 转换 {action} 的 guard 不能同时包含 all_of 与 any_of")
        key = "all_of" if "all_of" in guard else "any_of"
        if set(guard) != {key}:
            raise RegistryError(f"Task 转换 {action} 的 guard 不能混合 {key} 与其他字段")
        items = guard[key]
        if not isinstance(items, list) or not items:
            raise RegistryError(f"Task 转换 {action} 的 guard.{key} 必须是非空列表")
        return {
            key: [
                _normalize_guard(action, item, has_world=has_world, depth=depth + 1)
                for item in items
            ]
        }
    gtype = guard.get("type")
    if gtype == "file":
        raise RegistryError(f"Task 转换 {action} 不再支持 file guard")
    if gtype == "world":
        unknown = set(guard) - {"type", "op", "params"}
        if unknown:
            raise RegistryError(f"Task 转换 {action} 的 guard 包含未知字段: {sorted(unknown)}")
        return _world_guard(action, guard.get("op"), guard.get("params", {}), has_world)
    if gtype == "task":
        return _task_guard(action, guard)
    raise RegistryError(f"Task 转换 {action} 的 guard.type 不支持: {gtype!r}")


def _read_member_policy(spec: dict) -> str:
    policy = spec.get("member_policy", "retain")
    if not isinstance(policy, str) or policy not in MEMBER_POLICIES:
        raise RegistryError(
            "task_machine.member_policy 仅支持 %s: %r" % (", ".join(sorted(MEMBER_POLICIES)), policy)
        )
    return policy


def _default_machine(max_claims: Any, member_policy: str) -> dict[str, Any]:
    normalized = deepcopy(DEFAULT_TASK_MACHINE)
    normalized["max_claims_per_turn"] = max_claims
    normalized["member_policy"] = member_policy
    return normalized


def _normalize_from(action: str, from_raw: Any, states: dict[str, dict[str, Any]]) -> list[str]:
    if isinstance(from_raw, str):
        from_list = [from_raw]
    elif isinstance(from_raw, list):
        from_list = list(from_raw)
    else:
        raise RegistryError(f"Task 转换 {action} 的 from 必须是非空状态或状态列表")
    if (
        not from_list
        or any(not isinstance(item, str) or not item or item not in states for item in from_list)
    ):
        raise RegistryError(f"Task 转换 {action} 的 from 必须是非空有效状态或状态列表")
    return _dedupe(from_list)


def validate_task_machine(
    spec: Any,
    *,
    groups: set[str],
    agent_names: set[str],
    channel_names: set[str] | None = None,
    has_world: bool = False,
) -> dict[str, Any]:
    """Validate and normalize ``config.task_machine``.

    Omitted spec becomes the default open → claimed → done machine.
    ``channel_names`` is accepted and ignored: file guards are not part of v3.
    """
    del channel_names
    if spec is None:
        return deepcopy(DEFAULT_TASK_MACHINE)
    if not isinstance(spec, dict):
        raise RegistryError("task_machine 必须是对象")
    if "initial" in spec:
        raise RegistryError("task_machine 不再支持 initial，初始状态由唯一的 unassigned 相位推导")
    if "preset" in spec or "workflow" in spec:
        raise RegistryError("task_machine 不再支持 workflow.preset，请只声明 states 与 transitions")
    allowed_top = {"max_claims_per_turn", "member_policy", "states", "transitions"}
    unknown_top = set(spec) - allowed_top
    if unknown_top:
        raise RegistryError(f"task_machine 包含未知字段: {sorted(unknown_top)}")

    max_claims = spec.get("max_claims_per_turn", 1)
    if max_claims is not None and (type(max_claims) is not int or max_claims < 1):
        raise RegistryError("task_machine.max_claims_per_turn 必须是正整数或 null")
    member_policy = _read_member_policy(spec)
    if "states" not in spec and "transitions" not in spec:
        return _default_machine(max_claims, member_policy)

    raw_states = spec.get("states")
    if not isinstance(raw_states, dict) or not raw_states:
        raise RegistryError("task_machine.states 必须是非空对象")
    states: dict[str, dict[str, Any]] = {}
    for state_name, state_def in raw_states.items():
        if not isinstance(state_name, str) or not STATE_NAME_RE.fullmatch(state_name):
            raise RegistryError(f"Task 状态名不合法: {state_name!r}")
        if isinstance(state_def, str):
            if state_def not in PHASES:
                raise RegistryError(f"Task 状态 {state_name} 的 phase 必须是 {PHASES}")
            states[state_name] = {"phase": state_def}
            continue
        if not isinstance(state_def, dict):
            raise RegistryError(f"Task 状态 {state_name} 必须是相位字符串或对象")
        if "requires_assignee" in state_def:
            raise RegistryError(f"Task 状态 {state_name} 不再支持 requires_assignee，由 phase 推导")
        unknown_state = set(state_def) - {"phase", "wake"}
        if unknown_state:
            raise RegistryError(f"Task 状态 {state_name} 包含未知字段: {sorted(unknown_state)}")
        phase = state_def.get("phase")
        if phase not in PHASES:
            raise RegistryError(f"Task 状态 {state_name} 的 phase 必须是 {PHASES}")
        entry: dict[str, Any] = {"phase": phase}
        if "wake" in state_def:
            if phase != "active":
                raise RegistryError(f"Task 状态 {state_name} 的 wake 仅允许配置在 active 相位")
            entry["wake"] = _normalize_actor_selectors(
                state_def.get("wake"),
                allow_special=set(BUILTIN_STATE_WAKE),
                groups=groups,
                agent_names=agent_names,
                label=f"state.{state_name}.wake",
                allow_wildcard=False,
            )
        states[state_name] = entry

    unassigned = [name for name, cfg in states.items() if cfg["phase"] == "unassigned"]
    if len(unassigned) != 1:
        raise RegistryError("task_machine.states 必须有且仅有一个 unassigned 相位状态")
    if not any(cfg["phase"] == "terminal" for cfg in states.values()):
        raise RegistryError("task_machine.states 至少需要一个 terminal 相位状态")

    raw_transitions = spec.get("transitions")
    if not isinstance(raw_transitions, dict) or not raw_transitions:
        raise RegistryError("task_machine.transitions 必须是非空对象")
    allowed_trans_keys = {"from", "to", "by", "guard"}
    removed_trans_keys = {"assignee", "wake", "counts_as_claim"}
    transitions: dict[str, dict[str, Any]] = {}
    for action, transition in raw_transitions.items():
        if not isinstance(action, str) or not ACTION_NAME_RE.fullmatch(action):
            raise RegistryError(f"Task 转换动作名不合法: {action!r}")
        if not isinstance(transition, dict):
            raise RegistryError(f"Task 转换 {action} 必须是对象")
        removed = set(transition) & removed_trans_keys
        if removed:
            raise RegistryError(
                f"Task 转换 {action} 不再支持字段 {sorted(removed)}，负责人与认领由相位推导，唤醒请配置在 active 状态上"
            )
        unknown_trans = set(transition) - allowed_trans_keys
        if unknown_trans:
            raise RegistryError(f"Task 转换 {action} 包含未知字段: {sorted(unknown_trans)}")
        from_list = _normalize_from(action, transition.get("from"), states)
        from_phases = {states[item]["phase"] for item in from_list}
        if "unassigned" in from_phases and len(from_phases) > 1:
            raise RegistryError(f"Task 转换 {action} 的 from 不能混合 unassigned 与其他相位")
        to_state = transition.get("to")
        if not isinstance(to_state, str) or to_state not in states:
            raise RegistryError(f"Task 转换 {action} 的 to 必须是有效状态")
        from_unassigned = from_phases == {"unassigned"}
        if from_unassigned and states[to_state]["phase"] == "unassigned":
            raise RegistryError(f"Task 转换 {action} 不允许从 unassigned 自转换到 unassigned")
        if "by" not in transition:
            by_list = ["eligible"] if from_unassigned else ["assignee"]
        else:
            by_list = _normalize_actor_selectors(
                transition.get("by"),
                allow_special=set(BUILTIN_BY),
                groups=groups,
                agent_names=agent_names,
                label=f"transition.{action}.by",
                allow_wildcard=False,
            )
            if from_unassigned and "assignee" in by_list:
                raise RegistryError(f"Task 转换 {action} 的起点为 unassigned，by 不能包含 assignee")
        entry = {"from": from_list, "to": to_state, "by": by_list}
        if "guard" in transition:
            entry["guard"] = _normalize_guard(
                action,
                transition.get("guard"),
                has_world=has_world,
                depth=1,
            )
        transitions[action] = entry

    return {
        "max_claims_per_turn": max_claims,
        "member_policy": member_policy,
        "states": states,
        "transitions": transitions,
    }


def actor_matches_selector(
    selector: str,
    *,
    actor: dict[str, Any],
    task: dict[str, Any] | None = None,
    is_member: bool = True,
) -> bool:
    """Evaluate one principal selector.

    ``system`` stays valid for world role checks. Task ``by`` / ``wake`` lists no longer accept it.
    """
    if selector == "system":
        return bool(actor.get("is_system"))
    if actor.get("is_system"):
        return False
    if selector == "assignee":
        return bool(task and actor.get("agent_id") and task.get("assignee_agent_id") == actor["agent_id"])
    if selector == "eligible":
        if not is_member:
            return False
        eligible = (task or {}).get("eligible")
        if not eligible:
            return True
        return any(
            actor_matches_selector(item, actor=actor, task=task, is_member=is_member)
            for item in eligible
        )
    if selector == "*":
        return bool(is_member)
    if selector.startswith("group:"):
        return is_member and selector[len("group:"):] in (actor.get("group_names") or [])
    if selector.startswith("agent:"):
        return is_member and actor.get("name") == selector[len("agent:"):]
    return False


class TaskStateMachine:
    """Runtime interpreter over a validated ``task_machine`` configuration."""

    def __init__(self, spec: dict[str, Any] | None = None) -> None:
        raw = DEFAULT_TASK_MACHINE if spec is None else spec
        self.spec: dict[str, Any] = deepcopy(raw)
        self.max_claims_per_turn: int | None = self.spec.get("max_claims_per_turn", 1)
        policy = self.spec.get("member_policy", "retain")
        if policy not in MEMBER_POLICIES:
            raise RegistryError(
                "task_machine.member_policy 仅支持 %s: %r" % (", ".join(sorted(MEMBER_POLICIES)), policy)
            )
        self._member_policy = policy
        self.states: dict[str, dict[str, Any]] = self.spec["states"]
        self.transitions: dict[str, dict[str, Any]] = self.spec["transitions"]
        unassigned = [name for name, cfg in self.states.items() if cfg.get("phase") == "unassigned"]
        if len(unassigned) != 1:
            raise RegistryError("task_machine.states 必须有且仅有一个 unassigned 相位状态")
        self.initial: str = unassigned[0]

    def member_policy(self) -> str:
        return self._member_policy

    def phase_of(self, state_name: str) -> str:
        if state_name not in self.states:
            raise RegistryError(f"未知 Task 状态: {state_name}")
        return self.states[state_name]["phase"]

    def requires_assignee(self, state_name: str) -> bool:
        return self.phase_of(state_name) == "active"

    def is_unassigned(self, state_name: str) -> bool:
        return self.phase_of(state_name) == "unassigned"

    def is_active(self, state_name: str) -> bool:
        return self.phase_of(state_name) == "active"

    def is_terminal(self, state_name: str) -> bool:
        return self.phase_of(state_name) == "terminal"

    def first_active_state(self) -> str:
        for name, cfg in self.states.items():
            if cfg["phase"] == "active":
                return name
        raise RegistryError("task_machine 缺少 active 相位状态")

    def assignee_rule_for(self, action: str) -> str:
        trans = self.transitions.get(action)
        if trans is None:
            raise RegistryError(f"未知 Task 转换动作: {action}")
        if all(self.phase_of(item) == "unassigned" for item in trans["from"]) and self.phase_of(trans["to"]) == "active":
            return "set_caller"
        if self.phase_of(trans["to"]) == "unassigned":
            return "clear"
        return "keep"

    def is_eligible(self, actor: dict[str, Any], task: dict[str, Any], *, is_member: bool = True) -> bool:
        return actor_matches_selector("eligible", actor=actor, task=task, is_member=is_member)

    def matches_by(
        self,
        action: str,
        *,
        actor: dict[str, Any],
        task: dict[str, Any],
        is_member: bool = True,
    ) -> bool:
        trans = self.transitions.get(action)
        if trans is None:
            return False
        if actor.get("is_system"):
            return True
        return any(actor_matches_selector(item, actor=actor, task=task, is_member=is_member) for item in trans["by"])

    def can_transition(
        self,
        action: str,
        *,
        actor: dict[str, Any],
        task: dict[str, Any],
        is_member: bool = True,
    ) -> tuple[bool, str]:
        trans = self.transitions.get(action)
        if trans is None:
            return False, f"未知 Task 转换动作: {action}"
        if not self.matches_by(action, actor=actor, task=task, is_member=is_member):
            return False, f"当前角色无权执行任务动作 {action}"
        if task["status"] not in trans["from"]:
            return False, f"任务当前状态 {task['status']} 不允许执行 {action}"
        return True, ""

    def is_claim_transition(self, action: str) -> bool:
        return action in self.transitions and self.assignee_rule_for(action) == "set_caller"

    def transition_spec(self, action: str) -> dict[str, Any]:
        if action not in self.transitions:
            raise RegistryError(f"未知 Task 转换动作: {action}")
        return deepcopy(self.transitions[action])

    def wake_targets(self, state_name: str) -> list[str]:
        phase = self.phase_of(state_name)
        if phase in ("unassigned", "terminal"):
            return []
        state = self.states[state_name]
        if "wake" in state:
            return list(state["wake"])
        return ["assignee"]

    def wake_for_state(self, state_name: str) -> list[str]:
        return self.wake_targets(state_name)

    def schema_dict(self) -> dict[str, Any]:
        return {
            "max_claims_per_turn": self.max_claims_per_turn,
            "member_policy": self.member_policy(),
            "initial": self.initial,
            "states": deepcopy(self.states),
            "transitions": deepcopy(self.transitions),
        }

    def schema_for_actor(self, actor: dict[str, Any]) -> dict[str, Any]:
        """Return a self-discovery summary of states and transitions for ``task-schema``."""
        actions = {}
        for action, trans in self.transitions.items():
            actions[action] = {
                "from": list(trans["from"]),
                "to": trans["to"],
                "to_phase": self.phase_of(trans["to"]),
                "by": list(trans["by"]),
                "is_claim": self.is_claim_transition(action),
                "has_guard": "guard" in trans,
            }
        schema = self.schema_dict()
        schema["actor"] = {
            "name": actor.get("name"),
            "groups": list(actor.get("group_names") or []),
        }
        schema["transitions"] = actions
        return schema
