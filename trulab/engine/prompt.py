from __future__ import annotations

"""Turn prompts and the whitelisted system-message formatter."""

import re
import shlex
from pathlib import Path

from trulab.protocol.agent_interface import interface_lines
from trulab.protocol.errors import RegistryError
from trulab.protocol.models import Message
from trulab.runtime.environment import RunEnvironment


_SYSTEM_KINDS = frozenset({"task_receipt", "adhoc_channel_opened"})
_SYSTEM_FIELDS = frozenset({
    "requester_handle",
    "task_id",
    "title",
    "status",
    "phase",
    "assignee_name",
    "channel_id",
    "channel_name",
    "creator_name",
    "topic",
})
_FIELD_MAX = 2000


def format_system_message(kind, **fields):
    """Format a control-plane channel post from safe metadata only.

    World payloads (files, rows, workspace contents) are rejected. Every
    engine system post goes through this function.
    """
    if kind not in _SYSTEM_KINDS:
        raise RegistryError(f"不支持的系统消息类型: {kind}")
    unknown = set(fields) - _SYSTEM_FIELDS
    if unknown:
        raise RegistryError("系统消息包含未授权字段: " + ", ".join(sorted(unknown)))
    clean = {}
    for key, value in fields.items():
        if value is None:
            continue
        if isinstance(value, (dict, list, tuple)) or not isinstance(value, (str, int, float, bool)):
            raise RegistryError(f"系统消息字段 {key} 不能携带结构化载荷")
        if isinstance(value, str) and len(value) > _FIELD_MAX:
            raise RegistryError(f"系统消息字段 {key} 过长")
        clean[key] = value
    if kind == "task_receipt":
        handle = clean.get("requester_handle") or ""
        mention = f"@{handle} " if handle else ""
        return (
            f"{mention}任务完成回执：{clean.get('title', '')}；"
            f"Task {clean.get('task_id', '')}；"
            f"状态 {clean.get('status', '')}；"
            f"相位 {clean.get('phase', '')}；"
            f"负责人 {clean.get('assignee_name', '无')}；"
            f"频道 {clean.get('channel_id', '-')}。"
        )
    topic = clean.get("topic") or "（无）"
    return (
        f"临时协作频道已开启：{clean.get('channel_name', '')}"
        f"（{clean.get('channel_id', '')}）；"
        f"创建者 {clean.get('creator_name', '')}；主题 {topic}。"
    )


def is_system(row: dict) -> bool:
    return row.get("messageType") == "system" or row.get("senderType") == "system"


def is_archived(channel: dict) -> bool:
    return bool(channel.get("archived") or channel.get("archivedAt"))


def is_incoming(row: dict, aid: str) -> bool:
    return not is_system(row) and row.get("senderId") != aid and bool(message_text(row))


_RAFT_SEND = re.compile(r"```raft-send[^\n]*\n(.*?)```", re.DOTALL | re.IGNORECASE)


def explicit_send(text: str):
    matches = list(_RAFT_SEND.finditer(text or ""))
    if not matches:
        return None
    body = matches[-1].group(1).strip()
    if not body or body == "NO_REPLY":
        return None
    return body


def rows_to_messages(rows, channel_name: str):
    return [
        Message(
            id=str(row.get("id") or row.get("seq")),
            channel=channel_name,
            sender=message_sender(row),
            body=message_text(row),
            seq=int(row.get("seq") or 0),
        )
        for row in rows
        if message_text(row)
    ]


def session_rejected(message: str) -> bool:
    text = (message or "").lower()
    return "does not exist" in text or "was recorded in" in text or "cannot be adopted" in text


def mentions_agent(row: dict, agent_id: str, handle: str) -> bool:
    mentions = row.get("mentions")
    if isinstance(mentions, list):
        for mention in mentions:
            if not isinstance(mention, dict):
                continue
            if "targetId" in mention:
                kind = mention.get("targetType", mention.get("type", "agent"))
                if kind == "agent" and mention["targetId"] == agent_id:
                    return True
            elif mention.get("type") == "agent" and mention.get("id") == agent_id:
                return True
        return False
    return re.search(
        r"(?<![A-Za-z0-9_@-])@" + re.escape(handle) + r"(?![A-Za-z0-9_-])",
        message_text(row),
    ) is not None


def message_text(row: dict) -> str:
    for key in ("content", "text", "body"):
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def message_sender(row: dict) -> str:
    for key in ("senderHandle", "senderName"):
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "unknown"


def _channel_kind(channel: dict) -> str:
    kind = channel.get("kind")
    if kind in {"task", "collab"}:
        return kind
    if channel.get("task_id"):
        return "task"
    return "collab"


