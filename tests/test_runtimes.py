import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from maslab.runtime.adapters import ProcessRuntime
from maslab.runtime.router import RuntimeRouter, for_run, validate_config
from maslab.runtime.harness import DshHarness, HarnessError
from maslab.runtime.environment import AgentRun
from maslab.observability.event_trace import EventTrace
from maslab.observability.runtime_events import observe_runtime_event
from maslab.observability.merge import attempts
from maslab.workflow.events import _clock_active


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def adapter(self, source, kind='command', **config):
        script = self.root / ('agent_' + str(len(list(self.root.glob('*.py')))) + '.py')
        script.write_text(source)
        return ProcessRuntime({'kind': kind, 'command': [sys.executable, str(script)], 'timeout': 2, **config})

    def test_custom_agent_without_model_key_and_session_resume(self):
        runtime = self.adapter('''import json,sys,os
r=json.loads(sys.stdin.readline())
assert r['protocol']=='truagent-runtime-v1'
assert 'UNRELATED_API_KEY' not in os.environ
print(json.dumps({'type':'result','status':'completed','text':r['prompt'],'session_id':r['session_id'] or 'session1'}))
''')
        with patch.dict(os.environ, {'UNRELATED_API_KEY': 'must-not-leak'}):
            first = runtime.turn('a', 'first', self.root)
            second = runtime.turn('a', 'second', self.root, session_id=first.session_id)
        self.assertEqual(first.session_id, second.session_id)
        self.assertEqual(second.text, 'second')

    def test_missing_duplicate_and_truncated_results_are_rejected(self):
        result = json.dumps({'type': 'result', 'status': 'completed', 'text': 'ok'})
        for output in ('', result, result+'\n'+result+'\n', 'invalid\n'+result+'\n'):
            runtime = self.adapter(f'import sys\nsys.stdout.write({output!r})\n')
            with self.assertRaises(HarnessError): runtime.turn('a', 'test', self.root)

    def test_secret_delivery_and_error_redaction(self):
        runtime = self.adapter("import os,sys\nassert os.environ['CUSTOM_API_KEY']=='private-value'\nprint('private-value',file=sys.stderr)\nsys.exit(1)", key_env='CUSTOM_API_KEY')
        runtime.set_api_key('a', 'private-value')
        with self.assertRaises(HarnessError) as caught: runtime.turn('a', 'test', self.root)
        self.assertNotIn('private-value', str(caught.exception))

    def test_pi_exact_session_and_final_message(self):
        runtime = self.adapter('''import json,sys
args=sys.argv
assert '--session-id' in args and '--no-mcp' in args and '--no-approve' in args
assert '--api-key' not in args
sid=args[args.index('--session-id')+1]
prompt=sys.stdin.read()
for row in [{'type':'session','id':sid},
 {'type':'message_end','message':{'role':'assistant','stopReason':'stop','content':[{'type':'text','text':prompt}]}},
 {'type':'agent_end','willRetry':False}, {'type':'agent_settled','aborted':False}]: print(json.dumps(row))
''', kind='pi', provider='example', model='test', key_env='EXAMPLE_API_KEY')
        observed = []
        result = runtime.turn('a', 'hello', self.root, session_id='known-session', event_sink=observed.append)
        self.assertEqual(result.text, 'hello')
        self.assertEqual(result.session_id, 'known-session')
        self.assertEqual(observed[-1]['type'], 'observer/stream_ended')

    def test_pi_incomplete_generation_not_success(self):
        for reason in ('error', 'aborted', 'length', 'toolUse'):
            rows = [{'type':'message_end','message':{'role':'assistant','stopReason':reason,'content':[{'type':'text','text':'partial'}]}}, {'type':'agent_settled','aborted':False}]
            runtime = self.adapter(f'import json\nfor row in {rows!r}: print(json.dumps(row))', kind='pi', provider='x', model='x')
            with self.assertRaises(HarnessError): runtime.turn('a', 'test', self.root)

    def test_timeout_and_cancel_kill_process(self):
        runtime = self.adapter('import time\ntime.sleep(30)', timeout=0.05)
        with self.assertRaises(HarnessError) as caught: runtime.turn('a', 'test', self.root)
        self.assertEqual(caught.exception.reason, 'timeout')
        runtime = self.adapter('import time\ntime.sleep(30)', timeout=5)
        failures = []
        def execute():
            try: runtime.turn('a', 'test', self.root)
            except HarnessError as exc: failures.append(exc)
        thread = threading.Thread(target=execute)
        thread.start()
        deadline = time.monotonic() + 2
        while not runtime._procs and time.monotonic() < deadline: time.sleep(0.01)
        runtime.cancel_all()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(failures[0].reason, 'cancelled')

    def test_router_mixed_agents_and_no_key_readiness(self):
        router = RuntimeRouter({'agents': {'External': {'kind':'command','command':['python3','agent.py']},
                                         'Pi': {'kind':'pi','provider':'x','model':'x','credential_env':'X_API_KEY','key_env':'X_API_KEY'}}})
        state = {'agents': {'a':{'name':'External'}, 'b':{'name':'Legacy'}, 'c':{'name':'Pi'}}}
        router.bind(state)
        self.assertTrue(router.ready('a', {}))
        self.assertFalse(router.ready('b', {}))
        self.assertIsInstance(router.adapter('b'), DshHarness)
        with patch.dict(os.environ, {'X_API_KEY':'value'}): self.assertTrue(router.ready('c', {}))
        controller = SimpleNamespace(auto_run=True, runtime_ready=lambda aid: router.ready(aid, {}))
        self.assertTrue(_clock_active(controller, {'agents': {'a': {}}}))

    def test_v3_claim_and_channel_turns_with_keyless_command(self):
        from maslab.engine.controller import RunController, CLAIM_TARGET_ID
        adapter = self.adapter("""import json, sys
turn = json.loads(sys.stdin.readline())
print(json.dumps({'type':'result', 'status':'completed', 'text':'NO_REPLY',
                  'session_id': turn['session_id'] or 'new-session'}))
""")
        controller = object.__new__(RunController)
        controller.harness = RuntimeRouter({'default': adapter.config})
        controller.api_keys = {}
        controller.lock = threading.RLock()
        controller.registry = Mock()
        controller.registry.progress.return_value = {}
        controller.registry.read.return_value = {'agents': {'a': {'name': 'External'}},
            'channels': {'c': {'name': 'general', 'kind': 'collab'}}}
        controller.harness.bind(controller.registry.read())
        controller.env = Mock()
        # Exercise the process adapter without provisioning OS accounts in a unit test.
        run = SimpleNamespace(cwd=self.root, dsh_home=self.root, data_root=self.root,
                              add_dirs=(), launch=lambda command, *args, **kwargs: command)
        controller.env.agent_run.return_value = run
        controller.tasks = Mock()
        controller._claim_queue_check = Mock(return_value=(1, 0, ['task']))
        controller.require_member = Mock()
        controller.client = Mock()
        controller.client.messages.return_value = []
        controller.policy = Mock()
        controller.policy.pending_batch.return_value = []
        controller._actor_for = Mock()
        controller._readonly_workspace_dirs = Mock(return_value=())
        controller._deliver = Mock()
        with patch('maslab.engine.controller.build_claim_prompt', return_value='check queue'):
            controller.claim_once('a')
        controller.registry.update_progress.assert_called_with('a', CLAIM_TARGET_ID,
            id='new-session', queue_seen=1, recheck_seen=0)
        controller.registry.progress.return_value = {'id': 'channel-session'}
        with patch('maslab.engine.controller.build_turn_prompt',
                   return_value=('read channel', lambda rows: ('', {}))):
            controller.reply_once('a', {'id': 'c'})
        self.assertEqual(controller.registry.update_progress.call_args.kwargs['id'], 'channel-session')
        controller.env.write_key.assert_not_called()
        controller._deliver.assert_called_once()

    def test_binding_is_persistent_and_cannot_be_swapped(self):
        config = self.root / 'bindings.json'
        config.write_text(json.dumps({'default':{'kind':'command','command':['agent']}}))
        run = self.root / 'Run'
        for_run(run, config)
        self.assertIsInstance(for_run(run), RuntimeRouter)
        config.write_text(json.dumps({'default':{'kind':'dsh'}}))
        with self.assertRaises(ValueError): for_run(run, config)

    def test_configuration_rejects_secret_arguments_and_unknown_fields(self):
        for config in ({'default': {'kind':'command','command':['agent','--api-key','secret']}},
                       {'default': {'kind':'pi','model':'x'}},
                       {'default': {'kind':'command','command':'agent'}},
                       {'default': {'kind':'command','command':['agent'],'key_env':'LD_PRELOAD'}},
                       {'default': {'kind':'dsh','model':'x'}}):
            with self.assertRaises(ValueError): validate_config(config)

    def test_isolated_launch_keeps_helper_and_credential_file(self):
        root = self.root
        run = AgentRun('agent-user', root, root, root, root/'sessions', (), 501, root, root)
        command = run.launch(['pi'], root/'key-file', '/usr/bin', 'en_US.UTF-8', runtime_kind='pi', key_env='OPENAI_API_KEY')
        self.assertIn('/usr/bin/sudo', command)
        self.assertIn('--key-file', command)
        self.assertIn('OPENAI_API_KEY', command)
        self.assertEqual(command[-2:], ['--', 'pi'])

    def test_custom_events_cannot_impersonate_environment(self):
        trace = EventTrace(self.root/'events.jsonl')
        trace.register_secret('private-value')
        observe_runtime_event(trace, {'type':'resource.service_called','api_key':'private-value','ok':True},
                              {'agent_id':'a'}, 'attempt', 'command')
        row = json.loads((self.root/'events.jsonl').read_text().splitlines()[-1])
        self.assertEqual(row['type'], 'runtime.event')
        self.assertEqual(row['source'], 'command')
        self.assertNotIn('private-value', json.dumps(row))

    def test_pi_sessions_are_not_collected_as_dsh(self):
        event = {'run_id':'r','invocation_id':'i','type':'harness.started','data':{'runtime_kind':'pi'}}
        self.assertEqual(attempts([event]), [])


