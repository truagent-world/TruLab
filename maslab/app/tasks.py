"""The Run owns task transitions and mirrors them onto the Raft board."""
from __future__ import annotations

from copy import deepcopy
from threading import Lock
from uuid import uuid4

from maslab.app.registry import RegistryError
from maslab.raft.client import RaftError

FIELDS = {"id", "channel_id", "thread_id", "title", "status", "assignee_agent_id"}


def validate(task: dict) -> None:
    if set(task) != FIELDS:
        raise RegistryError("Task 必须只有六个字段")
    if any(not isinstance(task[k], str) or not task[k].strip() for k in ("id", "channel_id", "thread_id", "title")):
        raise RegistryError("Task ID、频道、Thread 和标题不能为空")
    if task["status"] not in {"open", "claimed", "done"}:
        raise RegistryError("未知 Task 状态")
    owner = task["assignee_agent_id"]
    if task["status"] == "open":
        if owner is not None:
            raise RegistryError("open Task 不能有负责人")
    elif not isinstance(owner, str) or not owner:
        raise RegistryError("claimed/done Task 必须有负责人")


class Tasks:
    def __init__(self, registry, client, require_member, trace=None):
        self.registry = registry
        self.client = client
        self.require_member = require_member
        self.trace = trace
        self._native_lock = Lock()

    @staticmethod
    def _announce(state, channel_id):
        revisions = state.setdefault('board_revisions', {})
        revisions[channel_id] = revisions.get(channel_id, 1) + 1

    def create(self, channel_id, title, instruction, *, request_id=None, handoff=None):
        request_id = request_id or str(uuid4())
        task = self._create(channel_id, title, instruction, request_id, handoff)
        self.sync_native(task['id'])
        return task

    def _create(self, channel_id, title, instruction, request_id, handoff):
        if not isinstance(title, str) or not title.strip() or not isinstance(instruction, str) or not instruction.strip():
            raise RegistryError("标题和任务说明不能为空")
        if handoff:
            self.require_member(handoff['requester_agent_id'], channel_id)
            if handoff.get('assignee_agent_id'):
                self.require_member(handoff['assignee_agent_id'], channel_id)
        # The operation survives every external boundary. randomId makes a
        # lost root-message response safe to retry; Thread creation is native.
        with self.registry.transaction() as state:
            if channel_id not in state["channels"]:
                raise RegistryError("任务必须属于本 Run 的普通 Channel")
            operations = state["operations"]
            op = operations.setdefault(request_id, {
                "kind": "create_task", "id": "K" + uuid4().hex,
                "channel_id": channel_id, "title": title, "instruction": instruction,
                "handoff": handoff, "root_has_title": True,
            })
            if op.get('handoff') != handoff or any(op[k] != v for k, v in (("kind", "create_task"), ("channel_id", channel_id), ("title", title), ("instruction", instruction))):
                raise RegistryError("创建请求 ID 已用于不同内容")
            if op["id"] in state["tasks"]:
                return deepcopy(state["tasks"][op["id"]])
        if not op.get("root_id"):
            # Existing requests may already have submitted their original body.
            body = f"{title}\n\n{instruction}" if op.get('root_has_title') else instruction
            root = self.client.post_message(channel_id, body, random_id=request_id)
            if self.trace and getattr(self.trace,'on_publication',None):
                self.trace.on_publication(channel_id,body,root,system_kind='task_root',platform_task_id=op['id'])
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
        task = dict(id=op["id"], channel_id=channel_id, thread_id=info["id"],
                    title=title, status="open", assignee_agent_id=None)
        if handoff and handoff.get('assignee_agent_id'):
            task.update(status='claimed', assignee_agent_id=handoff['assignee_agent_id'])
        validate(task)
        with self.registry.transaction() as state:
            if task["id"] not in state["tasks"]:
                state["tasks"][task["id"]] = task
                state["operations"][request_id]["native_sync_pending"] = True
                if task['status'] == 'open':
                    self._announce(state, channel_id)
                else:
                    state['sessions'].setdefault(f"{task['assignee_agent_id']}:{task['thread_id']}", {})['wake'] = True
            # Once linked, instruction lives only in Raft. Keep the operation
            # receipt for repeat calls and recovery, not a second Task record.
            state["operations"][request_id]["complete"] = True
            return deepcopy(state["tasks"][task["id"]])

    def recover(self):
        for request_id, op in self.registry.read()["operations"].items():
            if op.get("kind") == "create_task" and not op.get("complete"):
                self.create(op["channel_id"], op["title"], op["instruction"], request_id=request_id, handoff=op.get('handoff'))
        self.sync_native(verify=True)

    def sync_native(self, task_id=None, *, verify=False):
        # Serialize board writes. Local transitions may continue during a request.
        with self._native_lock:
            snapshot = self.registry.read()
            for request_id, op in snapshot['operations'].items():
                if op.get('kind') != 'create_task' or not op.get('complete'):
                    continue
                task = snapshot['tasks'][op['id']]
                if task_id is not None and task['id'] != task_id:
                    continue
                if not verify and op.get('native_task_id') and not op.get('native_sync_pending'):
                    continue
                try:
                    native_id = self.client.sync_native_task(task['channel_id'], op['root_id'],
                                                             task['status'], task['assignee_agent_id'])
                except (RaftError, OSError) as exc:
                    if not op.get('native_sync_pending'):
                        with self.registry.transaction() as state:
                            state['operations'][request_id]['native_sync_pending'] = True
                    if self.trace:
                        self.trace.append({'op': 'native_task_sync_failed', 'task_id': task['id'],
                                           'error_type': type(exc).__name__, 'detail': str(exc)})
                    continue
                if op.get('native_task_id') == native_id and not op.get('native_sync_pending'):
                    continue
                with self.registry.transaction() as state:
                    receipt = state['operations'][request_id]
                    receipt['native_task_id'] = native_id
                    if state['tasks'][task['id']] == task:
                        receipt.pop('native_sync_pending', None)

    def list(self, channel_id, agent_id=None):
        if agent_id is not None:
            self.require_member(agent_id, channel_id)
        return [t for t in self.registry.read()["tasks"].values() if t["channel_id"] == channel_id]

    def change(self, task_id, agent_id, action):
        task = self._change(task_id, agent_id, action)
        self.sync_native(task_id)
        return task

    def _change(self, task_id, agent_id, action):
        with self.registry.transaction() as state:
            task = state["tasks"].get(task_id)
            if task is None:
                raise RegistryError("没有这个 Task")
            self.require_member(agent_id, task["channel_id"])
            validate(task)
            owner = task["assignee_agent_id"]
            previous = task["status"]
            if action == "claim":
                if task["status"] == "claimed" and owner == agent_id:
                    return deepcopy(task)
                if task["status"] != "open":
                    raise RegistryError("Task 已被领取或完成")
                task.update(status="claimed", assignee_agent_id=agent_id)
                state["sessions"].setdefault(f"{agent_id}:{task['thread_id']}", {})["wake"] = True
            elif action in {"release", "complete"}:
                if owner != agent_id:
                    raise RegistryError("只有负责人可以释放或完成 Task")
                if action == "complete" and task["status"] == "done":
                    return deepcopy(task)
                if task["status"] != "claimed":
                    raise RegistryError("Task 不是 claimed 状态")
                task.update(status="open" if action == "release" else "done")
                state["sessions"].setdefault(f"{agent_id}:{task['thread_id']}", {})["wake"] = False
                if action == "release":
                    task["assignee_agent_id"] = None
                    self._announce(state, task['channel_id'])
                elif any(
                    other["channel_id"] == task["channel_id"] and other["status"] == "open"
                    for other in state["tasks"].values()
                ):
                    session = state["sessions"].setdefault(f"{agent_id}:{task['channel_id']}", {})
                    session["board_recheck_rev"] = int(session.get("board_recheck_rev", 0)) + 1
            else:
                raise RegistryError("未知 Task 操作")
            validate(task)
            result = deepcopy(task)
            for op in state['operations'].values():
                if op.get('kind') == 'create_task' and op['id'] == task_id:
                    op['native_sync_pending'] = True
                    break
        if self.trace:
            self.trace.append({'op': 'task_changed', 'action': action, 'agent_id': agent_id,
                               'task_id': task_id, 'from_status': previous, 'to_status': result['status']})
        return result

