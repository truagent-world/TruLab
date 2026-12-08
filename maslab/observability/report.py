"""Offline snapshot report. No credentials, network, or model imports."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import os
from pathlib import Path
import tempfile

from maslab.runtime.registry import RunRegistry
from maslab.observability.trace import read_trace


def generate_report(directory: Path) -> Path:
    state = RunRegistry(directory).read()  # Existing state only; no lease/writes.
    events, notes, _ = read_trace(directory / "events.jsonl")
    collected = datetime.now(timezone.utc).isoformat()
    def cell(value):
        return str(value if value is not None else "—").replace("|", "\\|").replace("\n", " ").replace("\r", " ")
    def named(bucket, key):
        item = state[bucket].get(key, {})
        return f"{item.get('name', key)} ({key})" if key else "—"
    lines = [f"# Run {cell(state['id'])}", "", f"采集时间：{collected}",
             f"场景：{cell(state.get('scenario', '未采集'))}", "",
             "本报告是本地采集快照；状态与事件不是跨文件事务快照。", ""]
    def table(title, headers, rows):
        lines.extend([f"## {title}", "", "| " + " | ".join(headers) + " |",
                      "| " + " | ".join("---" for _ in headers) + " |"])
        lines.extend("| " + " | ".join(cell(v) for v in row) + " |" for row in rows)
        lines.append("")
    table("Agent", ["名字 / ID", "角色", "Group"],
          [(named('agents', aid), a.get('role', ''), ', '.join(named('groups', g) for g in a.get('groups', []))) for aid, a in state['agents'].items()])
    group_members = {gid: [named('agents', aid) for aid, a in state['agents'].items() if gid in (a.get('groups') or [])] for gid in state['groups']}
    table("Group", ["名字 / ID", "成员"],
          [(named('groups', gid), ', '.join(group_members.get(gid, [])) or '—') for gid in state['groups']])
    table("Channel", ["名字 / ID", "绑定 Group", "唤醒模式", "成员"],
          [(named('channels', cid), ', '.join(named('groups', g) for g in c.get('groups', [])) or '—', c.get('wake_mode', 'all'), ', '.join(named('agents', a) for a in c.get('members', []))) for cid, c in state['channels'].items()])
    phase_counts = Counter(t.get('phase') or t['status'] for t in state['tasks'].values())
    status_counts = Counter(t['status'] for t in state['tasks'].values())
    lines.extend(["任务相位：" + ' · '.join(f"{p} {phase_counts[p]}" for p in ('unassigned', 'active', 'terminal')) + "；状态：" + ' · '.join(f"{k} {v}" for k, v in sorted(status_counts.items())), ""])
    table("Task", ["ID", "标题", "频道", "状态", "相位", "负责人", "Thread"],
          [(t['id'], t['title'], named('channels', t['channel_id']), t['status'], t.get('phase', '—'), named('agents', t['assignee_agent_id']), t['thread_id']) for t in state['tasks'].values()])
    def pending_label(pending):
        if isinstance(pending, dict) and pending.get('held'):
            return '暂缓 (held)'
        return '有' if pending else '无'
    table("Session 关联", ["Agent", "Target", "Session ID", "已处理 seq", "待发送结果"],
          [(named('agents', key.split(':', 1)[0]), key.split(':', 1)[-1], p.get('id'), p.get('seen', 0), pending_label(p.get('pending'))) for key, p in state['sessions'].items()])
    new = [e for e in events if e.get('event_version') == 2]
    ops = Counter(e.get('op') for e in new)
    delivered = {e['result_id']: e for e in new if e.get('op') == 'delivered' and e.get('result_id')}
    tool_sent = {e['result_id']: e for e in new if e.get('op') == 'message_tool_sent' and e.get('result_id')}
    held_ids = {e['result_id'] for e in new if e.get('op') in {'result_held', 'tool_send_held'} and e.get('result_id')}
    processed_ids = set(delivered) | set(tool_sent)
    public_sent_ids = {rid for rid, e in delivered.items() if e.get('published') is True} | set(tool_sent)
    work_cancelled = sum(1 for e in new if e.get('op') == 'work_failed' and e.get('error_type') == 'HarnessStopped')
    model_cancelled = sum(1 for e in new if e.get('op') == 'model_failed' and e.get('error_type') == 'HarnessStopped')
    cancelled_turns = work_cancelled or model_cancelled
    real_failures = sum(1 for e in new if str(e.get('op', '')).endswith('_failed') and e.get('error_type') != 'HarnessStopped')
    service_calls = [e for e in new if e.get('op') == 'service_resource_call']
    service_writes_ok = sum(1 for e in service_calls if e.get('ok') is True and e.get('mutated') is True)
    service_denied = Counter(e.get('error_code') or 'ERROR' for e in service_calls if e.get('ok') is False)
    activity_rows = [
        ("模型调用尝试（含 Session 重建重试）", ops['model_start'] if new else '未采集'),
        ("实际任务状态变化", ops['task_changed'] if new else '未采集'),
        ("已处理结果（按 result_id 去重）", len(processed_ids) if new else '未采集'),
        ("已确认公开发送（按 result_id 去重）", len(public_sent_ids) if new else '未采集'),
        ("其中协作工具发送（按 result_id 去重）", len(tool_sent) if new else '未采集'),
        ("无公开回复结果", sum(e.get('published') is False for e in delivered.values()) if new else '未采集'),
        ("已暂缓结果（send_held，按 result_id 去重）", len(held_ids) if new else '未采集'),
        ("失败事件", real_failures if new else '未采集'),
        ("主动停机中断轮次", cancelled_turns if new else '未采集'),
    ]
    if service_calls:
        denied_summary = f"{sum(service_denied.values())} (" + ", ".join(f"{k}:{v}" for k, v in sorted(service_denied.items())) + ")" if service_denied else "0"
        activity_rows.extend([
            ("服务型资源调用总数", len(service_calls)),
            ("服务型资源写入成功", service_writes_ok),
            ("服务型资源拒绝 / 冲突", denied_summary),
        ])
    table("已记录活动", ["计数含义", "数量"], activity_rows)
    if len(new) != len(events):
        notes.append("旧事件语义不完整，不纳入新版活动计数；历史总量未采集")
    lines.extend(["## 采集限制", ""] + [f"- {n}" for n in notes] + [
        "- 统计仅覆盖已落盘事件；不保证完整业务审计或恰好一次统计。",
        "- done 仅表示显式完成操作，不代表业务正确。",
        "- Token、费用、运行时长：未采集。",
        "- 未读取私有 Session 内容；未输出凭证或待发送正文。", ""])
    output = directory / "report.md"
    fd, temporary = tempfile.mkstemp(prefix=".report-", dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as writer:
            writer.write('\n'.join(lines))
            writer.flush()
            os.fsync(writer.fileno())
        os.replace(temporary, output)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return output
