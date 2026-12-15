"""Merge controller events with only explicitly mapped native dsh sessions."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from trulab.observability.format import TYPES, channel_catalog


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
        starts=[e for e in rows if e['type']=='harness.started' and e['data'].get('runtime_kind', 'dsh') == 'dsh']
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
                'scenario_id':start.get('scenario_id'),'scenario_version':start.get('scenario_version'),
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
                'platform_task_id':w.get('platform_task_id'),'scenario_id':w.get('scenario_id'),'scenario_version':w.get('scenario_version'),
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
            'dsh records are attributed by the exact session_id returned by the controller plus a unique attempt time interval, never guessed by nearest time.',
            'Existing adapter observation times are preserved; observed_at for offline backfill events is the export time, and unknown source clocks are not fabricated.',
            'Controller attempt durations include internal model and tool overhead and cannot be added to internal step durations.',
            f'{stats["unassigned"]} visualization events could not be uniquely attributed and were not merged; complete raw sessions are stored separately in native-sessions.json.']}
