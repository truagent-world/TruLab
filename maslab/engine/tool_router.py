from __future__ import annotations

"""Agent tool actions for flat channels, claim isolation, and task receipts."""

import json
import re
import time
from uuid import uuid4

from maslab.engine.prompt import format_system_message, is_system
from maslab.protocol.agents import normalize_selectors
from maslab.protocol.errors import RegistryError
from maslab.raft.client import RaftError


CLAIM_TARGET_ID = "__claim_queue__"
_CLAIM_ONLY = "领取检查轮仅允许 list / task-schema / claim 认领操作，禁止访问 world 或发送频道消息"


def _claim_turn(controller, aid):
    turns = getattr(controller, "_active_claim_turns", None) or {}
    return turns.get(aid)


def _reject_claim_tools(controller, aid, request):
    slot = _claim_turn(controller, aid)
    if slot is None:
        return
    action = request.get("action")
    if action in {"list", "task-schema"}:
        return
    if action == "transition":
        state = controller.registry.read()
        fsm = controller.tasks.machine(state)
        if fsm.is_claim_transition(request.get("transition") or ""):
            return
    raise RegistryError(_CLAIM_ONLY)


def tool_target(controller, aid, value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise RegistryError("目标必须是本 Run 的频道名称或频道 ID")
    channels = controller.registry.read()["channels"]
    if value in channels:
        tid = value
    else:
        matches = [
            cid for cid, item in channels.items()
            if isinstance(item, dict) and (item.get("name") == value or item.get("raft_name") == value)
        ]
        if len(matches) != 1:
            raise RegistryError("目标不属于本 Run" if not matches else "目标频道名称不唯一")
        tid = matches[0]
    stored = channels[tid]
    if stored.get("archived") or stored.get("archivedAt"):
        raise RegistryError("目标已归档")
    controller.require_member(aid, tid)
    try:
        live = controller.client.get_channel(tid)
    except Exception:
        live = None
    if isinstance(live, dict) and (live.get("archivedAt") or live.get("archived")):
        raise RegistryError("目标已归档")
    kind = stored.get("kind")
    if kind not in {"task", "collab"}:
        kind = "task" if stored.get("task_id") else "collab"
    return {
        "id": tid,
        "name": stored.get("name") or tid,
        "raft_name": stored.get("raft_name") or stored.get("name") or tid,
        "kind": kind,
        "task_id": stored.get("task_id"),
    }


def tool_request_id(request):
    value = request.get("request_id")
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise RegistryError("必须提供稳定的 request_id（1–128 字符），失败后复用同一 ID")
    return value.strip()


def read_discussion(controller, aid, request):
    target = controller._tool_target(aid, request.get("target"))
    after, limit = request.get("after", 0), request.get("limit", 50)
    if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise RegistryError("after 必须非负，limit 必须为 1–100")
    rows = controller.client.messages(target["id"], after)
    selected, size = [], 0
    read_limit = getattr(getattr(controller, "runtime", None), "tool_read_max_bytes", 48_000)
    for row in rows[:limit]:
        item = {k: row[k] for k in ("id", "seq", "senderId", "senderType", "content", "text", "body", "mentions", "messageType") if k in row}
        length = len(json.dumps(item, ensure_ascii=False).encode())
        if size + length > read_limit:
            if not selected:
                raise RegistryError("单条消息超过工具读取预算")
            break
        selected.append(item)
        size += length
    seen = max((int(row.get("seq") or 0) for row in selected), default=after)
    prior = controller.registry.progress(aid, target["id"]).get("tool_seen", 0)
    controller.registry.update_progress(aid, target["id"], tool_seen=max(int(prior or 0), seen))
    observer = getattr(controller, "observer", None)
    if observer:
        observer.observe_messages(selected, target["id"])
    if getattr(controller, "trace", None):
        controller.trace.append({
            "op": "discussion_read",
            "agent_id": aid,
            "target_id": target["id"],
            "message_ids": [row.get("id") for row in selected],
        })
    return {"target_id": target["id"], "messages": selected, "last_seq": seen, "has_more": len(selected) < len(rows)}


def advance_tool_seen(controller, aid, target_id, seq):
    try:
        seq_num = int(seq)
    except (TypeError, ValueError):
        return
    if seq_num <= 0:
        return
    prior = int(controller.registry.progress(aid, target_id).get("tool_seen", 0) or 0)
    if seq_num > prior:
        controller.registry.update_progress(aid, target_id, tool_seen=seq_num)


def send_discussion(controller, aid, request):
    target = controller._tool_target(aid, request.get("target"))
    body = request.get("body")
    msg_limit = getattr(getattr(controller, "runtime", None), "message_max_bytes", 32_000)
    if not isinstance(body, str) or not body.strip() or len(body.encode()) > msg_limit:
        raise RegistryError(f"消息不能为空或超过 {msg_limit} 字节")
    rid = "send:" + aid + ":" + controller._tool_request_id(request)
    with controller.registry.transaction() as state:
        op = state["operations"].setdefault(rid, {
            "kind": "send_message",
            "id": str(uuid4()),
            "agent_id": aid,
            "target_id": target["id"],
            "body": body,
        })
        if op.get("kind") != "send_message" or op.get("target_id") != target["id"] or op.get("body") != body:
            raise RegistryError("发送请求 ID 已用于不同内容")
        if "receipt" in op:
            return op["receipt"]
    progress = controller.registry.progress(aid, target["id"])
    with controller.lock:
        active_seen = int(controller.__dict__.setdefault("_active_prompt_seen", {}).get((aid, target["id"]), 0))
    seen = max(int(progress.get("tool_seen", 0) or 0), int(progress.get("seen", 0) or 0), active_seen)
    pending = {"id": op["id"], "body": body, "seen": seen}
    try:
        receipt = controller._publish(aid, target, pending)
    except RaftError as exc:
        if getattr(exc, "code", None) == "send_held":
            if getattr(controller, "trace", None):
                controller.trace.append({
                    "op": "tool_send_held",
                    "agent_id": aid,
                    "target_id": target["id"],
                    "result_id": op["id"],
                    "seen": seen,
                    "error_code": exc.code,
                })
            raise RaftError(
                "目标频道在你上次读取后有新消息，本次 tools.py send 未发出。"
                "请先用 tools.py read <target> 查看新增消息，确认内容仍适用后复用同一 --request-id 重试；"
                "若修改正文请换新的 --request-id。",
                exc.status,
                exc.code,
            ) from exc
        raise
    with controller.registry.transaction() as state:
        state["operations"][rid]["receipt"] = receipt
    if isinstance(receipt, dict):
        controller._advance_tool_seen(aid, target["id"], receipt.get("messageSeq") or receipt.get("seq"))
    with controller.lock:
        counts = controller.__dict__.setdefault("_agent_tool_send_count", {})
        counts[aid] = counts.get(aid, 0) + 1
    controller._last_activity_at = time.monotonic()
    if getattr(controller, "trace", None):
        controller.trace.append({"op": "message_tool_sent", "agent_id": aid, "target_id": target["id"], "result_id": op["id"]})
    return receipt


def _shares_channel(controller, state, aid, cid):
    if cid not in (state.get("channels") or {}):
        return False
    channel = state["channels"][cid]
    if channel.get("archived") or channel.get("archivedAt"):
        return False
    try:
        desired = controller._desired_channel_members(state, cid)
    except Exception:
        return False
    if aid not in desired:
        return False
    try:
        members = {row.get("id") for row in controller.client.agent_members(cid) if isinstance(row, dict)}
    except Exception:
        members = set(channel.get("members") or [])
    return aid in members


def _receipt_channel(controller, state, aid, task):
    channels = state.get("channels") or {}
    collab = []
    for cid, channel in channels.items():
        if not isinstance(channel, dict) or channel.get("archived") or channel.get("archivedAt"):
            continue
        kind = channel.get("kind")
        if kind not in {"task", "collab"}:
            kind = "task" if channel.get("task_id") else "collab"
        if kind != "collab":
            continue
        if _shares_channel(controller, state, aid, cid):
            collab.append((cid, channel))
    general = [cid for cid, channel in collab if channel.get("name") == "general"]
    if general:
        return general[0]
    if collab:
        return collab[0][0]
    own = task.get("channel_id")
    if own and _shares_channel(controller, state, aid, own):
        return own
    return None


def task_receipts(controller):
    state = controller.registry.read()
    fsm = controller.tasks.machine(state)
    tasks = state.get("tasks") or {}
    for rid, op in list((state.get("operations") or {}).items()):
        if not isinstance(op, dict) or op.get("kind") != "create_task":
            continue
        aid = op.get("requester_agent_id")
        task = tasks.get(op.get("id"))
        if not aid or not isinstance(task, dict) or not fsm.is_terminal(task.get("status")):
            continue
        if op.get("receipt_sent") or op.get("receipt_skipped"):
            continue
        target_id = _receipt_channel(controller, state, aid, task)
        if target_id is None:
            with controller.registry.transaction() as current:
                stored = current["operations"].get(rid)
                if isinstance(stored, dict) and not stored.get("receipt_sent"):
                    stored["receipt_skipped"] = True
            if getattr(controller, "trace", None):
                controller.trace.append({"op": "task_receipt_skipped", "task_id": task["id"], "agent_id": aid})
            continue
        try:
            agents = state.get("agents") or {}
            owner = task.get("assignee_agent_id")
            assignee_name = agents.get(owner, {}).get("name") if owner and owner in agents else "无"
            body = format_system_message(
                "task_receipt",
                requester_handle=agents[aid]["raft_name"],
                task_id=task["id"],
                title=task.get("title") or "",
                status=task.get("status") or "",
                phase=task.get("phase") or "",
                assignee_name=assignee_name,
                channel_id=task.get("channel_id") or "-",
            )
            receipt = controller.client.post_message(target_id, body, random_id="task-done-" + task["id"])
            controller._last_activity_at = time.monotonic()
            observer = getattr(controller, "observer", None)
            if observer:
                observer.system_publication(
                    target_id,
                    body,
                    receipt,
                    system_kind="task_receipt",
                    platform_task_id=task["id"],
                )
            with controller.registry.transaction() as current:
                current["operations"][rid]["receipt_sent"] = receipt
                current["sessions"].setdefault(f"{aid}:{target_id}", {})["wake"] = True
        except (RegistryError, RaftError) as exc:
            if getattr(controller, "trace", None):
                controller.trace.append({
                    "op": "task_receipt_pending",
                    "task_id": task["id"],
                    "error_type": type(exc).__name__,
                })


def _bump_claim_recheck(controller, aid):
    state = controller.registry.read()
    fsm = controller.tasks.machine(state)
    try:
        actor = controller._actor_for(aid, state)
    except RegistryError:
        return
    remaining = False
    for task in (state.get("tasks") or {}).values():
        if not isinstance(task, dict):
            continue
        try:
            if fsm.is_unassigned(task.get("status")) and fsm.is_eligible(actor, task, is_member=True):
                remaining = True
                break
        except RegistryError:
            continue
    if not remaining:
        return
    current = int(controller.registry.progress(aid, CLAIM_TARGET_ID).get("recheck_rev") or 0)
    controller.registry.update_progress(aid, CLAIM_TARGET_ID, recheck_rev=current + 1)


def _channel_rows(controller, aid):
    result = []
    state = controller.registry.read()
    for cid, channel in state["channels"].items():
        if not isinstance(channel, dict):
            continue
        try:
            controller.require_member(aid, cid)
        except RegistryError:
            continue
        kind = channel.get("kind")
        if kind not in {"task", "collab"}:
            kind = "task" if channel.get("task_id") else "collab"
        result.append({
            "id": cid,
            "name": channel.get("name") or cid,
            "raft_name": channel.get("raft_name") or channel.get("name") or cid,
            "kind": kind,
            "task_id": channel.get("task_id"),
        })
    return result


def _open_adhoc(controller, aid, request):
    state = controller.registry.read()
    mode = (state.get("config") or {}).get("adhoc_channels") or "off"
    if mode == "off":
        raise RegistryError("当前场景未启用运行期临时频道（adhoc_channels=off）")
    if mode not in {"shared_peers", "any"}:
        raise RegistryError("adhoc_channels 仅支持 off、shared_peers、any")
    rid = tool_request_id(request)
    opkey = "channel_open:" + aid + ":" + rid
    existing = (state.get("operations") or {}).get(opkey)
    if isinstance(existing, dict) and existing.get("result"):
        return existing["result"]
    raw_members = request.get("members")
    if not isinstance(raw_members, list) or not raw_members:
        raise RegistryError("channel-open 需要至少一名受邀成员")
    member_ids = []
    for item in raw_members:
        mid = controller._named("agents", item)
        if mid not in member_ids:
            member_ids.append(mid)
    if aid not in member_ids:
        member_ids.insert(0, aid)
    if len(set(member_ids)) < 2:
        raise RegistryError("临时频道至少需要 2 名不同成员")
    if mode == "shared_peers":
        for peer in member_ids:
            if peer == aid:
                continue
            shared = False
            for cid in state["channels"]:
                if _shares_channel(controller, state, aid, cid) and _shares_channel(controller, state, peer, cid):
                    shared = True
                    break
            if not shared:
                raise RegistryError("adhoc_channels=shared_peers 仅允许拉取与你有共同频道的协作对象")
    runtime = getattr(controller, "runtime", None)
    max_adhoc = getattr(runtime, "max_adhoc_channels", None)
    if not isinstance(max_adhoc, int) or max_adhoc < 1:
        max_adhoc = getattr(runtime, "adhoc_channel_max_per_run", 16)
    adhoc_count = sum(1 for channel in state["channels"].values() if isinstance(channel, dict) and channel.get("adhoc"))
    if not (isinstance(existing, dict) and existing.get("channel_id")) and adhoc_count >= max_adhoc:
        raise RegistryError(f"本 Run 临时频道已达上限 {max_adhoc}")
    topic = request.get("topic")
    if topic is None:
        topic = ""
    if not isinstance(topic, str) or len(topic) > 200:
        raise RegistryError("topic 必须是不超过 200 字符的字符串")
    topic = topic.strip()
    if isinstance(existing, dict) and existing.get("channel_id"):
        cid = existing["channel_id"]
        ch_name = existing.get("name") or state["channels"].get(cid, {}).get("name")
    else:
        ch_name = "adhoc-" + uuid4().hex[:8]
        while any(channel.get("name") == ch_name for channel in controller.registry.read()["channels"].values()):
            ch_name = "adhoc-" + uuid4().hex[:8]
        cid = controller.create_channel(
            ch_name,
            agents=member_ids,
            wake_mode="all",
            kind="collab",
            adhoc=True,
            created_by=aid,
            topic=topic or None,
        )
        with controller.registry.transaction() as current:
            op = current["operations"].setdefault(opkey, {"kind": "channel_open", "agent_id": aid})
            if op.get("result"):
                return op["result"]
            op["channel_id"] = cid
            op["name"] = ch_name
    agents = controller.registry.read()["agents"]
    body = format_system_message(
        "adhoc_channel_opened",
        creator_name=agents[aid]["name"],
        channel_name=ch_name,
        channel_id=cid,
        topic=topic,
    )
    receipt = controller.client.post_message(cid, body, random_id="adhoc-open-" + cid)
    observer = getattr(controller, "observer", None)
    if observer:
        observer.system_publication(cid, body, receipt, system_kind="adhoc_channel_opened")
    result = {"id": cid, "name": ch_name, "members": member_ids, "topic": topic}
    with controller.registry.transaction() as current:
        op = current["operations"].setdefault(opkey, {"kind": "channel_open", "agent_id": aid})
        op["result"] = result
        op["channel_id"] = cid
        for peer in member_ids:
            if peer == aid:
                continue
            current["sessions"].setdefault(f"{peer}:{cid}", {})["wake"] = True
    return result


def tool_dispatch(controller, aid, request):
    _reject_claim_tools(controller, aid, request)
    action = request.get("action")
    if action == "world":
        return controller.dispatch_world(aid, request.get("op") or "", request.get("params") or {})
    if action == "channels":
        return _channel_rows(controller, aid)
    if action == "channel-open":
        return _open_adhoc(controller, aid, request)
    if action == "task-schema":
        state = controller.registry.read()
        return controller.tasks.machine(state).schema_for_actor(controller._actor_for(aid, state))
    if action == "read":
        return controller._read_discussion(aid, request)
    if action == "send":
        return controller._send_discussion(aid, request)
    if action == "list":
        state = controller.registry.read()
        params = request.get("params") or {}
        if not isinstance(params, dict):
            raise RegistryError("list params 必须是对象")
        return controller.tasks.list_tasks(
            state,
            actor=controller._actor_for(aid, state),
            status=params.get("status"),
            phase=params.get("phase"),
            eligible_only=bool(params.get("eligible_only", False)),
        )
    if action == "create":
        state = controller.registry.read()
        assignee_raw = request.get("assignee")
        eligible_raw = request.get("eligible")
        if assignee_raw and eligible_raw:
            raise RegistryError("Task 不能同时指定 assignee 与 eligible")
        if not assignee_raw and not eligible_raw:
            raise RegistryError("Task 必须指定 assignee 或 eligible")
        assignee = controller._named("agents", assignee_raw) if assignee_raw else None
        eligible = None
        if eligible_raw is not None:
            if isinstance(eligible_raw, str):
                eligible_raw = [eligible_raw]
            eligible = normalize_selectors(
                list(eligible_raw),
                groups={group["name"] for group in state["groups"].values()},
                agent_names={agent["name"] for agent in state["agents"].values()},
                label="task.eligible",
            )
        rid = "create:" + aid + ":" + controller._tool_request_id(request)
        return controller.tasks.create(
            request["title"],
            request["instruction"],
            request_id=rid,
            assignee_agent_id=assignee,
            eligible=eligible,
            template=request.get("template"),
            tags=request.get("tags") or (),
            requester_agent_id=aid,
        )
    if action == "transition":
        return controller.transition_task(
            request["task"],
            aid,
            request["transition"],
            note=request.get("note"),
            from_tool=True,
        )
    raise RegistryError(f"不支持的工具动作: {action}")


def transition_task(controller, task_id, aid, action, *, note=None, from_tool=False):
    slot = None
    reserved = False
    token = None
    try:
        state = controller.registry.read()
        fsm = controller.tasks.machine(state)
        is_claim = fsm.is_claim_transition(action)
        max_claims = fsm.max_claims_per_turn
        with controller.lock:
            active = controller.__dict__.setdefault("_active_claim_turns", {}).get(aid)
            if from_tool and active is not None:
                token = active.get("token")
                slot = active
                if is_claim and max_claims is not None:
                    claimed = slot.setdefault("claimed_ids", [])
                    in_flight = slot.setdefault("in_flight_ids", set())
                    if task_id not in claimed:
                        if len(claimed) >= max_claims:
                            raise RegistryError(
                                f"本轮领取检查已领取任务 {', '.join(claimed)}，一次领取检查最多只能领取 {max_claims} 个任务；"
                                "请先结束本轮（输出 NO_REPLY），在已领取任务的任务频道中处理完成后再领取下一个。"
                            )
                        if len(claimed) + len(in_flight) >= max_claims and task_id not in in_flight:
                            raise RegistryError(
                                f"本轮领取检查正在处理任务 {', '.join(sorted(in_flight))} 的领取请求，"
                                f"一次领取检查最多只能领取 {max_claims} 个任务，请勿并发领取多个任务。"
                            )
                        if task_id not in in_flight:
                            in_flight.add(task_id)
                            reserved = True
        result = controller.tasks.transition(task_id, aid, action, note=note, claim_slot=token)
        if from_tool and isinstance(result, dict) and slot is not None:
            with controller.lock:
                claimed = slot.setdefault("claimed_ids", [])
                in_flight = slot.setdefault("in_flight_ids", set())
                if is_claim:
                    rid = result.get("id") or task_id
                    if rid not in claimed:
                        claimed.append(rid)
                    in_flight.discard(task_id)
                    reserved = False
                elif result.get("phase") == "unassigned" and task_id in claimed:
                    claimed.remove(task_id)
        if is_claim and isinstance(result, dict) and result.get("channel_id"):
            channel_id = result["channel_id"]
            try:
                rows = controller.client.messages(channel_id, 0)
                if rows and all(is_system(row) for row in rows):
                    controller._advance_tool_seen(aid, channel_id, max(int(row.get("seq") or 0) for row in rows))
            except Exception:
                pass
        if isinstance(result, dict) and result.get("phase") == "terminal":
            _bump_claim_recheck(controller, aid)
            controller._task_receipts()
        return result
    except Exception as exc:
        if reserved and slot is not None:
            with controller.lock:
                slot.setdefault("in_flight_ids", set()).discard(task_id)
        if getattr(controller, "trace", None):
            controller.trace.append({
                "op": "task_failed",
                "action": action,
                "agent_id": aid,
                "task_id": task_id,
                "error_type": type(exc).__name__,
            })
        raise
