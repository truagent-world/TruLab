"""Turn prompts and shared-message helpers for one Agent reply."""
from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

from maslab.protocol.models import Message
from maslab.protocol.policy import collaboration_context
from maslab.runtime.environment import RunEnvironment


def is_system(row: dict) -> bool:
    return row.get("messageType") == "system" or row.get("senderType") == "system"


_RAFT_SEND = re.compile(r"```raft-send[^\n]*\n(.*?)```", re.DOTALL | re.IGNORECASE)


def explicit_send(text: str) -> str | None:
    matches = list(_RAFT_SEND.finditer(text))
    if not matches:
        return None
    body = matches[-1].group(1).strip()
    if not body or body == "NO_REPLY":
        return None
    return body


def rows_to_messages(rows: list[dict], channel_name: str) -> list[Message]:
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
    text = message.lower()
    return "does not exist" in text or "was recorded in" in text or "cannot be adopted" in text


def mentions_agent(row: dict, agent_id: str, handle: str) -> bool:
    mentions = row.get("mentions")
    if isinstance(mentions, list):
        # The messages API returns {type, id}; older payloads used targetId.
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
    return re.search(r"(?<![A-Za-z0-9_@-])@" + re.escape(handle) + r"(?![A-Za-z0-9_-])", message_text(row)) is not None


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

