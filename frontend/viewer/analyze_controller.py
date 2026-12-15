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
    lines=['# Updated Warehouse Experiment Controller Trace Analysis','',f'Events: {result["event_count"]}; calls: {len(result["invocations"])}; observed peak dsh call concurrency: {result["harness_peak_concurrency"]}.','',
        '| Agent | Start time (Shanghai) | dsh call duration | Outcome | Trigger | Resumed |','| --- | --- | ---: | --- | --- | --- |']
    for r in result['invocations']:
        local=datetime.fromisoformat(r['start']).astimezone(ZoneInfo('Asia/Shanghai')).strftime('%H:%M:%S')
        lines.append(f'| {r["agent"]} | {local} | {r["duration_s"]} s | {r["outcome"]} | {r["trigger"]} | {r["resumed"]} |')
    lines+=['','## Notes','',
        'Judge each call by its terminal event; whether it spoke cannot substitute for whether it ran. no_reply means the call completed without posting a message, not that it failed.',
        'These durations cover the entire harness adapter call, including model, tool, and startup overhead; they are not pure model response time.',
        'The maximum concurrency in this snapshot is 1, showing that these recorded call intervals did not overlap; this alone does not prove the system cannot run in parallel.',
        'A missing run.ended means the console session has not recorded an end; it does not mean the business deliverable has not been produced.','',
        'The first two executions in this run were triggered by manual_run and the rest by unseen_messages; manual_run and automatic execution currently use different body-extraction logic, so early Channel content may contain raft-send/raft-steps markers.','',
        'This file contains controller events only. Tools, tokens, cost, and the exact file-read order require merging the corresponding dsh session logs and are not inferred here.']
    args.out.with_suffix('.md').write_text('\n'.join(lines)+'\n')
    print(json.dumps({k:v for k,v in result.items() if k not in ('invocations','event_types')},ensure_ascii=False,indent=2))

if __name__=='__main__':main()
