"""Local-only multi-agent trace viewer. Python standard library only."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

TYPES = {'turn/start':'agent.turn_started','turn/end':'agent.turn_ended',
         'step/start':'step.started','step/end':'step.ended',
         'tool/call':'tool.called','tool/result':'tool.returned',
         'job/registered':'job.started','job/settled':'job.ended',
         'user/message':'message.input','assistant/message':'message.output'}

SCHEMA_VERSIONS = ('trulab-events-v1', 'trulab-events-v3')


def channel_catalog(events):
    """Flat channel index. Task channels carry platform_task_id; collab channels do not require one."""
    found = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        data = event.get('data') if isinstance(event.get('data'), dict) else {}
        after = data.get('after') if isinstance(data.get('after'), dict) else {}
        channel_id = event.get('channel_id') or data.get('channel_id') or data.get('target_id') or after.get('id')
        if not channel_id:
            continue
        slot = found.setdefault(channel_id, {
            'channel_id': channel_id,
            'channel_name': None,
            'channel_kind': None,
            'platform_task_id': None,
            'target_id': channel_id,
        })
        name = event.get('channel_name') or data.get('channel_name') or after.get('name')
        kind = event.get('channel_kind') or data.get('channel_kind') or after.get('kind')
        task_id = event.get('platform_task_id') or data.get('platform_task_id') or after.get('task_id')
        if name:
            slot['channel_name'] = name
        if kind in ('task', 'collab'):
            slot['channel_kind'] = kind
        if task_id:
            slot['platform_task_id'] = task_id
    return [found[key] for key in sorted(found)]


def normalize(payload, name='import'):
    """Preserve canonical events; adapt the existing dsh export without inventing times."""
    if isinstance(payload, list):
        events = payload
        meta = {}
    elif isinstance(payload, dict) and 'sessions' not in payload:
        events = payload.get('events', [payload] if 'event_id' in payload else [])
        meta = {k:v for k,v in payload.items() if k != 'events'}
    elif isinstance(payload, dict):
        digest = hashlib.sha256(json.dumps(payload,sort_keys=True).encode()).hexdigest()[:10]
        events = []
        for session in payload['sessions']:
            sid = session['session_id']
            for raw in session['events']:
                stamp = raw.get('time')
                occurred = datetime.fromtimestamp(stamp/1000, timezone.utc).isoformat(timespec='milliseconds') if isinstance(stamp,(int,float)) else None
                d = raw.get('data') or {}
                events.append({'event_id':f'{session["agent"]}:{sid}:{raw.get("seq")}',
                    'run_id':f'import-{digest}', 'type':TYPES.get(raw.get('type'),raw.get('type')),
                    'occurred_at':occurred, 'observed_at':None, 'source':'dsh',
                    'source_seq':raw.get('seq'), 'agent_id':session['agent'],
                    'channel_id':None, 'session_id':sid,
                    'turn_id':str(d['turn']) if 'turn' in d else None,
                    'data':d, 'original_type':raw.get('type')})
        meta = {'schema_version':'trulab-events-v1', 'label':name,
            'warnings':['Import IDs are only for grouping, not real experiment run_ids.',
                        'Legacy logs do not record observed_at or channel_id; they are left empty.',
                        'Events represent observable behavior only, not a complete record of internal model reasoning.'],
            'limitations':payload.get('limitations',[])}
    else:
        raise ValueError('JSON must be an event, event array, events envelope or dsh export')
    if not events:
        raise ValueError('No events found')
    seen = set()
    for e in events:
        if not isinstance(e,dict) or not e.get('event_id') or not e.get('type'):
            raise ValueError('Each event requires event_id and type')
        identity = (e.get('run_id'), e['event_id'])
        if identity in seen:
            raise ValueError(f'Duplicate event_id: {e["event_id"]}')
        seen.add(identity)
        for key in ['occurred_at','observed_at']:
            if e.get(key) is not None:
                dt = datetime.fromisoformat(e[key].replace('Z','+00:00'))
                if dt.tzinfo is None:
                    raise ValueError(f'{key} must include timezone')
    return {**meta,'events':events}


def integrity(events):
    """Missing terminal records mean unknown completeness, never success or proven crash."""
    runs = {}
    for event in events:
        run = event.get('run_id')
        if not run:
            continue
        state = runs.setdefault(run, {'run_id':run, 'task_id':event.get('task_id'),
            'experiment_id':event.get('experiment_id'), 'ended':False, 'open_invocations':set(),
            'incomplete_streams':[]})
        kind, inv = event.get('type'), event.get('invocation_id')
        if kind == 'run.ended': state['ended'] = True
        if kind == 'invocation.started' and inv: state['open_invocations'].add(inv)
        if kind == 'invocation.ended': state['open_invocations'].discard(inv)
        if kind == 'harness.stream_ended' and not event.get('data',{}).get('complete'):
            state['incomplete_streams'].append(event['event_id'])
    for state in runs.values():
        state['open_invocations'] = sorted(state['open_invocations'])
        state['status'] = ('incomplete' if state['incomplete_streams'] or (state['ended'] and state['open_invocations'])
                           else 'closed' if state['ended'] else 'open_or_interrupted_unknown')
    return list(runs.values())


def load(path):
    text = path.read_text(encoding='utf-8')
    truncated = False
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        # A broken JSON document is not a JSONL tail. Never salvage it silently.
        if text.lstrip().startswith('['):
            raise
        lines = text.splitlines()
        value = []
        for index, line in enumerate(lines):
            if not line.strip(): continue
            try:
                value.append(json.loads(line))
            except json.JSONDecodeError:
                if index == len(lines)-1 and not text.endswith('\n') and value:
                    truncated = True
                else:
                    raise
    result = normalize(value, path.name)
    result['integrity'] = {'runs':integrity(result['events']), 'truncated_final_record':truncated}
    warnings = list(result.get('warnings',[]))
    if truncated: warnings.append('The log ends with an incomplete record; the fragment was excluded, complete records were kept, and run completion is unknown.')
    if any(r['status'] != 'closed' for r in result['integrity']['runs']):
        warnings.append('Some runs lack complete end or stream integrity records; they cannot be judged succeeded, failed, or still running.')
    result['warnings'] = warnings
    return result