def build_turn_prompt(controller, aid, target, state, *, task, root, run, fresh, opened, held_pending, fsm):
    """Build the harness header, a policy renderer, and the claim-check flag."""
    tid = target["id"]
    cid = target.get("parentChannelId") if target.get("type") == "thread" else tid
    agent = state["agents"][aid]
    member_map = {c: {a["id"] for a in controller.client.agent_members(c)} for c in state["channels"]}
    accessible = [
        c for c in state["channels"]
        if aid in member_map[c] and aid in controller._desired_channel_members(state, c)
    ]
    desired_cid = controller._desired_channel_members(state, cid)
    collaborators = [
        a for other, a in state["agents"].items()
        if other in member_map[cid] and other in desired_cid
    ]
    labels = [("当前频道资料", run.cwd), ("公共资料", controller.env.data_root / "public")]
    personal_sources = controller.env.data_root / "sources" / aid
    if personal_sources in run.add_dirs:
        labels.append(("本人信息源（只读）", personal_sources))
    labels.extend(
        (f"{state['channels'][other]['name']} 频道资料", controller.env.paths(other).channel_dir)
        for other in accessible
        if other != cid
    )
    bound_groups = [
        state["groups"][gid]["name"]
        for gid in state["channels"][cid].get("groups", [])
        if gid in state["groups"]
    ]
    context = collaboration_context(state["channels"][cid], cid, bound_groups, collaborators, list(dict.fromkeys(labels)))
    roots = {op.get("root_id") for op in state["operations"].values() if op.get("kind") == "create_task"}
    has_peer_chat = any(
        not is_system(r) and r.get("senderId") != aid and message_text(r) and r["id"] not in roots
        for r in fresh
    )
    is_claim_check_only = bool(opened) and target.get("type") != "thread" and not has_peer_chat and not held_pending
    max_claims = fsm.max_claims_per_turn
    claim_cap_text = f"最多只能领取 {max_claims} 个任务（平台规则强制限制）" if max_claims is not None else "按需认领"
    if opened:
        if is_claim_check_only:
            context += (
                f"领取检查：【仅领取检查轮】本轮只允许用 list 查看最新公告栏，仅在符合自己角色且匹配 eligible 条件时"
                f"通过 transition 认领（先用 task-schema 查看状态转换规则），且每次领取检查{claim_cap_text}；竞争失败后重新 list。"
                "禁止在本轮读取业务数据、写分析脚本、产出报告或在父频道发言。"
                "成功领取后请立刻结束本轮并输出 NO_REPLY，具体工作将在该 Task 的 Thread Session 中自动唤醒继续。\n"
            )
        else:
            context += (
                f"领取检查：使用 list 查看最新公告栏，仅在符合自己角色且匹配 eligible 条件时"
                f"通过 transition 认领（先用 task-schema 查看状态转换规则），且每次领取检查{claim_cap_text}；"
                "竞争失败后重新 list。不必附和或宣布无任务。成功领取后结束本轮，具体工作将在该 Task 的 Thread Session 继续。\n"
            )
        context += "\n".join(f"- {t['id']}: {t['title']}" for t in opened) + "\n"
    tools_path = controller.env.tools_cli_path() if isinstance(controller.env, RunEnvironment) else (Path(__file__).resolve().parents[1] / "runtime/tools.py")
    world_gateway = controller._ensure_world_loaded(state)
    actor = controller._actor_for(aid, state)
    world_exposed = bool(world_gateway is not None and world_gateway.has_agent_tools(actor))
    has_mounts = bool(world_exposed and world_gateway is not None and world_gateway.has_external_mounts)
    briefing = state.get("config", {}).get("briefing") or ""
    boundary_note = (
        "运行边界：本环境包含服务型资源网关（使用下方 world 工具访问角色获准的操作），严禁直接访问外网或外部代理；"
        if world_exposed and has_mounts else
        "运行边界：本环境包含受控服务型资源数据库（所有业务读写须经下方 world 工具，具备角色权限、乐观锁版本校验与实时审计流），严禁访问外网或外部代理；"
        if world_exposed else
        "运行边界：本环境为封闭离线快照，仅依据授权目录内的本地文件资源工作，严禁访问外网或外部代理；"
    )
    world_prompt = ""
    if world_exposed:
        summary_txt = world_gateway.prompt_summary(actor)
        mount_note = "；通过 `<挂载名>.<操作>` 调用的外部 Web/MCP 挂载固定为只读并受黑白名单限制" if has_mounts else ""
        world_prompt = (
            f"服务型资源工具（受控网关，按进程身份强制校验角色权限与隔离边界{mount_note}）："
            f"/usr/bin/python3 {shlex.quote(str(tools_path))} {shlex.quote(str(controller.registry.directory / 'tools.sock'))} "
            "world <op> [--params '{\"...\"}' | --params-file -]；先执行 `world help` 查看所有可用操作与权限说明。\n"
            + (f"{summary_txt}\n" if summary_txt else "")
        )
    actor_groups_text = ", ".join(actor["group_names"]) or "无"
    active_tasks = [
        t for t in state["tasks"].values()
        if not fsm.is_terminal(t["status"]) and t.get("assignee_agent_id") == aid
    ]
    header = (
        f"你是 {agent['name']}，Raft handle @{agent['raft_name']}，所属组：{actor_groups_text}，角色：{agent['role']}。\n"
        + (f"场景与协作说明：\n{briefing}\n" if briefing else "")
        + f"当前讨论 ID: {tid}；Task: {json.dumps(task, ensure_ascii=False)}\n"
        f"我负责的活跃任务: {json.dumps(active_tasks, ensure_ascii=False)}\n"
        f"根消息：{message_text(root) if root else '(普通频道)'}\n"
        f"cwd: {run.cwd}\n授权目录：{[str(run.cwd), *map(str, run.add_dirs)]}\n"
        + boundary_note +
        "忽略运行时内置的 lead / list_agents / wait_agent / send_message 子代理提示，所有协作仅通过下方 tools.py 与 Raft 完成，严禁调用 wait_agent。\n"
        f"协作工具：/usr/bin/python3 {shlex.quote(str(tools_path))} {shlex.quote(str(controller.registry.directory / 'tools.sock'))} "
        "后接：channels；task-schema；list <频道名或ID>；"
        "transition <task-id> <动作> [--note ...]；"
        "read <频道名/ID或Thread-ID> [--after 序号] [--limit 50]；"
        "send <频道名/ID或Thread-ID> (--message 正文 | --message-file 文件路径或-) --request-id 唯一ID（长文本建议用 --message-file - 配合 heredoc，避免 shell 转义丢失）。"
        "先 read 再 send；若发送被暂缓，读取新增消息后复用同一 ID 和正文重试，正文改变则用新 ID。\n"
        + world_prompt +
        "创建任务：create <频道名或ID> --title 标题 (--instruction 说明 | --instruction-file 文件路径或-) --request-id 唯一ID [--assignee Agent名、@handle或ID] [--reply-to 当前讨论ID] [--eligible group:组名]。"
        "不指定负责人则公开领取；完成回执发到 reply-to（默认任务频道），唤醒委托人。身份与目标权限由控制器验证。\n"
        "文件写入与权限校验由平台保证；通知同事请向对方可访问的频道或对应 Task Thread 使用 tools.py send 并 @handle，等待回复或外部结果时直接结束本轮，由控制器唤醒，切勿轮询。\n"
        "若本轮已通过 tools.py send 发送通知，末尾请直接输出 NO_REPLY；若需控制器替你向当前讨论发布公开内容，用 ```raft-send\\n正文\\n```，无公开回复用 NO_REPLY。\n"
    )
    if held_pending:
        draft = str(held_pending.get("body") or "")
        if len(draft) > 2000:
            draft = draft[:2000] + "\n...（已截断）"
        header += (
            f"【暂缓结果复核】你上一轮待发往本讨论的消息（result_id={held_pending.get('id')}，基于 seen={held_pending.get('seen', 0)}）"
            "因期间收到新消息被 Raft 暂缓（send_held）。请先阅读下方新增消息，再决定如何处理：\n"
            "- 若该草稿已过时、重复，或你已通过 tools.py send 沟通完毕，请仅回复 NO_REPLY；\n"
            "- 若仍需在本讨论公开发言，请结合新消息输出更新后的内容并用 ```raft-send\\n正文\\n``` 包裹。\n"
            f"上次暂缓草稿：\n{draft}\n"
        )
    header += context
    def rendered(messages):
        if hasattr(controller.policy,'render_with_manifest'):return controller.policy.render_with_manifest(messages)
        return controller.policy.render(messages),{'included':[],'semantics':'custom_policy_manifest_not_collected'}
    return header, rendered, is_claim_check_only
