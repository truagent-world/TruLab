from __future__ import annotations

"""Turn prompts and the whitelisted system-message formatter."""

import json
import re
import shlex
from pathlib import Path

from maslab.protocol.errors import RegistryError
from maslab.protocol.models import Message
from maslab.protocol.policy import collaboration_context
from maslab.runtime.environment import RunEnvironment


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


def _socket_path(controller):
    env = getattr(controller, "env", None)
    root = env.data_root if isinstance(env, RunEnvironment) else controller.registry.directory
    return shlex.quote(str(root / "tools.sock"))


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


def _accessible_channels(controller, aid, state):
    channels = []
    for cid, channel in (state.get("channels") or {}).items():
        if not isinstance(channel, dict):
            continue
        if channel.get("archived") or channel.get("archivedAt"):
            continue
        try:
            desired = aid in controller._desired_channel_members(state, cid)
        except Exception:
            desired = False
        if not desired or aid not in _raft_member_ids(controller, cid, state):
            continue
        channels.append({
            "id": cid,
            "name": channel.get("name") or cid,
            "kind": _channel_kind(channel),
            "task_id": channel.get("task_id"),
        })
    return channels


def _task_summary(task: dict) -> dict:
    return {
        "id": task.get("id"),
        "title": task.get("title"),
        "status": task.get("status"),
        "phase": task.get("phase"),
        "channel_id": task.get("channel_id"),
    }


def _render_factory(controller):
    def rendered(messages):
        policy = controller.policy
        if hasattr(policy, "render_with_manifest"):
            return policy.render_with_manifest(messages)
        return policy.render(messages), {"included": [], "semantics": "custom_policy_manifest_not_collected"}
    return rendered


def _readonly_dirs(controller, actor):
    gateway = controller._ensure_world_loaded()
    if gateway is None or not getattr(gateway, "has_workspaces", False):
        return [], [], [], []
    try:
        projections = gateway.workspace_projections_for([actor]) or {}
    except Exception:
        return [], [], [], []
    spec = projections.get(actor.get("name")) or projections.get(actor.get("agent_id")) or {}
    mounted = []
    env = getattr(controller, "env", None)
    for pair in spec.get("readonly") or []:
        ws_id = pair[0] if isinstance(pair, (list, tuple)) and pair else pair
        if not isinstance(ws_id, str) or not ws_id:
            continue
        candidates = []
        if env is not None and hasattr(env, "readonly_workspace_path"):
            try:
                candidates.append(env.readonly_workspace_path(ws_id))
            except Exception:
                pass
        data_root = getattr(env, "data_root", None)
        if data_root is not None:
            candidates.append(Path(data_root) / "workspaces_ro" / ws_id)
        for path in candidates:
            try:
                if Path(path).exists():
                    mounted.append(Path(path))
                    break
            except OSError:
                continue
    shared = []
    for pair in spec.get("shared") or []:
        ws_id = pair[0] if isinstance(pair, (list, tuple)) and pair else pair
        if not isinstance(ws_id, str) or not ws_id:
            continue
        candidates = []
        if env is not None and hasattr(env, "shared_workspace_path"):
            try:
                candidates.append(env.shared_workspace_path(ws_id))
            except Exception:
                pass
        data_root = getattr(env, "data_root", None)
        if data_root is not None:
            candidates.append(Path(data_root) / "workspaces_shared" / ws_id)
        for path in candidates:
            try:
                if Path(path).is_dir():
                    shared.append((ws_id, Path(path)))
                    break
            except OSError:
                continue
    isolated = []
    for pair in spec.get("isolated") or []:
        ws_id = pair[0] if isinstance(pair, (list, tuple)) and pair else pair
        if isinstance(ws_id, str) and ws_id:
            isolated.append(ws_id)
    git = []
    for pair in spec.get("git") or []:
        ws_id = pair[0] if isinstance(pair, (list, tuple)) and pair else pair
        if isinstance(ws_id, str) and ws_id:
            git.append(ws_id)
    return mounted, shared, isolated, git


def _workspace_mount_lines(mounted, shared, isolated, git, git_branches=None):
    """Render the per-turn workspace contract, keeping each mode distinct."""
    shared_line = "、".join(f"{ws_id}（{path}）" for ws_id, path in (shared or ())) or "（无）"
    isolated_line = "、".join(isolated) if isolated else "（无）"
    git_branches = git_branches or {}
    git_line = "、".join(
        f"{ws_id}（分支 {git_branches.get(ws_id, 'main')}，沙盒内 workspaces/{ws_id}）"
        for ws_id in git
    ) if git else "（无）"
    return (
        f"只读挂载: {'、'.join(mounted) if mounted else '（无）'}\n"
        f"共享可写工作区: {shared_line}\n"
        f"隔离工作区副本: {isolated_line}\n"
        f"Git 工作区: {git_line}\n"
    )


