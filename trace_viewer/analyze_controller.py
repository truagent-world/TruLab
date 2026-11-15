#!/usr/bin/env python3
"""Analyze controller events using the viewer's canonical input adapter."""
import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from viewer import load


def analyze(trace):
    rows=trace['events']; groups=defaultdict(list)
    for e in rows:
        if e.get('invocation_id'):groups[(e['run_id'],e['invocation_id'])].append(e)
    runs=[];boundary=[]
    for (run_id,invocation),items in groups.items():
        get=lambda kind:next((e for e in items if e['type']==kind),None)
        context=get('context.prepared');start=get('harness.started');finish=get('harness.ended');terminal=get('invocation.ended')
        if not start:continue
        dt=lambda e:datetime.fromisoformat(e['occurred_at'])
        if finish:boundary.extend([(dt(start),1),(dt(finish),-1)])
        runs.append({'run_id':run_id,'invocation_id':invocation,
            'agent':context['data'].get('agent_name',start['agent_id']) if context else start['agent_id'],
            'start':start['occurred_at'],'end':finish['occurred_at'] if finish else None,
            'duration_s':round((dt(finish)-dt(start)).total_seconds(),3) if finish else None,
            'outcome':terminal['data']['outcome'] if terminal else 'end_unknown',
            'trigger':context['data'].get('trigger') if context else None,
            'resumed':context['data'].get('resumed') if context else None,
            'session_id':next((e['session_id'] for e in items if e['type']=='harness.session_bound'),None),
            'published_messages':sum(e['type']=='message.sent' for e in items)})
    active=peak=0
    for _,delta in sorted(boundary,key=lambda x:(x[0],x[1])):
        active+=delta;peak=max(peak,active)
    runs.sort(key=lambda x:x['start'])
    return {'event_count':len(rows),'event_types':dict(Counter(e['type'] for e in rows)),
        'run_ids':sorted({e['run_id'] for e in rows}),
        'outcomes':dict(Counter(r['outcome'] for r in runs)),
        'harness_peak_concurrency':peak,'invocations':runs,
        'run_end_recorded':any(e['type']=='run.ended' for e in rows),
        'limits':['Controller-only snapshot: no tool-step/token/cost counts can be derived.',
                  'A controller run is not automatically a single business task.',
                  'No causal links inferred from timestamp order.']}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input',type=Path)
    parser.add_argument('--out',type=Path,default=Path('trace-exports/warehouse-v2-analysis'))
    args=parser.parse_args();result=analyze(load(args.input));args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.with_suffix('.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
    lines=['# 新版仓储实验控制器 Trace 分析','',f'事件：{result["event_count"]}；调用：{len(result["invocations"])}；观测到的最大 dsh 调用并发：{result["harness_peak_concurrency"]}。','',
        '| Agent | 开始时间（上海） | dsh 调用耗时 | 结果 | 触发方式 | 续接 |','| --- | --- | ---: | --- | --- | --- |']
    for r in result['invocations']:
        local=datetime.fromisoformat(r['start']).astimezone(ZoneInfo('Asia/Shanghai')).strftime('%H:%M:%S')
        lines.append(f'| {r["agent"]} | {local} | {r["duration_s"]} s | {r["outcome"]} | {r["trigger"]} | {r["resumed"]} |')
    lines+=['','## 解释','',
        '各次调用均需按终止事件判断，不能用是否发言代替是否执行。no_reply 是完成调用后不发言，不等于失败。',
        '这些耗时是 harness 适配器调用的整体区间，包含模型、工具和启动等开销，不能当作纯模型响应耗时。',
        '本快照中最大并发为1，证明这些调用的记录区间没有重叠；不能只据此推断系统不支持并行。',
        '没有 run.ended 表示控制台会话尚未记录结束，不代表业务交付尚未生成。','',
        '本次前两次执行由 manual_run 触发，其余由 unseen_messages 触发；manual_run 与自动执行目前采用不同的正文提取逻辑，早期频道内容可能包含 raft-send/raft-steps 标记。','',
        '本文件只含控制器事件。工具、token、费用及具体文件读取顺序需要合并对应 dsh session 日志，未在这里推测。']
    args.out.with_suffix('.md').write_text('\n'.join(lines)+'\n')
    print(json.dumps({k:v for k,v in result.items() if k not in ('invocations','event_types')},ensure_ascii=False,indent=2))

if __name__=='__main__':main()
