#!/usr/bin/env python3
"""Local-only multi-agent trace viewer. Python standard library only."""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TYPES = {'turn/start':'agent.turn_started','turn/end':'agent.turn_ended',
         'step/start':'step.started','step/end':'step.ended',
         'tool/call':'tool.called','tool/result':'tool.returned',
         'job/registered':'job.started','job/settled':'job.ended',
         'user/message':'message.input','assistant/message':'message.output'}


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
            'warnings':['The import ID is for grouping only and is not a real experiment run_id.',
                        'Legacy logs did not record observed_at or channel_id; both remain null.',
                        'Events represent observable behavior only, not the model\'s full internal reasoning.'],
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
    if truncated: warnings.append('The log ends with an incomplete record; the trailing fragment was excluded and complete records were kept. Run end state is unknown.')
    if any(r['status'] != 'closed' for r in result['integrity']['runs']):
        warnings.append('Some Runs lack complete end or stream-integrity records; they cannot be classified as succeeded, failed, or still running.')
    # Legacy recovery receipts are read-only supplementary evidence, never rewritten events.
    recoveries = list(result.get('recovery_receipts', []))
    for receipt_path in sorted(path.parent.glob('*release*.json')):
        if receipt_path.is_symlink() or receipt_path.stat().st_size > 65536:
            continue
        try:
            receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
            if not isinstance(receipt, dict) or not str(receipt.get('action', '')).startswith('release_saved_'):
                continue
            bound = receipt.get('channel_id') or receipt.get('thread_id')
            saved = [e for e in result['events'] if e['type'] == 'result.saved'
                     and e.get('data', {}).get('result_id') == receipt.get('result_id')
                     and e.get('agent_id') == receipt.get('agent_id')
                     and e.get('channel_id') == bound]
            observed = [e for e in result['events'] if e['type'] == 'message.received'
                        and e.get('data', {}).get('message_id') == receipt.get('server_message_id')
                        and e.get('channel_id') == bound
                        and e.get('data', {}).get('sender') == receipt.get('agent_id')]
            if len(saved) != 1 or not observed or not saved[0].get('invocation_id'):
                continue
            if any(hashlib.sha256(e['data'].get('content', '').encode()).hexdigest() != receipt.get('content_sha256') for e in observed):
                warnings.append('Recovery receipt body mismatch; association not loaded: ' + receipt_path.name)
                continue
            entry = {'source_file': receipt_path.name, 'receipt': receipt}
            if entry not in recoveries:
                recoveries.append(entry)
        except (OSError, ValueError, TypeError):
            warnings.append('Recovery receipt could not be read: ' + receipt_path.name)
    if recoveries:
        result['recovery_receipts'] = recoveries
    result['warnings'] = warnings
    return result


class Handler(BaseHTTPRequestHandler):
    def __init__(self,*args, trace=None, provider=None, **kwargs):
        self.trace = trace
        self.provider = provider
        super().__init__(*args,**kwargs)

    def do_GET(self):
        route = self.path.split('?')[0]
        if route == '/':
            content = Path(__file__).with_name('index.html').read_bytes().replace(b'<html ', b'<html data-trace-url="/trace.json" ', 1)
            mime = 'text/html; charset=utf-8'
        elif route == '/styles.css':
            content = Path(__file__).with_name('styles.css').read_bytes()
            mime = 'text/css; charset=utf-8'
        elif route in ('/trace-model.js', '/message-links.js', '/app.js'):
            content = Path(__file__).with_name(route[1:]).read_bytes()
            mime = 'application/javascript; charset=utf-8'
        elif route == '/trace.json':
            content = json.dumps(self.provider() if self.provider else self.trace,ensure_ascii=False).encode()
            mime = 'application/json; charset=utf-8'
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(content)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.end_headers()
        self.wfile.write(content)

    def log_message(self,*args):
        pass


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=Path(__file__).with_name('examples')/'demo.json')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--export', type=Path, help='Write canonical events and exit')
    parser.add_argument("--reload-input",action="store_true",help="Read the latest atomic merged file on page refresh")
    args = parser.parse_args(argv)
    trace = load(args.input)
    if args.export:
        args.export.parent.mkdir(parents=True,exist_ok=True)
        args.export.write_text(json.dumps(trace,ensure_ascii=False,indent=2))
        print(f'Exported {len(trace["events"])} events to {args.export}')
        return
    cached=[trace]
    def provider():
        try:cached[0]=load(args.input)
        except (OSError,ValueError):
            current={**cached[0],'warnings':[*cached[0].get('warnings',[]),'Reload failed; keeping the last valid snapshot.']}
            return current
        return cached[0]
    server = ThreadingHTTPServer(('127.0.0.1',args.port),partial(Handler,trace=trace,provider=provider if args.reload_input else None))
    print(f'Trace: http://127.0.0.1:{args.port}',flush=True)
    print(f'{len(trace["events"])} events · local only · Ctrl+C to stop',flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()

if __name__ == '__main__':
    main()