def _tools_path(controller) -> Path:
    env = getattr(controller, "env", None)
    if isinstance(env, RunEnvironment):
        return env.tools_cli_path()
    return Path(__file__).resolve().parents[1] / "runtime" / "tools.py"


def _raft_member_ids(controller, cid, state):
    try:
        rows = controller.client.agent_members(cid)
    except Exception:
        stored = (state.get("channels") or {}).get(cid) or {}
        return set(stored.get("members") or [])
    found = set()
    for row in rows or []:
        if isinstance(row, dict):
            if row.get("id"):
                found.add(row["id"])
            elif row.get("agentId"):
                found.add(row["agentId"])
        elif isinstance(row, str):
            found.add(row)
    return found


def _render_factory(controller):
    def rendered(messages):
        policy = controller.policy
        if hasattr(policy, "render_with_manifest"):
            return policy.render_with_manifest(messages)
        return policy.render(messages), {"included": [], "semantics": "custom_policy_manifest_not_collected"}
    return rendered


def _header(controller, agent, actor, config, facts, *, peers=(), **surface):
    """Keep authored text separate from the two platform-generated sections."""
    groups = "、".join(actor.get("group_names") or []) or "无"
    identity = f"你的身份是 {agent['name']}（@{agent['raft_name']}），所属组 {groups}。"
    sections = ["\n".join(["【环境事实】", identity, *facts])]
    authored = []
    if agent.get("role"):
        authored.append(f"你的角色\n{agent['role']}")
    if config.get("briefing"):
        authored.append(f"公共简报\n{config['briefing']}")
    for peer in peers:
        if peer.get("role"):
            authored.append(f"成员 {peer['name']} 的角色\n{peer['role']}")
    if authored:
        sections.append("\n".join(["【场景提供】", *authored]))
    env = getattr(controller, "env", None)
    root = env.data_root if isinstance(env, RunEnvironment) else controller.registry.directory
    socket = (root / "tools.sock").absolute()
    tool = shlex.join(["/usr/bin/python3", str(_tools_path(controller)), str(socket)])
    sections.append("\n".join(["【接口协议】", *interface_lines(tool, **surface)]))
    return "\n\n".join(sections) + "\n"


def _channel_facts(controller, aid, cid, state, task, fsm, peers, archived):
    channel = state["channels"][cid]
    kind = _channel_kind(channel)
    name = channel.get("name") or cid
    label = "任务频道" if kind == "task" else "协作频道"
    yield f"当前{label} {name}（ID {cid}）"
    if channel.get("topic"):
        yield f"频道主题 {channel['topic']}"
    if archived:
        mode = "archived"
    elif kind == "task":
        mode = "all" if task and aid in (task.get("active_members") or []) else "mention_only"
        if task and fsm.is_terminal(task["status"]):
            mode = "none"
    else:
        mode = channel.get("wake_mode", "all")
    yield {
        "archived": "当前频道已归档，只读。本轮仅补读未读消息，无需回复。",
        "all": "其他成员的新消息可以唤醒你。",
        "mention_only": "其他成员的新消息仅在提及你时可以唤醒你。",
        "none": "频道新消息不触发你的自动唤醒。",
    }[mode]

    if peers:
        yield "本频道其他成员 " + "、".join(f"{peer['name']}（@{peer['raft_name']}）" for peer in peers)
    else:
        yield "本频道没有其他 Agent。"

    others = []
    for key, other in state["channels"].items():
        if key == cid or is_archived(other):
            continue
        if aid not in controller._desired_channel_members(state, key):
            continue
        if aid not in _raft_member_ids(controller, key, state):
            continue
        detail = f"任务 {other['task_id']}" if other.get("task_id") else f"协作，wake_mode={other.get('wake_mode', 'all')}"
        others.append(f"{other.get('name') or key}（{key}，{detail}）")
    if others:
        yield "其他可访问频道 " + "、".join(others)


def _actions(fsm, actor, task, *, claim=False):
    """Match the same status and selector checks as Tasks.transition. Never run guards here."""
    actions = []
    for action, edge in fsm.transitions.items():
        if claim and not fsm.is_claim_transition(action):
            continue
        allowed, _ = fsm.can_transition(action, actor=actor, task=task, is_member=True)
        if allowed:
            guard = "（执行时另有条件校验）" if "guard" in edge else ""
            actions.append(f"{action} → {edge['to']}{guard}")
    return "、".join(actions) or "无"


