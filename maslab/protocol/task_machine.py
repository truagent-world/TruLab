"""Scenario-configurable task state machine projected onto three kernel phases."""
from __future__ import annotations

from copy import deepcopy
import re
from typing import Any

from maslab.protocol.errors import RegistryError


PHASES = ("unassigned", "active", "terminal")
PHASE_TO_NATIVE = {
    "unassigned": "todo",
    "active": "in_progress",
    "terminal": "done",
}
STATE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
ACTION_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
ASSIGNEE_RULES = {"keep", "set_caller", "clear", "set_target"}
BUILTIN_BY = {"member", "eligible", "assignee", "system"}
BUILTIN_WAKE = {"assignee", "board"}

DEFAULT_TASK_MACHINE: dict[str, Any] = {
    "max_claims_per_turn": 1,
    "initial": "open",
    "states": {
        "open": {"phase": "unassigned", "requires_assignee": False},
        "claimed": {"phase": "active", "requires_assignee": True},
        "done": {"phase": "terminal", "requires_assignee": False},
    },
    "transitions": {
        "claim": {
            "from": ["open"],
            "to": "claimed",
            "by": ["eligible"],
            "assignee": "set_caller",
            "wake": ["assignee"],
            "counts_as_claim": True,
        },
        "release": {
            "from": ["claimed"],
            "to": "open",
            "by": ["assignee"],
            "assignee": "clear",
            "wake": ["board"],
            "counts_as_claim": False,
        },
        "complete": {
            "from": ["claimed"],
            "to": "done",
            "by": ["assignee"],
            "assignee": "keep",
            "wake": [],
            "counts_as_claim": False,
        },
    },
}


def validate_selectors(
    selectors: Any,
    *,
    groups: set[str],
    agent_names: set[str],
    label: str = "eligible",
) -> list[str] | None:
    """Validate optional task eligibility selectors (`group:<name>` or `agent:<name>`)."""
    if selectors is None:
        return None
    if not isinstance(selectors, list) or not selectors:
        raise RegistryError(f"{label} 必须是非空字符串列表")
    normalized: list[str] = []
    for raw in selectors:
        if not isinstance(raw, str) or ":" not in raw:
            raise RegistryError(f"{label} 选择器格式不合法（须为 group:<名> 或 agent:<名>）: {raw!r}")
        kind, name = raw.split(":", 1)
        if kind == "group":
            if name not in groups:
                raise RegistryError(f"{label} 引用了未知 Group: {name}")
        elif kind == "agent":
            if name not in agent_names:
                raise RegistryError(f"{label} 引用了未知 Agent: {name}")
        else:
            raise RegistryError(f"{label} 不支持的选择器前缀: {raw!r}")
        if raw not in normalized:
            normalized.append(raw)
    return normalized


def _validate_principal_ref(
    token: Any,
    *,
    builtins: set[str],
    groups: set[str],
    agent_names: set[str],
    label: str,
) -> str:
    if not isinstance(token, str) or not token.strip():
        raise RegistryError(f"{label} 必须是非空字符串")
    if token in builtins:
        return token
    if ":" in token:
        kind, name = token.split(":", 1)
        if kind == "group" and name in groups:
            return token
        if kind == "agent" and name in agent_names:
            return token
    raise RegistryError(f"{label} 包含无效或未知目标: {token!r}")


