"""Agent tool actions: discussion, task handoff, and state transitions."""
from __future__ import annotations

import json
import re
import time
from uuid import uuid4

from maslab.engine.prompt import is_system
from maslab.protocol.errors import RegistryError
from maslab.protocol.task_machine import validate_selectors
from maslab.raft.client import RaftError


def tool_target(controller, aid, value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value):
        raise RegistryError("目标必须是本 Run 的频道名称、频道 ID 或 Thread ID")
    channels = controller.registry.read()['channels']
    matches = [cid for cid, item in channels.items() if item['name'] == value]
    tid = value if value in channels or not matches else matches[0]
    target = controller.client.get_channel(tid)
    cid = target.get('parentChannelId') if target.get('type') == 'thread' else target['id']
    controller.require_member(aid, cid)
    if target.get('archivedAt'):
        raise RegistryError("目标已归档")
    return target

def tool_request_id(request):
    value = request.get('request_id')
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise RegistryError("必须提供稳定的 request_id（1–128 字符），失败后复用同一 ID")
    return value

def read_discussion(controller, aid, request):
    target = controller._tool_target(aid, request.get('target'))
    after, limit = request.get('after', 0), request.get('limit', 50)
    if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise RegistryError("after 必须非负，limit 必须为 1–100")
    rows = controller.client.messages(target['id'], after)
    selected, size = [], 0
    read_limit = getattr(getattr(controller, "runtime", None), "tool_read_max_bytes", 48_000)
    for row in rows[:limit]:
        item = {k: row[k] for k in ('id', 'seq', 'senderId', 'senderType', 'content', 'text', 'body', 'mentions') if k in row}
        length = len(json.dumps(item, ensure_ascii=False).encode())
        if size + length > read_limit:
            if not selected:
                raise RegistryError("单条消息超过工具读取预算")
            break
        selected.append(item)
        size += length
    seen = max((int(row.get('seq', 0)) for row in selected), default=after)
    # Explicit reads do not consume the scheduler's separate context cursor.
    prior = controller.registry.progress(aid, target['id']).get('tool_seen', 0)
    controller.registry.update_progress(aid, target['id'], tool_seen=max(prior, seen))
    if getattr(controller, 'observer', None):
        controller.observer.observe_messages(selected, target['id'], target.get('parentChannelId') or target['id'])
    controller.trace.append({'op': 'discussion_read', 'agent_id': aid, 'target_id': target['id'],
                       'message_ids': [row['id'] for row in selected]})
    return {'target_id': target['id'], 'messages': selected, 'last_seq': seen, 'has_more': len(selected) < len(rows)}

def advance_tool_seen(controller, aid, target_id, seq):
    try:
        seq_num = int(seq)
    except (TypeError, ValueError):
        return
    if seq_num <= 0:
        return
    prior = int(controller.registry.progress(aid, target_id).get("tool_seen", 0))
    if seq_num > prior:
        controller.registry.update_progress(aid, target_id, tool_seen=seq_num)

