"""The Run owns task state transitions (via TaskStateMachine) and mirrors phases onto Raft."""
from __future__ import annotations

from copy import deepcopy
from threading import Lock
from uuid import uuid4

from maslab.protocol.errors import RegistryError
from maslab.protocol.task_machine import TaskStateMachine, actor_matches_selector
from maslab.platform.runtime.raft_client import RaftError

FIELDS = {"id", "channel_id", "thread_id", "title", "status", "phase", "assignee_agent_id", "eligible"}


def validate(task: dict, machine: TaskStateMachine | None = None) -> None:
    if set(task) != FIELDS:
        raise RegistryError("Task 必须包含八个规范字段")
    if any(not isinstance(task[k], str) or not task[k].strip() for k in ("id", "channel_id", "thread_id", "title")):
        raise RegistryError("Task ID、频道、Thread 和标题不能为空")
    fsm = machine or TaskStateMachine()
    expected_phase = fsm.phase_of(task["status"])
    if task["phase"] != expected_phase:
        raise RegistryError(f"Task phase {task['phase']} 与状态 {task['status']} 不一致")
    owner = task["assignee_agent_id"]
    if task["phase"] == "unassigned":
        if owner is not None:
            raise RegistryError("unassigned 相位 Task 不能有负责人")
    elif fsm.requires_assignee(task["status"]):
        if not isinstance(owner, str) or not owner:
            raise RegistryError(f"Task 状态 {task['status']} 必须有负责人")
    eligible = task["eligible"]
    if eligible is not None:
        if not isinstance(eligible, list) or not eligible or not all(isinstance(s, str) and ":" in s for s in eligible):
            raise RegistryError("Task eligible 必须是 null 或非空选择器列表")


def _default_actor(state: dict, aid: str | None, *, is_system: bool = False) -> dict:
    if is_system or aid is None:
        return {"agent_id": None, "name": "system", "role": "system", "groups": [], "group_names": [], "is_system": True}
    agent = state["agents"].get(aid)
    if not agent:
        raise RegistryError("Agent 不属于本 Run")
    groups = list(agent.get("groups") or [])
    group_names = [state["groups"][gid]["name"] for gid in groups if gid in state.get("groups", {})]
    return {
        "agent_id": aid,
        "name": agent["name"],
        "role": agent.get("role", ""),
        "groups": groups,
        "group_names": group_names,
        "is_system": False,
    }


