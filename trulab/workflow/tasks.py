from __future__ import annotations

"""Channel-free task lifecycle. Task channels appear on first activation."""

from copy import deepcopy
from uuid import uuid4

from trulab.protocol.agents import normalize_selectors
from trulab.protocol.errors import RegistryError
from trulab.protocol.task_machine import (
    TaskStateMachine,
    actor_matches_selector,
    bind_guard_params,
)


FIELDS = {
    "id",
    "title",
    "instruction",
    "status",
    "phase",
    "assignee_agent_id",
    "eligible",
    "template",
    "tags",
    "channel_id",
    "member_policy",
    "active_members",
    "silent_members",
}


def validate(task: dict, machine: TaskStateMachine | None = None) -> None:
    """Reject a task record that is not the v3 canonical shape."""
    if not isinstance(task, dict) or set(task) != FIELDS:
        raise RegistryError("Task 必须包含规范字段且不能包含旧字段")
    if not isinstance(task["id"], str) or not task["id"].startswith("K") or not task["id"][1:]:
        raise RegistryError("Task ID 不合法")
    if any(not isinstance(task[key], str) or not task[key].strip() for key in ("title", "instruction")):
        raise RegistryError("Task 标题和说明不能为空")
    fsm = machine or TaskStateMachine()
    if not isinstance(task["status"], str) or not task["status"]:
        raise RegistryError("Task 状态不合法")
    expected_phase = fsm.phase_of(task["status"])
    if task["phase"] != expected_phase:
        raise RegistryError(f"Task phase {task['phase']} 与状态 {task['status']} 不一致")
    owner = task["assignee_agent_id"]
    if expected_phase == "unassigned":
        if owner is not None:
            raise RegistryError("unassigned 相位 Task 不能有负责人")
    elif expected_phase == "active":
        if not isinstance(owner, str) or not owner:
            raise RegistryError(f"Task 状态 {task['status']} 必须有负责人")
    elif owner is not None and (not isinstance(owner, str) or not owner):
        raise RegistryError("terminal 相位 Task 的负责人必须是非空字符串或 null")
    eligible = task["eligible"]
    if eligible is not None:
        if (
            not isinstance(eligible, list)
            or not eligible
            or not all(isinstance(item, str) and item.strip() for item in eligible)
        ):
            raise RegistryError("Task eligible 必须是 null 或非空选择器列表")
    template = task["template"]
    if template is not None and (not isinstance(template, str) or not template.strip()):
        raise RegistryError("Task template 必须是非空字符串或 null")
    tags = task["tags"]
    if not isinstance(tags, list) or not all(isinstance(item, str) for item in tags):
        raise RegistryError("Task tags 必须是字符串列表")
    channel_id = task["channel_id"]
    if channel_id is not None and (not isinstance(channel_id, str) or not channel_id):
        raise RegistryError("Task channel_id 必须是非空字符串或 null")
    if task["member_policy"] not in ("retain", "strict_replace"):
        raise RegistryError("Task member_policy 仅支持 retain 或 strict_replace")
    for key in ("active_members", "silent_members"):
        members = task[key]
        if not isinstance(members, list) or not all(isinstance(item, str) and item for item in members):
            raise RegistryError(f"Task {key} 必须是 Agent ID 列表")
    if set(task["active_members"]) & set(task["silent_members"]):
        raise RegistryError("Task active_members 与 silent_members 不能重叠")


def _root_body(task: dict) -> str:
    return "\n".join(
        (
            f"Task ID: {task['id']}",
            f"Title: {task['title']}",
            f"Instruction: {task['instruction']}",
            f"Status: {task['status']}",
        )
    )


def _status_body(actor_name: str, action: str, from_status: str, to_status: str, note: str | None) -> str:
    lines = [
        f"Actor: {actor_name}",
        f"Action: {action}",
        f"Status: {from_status} -> {to_status}",
    ]
    if note:
        lines.append(f"Note: {note}")
    return "\n".join(lines)