def send_discussion(controller, aid, request):
    target = controller._tool_target(aid, request.get('target'))
    body = request.get('body')
    msg_limit = getattr(getattr(controller, "runtime", None), "message_max_bytes", 32_000)
    if not isinstance(body, str) or not body.strip() or len(body.encode()) > msg_limit:
        raise RegistryError(f"消息不能为空或超过 {msg_limit} 字节")
    rid = 'send:' + aid + ':' + controller._tool_request_id(request)
    with controller.registry.transaction() as state:
        op = state['operations'].setdefault(rid, {'kind': 'send_message', 'id': str(uuid4()),
            'agent_id': aid, 'target_id': target['id'], 'body': body})
        if op.get('kind') != 'send_message' or op.get('target_id') != target['id'] or op.get('body') != body:
            raise RegistryError("发送请求 ID 已用于不同内容")
        if 'receipt' in op:
            return op['receipt']
    progress = controller.registry.progress(aid, target['id'])
    with controller.lock:
        active_seen = int(controller.__dict__.setdefault('_active_prompt_seen', {}).get((aid, target['id']), 0))
    seen = max(int(progress.get('tool_seen', 0)), int(progress.get('seen', 0)), active_seen)
    pending = {'id': op['id'], 'body': body, 'seen': seen}
    try:
        receipt = controller._publish(aid, target, pending)
    except RaftError as exc:
        if getattr(exc, 'code', None) == 'send_held':
            controller.trace.append({
                'op': 'tool_send_held',
                'agent_id': aid,
                'target_id': target['id'],
                'result_id': op['id'],
                'seen': seen,
                'error_code': exc.code,
            })
            raise RaftError(
                "目标讨论在你上次读取后有新消息，本次 tools.py send 未发出。"
                "请先用 tools.py read <target> 查看新增消息，确认内容仍适用后复用同一 --request-id 重试；"
                "若修改正文请换新的 --request-id。",
                exc.status,
                exc.code,
            ) from exc
        raise
    with controller.registry.transaction() as state:
        state['operations'][rid]['receipt'] = receipt
    if isinstance(receipt, dict):
        controller._advance_tool_seen(aid, target['id'], receipt.get('messageSeq') or receipt.get('seq'))
    with controller.lock:
        counts = controller.__dict__.setdefault('_agent_tool_send_count', {})
        counts[aid] = counts.get(aid, 0) + 1
    controller._last_activity_at = time.monotonic()
    controller.trace.append({'op': 'message_tool_sent', 'agent_id': aid, 'target_id': target['id'], 'result_id': op['id']})
    return receipt

def task_receipts(controller):
    # Durable create operations carry delegation metadata; Task stays eight-field.
    state = controller.registry.read()
    fsm = controller.tasks.machine(state)
    for rid, op in state['operations'].items():
        handoff = op.get('handoff') if op.get('kind') == 'create_task' else None
        task = state['tasks'].get(op.get('id'))
        if not handoff or not task or not fsm.is_terminal(task['status']) or op.get('receipt_sent'):
            continue
        aid = handoff['requester_agent_id']
        try:
            controller.require_member(aid, task['channel_id'])
            target = controller._tool_target(aid, handoff['reply_to'])
            owner_name = state['agents'][task['assignee_agent_id']]['name'] if task.get('assignee_agent_id') else '无'
            body = (f"@{state['agents'][aid]['raft_name']} 任务完成回执：{task['title']}；"
                    f"Task {task['id']}；负责人 {owner_name}；"
                    f"结果讨论 Thread {task['thread_id']}。")
            receipt = controller.client.post_message(target['id'], body, random_id='task-done-' + task['id'])
            controller._last_activity_at = time.monotonic()
            if getattr(controller, 'observer', None):
                controller.observer.system_publication(target['id'], body, receipt, system_kind='task_receipt', platform_task_id=task['id'])
            with controller.registry.transaction() as current:
                current['operations'][rid]['receipt_sent'] = receipt
                current['sessions'].setdefault(f"{aid}:{target['id']}", {})['wake'] = True
        except (RegistryError, RaftError) as exc:
            controller.trace.append({'op': 'task_receipt_pending', 'task_id': task['id'], 'error_type': type(exc).__name__})

def tool_dispatch(controller, aid, request):
    action = request.get("action")
    if action == 'world':
        return controller.dispatch_world(aid, request.get('op') or '', request.get('params') or {})
    if action == 'channels':
        result = []
        for cid, channel in controller.registry.read()['channels'].items():
            try:
                controller.require_member(aid, cid)
            except RegistryError:
                continue
            result.append({'id': cid, 'name': channel['name'], 'raft_name': channel['raft_name']})
        return result
    if action == 'task-schema':
        state = controller.registry.read()
        return controller.tasks.machine(state).schema_for_actor(controller._actor_for(aid, state))
    if action == 'read':
        return controller._read_discussion(aid, request)
    if action == 'send':
        return controller._send_discussion(aid, request)
    if action == "list":
        return controller.tasks.list(controller._named('channels', request['channel']), aid)
    if action == "create":
        state = controller.registry.read()
        cid = controller._named('channels', request['channel'])
        controller.require_member(aid, cid)
        reply = controller._tool_target(aid, request.get('reply_to') or cid)
        assignee = controller._named('agents', request['assignee']) if request.get('assignee') else None
        if assignee:
            controller.require_member(assignee, cid)
        eligible = validate_selectors(
            request.get('eligible'),
            groups={g['name'] for g in state['groups'].values()},
            agent_names={a['name'] for a in state['agents'].values()},
            label="task.eligible",
        )
        controller._sync_files_safe()
        handoff = {'requester_agent_id': aid, 'reply_to': reply['id'], 'assignee_agent_id': assignee}
        rid = 'create:' + aid + ':' + controller._tool_request_id(request)
        created = controller.tasks.create(
            cid,
            request['title'],
            request['instruction'],
            request_id=rid,
            handoff=handoff,
            eligible=eligible,
        )
        op = controller.registry.read().get('operations', {}).get(rid, {})
        if isinstance(op, dict) and op.get('root_seq') is not None:
            controller._advance_tool_seen(aid, cid, op.get('root_seq'))
        return created
    if action == "transition":
        return controller.transition_task(
            request['task'],
            aid,
            request['transition'],
            note=request.get('note'),
            from_tool=True,
        )
    raise RegistryError(f"不支持的工具动作: {action}")

