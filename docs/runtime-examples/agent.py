"""Minimal JSONL adapter example. Replace answer() with your own agent call."""
import json
import sys
from uuid import uuid4


def answer(request):
    # Call your harness here, passing request['prompt'] and preserving its memory
    # in request['session_dir']. This demonstration does not call a model.
    return 'NO_REPLY'


request = json.load(sys.stdin)
if request.get('protocol') != 'truagent-runtime-v1' or request.get('type') != 'turn':
    raise ValueError('Unsupported runtime protocol')
print(json.dumps({'type': 'result', 'status': 'completed', 'text': answer(request),
                  'session_id': request.get('session_id') or uuid4().hex}), flush=True)