def _task_facts(state, actor, task, fsm):
    aid = actor["agent_id"]
    if task:
        owner = task.get("assignee_agent_id")
        assignee = "你" if owner == aid else (state["agents"].get(owner) or {}).get("name", "无")
        yield f"绑定任务 {task['id']}，状态 {task['status']}（{task['phase']}），负责人 {assignee}。"
        yield f"任务标题 {task['title']}"
        yield f"当前身份与状态匹配的动作 {_actions(fsm, actor, task)}"
    assigned = []
    eligible = 0
    for item in state.get("tasks", {}).values():
        if fsm.is_unassigned(item["status"]) and fsm.is_eligible(actor, item, is_member=True):
            eligible += 1
        if task and item["id"] == task["id"]:
            continue
        if item.get("assignee_agent_id") == aid and not fsm.is_terminal(item["status"]):
            assigned.append(f"{item['id']} {item['title']}（{item['status']}）")
    if assigned:
        yield ("你负责的其他活跃任务 " if task else "你负责的活跃任务 ") + "、".join(assigned)
    yield f"符合你领取资格的未分配任务数 {eligible}"


def _workspace_facts(gateway, actor, run):
    """Use actual runtime mounts and only this actor's projected private copies."""
    lines = []
    if gateway is None or not gateway.has_workspaces:
        return lines, False
    specs = gateway.workspace_projections_for([actor])
    spec = specs.get(actor["name"], {})
    mounts = {Path(path).name: path for path in run.add_dirs}
    for mode, label in (("readonly", "只读目录"), ("shared", "共享可写目录")):
        for name, _ in spec.get(mode, ()):
            if name in mounts:
                lines.append(f"{label} {name}  {mounts[name]}")
    for name, _ in spec.get("isolated", ()):
        lines.append(f"私有工作区副本 {name}  workspaces/{name}")
    git = spec.get("git", ())
    if git:
        branches = gateway.workspace_git_branches()
        for name, _ in git:
            lines.append(f"Git 本地副本 {name}  workspaces/{name}（共享仓库分支 {branches[name]}）")
    return lines, bool(git)


def _held_draft(pending):
    body = str(pending.get("body") or "")
    if len(body) > _FIELD_MAX:
        body = body[:_FIELD_MAX] + "\n（草稿已截断）"
    return (f"上次频道回复因 send_held 未发出（result_id={pending['id']}，seen={pending.get('seen', 0)}）。"
            f"以下为未发布的草稿\n{body}")


def build_turn_prompt(controller, aid, target, state, *, task, run, fresh, held_pending, fsm):
    """Build a channel snapshot. Channel history is rendered separately under its byte budget."""
    cid = target["id"]
    archived = is_archived(target) or is_archived(state["channels"][cid])
    actor = controller._actor_for(aid, state)
    config = state.get("config") or {}
    members = _raft_member_ids(controller, cid, state) & controller._desired_channel_members(state, cid)
    peers = [agent for key, agent in state["agents"].items() if key != aid and key in members]
    gateway = controller._ensure_world_loaded(state)
    world = gateway is not None and gateway.has_agent_tools(actor)
    workspaces, git = _workspace_facts(gateway, actor, run)
    facts = [
        *_channel_facts(controller, aid, cid, state, task, fsm, peers, archived),
        *_task_facts(state, actor, task, fsm),
        f"私有沙盒工作目录 {run.cwd}。本环境不允许直接访问外网。",
        *workspaces,
    ]
    if world:
        facts.append("受控资源通过 World 接口访问。权限取决于个人身份，频道成员资格不授予资源写权限。")
        summary = gateway.prompt_summary(actor)
        if summary:
            facts.append(summary)
    if fresh:
        facts.append(f"本轮包含的频道更新截至 seq={fresh[-1]['seq']}。")
    if held_pending:
        facts.append(_held_draft(held_pending))
    header = _header(controller, state["agents"][aid], actor, config, facts, peers=peers,
                     adhoc=config.get("adhoc_channels") or "off", world=world, git=git, archived=archived)
    return header, _render_factory(controller)


def build_claim_prompt(controller, aid, state, *, opened, fsm):
    """The queue shares scenario context, but has no channel or World tool surface."""
    actor = controller._actor_for(aid, state)
    limit = fsm.max_claims_per_turn
    cap = f"本轮领取上限为 {limit} 个" if limit is not None else "本轮无领取数量上限"
    facts = [
        f"当前是领取检查轮，{cap}。本轮不提供频道和 World 接口。",
        "符合领取资格的未分配任务及匹配的领取动作",
    ]
    for item in opened:
        details = []
        if item.get("tags"):
            details.append("tags=" + ",".join(item["tags"]))
        if item.get("template"):
            details.append("template=" + item["template"])
        details.append(f"领取动作 {_actions(fsm, actor, item, claim=True)}")
        facts.append(f"- {item['id']} {item['title']}  " + "  ".join(details))
    return _header(controller, state["agents"][aid], actor, state.get("config") or {}, facts, claim=True)
