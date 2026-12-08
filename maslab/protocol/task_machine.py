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
BUILTIN_BY = {"eligible", "assignee"}
BUILTIN_STATE_WAKE = {"assignee"}
_REMOVED_SELECTORS = {"board", "member", "system"}
_FILE_GUARD_BUCKETS = {"public", "channels", "sources"}
_MAX_FILE_PATH = 1024
_MAX_CONTAINS_BYTES = 4096

DEFAULT_TASK_MACHINE: dict[str, Any] = {
    "max_claims_per_turn": 1,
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
    if token in _REMOVED_SELECTORS:
        raise RegistryError(f"{label} 不再支持选择器 {token!r}")
    if token in builtins:
        return token
    if ":" in token:
        kind, name = token.split(":", 1)
        if kind == "group":
            if name not in groups:
                raise RegistryError(f"{label} 引用了未知 Group: {name}")
            return token
        if kind == "agent":
            if name not in agent_names:
                raise RegistryError(f"{label} 引用了未知 Agent: {name}")
            return token
    raise RegistryError(f"{label} 包含无效或未知目标: {token!r}")


def _dedupe(items: list[str]) -> list[str]:
    normalized: list[str] = []
    for item in items:
        if item not in normalized:
            normalized.append(item)
    return normalized


def _normalize_selector_list(
    raw: Any,
    *,
    builtins: set[str],
    groups: set[str],
    agent_names: set[str],
    label: str,
) -> list[str]:
    if not isinstance(raw, list) or not raw:
        raise RegistryError(f"{label} 必须是非空列表")
    return _dedupe(
        [
            _validate_principal_ref(
                item,
                builtins=builtins,
                groups=groups,
                agent_names=agent_names,
                label=label,
            )
            for item in raw
        ]
    )


def _validate_file_guard_path(
    value: Any,
    *,
    action: str,
    channel_names: set[str] | None,
    agent_names: set[str],
) -> str:
    label = f"Task 转换 {action} 的 guard.path"
    if (
        not isinstance(value, str)
        or not value
        or "\\" in value
        or "\x00" in value
        or ":" in value
        or len(value) > _MAX_FILE_PATH
        or value.startswith("/")
    ):
        raise RegistryError(f"{label} 必须是相对 POSIX 路径")
    parts = value.split("/")
    if any(part in ("", ".", "..") or part.startswith(".") for part in parts):
        raise RegistryError(f"{label} 不允许绝对路径、隐藏文件或路径穿越: {value}")
    bucket = parts[0]
    if bucket not in _FILE_GUARD_BUCKETS:
        raise RegistryError(f"{label} 必须位于 public/、channels/ 或 sources/ 内: {value}")
    if bucket == "public":
        if len(parts) < 2:
            raise RegistryError(f"{label} 缺少文件名: {value}")
        return value
    if len(parts) < 3:
        raise RegistryError(f"{label} 缺少文件名: {value}")
    if bucket == "channels":
        if channel_names is not None and parts[1] not in channel_names:
            raise RegistryError(f"{label} 引用了未知 Channel: {parts[1]}")
        return value
    if parts[1] not in agent_names:
        raise RegistryError(f"{label} 引用了未知 Agent: {parts[1]}")
    return value


def _normalize_guard(
    action: str,
    guard: Any,
    *,
    has_world: bool,
    channel_names: set[str] | None,
    agent_names: set[str],
) -> dict[str, Any]:
    if isinstance(guard, str):
        op_name = guard.strip()
        if not op_name:
            raise RegistryError(f"Task 转换 {action} 的 guard 不能为空")
        if not has_world:
            raise RegistryError(f"Task 转换 {action} 配置了 world guard，但场景未声明 config.world")
        return {"type": "world", "op": op_name, "params": {}}
    if not isinstance(guard, dict):
        raise RegistryError(f"Task 转换 {action} 的 guard 必须是操作名或对象")
    gtype = guard.get("type")
    if gtype == "world":
        unknown = set(guard) - {"type", "op", "params"}
        if unknown:
            raise RegistryError(f"Task 转换 {action} 的 guard 包含未知字段: {sorted(unknown)}")
        if not has_world:
            raise RegistryError(f"Task 转换 {action} 配置了 world guard，但场景未声明 config.world")
        op_name = guard.get("op")
        if not isinstance(op_name, str) or not op_name.strip():
            raise RegistryError(f"Task 转换 {action} 的 guard.op 不能为空")
        params = guard.get("params", {})
        if not isinstance(params, dict):
            raise RegistryError(f"Task 转换 {action} 的 guard.params 必须是对象")
        return {"type": "world", "op": op_name.strip(), "params": dict(params)}
    if gtype == "file":
        unknown = set(guard) - {"type", "path", "exists", "contains", "min_bytes"}
        if unknown:
            raise RegistryError(f"Task 转换 {action} 的 guard 包含未知字段: {sorted(unknown)}")
        path = _validate_file_guard_path(
            guard.get("path"),
            action=action,
            channel_names=channel_names,
            agent_names=agent_names,
        )
        if "exists" in guard and not isinstance(guard["exists"], bool):
            raise RegistryError(f"Task 转换 {action} 的 guard.exists 必须是布尔值")
        contains = guard.get("contains")
        if "contains" in guard and (not isinstance(contains, str) or not contains):
            raise RegistryError(f"Task 转换 {action} 的 guard.contains 必须是非空字符串")
        if isinstance(contains, str) and len(contains.encode("utf-8")) > _MAX_CONTAINS_BYTES:
            raise RegistryError(f"Task 转换 {action} 的 guard.contains 不能超过 {_MAX_CONTAINS_BYTES} 字节")
        min_bytes = guard.get("min_bytes")
        if "min_bytes" in guard and (type(min_bytes) is not int or min_bytes < 0):
            raise RegistryError(f"Task 转换 {action} 的 guard.min_bytes 必须是非负整数")
        if guard.get("exists") is False and ("contains" in guard or "min_bytes" in guard):
            raise RegistryError(f"Task 转换 {action} 的 guard.exists=false 不能与内容或大小条件同用")
        normalized: dict[str, Any] = {"type": "file", "path": path}
        if "exists" in guard:
            normalized["exists"] = guard["exists"]
        elif "contains" not in guard and "min_bytes" not in guard:
            normalized["exists"] = True
        if "contains" in guard:
            normalized["contains"] = contains
        if "min_bytes" in guard:
            normalized["min_bytes"] = min_bytes
        return normalized
    raise RegistryError(f"Task 转换 {action} 的 guard.type 不支持: {gtype!r}")


def _default_machine(max_claims: Any) -> dict[str, Any]:
    normalized = deepcopy(DEFAULT_TASK_MACHINE)
    normalized["max_claims_per_turn"] = max_claims
    return normalized


def validate_task_machine(
    spec: Any,
    *,
    groups: set[str],
    agent_names: set[str],
    channel_names: set[str] | None = None,
    has_world: bool = False,
) -> dict[str, Any]:
    """Validate and normalize scenario `config.task_machine`."""
    if spec is None:
        return deepcopy(DEFAULT_TASK_MACHINE)
    if not isinstance(spec, dict):
        raise RegistryError("task_machine 必须是对象")
    if "initial" in spec:
        raise RegistryError("task_machine 不再支持 initial，初始状态由唯一的 unassigned 相位推导")
    allowed_top = {"max_claims_per_turn", "states", "transitions"}
    unknown_top = set(spec) - allowed_top
    if unknown_top:
        raise RegistryError(f"task_machine 包含未知字段: {sorted(unknown_top)}")

    max_claims = spec.get("max_claims_per_turn", 1)
    if max_claims is not None and (type(max_claims) is not int or max_claims < 1):
        raise RegistryError("task_machine.max_claims_per_turn 必须是正整数或 null")
    if "states" not in spec and "transitions" not in spec:
        return _default_machine(max_claims)

    raw_states = spec.get("states")
    if not isinstance(raw_states, dict) or not raw_states:
        raise RegistryError("task_machine.states 必须是非空对象")
    states: dict[str, dict[str, Any]] = {}
    for sname, sdef in raw_states.items():
        if not isinstance(sname, str) or not STATE_NAME_RE.fullmatch(sname):
            raise RegistryError(f"Task 状态名不合法: {sname!r}")
        if isinstance(sdef, str):
            if sdef not in PHASES:
                raise RegistryError(f"Task 状态 {sname} 的 phase 必须是 {PHASES}")
            states[sname] = {"phase": sdef}
            continue
        if not isinstance(sdef, dict):
            raise RegistryError(f"Task 状态 {sname} 必须是相位字符串或对象")
        if "requires_assignee" in sdef:
            raise RegistryError(f"Task 状态 {sname} 不再支持 requires_assignee，由 phase 推导")
        unknown_state = set(sdef) - {"phase", "wake"}
        if unknown_state:
            raise RegistryError(f"Task 状态 {sname} 包含未知字段: {sorted(unknown_state)}")
        phase = sdef.get("phase")
        if phase not in PHASES:
            raise RegistryError(f"Task 状态 {sname} 的 phase 必须是 {PHASES}")
        entry: dict[str, Any] = {"phase": phase}
        if "wake" in sdef:
            if phase != "active":
                raise RegistryError(f"Task 状态 {sname} 的 wake 仅允许配置在 active 相位")
            entry["wake"] = _normalize_selector_list(
                sdef.get("wake"),
                builtins=BUILTIN_STATE_WAKE,
                groups=groups,
                agent_names=agent_names,
                label=f"state.{sname}.wake",
            )
        states[sname] = entry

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
    for action, tdef in raw_transitions.items():
        if not isinstance(action, str) or not ACTION_NAME_RE.fullmatch(action):
            raise RegistryError(f"Task 转换动作名不合法: {action!r}")
        if not isinstance(tdef, dict):
            raise RegistryError(f"Task 转换 {action} 必须是对象")
        removed = set(tdef) & removed_trans_keys
        if removed:
            raise RegistryError(
                f"Task 转换 {action} 不再支持字段 {sorted(removed)}，负责人与认领由相位推导，唤醒请配置在 active 状态上"
            )
        unknown_trans = set(tdef) - allowed_trans_keys
        if unknown_trans:
            raise RegistryError(f"Task 转换 {action} 包含未知字段: {sorted(unknown_trans)}")
        from_raw = tdef.get("from")
        if (
            not isinstance(from_raw, list)
            or not from_raw
            or any(not isinstance(item, str) or item not in states for item in from_raw)
        ):
            raise RegistryError(f"Task 转换 {action} 的 from 必须是非空有效状态列表")
        from_list = _dedupe(from_raw)
        from_phases = {states[item]["phase"] for item in from_list}
        if "unassigned" in from_phases and len(from_phases) > 1:
            raise RegistryError(f"Task 转换 {action} 的 from 不能混合 unassigned 与其他相位")
        to_state = tdef.get("to")
        if not isinstance(to_state, str) or to_state not in states:
            raise RegistryError(f"Task 转换 {action} 的 to 必须是有效状态")
        from_unassigned = from_phases == {"unassigned"}
        if from_unassigned and states[to_state]["phase"] == "unassigned":
            raise RegistryError(f"Task 转换 {action} 不允许从 unassigned 自转换到 unassigned")
        if "by" not in tdef:
            by_list = ["eligible"] if from_unassigned else ["assignee"]
        else:
            by_list = _normalize_selector_list(
                tdef.get("by"),
                builtins=BUILTIN_BY,
                groups=groups,
                agent_names=agent_names,
                label=f"transition.{action}.by",
            )
            if from_unassigned and "assignee" in by_list:
                raise RegistryError(f"Task 转换 {action} 的起点为 unassigned，by 不能包含 assignee")
        entry = {"from": from_list, "to": to_state, "by": by_list}
        if "guard" in tdef:
            entry["guard"] = _normalize_guard(
                action,
                tdef.get("guard"),
                has_world=has_world,
                channel_names=channel_names,
                agent_names=agent_names,
            )
        transitions[action] = entry

    return {
        "max_claims_per_turn": max_claims,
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
        return any(actor_matches_selector(item, actor=actor, task=task, is_member=is_member) for item in eligible)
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
        self.states: dict[str, dict[str, Any]] = self.spec["states"]
        self.transitions: dict[str, dict[str, Any]] = self.spec["transitions"]
        unassigned = [name for name, cfg in self.states.items() if cfg.get("phase") == "unassigned"]
        if len(unassigned) != 1:
            raise RegistryError("task_machine.states 必须有且仅有一个 unassigned 相位状态")
        self.initial: str = unassigned[0]

    def phase_of(self, state_name: str) -> str:
        if state_name not in self.states:
            raise RegistryError(f"未知 Task 状态: {state_name}")
        return self.states[state_name]["phase"]

    def requires_assignee(self, state_name: str) -> bool:
        return self.phase_of(state_name) == "active"

    def is_unassigned(self, state_name: str) -> bool:
        return self.phase_of(state_name) == "unassigned"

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

    def wake_for_state(self, state_name: str) -> list[str]:
        phase = self.phase_of(state_name)
        if phase in ("unassigned", "terminal"):
            return []
        state = self.states[state_name]
        if "wake" in state:
            return list(state["wake"])
        return ["assignee"]

    def schema_for_actor(self, actor: dict[str, Any]) -> dict[str, Any]:
        """Return a self-discovery summary of states and transitions for `task-schema`."""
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