def validate_task_machine(
    spec: Any,
    *,
    groups: set[str],
    agent_names: set[str],
    has_world: bool = False,
) -> dict[str, Any]:
    """Validate and normalize scenario `config.task_machine`."""
    if spec is None:
        return deepcopy(DEFAULT_TASK_MACHINE)
    if not isinstance(spec, dict):
        raise RegistryError("task_machine 必须是对象")
    allowed_top = {"max_claims_per_turn", "initial", "states", "transitions"}
    unknown_top = set(spec) - allowed_top
    if unknown_top:
        raise RegistryError(f"task_machine 包含未知字段: {sorted(unknown_top)}")

    max_claims = spec.get("max_claims_per_turn", 1)
    if max_claims is not None and (type(max_claims) is not int or max_claims < 1):
        raise RegistryError("task_machine.max_claims_per_turn 必须是正整数或 null")

    if "states" not in spec and "transitions" not in spec and "initial" not in spec:
        normalized = deepcopy(DEFAULT_TASK_MACHINE)
        normalized["max_claims_per_turn"] = max_claims
        return normalized

    raw_states = spec.get("states")
    if not isinstance(raw_states, dict) or not raw_states:
        raise RegistryError("task_machine.states 必须是非空对象")
    states: dict[str, dict[str, Any]] = {}
    for sname, sdef in raw_states.items():
        if not isinstance(sname, str) or not STATE_NAME_RE.fullmatch(sname):
            raise RegistryError(f"Task 状态名不合法: {sname!r}")
        if not isinstance(sdef, dict) or set(sdef) - {"phase", "requires_assignee"}:
            raise RegistryError(f"Task 状态 {sname} 字段不合法")
        phase = sdef.get("phase")
        if phase not in PHASES:
            raise RegistryError(f"Task 状态 {sname} 的 phase 必须是 {PHASES}")
        default_req = phase == "active"
        req = sdef.get("requires_assignee", default_req)
        if not isinstance(req, bool):
            raise RegistryError(f"Task 状态 {sname} 的 requires_assignee 必须是布尔值")
        if phase == "unassigned" and req:
            raise RegistryError(f"unassigned 相位状态 {sname} 不允许 requires_assignee=true")
        states[sname] = {"phase": phase, "requires_assignee": req}

    initial = spec.get("initial")
    if not isinstance(initial, str) or initial not in states:
        raise RegistryError("task_machine.initial 必须是已声明的状态")
    if states[initial]["phase"] != "unassigned":
        raise RegistryError("task_machine.initial 必须属于 unassigned 相位")
    if not any(s["phase"] == "terminal" for s in states.values()):
        raise RegistryError("task_machine.states 至少需要一个 terminal 相位状态")

    raw_transitions = spec.get("transitions")
    if not isinstance(raw_transitions, dict) or not raw_transitions:
        raise RegistryError("task_machine.transitions 必须是非空对象")
    allowed_trans_keys = {"from", "to", "by", "assignee", "wake", "counts_as_claim", "guard"}
    transitions: dict[str, dict[str, Any]] = {}
    for action, tdef in raw_transitions.items():
        if not isinstance(action, str) or not ACTION_NAME_RE.fullmatch(action):
            raise RegistryError(f"Task 转换动作名不合法: {action!r}")
        if not isinstance(tdef, dict) or set(tdef) - allowed_trans_keys:
            raise RegistryError(f"Task 转换 {action} 字段不合法")
        from_raw = tdef.get("from")
        if not isinstance(from_raw, list) or not from_raw or any(not isinstance(s, str) or s not in states for s in from_raw):
            raise RegistryError(f"Task 转换 {action} 的 from 必须是非空有效状态列表")
        to_state = tdef.get("to")
        if not isinstance(to_state, str) or to_state not in states:
            raise RegistryError(f"Task 转换 {action} 的 to 必须是有效状态")
        by_raw = tdef.get("by")
        if not isinstance(by_raw, list) or not by_raw:
            raise RegistryError(f"Task 转换 {action} 的 by 必须是非空权限列表")
        by_list = [
            _validate_principal_ref(item, builtins=BUILTIN_BY, groups=groups, agent_names=agent_names, label=f"transition.{action}.by")
            for item in by_raw
        ]
        assignee_rule = tdef.get("assignee", "keep")
        if assignee_rule not in ASSIGNEE_RULES:
            raise RegistryError(f"Task 转换 {action} 的 assignee 必须是 {sorted(ASSIGNEE_RULES)}")
        if states[to_state]["phase"] == "unassigned" and assignee_rule in {"set_caller", "set_target"}:
            raise RegistryError(f"Task 转换 {action} 目标为 unassigned，不允许 {assignee_rule}")
        if states[to_state]["requires_assignee"] and assignee_rule == "clear":
            raise RegistryError(f"Task 转换 {action} 目标要求负责人，不允许 clear")

        wake_raw = tdef.get("wake", [])
        if not isinstance(wake_raw, list):
            raise RegistryError(f"Task 转换 {action} 的 wake 必须是列表")
        wake_list = [
            _validate_principal_ref(item, builtins=BUILTIN_WAKE, groups=groups, agent_names=agent_names, label=f"transition.{action}.wake")
            for item in wake_raw
        ]
        default_counts = (
            all(states[s]["phase"] == "unassigned" for s in from_raw)
            and states[to_state]["phase"] == "active"
            and assignee_rule == "set_caller"
        )
        counts_as_claim = tdef.get("counts_as_claim", default_counts)
        if not isinstance(counts_as_claim, bool):
            raise RegistryError(f"Task 转换 {action} 的 counts_as_claim 必须是布尔值")

        guard = tdef.get("guard")
        norm_guard = None
        if guard is not None:
            if not isinstance(guard, dict) or set(guard) - {"type", "op", "params"}:
                raise RegistryError(f"Task 转换 {action} 的 guard 字段不合法")
            if guard.get("type") != "world":
                raise RegistryError(f"Task 转换 {action} 的 guard.type 目前仅支持 world")
            if not has_world:
                raise RegistryError(f"Task 转换 {action} 配置了 world guard，但场景未声明 config.world")
            op_name = guard.get("op")
            if not isinstance(op_name, str) or not op_name.strip():
                raise RegistryError(f"Task 转换 {action} 的 guard.op 不能为空")
            gparams = guard.get("params", {})
            if not isinstance(gparams, dict):
                raise RegistryError(f"Task 转换 {action} 的 guard.params 必须是对象")
            norm_guard = {"type": "world", "op": op_name.strip(), "params": dict(gparams)}

        entry: dict[str, Any] = {
            "from": list(dict.fromkeys(from_raw)),
            "to": to_state,
            "by": list(dict.fromkeys(by_list)),
            "assignee": assignee_rule,
            "wake": list(dict.fromkeys(wake_list)),
            "counts_as_claim": counts_as_claim,
        }
        if norm_guard is not None:
            entry["guard"] = norm_guard
        transitions[action] = entry

    return {
        "max_claims_per_turn": max_claims,
        "initial": initial,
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
    """Evaluate a single principal selector (`member`/`eligible`/`assignee`/`system`/`group:*`/`agent:*`)."""
    if selector == "system":
        return bool(actor.get("is_system"))
    if actor.get("is_system"):
        return False
    if selector == "member":
        return is_member
    if selector == "assignee":
        return bool(task and actor.get("agent_id") and task.get("assignee_agent_id") == actor["agent_id"])
    if selector == "eligible":
        if not is_member:
            return False
        eligible = (task or {}).get("eligible")
        if not eligible:
            return True
        return any(actor_matches_selector(sel, actor=actor, task=task, is_member=is_member) for sel in eligible)
    if selector.startswith("group:"):
        return is_member and selector[6:] in (actor.get("group_names") or [])
    if selector.startswith("agent:"):
        return is_member and actor.get("name") == selector[6:]
    return False


class TaskStateMachine:
    """Runtime interpreter over a validated `task_machine` configuration."""

    def __init__(self, spec: dict[str, Any] | None = None) -> None:
        raw = DEFAULT_TASK_MACHINE if spec is None else spec
        self.spec: dict[str, Any] = deepcopy(raw)
        self.max_claims_per_turn: int | None = self.spec.get("max_claims_per_turn", 1)
        self.initial: str = self.spec["initial"]
        self.states: dict[str, dict[str, Any]] = self.spec["states"]
        self.transitions: dict[str, dict[str, Any]] = self.spec["transitions"]

    def phase_of(self, state_name: str) -> str:
        if state_name not in self.states:
            raise RegistryError(f"未知 Task 状态: {state_name}")
        return self.states[state_name]["phase"]

    def requires_assignee(self, state_name: str) -> bool:
        if state_name not in self.states:
            raise RegistryError(f"未知 Task 状态: {state_name}")
        return bool(self.states[state_name].get("requires_assignee", False))

    def is_unassigned(self, state_name: str) -> bool:
        return self.phase_of(state_name) == "unassigned"

    def is_terminal(self, state_name: str) -> bool:
        return self.phase_of(state_name) == "terminal"

    def first_active_state(self) -> str:
        for name, cfg in self.states.items():
            if cfg["phase"] == "active":
                return name
        raise RegistryError("task_machine 缺少 active 相位状态")

    def is_eligible(self, actor: dict[str, Any], task: dict[str, Any], *, is_member: bool = True) -> bool:
        return actor_matches_selector("eligible", actor=actor, task=task, is_member=is_member)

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
        if not any(actor_matches_selector(sel, actor=actor, task=task, is_member=is_member) for sel in trans["by"]):
            return False, f"当前角色无权执行任务动作 {action}"
        if task["status"] not in trans["from"]:
            return False, f"任务当前状态 {task['status']} 不允许执行 {action}"
        return True, ""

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
        return any(actor_matches_selector(sel, actor=actor, task=task, is_member=is_member) for sel in trans["by"])

    def is_claim_transition(self, action: str) -> bool:
        trans = self.transitions.get(action)
        return bool(trans and trans.get("counts_as_claim"))

    def schema_for_actor(self, actor: dict[str, Any]) -> dict[str, Any]:
        """Return a self-discovery summary of states and transitions for `task-schema`."""
        actions = {}
        for action, trans in self.transitions.items():
            actions[action] = {
                "from": list(trans["from"]),
                "to": trans["to"],
                "to_phase": self.phase_of(trans["to"]),
                "by": list(trans["by"]),
                "assignee": trans["assignee"],
                "counts_as_claim": bool(trans.get("counts_as_claim")),
                "has_guard": "guard" in trans,
            }
        return {
            "actor": {
                "name": actor.get("name"),
                "groups": list(actor.get("group_names") or []),
            },
            "max_claims_per_turn": self.max_claims_per_turn,
            "initial": self.initial,
            "states": deepcopy(self.states),
            "transitions": actions,
        }