if __name__ == '__main__': unittest.main()

@unittest.skipUnless(os.environ.get('PI_TEST_BINARY'), 'Set PI_TEST_BINARY to run real Pi against a local fake model')
class PiIntegrationTests(unittest.TestCase):
    def test_real_pi_stream_and_session_resume(self):
        self.run_provider('deepseek','deepseek-flash','DEEPSEEK_API_KEY')

    def test_real_pi_kimi_tools_and_session_resume(self):
        self.run_provider('moonshotai-cn','kimi-k3.1-pro','MOONSHOT_API_KEY')

    def run_provider(self,provider,model,key_env):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        requests=[]
        class Model(BaseHTTPRequestHandler):
            def log_message(self,*_): pass
            def do_POST(self):
                body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append(body)
                self.send_response(200)
                self.send_header('Content-Type','text/event-stream')
                self.end_headers()
                chunks = [({'role':'assistant','content':'mock model reply'},None),({},'stop')]
                if len(requests) == 1:
                    chunks = [({'role':'assistant','tool_calls':[{'index':0,'id':'call_test','type':'function','function':{'name':'bash','arguments':json.dumps({'command':'printf runtime-tool-ok'})}}]},None),({},'tool_calls')]
                for delta,finish in chunks:
                    chunk={'id':'test','object':'chat.completion.chunk','created':1,'model':model,
                           'choices':[{'index':0,'delta':delta,'finish_reason':finish}]}
                    self.wfile.write(('data: '+json.dumps(chunk)+'\n\n').encode())
                self.wfile.write(b'data: [DONE]\n\n')
        server=ThreadingHTTPServer(('127.0.0.1',0),Model)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            with tempfile.TemporaryDirectory() as folder:
                root=Path(folder).resolve()
                config=root/'.truagent/a/pi-config';config.mkdir(parents=True)
                # Only a test fixture overrides the endpoint. No real credential/network provider is used.
                (config/'models.json').write_text(json.dumps({'providers':{provider:{'baseUrl':f'http://127.0.0.1:{server.server_port}/v1'}}}))
                runtime=ProcessRuntime({'kind':'pi','command':[os.environ['PI_TEST_BINARY']],
                                        'provider':provider,'model':model,'key_env':key_env,'timeout':20})
                runtime.set_api_key('a','sk-test-local-only')
                events=[]
                first=runtime.turn('a','first turn',root,event_sink=events.append)
                second=runtime.turn('a','second turn',root,session_id=first.session_id)
                self.assertEqual(first.text,'mock model reply')
                self.assertEqual(second.text,'mock model reply')
                self.assertEqual(first.session_id,second.session_id)
                self.assertEqual(len(requests),3)
                self.assertIn('runtime-tool-ok',json.dumps(requests[1]['messages']))
                self.assertIn('first turn',json.dumps(requests[2]['messages']))
                self.assertIn('second turn',json.dumps(requests[2]['messages']))
                self.assertTrue(any(e.get('type')=='tool_execution_end' for e in events))
        finally:
            server.shutdown();server.server_close();thread.join()