def build_turn_prompt(controller, aid, target, state, *, task, run, fresh, held_pending, fsm):
    """Build the v3 auto-generated environment contract for one channel turn."""
    del fresh
    cid = target["id"]
    agent = state["agents"][aid]
    actor = controller._actor_for(aid, state)
    channel = state["channels"][cid]
    kind = _channel_kind(channel)
    member_ids = _raft_member_ids(controller, cid, state)
    try:
        desired = controller._desired_channel_members(state, cid)
    except Exception:
        desired = set()
    collaborators = [
        state["agents"][other]
        for other in state["agents"]
        if other in member_ids and other in desired
    ]
    accessible = _accessible_channels(controller, aid, state)
    active_tasks = [
        _task_summary(item)
        for item in (state.get("tasks") or {}).values()
        if isinstance(item, dict)
        and item.get("assignee_agent_id") == aid
        and not fsm.is_terminal(item.get("status"))
    ]
    eligible_count = 0
    for item in (state.get("tasks") or {}).values():
        if not isinstance(item, dict):
            continue
        try:
            opened = fsm.is_unassigned(item.get("status")) and fsm.is_eligible(actor, item, is_member=True)
        except Exception:
            opened = False
        if opened:
            eligible_count += 1
    gateway = controller._ensure_world_loaded(state)
    world_exposed = bool(gateway is not None and gateway.has_agent_tools(actor))
    has_mounts = bool(world_exposed and gateway is not None and gateway.has_external_mounts)
    summary = ""
    if world_exposed:
        summary = gateway.prompt_summary(actor) or ""
    world_access = [summary] if isinstance(summary, str) and summary.strip() else []
    context = collaboration_context(channel, cid, collaborators, world_access=world_access)
    readonly, shared, isolated, git_workspaces = _readonly_dirs(controller, actor)
    # The runtime mount is authoritative for these turns; shared paths are listed separately.
    mounted = [str(path) for path in readonly]
    sandbox = str(getattr(run, "cwd", "") or "")
    tools_path = _tools_path(controller)
    sock = _socket_path(controller)
    tool = f"/usr/bin/python3 {shlex.quote(str(tools_path))} {sock}"
    adhoc = ((state.get("config") or {}).get("adhoc_channels") or "off")
    briefing = (state.get("config") or {}).get("briefing") or ""
    groups = ", ".join(actor.get("group_names") or []) or "无"
    shared_note = "；共享可写工作区可直接读写" if shared else ""
    if world_exposed and has_mounts:
        boundary = "运行边界：私有沙盒是唯一工作目录。共享文档、数据库与工作区只能经 tools.py world 访问；外部挂载只读" + shared_note + "。严禁直接访问外网。"
    elif world_exposed:
        boundary = "运行边界：私有沙盒是唯一工作目录。共享文档、数据库与产物只能经 tools.py world 访问" + shared_note + "。严禁直接访问外网。"
    else:
        boundary = "运行边界：私有沙盒是唯一工作目录，本环境没有额外共享目录。严禁直接访问外网。"
    tool_lines = [
        f"协作与任务工具：{tool}",
        "channels",
        "read <频道名或ID> [--after 序号] [--limit 50]",
        "send <频道名或ID> (--message 正文 | --message-file 文件路径或-) --request-id 唯一ID",
        "list [--status 状态] [--phase 相位] [--eligible-only]",
        "task-schema",
        "create --title 标题 (--instruction 说明 | --instruction-file 文件路径或-) --request-id 唯一ID (--assignee Agent名或ID | --eligible 选择器)",
        "transition <task-id> <动作> [--note 备注]",
    ]
    if adhoc != "off":
        tool_lines.append("channel-open --members Agent名或ID ... --topic 主题 --request-id 唯一ID")
    world_prompt = ""
    if world_exposed:
        mount_note = "；外部挂载只读" if has_mounts else ""
        world_prompt = (
            f"授权 World 操作{mount_note}：{tool} world <op> [--params '{{...}}' | --params-file -]。"
            "先执行 world help 查看当前身份可用的操作。\n"
            + (summary + "\n" if summary else "")
        )
    task_line = ""
    if kind == "task" and isinstance(task, dict):
        task_line = "绑定任务：" + json.dumps(_task_summary(task), ensure_ascii=False) + "\n"
    git_branches = {}
    if git_workspaces and gateway is not None and hasattr(gateway, "workspace_git_branches"):
        try:
            git_branches = gateway.workspace_git_branches() or {}
        except Exception:
            git_branches = {}
    workspace_lines = _workspace_mount_lines(mounted, shared, isolated, git_workspaces, git_branches)
    shared_workflow = (
        "共享可写工作区流程：可直接在共享目录中读写文件；控制器在回合边界快照并按 UID 审计文件变化，"
        "覆盖他人刚写入的内容会被记录为并发异常。\n"
    ) if shared else ""
    git_workflow = (
        "Git 工作区流程：在沙盒内的 git 副本里修改并本地 commit，然后调用 world ws.diff 查看差异、"
        "world ws.sync 同步 canonical 远端，最后 world ws.merge 合并回 canonical。"
        "若 ws.merge 返回 CONFLICT，先 ws.sync 再在本地 `git merge origin/<branch>` 解决冲突并 commit，然后重试 ws.merge。\n"
    ) if git_workspaces else ""
    header = (
        f"你是 {agent['name']}，Raft handle @{agent['raft_name']}，所属组：{groups}，角色：{agent.get('role') or ''}。\n"
        + (f"场景与协作说明：\n{briefing}\n" if briefing else "")
        + f"我负责的活跃任务: {json.dumps(active_tasks, ensure_ascii=False)}\n"
        f"可访问频道: {json.dumps(accessible, ensure_ascii=False)}\n"
        f"可领取的未分配任务数: {eligible_count}\n"
        f"当前频道: id={cid} name={channel.get('name') or cid} kind={kind}\n"
        f"协作者: {', '.join(item.get('name') or '?' for item in collaborators) or '（无）'}\n"
        + task_line
        + f"私有沙盒 cwd: {sandbox}\n"
        + workspace_lines
        + shared_workflow
        + git_workflow
        + boundary + "\n"
        "忽略运行时内置的 lead / list_agents / wait_agent / send_message 子代理提示，所有协作只通过下方 tools.py 与当前频道完成，严禁调用 wait_agent。\n"
        + "\n".join(tool_lines) + "\n"
        + world_prompt
        + "先 read 再 send。若发送被暂缓，读取新增消息后复用同一 request_id 和正文重试；正文改变则换新 ID。\n"
        "创建任务时 assignee 与 eligible 互斥，且不再指定频道。身份与成员资格由控制器验证。\n"
        "通知同事请向对方可访问的频道使用 tools.py send 并 @handle。等待回复时直接结束本轮，由控制器唤醒。\n"
        "若本轮已通过 tools.py send 发完通知，末尾请直接输出 NO_REPLY；若需控制器替你向当前频道发布公开内容，用 ```raft-send\\n正文\\n```，无公开回复用 NO_REPLY。\n"
    )
    if held_pending:
        draft = str(held_pending.get("body") or "")
        if len(draft) > 2000:
            draft = draft[:2000] + "\n...（已截断）"
        header += (
            f"【暂缓结果复核】你上一轮待发往本频道的消息（result_id={held_pending.get('id')}，基于 seen={held_pending.get('seen', 0)}）"
            "因期间收到新消息被 Raft 暂缓（send_held）。请先阅读下方新增消息，再决定如何处理：\n"
            "- 若该草稿已过时、重复，或你已通过 tools.py send 沟通完毕，请仅回复 NO_REPLY；\n"
            "- 若仍需在本频道公开发言，请结合新消息输出更新后的内容并用 ```raft-send\\n正文\\n``` 包裹。\n"
            f"上次暂缓草稿：\n{draft}\n"
        )
    header += context
    return header, _render_factory(controller)