def transition_task(controller, task_id, aid, action, *, note=None, from_tool=False):
    slot = None
    reserved = False
    try:
        state = controller.registry.read()
        fsm = controller.tasks.machine(state)
        is_claim = fsm.is_claim_transition(action)
        max_claims = fsm.max_claims_per_turn
        trans = fsm.transitions.get(action)
        target_phase = fsm.phase_of(trans["to"]) if trans else None
        if from_tool and is_claim and max_claims is not None:
            with controller.lock:
                slot = controller.__dict__.setdefault('_active_claim_checks', {}).get(aid)
                if slot is not None:
                    claimed = slot.setdefault('claimed_ids', [])
                    in_flight = slot.setdefault('in_flight_ids', set())
                    if task_id not in claimed:
                        if len(claimed) >= max_claims:
                            raise RegistryError(
                                f"本轮领取检查已领取任务 {', '.join(claimed)}，一次领取检查最多只能领取 {max_claims} 个任务；"
                                "请先结束本轮（输出 NO_REPLY），在已领取任务的 Thread Session 中处理完成后再领取下一个。"
                            )
                        if len(claimed) + len(in_flight) >= max_claims and task_id not in in_flight:
                            raise RegistryError(
                                f"本轮领取检查正在处理任务 {', '.join(sorted(in_flight))} 的领取请求，一次领取检查最多只能领取 {max_claims} 个任务，请勿并发领取多个任务。"
                            )
                        if task_id not in in_flight:
                            in_flight.add(task_id)
                            reserved = True
        if target_phase == 'terminal':
            controller._sync_files_safe()
        result = controller.tasks.transition(
            task_id,
            aid,
            action,
            note=note,
        )
        if from_tool and isinstance(result, dict):
            with controller.lock:
                active_slot = controller.__dict__.setdefault('_active_claim_checks', {}).get(aid)
                if active_slot is not None:
                    claimed = active_slot.setdefault('claimed_ids', [])
                    in_flight = active_slot.setdefault('in_flight_ids', set())
                    if is_claim:
                        rid = result.get('id') or task_id
                        if rid not in claimed:
                            claimed.append(rid)
                        in_flight.discard(task_id)
                        reserved = False
                    elif result.get('phase') == 'unassigned' and task_id in claimed:
                        claimed.remove(task_id)
        if is_claim and isinstance(result, dict) and result.get('thread_id'):
            thread_id = result['thread_id']
            try:
                progress = controller.registry.progress(aid, thread_id)
                floor = max(int(progress.get('tool_seen', 0)), int(progress.get('seen', 0)))
                rows = controller.client.messages(thread_id, floor)
                if rows and all(is_system(r) for r in rows):
                    controller._advance_tool_seen(aid, thread_id, max(int(r.get('seq', 0)) for r in rows))
            except Exception:
                pass
        if isinstance(result, dict) and result.get('phase') == 'terminal':
            controller._task_receipts()
        return result
    except Exception as exc:
        if reserved and slot is not None:
            with controller.lock:
                slot.setdefault('in_flight_ids', set()).discard(task_id)
        controller.trace.append({'op': 'task_failed', 'action': action, 'agent_id': aid,
                           'task_id': task_id, 'error_type': type(exc).__name__})
        raise

