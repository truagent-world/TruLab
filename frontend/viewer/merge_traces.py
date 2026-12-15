#!/usr/bin/env python3
"""Merge controller events with only explicitly mapped native dsh sessions."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from viewer import load, TYPES


def channel_catalog(events):
    found={}
    for event in events:
        if not isinstance(event, dict):
            continue
        data=event.get('data') if isinstance(event.get('data'), dict) else {}
        after=data.get('after') if isinstance(data.get('after'), dict) else {}
        channel_id=event.get('channel_id') or data.get('channel_id') or data.get('target_id') or after.get('id')
        if not channel_id:
            continue
        slot=found.setdefault(channel_id, {'channel_id':channel_id,'channel_name':None,'channel_kind':None,'platform_task_id':None,'target_id':channel_id})
        name=event.get('channel_name') or data.get('channel_name') or after.get('name')
        kind=event.get('channel_kind') or data.get('channel_kind') or after.get('kind')
        task_id=event.get('platform_task_id') or data.get('platform_task_id') or after.get('task_id')
        if name:slot['channel_name']=name
        if kind in ('task','collab'):slot['channel_kind']=kind
        if task_id:slot['platform_task_id']=task_id
    return [found[key] for key in sorted(found)]


def stamp(value):
    return datetime.fromisoformat(value.replace('Z','+00:00')).timestamp()*1000


def redact(value):
    if isinstance(value,str):return re.sub(r'\bsk-[A-Za-z0-9_-]{6,}','[REDACTED]',value)
    if isinstance(value,list):return [redact(v) for v in value]
    if isinstance(value,dict):return {k:'[REDACTED]' if k.lower() in {'api_key','password','authorization','token','secret'} else redact(v) for k,v in value.items()}
    return value


def attempts(events):
    groups=defaultdict(list)
    for e in events:
        if e.get('invocation_id'):groups[(e['run_id'],e['invocation_id'])].append(e)
    result=[]
    for (run,inv),rows in groups.items():
        starts=[e for e in rows if e['type']=='harness.started']
        for start in starts:
            aid=start['data'].get('attempt_id')
            end=next((e for e in rows if e['type']=='harness.ended' and e['data'].get('attempt_id')==aid),None)
            bound=next((e for e in rows if e['type']=='harness.session_bound' and e['data'].get('attempt_id')==aid),None)
            sid=(bound or end or {}).get('session_id')
            if not sid or not end:continue
            context=next((e for e in rows if e['type']=='context.prepared'),None)
            context_data=context['data'] if context and isinstance(context.get('data'), dict) else {}
            result.append({'run_id':run,'invocation_id':inv,'agent_id':start['agent_id'],
                'channel_id':start['channel_id'],'session_id':sid,'attempt_id':aid,
                'task_id':start.get('task_id'),'experiment_id':start.get('experiment_id'),
                'platform_task_id':start.get('platform_task_id') or context_data.get('platform_task_id'),
                'channel_kind':start.get('channel_kind') or context_data.get('channel_kind'),
                'channel_name':start.get('channel_name') or context_data.get('channel_name'),
                'agent_name':context_data.get('agent_name') if context else None,
                'start_ms':stamp(start['occurred_at']),'end_ms':stamp(end['occurred_at'])})
    return result


def merge(controller,native_sessions):
    windows=attempts(controller['events']);events=list(controller['events']);stats={'sessions':0,'native_events':0,'unassigned':0};seen=set()
    def native_payload(data):
        return json.dumps(redact({k:v for k,v in data.items() if k not in {'attempt_id','observation_semantics'}}), sort_keys=True)
    live_keys={(e.get('run_id'),e.get('invocation_id'),e.get('data',{}).get('attempt_id'),
                e.get('source_seq'),e.get('type'),native_payload(e.get('data',{})))
               for e in events if e.get('source')=='dsh' and e.get('source_seq') is not None}
    observed=datetime.now(timezone.utc).isoformat(timespec='microseconds')
    for sid,raw_rows in native_sessions.items():
        matched=[w for w in windows if w['session_id']==sid]
        if not matched:continue
        stats['sessions']+=1
        for raw in raw_rows:
            if raw.get('type') not in TYPES:continue
            identity=(sid,raw.get('seq'))
            if identity in seen:continue
            seen.add(identity)
            ms=raw.get('time')
            if not isinstance(ms,(int,float)):continue
            possible=[w for w in matched if w['start_ms']<=ms<=w['end_ms']]
            # Exact returned session plus unique containment, never nearest-time assignment.
            if len(possible)!=1:
                stats['unassigned']+=1
                continue
            w=possible[0];d=raw.get('data') or {}
            if (w['run_id'],w['invocation_id'],w['attempt_id'],raw.get('seq'),TYPES[raw['type']],native_payload(d)) in live_keys:
                continue
            native_event={'event_id':f'dsh:{sid}:{raw.get("seq")}',
                'task_id':w.get('task_id'),'experiment_id':w.get('experiment_id'),
                'platform_task_id':w.get('platform_task_id'),
                'run_id':w['run_id'],'invocation_id':w['invocation_id'],'attempt_id':w['attempt_id'],
                'type':TYPES[raw['type']],'occurred_at':datetime.fromtimestamp(ms/1000,timezone.utc).isoformat(timespec='milliseconds'),
                'observed_at':raw.get('observed_at') or observed,'source':'dsh','source_seq':raw.get('seq'),
                'observer_clock_id':raw.get('observer_clock_id'),'observed_monotonic_ns':raw.get('observed_monotonic_ns'),
                'monotonic_ns':raw.get('monotonic_ns'),
                'clock_id':raw.get('clock_id'),'agent_id':w['agent_id'],'channel_id':w['channel_id'],
                'session_id':sid,'turn_id':str(d['turn']) if 'turn' in d else None,
                'data':redact(d),'original_type':raw['type'],
                'provenance':{'join':'exact_session_and_unique_attempt_interval',
                    'observed_at_semantics':'native_observer_record' if raw.get('observed_at') else 'export_read_time','native_seq':raw.get('seq')}}
            if w.get('channel_kind') in ('task','collab'):
                native_event['channel_kind']=w['channel_kind']
            if w.get('channel_name'):
                native_event['channel_name']=w['channel_name']
            events.append(native_event)
            stats['native_events']+=1
    events.sort(key=lambda e:(stamp(e.get('occurred_at') or e['observed_at']),0 if e.get('source')=='controller' else 1,e.get('source_seq') or 0))
    return {'schema_version':'trulab-events-v3','channel_model':'flat','channels':channel_catalog(events),'label':'controller-dsh-merged','events':events,
        'merge_stats':stats,'warnings':[
            'dsh events are assigned only by the exact session_id returned by the controller and a unique call time interval, never guessed by nearest time.',
            'Existing adapter observation times are preserved; for offline supplemental events, observed_at is the export time, and unknown source clocks are not fabricated.',
            'Controller call bars include internal model and tool overhead and must not be added to internal step durations.',
            f'{stats["unassigned"]} visual events could not be uniquely assigned and were not merged; complete raw sessions are saved separately in native-sessions.json.']}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--controller',type=Path,required=True);p.add_argument('--session-root',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True);p.add_argument('--sudo-read',action='store_true')
    args=p.parse_args();controller=load(args.controller);required={w['session_id'] for w in attempts(controller['events'])}
    root=args.session_root.resolve()
    if (root/'sandboxes').is_dir():
        root=root/'sandboxes'
    prefix=['sudo','-A'] if args.sudo_read else []
    paths=subprocess.check_output(prefix+['/usr/bin/find',str(root),'-name','session.v4.jsonl.zstd','-type','f'],text=True).splitlines()
    zstd=shutil.which('zstd') or '/opt/homebrew/bin/zstd';native={}
    for text in paths:
        path=Path(text)
        if not path.is_relative_to(root) or path.parent.name not in required:continue
        raw=subprocess.check_output(prefix+[zstd,'-dc',str(path)])
        records=[json.loads(line) for line in raw.splitlines() if line.strip()]
        # Exclude headers/configuration; retain event stream used for rendering.
        native.setdefault(path.parent.name,[]).extend(redact(e) for e in records if e.get('type') in TYPES)
    if required-set(native):raise SystemExit('Missing mapped sessions: '+', '.join(required-set(native)))
    merged=merge(controller,native);args.out.parent.mkdir(parents=True,exist_ok=True)
    def write(path,payload):
        fd=os.open(path,os.O_CREAT|os.O_TRUNC|os.O_WRONLY,0o600)
        with os.fdopen(fd,'w') as f:json.dump(payload,f,ensure_ascii=False,indent=2)
    write(args.out,merged);write(args.out.with_name(args.out.stem+'.native-sessions.json'),native)
    print(json.dumps(merged['merge_stats'],ensure_ascii=False));print(args.out.resolve())

if __name__=='__main__':main()