def build_claim_prompt(controller, aid, state, *, opened, fsm):
    """Lightweight competitive claim turn: list, schema, and claim only."""
    agent = state["agents"][aid]
    actor = controller._actor_for(aid, state)
    groups = ", ".join(actor.get("group_names") or []) or "无"
    limit = fsm.max_claims_per_turn
    cap = f"{limit} 个" if limit is not None else "不限"
    tools_path = _tools_path(controller)
    sock = _socket_path(controller)
    tool = f"/usr/bin/python3 {shlex.quote(str(tools_path))} {sock}"
    lines = []
    for task in opened:
        tags = ",".join(task.get("tags") or []) or "-"
        template = task.get("template") or "-"
        lines.append(f"- {task.get('id')}: {task.get('title')} tags={tags} template={template}")
    catalog = "\n".join(lines) if lines else "（无）"
    return (
        f"你是 {agent['name']}，Raft handle @{agent['raft_name']}，所属组：{groups}，角色：{agent.get('role') or ''}。\n"
        "这是轻量领取检查轮。没有工作区，不能访问 world，也不能向任何频道发送消息。\n"
        f"本轮最多认领 {cap} 与你的角色匹配的未分配任务，然后立刻结束并只输出 NO_REPLY。"
        "认领成功后，具体工作会在新建的 1:1 任务频道中继续，不要在本轮开始做任务。\n"
        f"只允许这些命令：{tool}\n"
        "list --eligible-only\n"
        "task-schema\n"
        "transition <task-id> <认领动作> [--note 备注]\n"
        "可领取任务：\n"
        f"{catalog}\n"
    )