class Tasks:
    def __init__(
        self,
        registry,
        client,
        require_member,
        trace=None,
        *,
        machine: TaskStateMachine | None = None,
        actor_resolver=None,
        world_checker=None,
    ):
        self.registry = registry
        self.client = client
        self.require_member = require_member
        self.trace = trace
        self._fixed_machine = machine
        self._actor_resolver = actor_resolver
        self._world_checker = world_checker
        self._native_lock = Lock()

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

    @staticmethod
    def _announce(state: dict, channel_id: str) -> None:
        revisions = state.setdefault("board_revisions", {})
        revisions[channel_id] = revisions.get(channel_id, 1) + 1

    def create(self, channel_id, title, instruction, *, request_id=None, handoff=None, eligible=None):
        request_id = request_id or str(uuid4())
        task = self._create(channel_id, title, instruction, request_id, handoff, eligible)
        self.sync_native(task["id"])
        return task

    def _create(self, channel_id, title, instruction, request_id, handoff, eligible):
        if not isinstance(title, str) or not title.strip() or not isinstance(instruction, str) or not instruction.strip():
            raise RegistryError("标题和任务说明不能为空")
        if handoff:
            self.require_member(handoff["requester_agent_id"], channel_id)
            if handoff.get("assignee_agent_id"):
                self.require_member(handoff["assignee_agent_id"], channel_id)
        norm_eligible = list(eligible) if eligible else None
        # The operation survives every external boundary. randomId makes a
        # lost root-message response safe to retry; Thread creation is native.
        with self.registry.transaction() as state:
            if channel_id not in state["channels"]:
                raise RegistryError("任务必须属于本 Run 的 Channel")
            operations = state["operations"]
            op = operations.setdefault(
                request_id,
                {
                    "kind": "create_task",
                    "id": "K" + uuid4().hex,
                    "channel_id": channel_id,
                    "title": title,
                    "instruction": instruction,
                    "handoff": handoff,
                    "eligible": norm_eligible,
                    "root_has_title": True,
                },
            )
            if (
                op.get("handoff") != handoff
                or op.get("eligible") != norm_eligible
                or any(op[k] != v for k, v in (("kind", "create_task"), ("channel_id", channel_id), ("title", title), ("instruction", instruction)))
            ):
                raise RegistryError("创建请求 ID 已用于不同内容")
            if op["id"] in state["tasks"]:
                return deepcopy(state["tasks"][op["id"]])
        if not op.get("root_id"):
            body = f"{title}\n\n{instruction}" if op.get("root_has_title") else instruction
            root = self.client.post_message(channel_id, body, random_id=request_id)
            if self.trace and getattr(self.trace, "on_publication", None):
                self.trace.on_publication(channel_id, body, root, system_kind="task_root", platform_task_id=op["id"])
            with self.registry.transaction() as state:
                state["operations"][request_id]["root_id"] = root["id"]
                if isinstance(root, dict) and root.get("seq") is not None:
                    try:
                        state["operations"][request_id]["root_seq"] = int(root["seq"])
                    except (TypeError, ValueError):
                        pass
            op["root_id"] = root["id"]
        thread = self.client.create_thread(channel_id, op["root_id"])
        info = self.client.get_channel(thread["threadChannelId"])
        if info.get("type") != "thread" or info.get("parentChannelId") != channel_id or info.get("parentMessageId") != op["root_id"]:
            raise RegistryError("Raft Thread 与任务频道/根消息不一致")
        with self.registry.transaction() as state:
            if op["id"] in state["tasks"]:
                return deepcopy(state["tasks"][op["id"]])
            fsm = self.machine(state)
            if handoff and handoff.get("assignee_agent_id"):
                initial_status = fsm.first_active_state()
                initial_phase = fsm.phase_of(initial_status)
                owner = handoff["assignee_agent_id"]
            else:
                initial_status = fsm.initial
                initial_phase = fsm.phase_of(initial_status)
                owner = None
            task = {
                "id": op["id"],
                "channel_id": channel_id,
                "thread_id": info["id"],
                "title": title,
                "status": initial_status,
                "phase": initial_phase,
                "assignee_agent_id": owner,
                "eligible": norm_eligible,
            }
            validate(task, fsm)
            state["tasks"][task["id"]] = task
            state["operations"][request_id]["native_sync_pending"] = True
            if initial_phase == "unassigned":
                self._announce(state, channel_id)
            else:
                state["sessions"].setdefault(f"{owner}:{task['thread_id']}", {})["wake"] = True
            # Once linked, instruction lives only in Raft. Keep the operation
            # receipt for repeat calls and recovery, not a second Task record.
            state["operations"][request_id]["complete"] = True
            return deepcopy(state["tasks"][task["id"]])

    def recover(self):
        for request_id, op in self.registry.read()["operations"].items():
            if op.get("kind") == "create_task" and not op.get("complete"):
                self.create(
                    op["channel_id"],
                    op["title"],
                    op["instruction"],
                    request_id=request_id,
                    handoff=op.get("handoff"),
                    eligible=op.get("eligible"),
                )
        self.sync_native(verify=True)

    def sync_native(self, task_id=None, *, verify=False):
        with self._native_lock:
            snapshot = self.registry.read()
            for request_id, op in snapshot["operations"].items():
                if op.get("kind") != "create_task" or not op.get("complete"):
                    continue
                task = snapshot["tasks"][op["id"]]
                if task_id is not None and task["id"] != task_id:
                    continue
                if not verify and op.get("native_task_id") and not op.get("native_sync_pending"):
                    continue
                try:
                    native_id = self.client.sync_native_task(
                        task["channel_id"],
                        op["root_id"],
                        task["phase"],
                        task["assignee_agent_id"],
                    )
                except (RaftError, OSError) as exc:
                    if not op.get("native_sync_pending"):
                        with self.registry.transaction() as state:
                            state["operations"][request_id]["native_sync_pending"] = True
                    if self.trace:
                        self.trace.append(
                            {
                                "op": "native_task_sync_failed",
                                "task_id": task["id"],
                                "error_type": type(exc).__name__,
                                "detail": str(exc),
                            }
                        )
                    continue
                if op.get("native_task_id") == native_id and not op.get("native_sync_pending"):
                    continue
                with self.registry.transaction() as state:
                    receipt = state["operations"][request_id]
                    receipt["native_task_id"] = native_id
                    if state["tasks"][task["id"]] == task:
                        receipt.pop("native_sync_pending", None)

    def list(self, channel_id, agent_id=None):
        if agent_id is not None:
            self.require_member(agent_id, channel_id)
        return [t for t in self.registry.read()["tasks"].values() if t["channel_id"] == channel_id]

    def assign_created_task(self, request_id, task, assignee):
        """Apply a declared assignment once, using the task's regular transition rules."""
        from maslab.protocol.task_templates import assignment_action

        state = self.registry.read()
        if state["operations"][request_id].get("assignment_applied"):
            return
        actor = self._actor(state, assignee)
        fsm = self.machine(state)
        name, system = assignment_action(fsm, actor, {**task, "status": fsm.initial})
        self.transition(task["id"], None if system else assignee, name, is_system=system,
                        target_assignee=assignee if system else None, creation_request_id=request_id)

    def transition(
        self,
        task_id: str,
        agent_id: str | None,
        action: str,
        *,
        target_assignee: str | None = None,
        note: str | None = None,
        is_system: bool = False,
        creation_request_id: str | None = None,
    ) -> dict:
        task, changed_event = self._transition(
            task_id,
            agent_id,
            action,
            target_assignee=target_assignee,
            note=note,
            is_system=is_system,
            creation_request_id=creation_request_id,
        )
        if changed_event is not None:
            self.sync_native(task_id)
            if self.trace:
                self.trace.append(changed_event)
        return task

    def _transition(
        self,
        task_id: str,
        agent_id: str | None,
        action: str,
        *,
        target_assignee: str | None = None,
        note: str | None = None,
        is_system: bool = False,
        creation_request_id: str | None = None,
    ) -> tuple[dict, dict | None]:
        with self.registry.transaction() as state:
            task = state["tasks"].get(task_id)
            if task is None:
                raise RegistryError("没有这个 Task")
            if creation_request_id is not None:
                receipt = state["operations"].get(creation_request_id)
                if not receipt or receipt.get("kind") != "create_task" or receipt.get("id") != task_id:
                    raise RegistryError("初始分配请求与 Task 不匹配")
                if receipt.get("assignment_applied"):
                    return deepcopy(task), None
                # This marker commits only if the transition transaction succeeds.
                receipt["assignment_applied"] = True
            fsm = self.machine(state)
            validate(task, fsm)
            if not is_system:
                if not agent_id:
                    raise RegistryError("缺少操作 Agent ID")
                self.require_member(agent_id, task["channel_id"])
            actor = self._actor(state, agent_id, is_system=is_system)
            trans = fsm.transitions.get(action)
            if trans is None:
                raise RegistryError(f"未知 Task 转换动作: {action}")

            prev_status = task["status"]
            prev_phase = task["phase"]
            prev_owner = task["assignee_agent_id"]
            assignee_rule = trans["assignee"]

            resolved_target = None
            if assignee_rule == "set_target":
                if not target_assignee:
                    raise RegistryError(f"动作 {action} 需要通过 --assignee 指定目标负责人")
                if target_assignee not in state["agents"]:
                    raise RegistryError("目标负责人不属于本 Run")
                self.require_member(target_assignee, task["channel_id"])
                resolved_target = target_assignee

            # Idempotent re-application if already in the target state with the matching owner.
            if prev_status == trans["to"]:
                idempotent = False
                if assignee_rule == "set_caller" and not is_system and prev_owner == agent_id:
                    idempotent = True
                elif assignee_rule == "clear" and prev_owner is None and fsm.matches_by(action, actor=actor, task=task, is_member=True):
                    idempotent = True
                elif assignee_rule == "keep" and fsm.matches_by(action, actor=actor, task=task, is_member=True):
                    idempotent = True
                elif assignee_rule == "set_target" and prev_owner == resolved_target and fsm.matches_by(action, actor=actor, task=task, is_member=True):
                    idempotent = True
                if idempotent:
                    return deepcopy(task), None

            ok, reason = fsm.can_transition(action, actor=actor, task=task, is_member=True)
            if not ok:
                raise RegistryError(reason)

            guard = trans.get("guard")
            if guard is not None:
                if self._world_checker is None:
                    raise RegistryError("当前环境未挂载 World，无法校验状态转换守卫")
                if not self._world_checker(guard["op"], dict(guard.get("params") or {})):
                    raise RegistryError(f"任务状态转换 {action} 未满足前置世界条件 ({guard['op']})")

            new_status = trans["to"]
            new_phase = fsm.phase_of(new_status)
            if assignee_rule == "keep":
                new_owner = prev_owner
            elif assignee_rule == "set_caller":
                if is_system or not agent_id:
                    raise RegistryError("系统调用不能使用 set_caller")
                new_owner = agent_id
            elif assignee_rule == "clear":
                new_owner = None
            else:
                new_owner = resolved_target

            task.update(status=new_status, phase=new_phase, assignee_agent_id=new_owner)
            validate(task, fsm)

            tid = task["thread_id"]
            cid = task["channel_id"]
            sessions = state["sessions"]

            # Apply phase cleanup and transition wake targets cleanly.
            wake_targets: set[str] = set()
            announce_board = False
            channel = state["channels"][cid]
            explicit = {aid for aid in channel.get("agents", []) if aid in state["agents"]}
            bound_groups = set(channel.get("groups") or [])
            via_groups = {
                aid
                for aid, agent in state["agents"].items()
                if bound_groups & set(agent.get("groups") or [])
            }
            channel_members = sorted(explicit | via_groups)

            if new_phase == "terminal":
                for key, sess in sessions.items():
                    if key.endswith(f":{tid}"):
                        sess["wake"] = False
                if not is_system and agent_id and any(
                    other["channel_id"] == cid
                    and fsm.is_unassigned(other["status"])
                    and fsm.is_eligible(actor, other, is_member=True)
                    for other in state["tasks"].values()
                ):
                    board_sess = sessions.setdefault(f"{agent_id}:{cid}", {})
                    board_sess["board_recheck_rev"] = int(board_sess.get("board_recheck_rev", 0)) + 1
            else:
                if new_phase == "unassigned" and prev_phase != "unassigned":
                    if prev_owner:
                        sessions.setdefault(f"{prev_owner}:{tid}", {})["wake"] = False
                    announce_board = True

                for w in trans.get("wake", []):
                    if w == "board":
                        announce_board = True
                    elif w == "assignee":
                        if new_owner:
                            wake_targets.add(new_owner)
                    elif w.startswith(("group:", "agent:")):
                        for member_id in channel_members:
                            if member_id not in state["agents"]:
                                continue
                            m_actor = self._actor(state, member_id, is_system=False)
                            if actor_matches_selector(w, actor=m_actor, task=task, is_member=True):
                                wake_targets.add(member_id)

                if prev_owner and prev_owner not in wake_targets:
                    sessions.setdefault(f"{prev_owner}:{tid}", {})["wake"] = False
                if not is_system and agent_id and agent_id not in wake_targets:
                    sessions.setdefault(f"{agent_id}:{tid}", {})["wake"] = False
                for target_aid in wake_targets:
                    sessions.setdefault(f"{target_aid}:{tid}", {})["wake"] = True

            if announce_board:
                self._announce(state, cid)

            for op in state["operations"].values():
                if op.get("kind") == "create_task" and op["id"] == task_id:
                    op["native_sync_pending"] = True
                    break

            result = deepcopy(task)

        event = {
            "op": "task_changed",
            "action": action,
            "agent_id": agent_id,
            "task_id": task_id,
            "from_status": prev_status,
            "to_status": new_status,
            "from_phase": prev_phase,
            "to_phase": new_phase,
        }
        if note:
            event["note"] = str(note)[:400]
        return result, event