def _default_actor(state: dict, aid: str | None, *, is_system: bool = False) -> dict:
    if is_system or aid is None:
        return {
            "agent_id": None,
            "name": "system",
            "role": "system",
            "groups": [],
            "group_names": [],
            "is_system": True,
        }
    agent = (state.get("agents") or {}).get(aid)
    if not agent:
        raise RegistryError("Agent 不属于本 Run")
    groups = list(agent.get("groups") or [])
    group_names = []
    known = state.get("groups") or {}
    for gid in groups:
        info = known.get(gid)
        if isinstance(info, dict) and isinstance(info.get("name"), str):
            group_names.append(info["name"])
        elif isinstance(gid, str) and gid not in known:
            group_names.append(gid)
    explicit = agent.get("group_names")
    if isinstance(explicit, list):
        for name in explicit:
            if isinstance(name, str) and name not in group_names:
                group_names.append(name)
    return {
        "agent_id": aid,
        "name": agent["name"],
        "role": agent.get("role", ""),
        "groups": groups,
        "group_names": group_names,
        "is_system": False,
    }


def _agent_names(state: dict) -> set:
    names = set()
    for agent in (state.get("agents") or {}).values():
        if isinstance(agent, dict) and isinstance(agent.get("name"), str):
            names.add(agent["name"])
    return names


def _group_names(state: dict) -> set:
    names = set()
    for info in (state.get("groups") or {}).values():
        if isinstance(info, dict) and isinstance(info.get("name"), str):
            names.add(info["name"])
        elif isinstance(info, str):
            names.add(info)
    return names


def _bump_queue(state: dict) -> None:
    state["task_queue_revision"] = int(state.get("task_queue_revision") or 0) + 1


