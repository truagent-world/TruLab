"""Pi JSON mode and user-owned JSONL processes, inside the existing Agent sandbox."""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from uuid import uuid4

from trulab.protocol.models import HarnessResult
from trulab.runtime.harness import HarnessError, _run, _kill_process_group


class ProcessRuntime:
    supports_events = True

    def __init__(self, config):
        self.config = config
        self.kind = config['kind']
        self.api_keys = {}
        self._stop = False
        self._procs = []
        self._proc_lock = threading.Lock()

    def set_api_key(self, agent_id, api_key):
        self.api_keys[agent_id] = api_key

    def cancel_all(self):
        with self._proc_lock:
            self._stop = True
            for process in self._procs:
                _kill_process_group(process)

    def allow_runs(self):
        with self._proc_lock:
            self._stop = False

    def turn(self, agent_id, prompt, workspace, *, run=None, key_file=None,
             session_id=None, event_sink=None):
        workspace = Path(workspace).resolve()
        home = run.dsh_home if run else workspace / '.trulab' / agent_id
        if run is None:
            home.mkdir(parents=True, exist_ok=True, mode=0o700)
        if session_id and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', session_id):
            raise HarnessError('Invalid runtime session ID')
        sid = session_id or uuid4().hex
        command = list(self.config['command'])
        if self.kind == 'pi':
            command += ['--mode', 'json', '--provider', self.config['provider'],
                        '--model', self.config['model'], '--session-id', sid,
                        '--session-dir', str(home), '--agent-dir', str(home / 'pi-config'),
                        '--no-extensions', '--no-skills', '--no-prompt-templates',
                        '--no-context-files', '--no-mcp', '--no-approve', '--offline',
                        '--tools', 'read,bash,edit,write']
            stdin = prompt
        else:
            stdin = json.dumps({'protocol': 'trulab-runtime-v1', 'type': 'turn',
                'agent_id': agent_id, 'session_id': session_id, 'prompt': prompt,
                'workspace': str(workspace), 'session_dir': str(home),
                'environment': {'tools_socket': str(run.data_root / 'tools.sock') if run else None,
                                'authorized_directories': [str(p) for p in run.add_dirs] if run else []}},
                ensure_ascii=False) + '\n'
        # Do not inherit the operator's other credentials or model configuration.
        env = {k: os.environ[k] for k in ('PATH', 'LANG', 'LC_ALL', 'SUDO_ASKPASS') if k in os.environ}
        if run:
            command = run.launch(command, key_file, os.environ.get('PATH', '/usr/bin:/bin'),
                                 os.environ.get('LANG', ''), runtime_kind=self.kind,
                                 key_env=self.config.get('key_env', 'TRULAB_API_KEY'))
        else:
            env.update(HOME=str(home), TRULAB_SESSION_DIR=str(home))
            key = self.api_keys.get(agent_id)
            if key:
                env[self.config.get('key_env', 'TRULAB_API_KEY')] = key
        rows = []
        transport = {}
        def observe(row):
            if row.get('type') == 'observer/stream_ended':
                transport.update(row.get('data', {}))
            else:
                rows.append(row)
            if event_sink:
                event_sink(row)
        try:
            completed = _run(command, stdin, workspace, self.config.get('timeout', 600),
                             harness=self, event_sink=observe, process_env=env)
        except HarnessError as exc:
            # Provider stderr can contain arbitrary secrets; do not echo it into UI/logs.
            raise HarnessError(f'{self.kind} execution failed ({exc.reason})', reason=exc.reason,
                               session_id=sid if self.kind == 'pi' else session_id,
                               returncode=exc.returncode, stream_complete=exc.stream_complete) from None
        finally:
            if key_file:
                key_file.unlink(missing_ok=True)
        if not transport.get('complete'):
            raise HarnessError('Incomplete runtime JSONL output', reason='incomplete', session_id=sid if self.kind == 'pi' else session_id)
        if self.kind == 'pi':
            settled = [r for r in rows if r.get('type') == 'agent_settled']
            messages = [r['message'] for r in rows if r.get('type') == 'message_end'
                        and isinstance(r.get('message'), dict) and r['message'].get('role') == 'assistant']
            if not settled or settled[-1].get('aborted') or not messages:
                raise HarnessError('Pi did not confirm this turn ended cleanly', session_id=sid, reason='incomplete')
            message = messages[-1]
            if message.get('stopReason') in ('error', 'aborted', 'length', 'toolUse'):
                raise HarnessError('Pi did not produce a complete final answer', session_id=sid, reason='incomplete')
            text = '\n'.join(block['text'] for block in message.get('content', [])
                             if block.get('type') == 'text' and isinstance(block.get('text'), str))
        else:
            finals = [r for r in rows if r.get('type') == 'result']
            if len(finals) != 1 or rows[-1] is not finals[0]:
                raise HarnessError('Custom Agent must end with a single result record', reason='incomplete', session_id=session_id)
            result = finals[0]
            if result.get('status') != 'completed' or not isinstance(result.get('text'), str):
                raise HarnessError('Custom Agent did not complete this turn', reason='incomplete', session_id=session_id)
            text = result['text']
            sid = result.get('session_id')
            if sid is not None and (not isinstance(sid, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', sid)):
                raise HarnessError('Custom Agent returned an invalid session ID')
        if not text.strip():
            raise HarnessError('Runtime returned no answer; to stay silent, explicitly return NO_REPLY', session_id=sid)
        return HarnessResult(text=text, raw=completed.stdout, session_id=sid)