class Tasks:
    def __init__(self, registry, client, trace=None, *, machine=None, actor_resolver=None, world_checker=None):
        self.registry = registry
        self.client = client
        self.trace = trace
        self._fixed_machine = machine
        self._actor_resolver = actor_resolver
        self._world_checker = world_checker

    def machine(self, state: dict | None = None) -> TaskStateMachine:
        if self._fixed_machine is not None:
            return self._fixed_machine
        data = state if state is not None else self.registry.read()
        spec = (data.get("config") or {}).get("task_machine")
        return TaskStateMachine(spec)

    def _actor(self, state: dict, aid: str | None, *, is_system: bool = False) -> dict:
        if self._actor_resolver is not None:
            return self._actor_resolver(aid, state=state, is_system=is_system)
        return _default_actor(state, aid, is_system=is_system)

    def _publish(self, channel_id: str, body: str, receipt: dict, **meta) -> None:
        publisher = getattr(self.trace, "on_publication", None) if self.trace else None
        if publisher:
            publisher(channel_id, body, receipt, **meta)

    def _flush_publications(self, publications: list) -> None:
        for channel_id, body, receipt, meta in publications:
            self._publish(channel_id, body, receipt, **meta)

    def create(
        self,
        title,
        instruction,
        *,
        request_id=None,
        assignee_agent_id=None,
        eligible=None,
        template=None,
        tags=(),
        requester_agent_id=None,
    ) -> dict:
        if assignee_agent_id is not None and eligible is not None:
            raise RegistryError("Task 不能同时指定 assignee 与 eligible")
        if assignee_agent_id is None and eligible is None:
            raise RegistryError("Task 必须指定 assignee 或 eligible")
        if not isinstance(title, str) or not title.strip() or not isinstance(instruction, str) or not instruction.strip():
            raise RegistryError("标题和任务说明不能为空")
        if template is not None and (not isinstance(template, str) or not template.strip()):
            raise RegistryError("Task template 不合法")
        if isinstance(tags, tuple):
            tags = list(tags)
        if not isinstance(tags, list) or not all(isinstance(item, str) and item.strip() for item in tags):
            raise RegistryError("Task tags 必须是字符串列表")
        request_id = request_id or str(uuid4())
        publications: list = []
        with self.registry.transaction() as state:
            if assignee_agent_id is not None and assignee_agent_id not in (state.get("agents") or {}):
                raise RegistryError("负责人不属于本 Run")
            if requester_agent_id is not None and requester_agent_id not in (state.get("agents") or {}):
                raise RegistryError("请求者不存在")
            norm_eligible = None
            if eligible is not None:
                norm_eligible = normalize_selectors(
                    list(eligible),
                    groups=_group_names(state),
                    agent_names=_agent_names(state),
                    allow_wildcard=True,
                    label="Task eligible",
                )
            snapshot = {
                "kind": "create_task",
                "title": title,
                "instruction": instruction,
                "assignee_agent_id": assignee_agent_id,
                "eligible": norm_eligible,
                "template": template,
                "tags": list(tags),
                "requester_agent_id": requester_agent_id,
            }
            operations = state.setdefault("operations", {})
            existing = operations.get(request_id)
            if existing is None:
                op = dict(snapshot)
                op["id"] = "K" + uuid4().hex
                op["complete"] = False
                operations[request_id] = op
            else:
                if any(existing.get(key) != value for key, value in snapshot.items()):
                    raise RegistryError("创建请求 ID 已用于不同内容")
                op = existing
                if op["id"] in state.get("tasks", {}):
                    return deepcopy(state["tasks"][op["id"]])
            fsm = self.machine(state)
            if assignee_agent_id is not None:
                status = fsm.first_active_state()
                owner = assignee_agent_id
            else:
                status = fsm.initial
                owner = None
            task = {
                "id": op["id"],
                "title": title,
                "instruction": instruction,
                "status": status,
                "phase": fsm.phase_of(status),
                "assignee_agent_id": owner,
                "eligible": list(norm_eligible) if norm_eligible is not None else None,
                "template": template,
                "tags": list(tags),
                "channel_id": None,
                "member_policy": fsm.member_policy(),
                "active_members": [],
                "silent_members": [],
            }
            validate(task, fsm)
            state.setdefault("tasks", {})[task["id"]] = task
            if owner is None:
                _bump_queue(state)
            else:
                self._on_activate(state, task, fsm, publications=publications)
            op["complete"] = True
            validate(task, fsm)
            created = deepcopy(task)
        self._flush_publications(publications)
        return created

    def _on_activate(self, state: dict, task: dict, fsm: TaskStateMachine, *, publications: list | None = None) -> None:
        """Materialize the 1:1 task channel the first time a task becomes active."""
        if task.get("phase") != "active":
            return
        if not task.get("assignee_agent_id"):
            raise RegistryError("active 相位 Task 必须有负责人")
        self._ensure_channel(state, task, publications=publications)
        self._sync_active_members(state, task, fsm)

    def _ensure_channel(self, state: dict, task: dict, *, publications: list | None = None) -> str:
        current = task.get("channel_id")
        if current:
            return current
        channels = state.setdefault("channels", {})
        for cid, info in channels.items():
            if isinstance(info, dict) and info.get("kind") == "task" and info.get("task_id") == task["id"]:
                task["channel_id"] = cid
                return cid
        name = f"task-{task['id'][:12].lower()}"
        description = f"Task {task['id']}: {task['title'][:120]}"
        created = self.client.create_channel(name, visibility="private", description=description)
        cid = created["id"]
        channels[cid] = {
            "id": cid,
            "name": name,
            "kind": "task",
            "task_id": task["id"],
            "groups": [],
            "agents": [],
            "wake_mode": "all",
        }
        task["channel_id"] = cid
        body = _root_body(task)
        receipt = self.client.post_message(cid, body, random_id=f"task-root-{task['id']}")
        meta = {"system_kind": "task_root", "platform_task_id": task["id"]}
        if publications is not None:
            publications.append((cid, body, receipt, meta))
        else:
            self._publish(cid, body, receipt, **meta)
        return cid

    def _match_selector(self, state: dict, task: dict, selector: str) -> list:
        if selector == "assignee":
            owner = task.get("assignee_agent_id")
            return [owner] if owner else []
        matched = []
        for aid in state.get("agents") or {}:
            actor = self._actor(state, aid, is_system=False)
            if actor_matches_selector(selector, actor=actor, task=task, is_member=True):
                matched.append(aid)
        return matched

    def _woken_ids(self, state: dict, task: dict, fsm: TaskStateMachine) -> list:
        ordered = []
        owner = task.get("assignee_agent_id")
        if owner:
            ordered.append(owner)
        if task.get("phase") != "active":
            return ordered
        for selector in fsm.wake_targets(task["status"]):
            for aid in self._match_selector(state, task, selector):
                if aid not in ordered:
                    ordered.append(aid)
        return ordered

    def _sync_active_members(self, state: dict, task: dict, fsm: TaskStateMachine) -> None:
        cid = task["channel_id"]
        channel = state["channels"][cid]
        channel.pop("archived", None)
        needed = self._woken_ids(state, task, fsm)
        agents = channel.setdefault("agents", [])
        for aid in needed:
            if aid not in agents:
                self.client.add_member(cid, aid)
                agents.append(aid)
        needed_set = set(needed)
        task["active_members"] = list(needed)
        silent = []
        for aid in agents:
            if aid not in needed_set and aid not in silent:
                silent.append(aid)
        task["silent_members"] = silent
        sessions = state.setdefault("sessions", {})
        for aid in agents:
            sessions.setdefault(f"{aid}:{cid}", {})["wake"] = aid in needed_set

    def _set_wake(self, state: dict, aid: str, cid: str | None, value: bool) -> None:
        if not cid or not aid:
            return
        state.setdefault("sessions", {}).setdefault(f"{aid}:{cid}", {})["wake"] = bool(value)

    def _clear_wakes(self, state: dict, cid: str | None) -> None:
        if not cid:
            return
        suffix = ":" + cid
        for key, sess in (state.get("sessions") or {}).items():
            if isinstance(key, str) and key.endswith(suffix) and isinstance(sess, dict):
                sess["wake"] = False

    def _drop_member(self, state: dict, task: dict, aid: str) -> None:
        cid = task.get("channel_id")
        task["active_members"] = [item for item in task.get("active_members") or [] if item != aid]
        task["silent_members"] = [item for item in task.get("silent_members") or [] if item != aid]
        if not cid:
            return
        channel = (state.get("channels") or {}).get(cid) or {}
        agents = list(channel.get("agents") or [])
        if aid in agents:
            self.client.remove_member(cid, aid)
            channel["agents"] = [item for item in agents if item != aid]
        self._set_wake(state, aid, cid, False)

    def _demote(self, state: dict, task: dict, aid: str) -> None:
        task["active_members"] = [item for item in task.get("active_members") or [] if item != aid]
        if aid not in task["silent_members"]:
            task["silent_members"].append(aid)
        self._set_wake(state, aid, task.get("channel_id"), False)

    def _on_assignee_change(self, state: dict, task: dict, fsm: TaskStateMachine, old: str | None, new: str | None) -> None:
        """Responsibility always moves. Membership follows member_policy."""
        if not old or old == new:
            return
        self._set_wake(state, old, task.get("channel_id"), False)
        matched = set(self._woken_ids(state, task, fsm)) if task.get("phase") == "active" else set()
        if old in matched:
            return
        if task.get("member_policy") == "strict_replace":
            self._drop_member(state, task, old)
        else:
            self._demote(state, task, old)

    def _silence_channel(self, state: dict, task: dict) -> None:
        cid = task.get("channel_id")
        task["active_members"] = []
        if not cid:
            return
        agents = list(((state.get("channels") or {}).get(cid) or {}).get("agents") or [])
        silent = list(task.get("silent_members") or [])
        for aid in agents:
            if aid not in silent:
                silent.append(aid)
            self._set_wake(state, aid, cid, False)
        task["silent_members"] = silent
        self._clear_wakes(state, cid)

    def _post_status(self, state: dict, task: dict, actor: dict, action: str, from_status: str, to_status: str, note: str | None, *, publications: list | None = None) -> None:
        cid = task.get("channel_id")
        if not cid:
            return
        body = _status_body(actor.get("name") or "system", action, from_status, to_status, note)
        seq = int(state.get("task_event_seq") or 0) + 1
        state["task_event_seq"] = seq
        receipt = self.client.post_message(cid, body, random_id=f"task-status-{task['id']}-{seq}")
        meta = {
            "system_kind": "task_status",
            "platform_task_id": task["id"],
            "action": action,
        }
        if publications is not None:
            publications.append((cid, body, receipt, meta))
        else:
            self._publish(cid, body, receipt, **meta)

    def _remember(self, state: dict, task_id: str, action: str, aid, is_system: bool, to_status: str) -> None:
        transitions = state.get("task_last_transitions")
        if not isinstance(transitions, dict):
            transitions = {}
            state["task_last_transitions"] = transitions
        transitions[task_id] = {
            "action": action,
            "agent_id": aid,
            "is_system": bool(is_system),
            "to": to_status,
        }

    def _task_guard_ok(self, state: dict, guard: dict) -> bool:
        count = 0
        for item in (state.get("tasks") or {}).values():
            if not isinstance(item, dict):
                continue
            if "template" in guard and item.get("template") != guard["template"]:
                continue
            if "tag" in guard and guard["tag"] not in (item.get("tags") or []):
                continue
            if "state" in guard and item.get("status") != guard["state"]:
                continue
            if "phase" in guard and item.get("phase") != guard["phase"]:
                continue
            count += 1
        needed = guard.get("count_gte", 1)
        if type(needed) is not int or needed < 1:
            needed = 1
        return count >= needed

    def _eval_guard(self, state: dict, task: dict, action: str, guard, actor: dict) -> bool:
        if isinstance(guard, str):
            guard = {"type": "world", "op": guard, "params": {}}
        if not isinstance(guard, dict):
            raise RegistryError(f"任务状态转换 {action} 的守卫不合法")
        if "all_of" in guard:
            items = guard.get("all_of")
            if not isinstance(items, list) or not items:
                raise RegistryError(f"任务状态转换 {action} 的 all_of 守卫不合法")
            return all(self._eval_guard(state, task, action, item, actor) for item in items)
        if "any_of" in guard:
            items = guard.get("any_of")
            if not isinstance(items, list) or not items:
                raise RegistryError(f"任务状态转换 {action} 的 any_of 守卫不合法")
            return any(self._eval_guard(state, task, action, item, actor) for item in items)
        gtype = guard.get("type")
        if gtype == "file":
            raise RegistryError(f"任务状态转换 {action} 不再支持 file guard")
        if gtype == "world":
            if self._world_checker is None:
                raise RegistryError("当前环境未挂载 World，无法校验状态转换守卫")
            params = guard.get("params") or {}
            bound = bind_guard_params(
                params,
                task_id=task["id"],
                task_title=task["title"],
                task_status=task["status"],
                actor_name=actor.get("name") or "",
            )
            return bool(self._world_checker(guard.get("op"), bound, actor=actor))
        if gtype == "task":
            return self._task_guard_ok(state, guard)
        raise RegistryError(f"任务状态转换 {action} 的守卫类型不支持: {gtype!r}")

    def _reserve_claim(self, state: dict, aid: str, task_id: str, claim_slot, limit) -> None:
        if limit is None or not aid:
            return
        token = "default" if claim_slot is None else str(claim_slot)
        slots = state.setdefault("claim_slots", {})
        slot = slots.setdefault(f"{aid}:{token}", {"claimed_ids": []})
        claimed = slot.setdefault("claimed_ids", [])
        if task_id in claimed:
            return
        if len(claimed) >= int(limit):
            raise RegistryError(f"本轮最多认领 {limit} 个任务")
        claimed.append(task_id)

    def _bump_recheck(self, state: dict, aid: str | None, cid: str | None, fsm: TaskStateMachine) -> None:
        if not aid or not cid or aid not in (state.get("agents") or {}):
            return
        actor = self._actor(state, aid, is_system=False)
        remaining = False
        for other in (state.get("tasks") or {}).values():
            if not isinstance(other, dict):
                continue
            try:
                unassigned = fsm.is_unassigned(other.get("status"))
            except RegistryError:
                continue
            if unassigned and fsm.is_eligible(actor, other, is_member=True):
                remaining = True
                break
        if not remaining:
            return
        sess = state.setdefault("sessions", {}).setdefault(f"{aid}:{cid}", {})
        sess["recheck_rev"] = int(sess.get("recheck_rev") or 0) + 1

    def transition(self, task_id, aid, action, *, note=None, is_system=False, claim_slot=None) -> dict:
        result, event = self._transition(
            task_id,
            aid,
            action,
            note=note,
            is_system=is_system,
            claim_slot=claim_slot,
        )
        if event is not None and self.trace is not None and hasattr(self.trace, "append"):
            self.trace.append(event)
        return result

    def _transition(self, task_id, aid, action, *, note=None, is_system=False, claim_slot=None):
        if note is not None and not isinstance(note, str):
            raise RegistryError("Task note 必须是字符串")
        note_text = note.strip() if isinstance(note, str) and note.strip() else None
        publications: list = []
        # Take the channel lock first so a slow send never holds up unrelated state.
        with self.registry.channel_lock(task_id=task_id), self.registry.transaction() as state:
            task = (state.get("tasks") or {}).get(task_id)
            if task is None:
                raise RegistryError("没有这个 Task")
            fsm = self.machine(state)
            validate(task, fsm)
            trans = fsm.transitions.get(action)
            if trans is None:
                raise RegistryError(f"未知 Task 转换动作: {action}")
            rule = fsm.assignee_rule_for(action)
            last = (state.get("task_last_transitions") or {}).get(task_id)
            if (
                isinstance(last, dict)
                and last.get("action") == action
                and last.get("to") == trans["to"]
                and last.get("agent_id") == aid
                and bool(last.get("is_system")) == bool(is_system)
                and task["status"] == trans["to"]
            ):
                if rule == "set_caller" and task.get("assignee_agent_id") == aid:
                    return deepcopy(task), None
                if rule == "clear" and task.get("assignee_agent_id") is None:
                    return deepcopy(task), None
                if rule == "keep":
                    return deepcopy(task), None
            if is_system:
                if task["status"] not in trans["from"]:
                    raise RegistryError(f"任务当前状态 {task['status']} 不允许执行 {action}")
                actor = self._actor(state, None, is_system=True)
                if rule == "set_caller" and (not aid or aid not in (state.get("agents") or {})):
                    raise RegistryError("系统不能在没有明确负责人的情况下认领任务")
            else:
                if not aid:
                    raise RegistryError("缺少操作 Agent ID")
                actor = self._actor(state, aid, is_system=False)
                ok, reason = fsm.can_transition(action, actor=actor, task=task, is_member=True)
                if not ok:
                    raise RegistryError(reason)
                if rule == "set_caller" and aid not in (state.get("agents") or {}):
                    raise RegistryError("认领必须由具体 Agent 执行")
            guard = trans.get("guard")
            if guard is not None and not self._eval_guard(state, task, action, guard, actor):
                raise RegistryError(f"任务状态转换 {action} 未满足前置条件")
            prev_status = task["status"]
            prev_phase = task["phase"]
            prev_owner = task.get("assignee_agent_id")
            new_status = trans["to"]
            new_phase = fsm.phase_of(new_status)
            if rule == "keep":
                new_owner = prev_owner
            elif rule == "set_caller":
                new_owner = aid
            else:
                new_owner = None
            if rule == "set_caller":
                self._reserve_claim(state, aid, task_id, claim_slot, fsm.max_claims_per_turn)
            task["status"] = new_status
            task["phase"] = new_phase
            task["assignee_agent_id"] = new_owner
            self._on_assignee_change(state, task, fsm, prev_owner, new_owner)
            if new_phase == "active":
                self._on_activate(state, task, fsm, publications=publications)
                self._post_status(state, task, actor, action, prev_status, new_status, note_text, publications=publications)
            elif new_phase == "unassigned":
                self._silence_channel(state, task)
                self._post_status(state, task, actor, action, prev_status, new_status, note_text, publications=publications)
                _bump_queue(state)
            else:
                self._post_status(state, task, actor, action, prev_status, new_status, note_text, publications=publications)
                self._clear_wakes(state, task.get("channel_id"))
                cid = task.get("channel_id")
                if cid and cid in (state.get("channels") or {}):
                    state["channels"][cid]["archived"] = True
                self._bump_recheck(state, None if is_system else aid, cid, fsm)
            validate(task, fsm)
            self._remember(state, task_id, action, aid, is_system, new_status)
            result = deepcopy(task)
        self._flush_publications(publications)
        event = {
            "op": "task_changed",
            "action": action,
            "agent_id": aid,
            "task_id": task_id,
            "from_status": prev_status,
            "to_status": new_status,
            "from_phase": prev_phase,
            "to_phase": new_phase,
        }
        if note_text:
            event["note"] = note_text
        return result, event

    def list_tasks(self, state, *, actor=None, status=None, phase=None, eligible_only=False) -> list:
        fsm = self.machine(state)
        resolved = actor
        if isinstance(actor, str):
            resolved = self._actor(state, actor, is_system=False)
        rows = []
        for task in (state.get("tasks") or {}).values():
            if not isinstance(task, dict):
                continue
            if status is not None and task.get("status") != status:
                continue
            if phase is not None and task.get("phase") != phase:
                continue
            if eligible_only:
                if not isinstance(resolved, dict) or not fsm.is_eligible(resolved, task, is_member=True):
                    continue
            rows.append(deepcopy(task))
        rows.sort(key=lambda item: item.get("id") or "")
        return rows
