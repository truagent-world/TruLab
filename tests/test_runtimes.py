from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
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

from trulab.runtime.adapters import ProcessRuntime
from trulab.runtime.router import RuntimeRouter, for_run, validate_config
from trulab.runtime.harness import DshHarness, HarnessError
from trulab.runtime.environment import AgentRun
from trulab.observability.event_trace import EventTrace
from trulab.observability.runtime_events import observe_runtime_event
from trulab.observability.merge import attempts
from trulab.workflow.events import _clock_active, has_pending_blocking_events, stage_events, tick_events, validate_events
from trulab.runtime.registry import RunRegistry
from trulab.workflow.tasks import Tasks
from trulab.protocol.errors import RegistryError
from trulab.protocol.policy import ContextPolicy
from trulab.raft.client import RaftClient


def timer(name, seconds, *actions, **options):
    return {"id": name, "trigger": {"type": "at", "seconds": seconds}, "actions": list(actions), **options}


def notice(body):
    return {"type": "task_update", "task": "case", "body": body}


class TaskUpdateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.registry = RunRegistry(self.root / "Run", create=True)
        self.client = Mock()
        self.client.create_channel.return_value = {"id": "case-channel"}
        self.client.post_message.side_effect = lambda cid, body, random_id: {"id": random_id}
        self.tasks = Tasks(self.registry, self.client)
        self.controller = SimpleNamespace(registry=self.registry, client=self.client, tasks=self.tasks,
                                          observer=Mock(), auto_run=True, runtime_ready=lambda aid: True)
        with self.registry.transaction() as state:
            state["agents"]["a"] = {"name": "Writer"}
        self.create = {"type": "task_create", "ref": "case", "title": "Review",
                       "instruction": "Check the draft", "eligible": ["*"]}

    def validate(self, rules, tasks=()):
        return validate_events(rules, self.root, groups=set(), agent_names={"Writer"}, tasks=list(tasks))

    def install(self, rules):
        events = stage_events(self.root, self.registry.directory, self.validate(rules), agents={"Writer": "a"})
        with self.registry.transaction() as state:
            state["config"]["events"] = events

    def test_early_updates_survive_reopen_and_only_reach_the_selected_task(self):
        self.install([timer("news", 0, notice("First"), notice("Second")),
                      timer("create", 1, self.create), timer("active", 2, notice("Third"))])
        self.tasks.create("Review", "Another task with the same title", eligible=["*"])
        tick_events(self.controller, now=10)
        self.client.post_message.assert_not_called()
        self.assertFalse(has_pending_blocking_events(self.registry.read()))

        # Reopen from disk before the target exists, then claim the task after it is created.
        self.registry = RunRegistry(self.registry.directory)
        self.controller.registry = self.registry
        self.controller.tasks = Tasks(self.registry, self.client)
        created = tick_events(self.controller, now=11)[0]["actions"][0]
        self.assertIsNone(created["channel_id"])
        self.controller.tasks.transition(created["task_id"], "a", "claim")
        tick_events(self.controller, now=12)
        tick_events(self.controller, now=13)
        updates = [call for call in self.client.post_message.call_args_list
                   if call.kwargs["random_id"].startswith("event-")]
        self.assertEqual([call.args for call in updates],
                         [("case-channel", "First"), ("case-channel", "Second"), ("case-channel", "Third")])
        self.assertEqual(len({call.kwargs["random_id"] for call in updates}), 3)
        self.assertEqual(self.registry.read()["pending_task_updates"], {})

    def test_long_transition_note_reaches_channel_and_trace(self):
        self.tasks.trace = Mock()
        task = self.tasks.create("Review", "Check text", eligible=["*"])
        note = "Review notes " * 110 + "Final conclusion"
        self.tasks.transition(task["id"], "a", "claim", note=note)
        self.assertEqual(self.tasks.trace.append.call_args.args[0]["note"], note)
        self.assertTrue(any(note in call.args[1] for call in self.client.post_message.call_args_list))

    def test_timer_runs_during_slow_poll(self):
        from trulab.engine.repl import _loop
        import queue
        self.install([timer("create", 0.1, self.create)])
        session = self.controller
        session.runtime = SimpleNamespace(poll_interval_seconds=5)
        session.agents = []
        session.prepare_admin = lambda: None
        session._halt_agents = Mock()
        session._notes = queue.Queue()
        session._note = session._notes.put
        blocked, release = threading.Event(), threading.Event()
        def poll():
            blocked.set()
            release.wait(2)
        session.poll = poll
        worker = threading.Thread(target=_loop, args=(session,), kwargs=dict(stdout=io.StringIO(), duration=1))
        worker.start()
        try:
            self.assertTrue(blocked.wait(1))
            worker.join(2)
            self.assertFalse(worker.is_alive())
            session._halt_agents.assert_called_once_with("duration_limit")
            self.assertEqual(self.registry.read()["schedule"]["fired"]["create"]["count"], 1)
        finally:
            release.set()

    def test_loop_exit_reasons(self):
        from trulab.engine.repl import _loop
        session = self.controller
        session.prepare_admin = lambda: None
        session.agents = []
        session.is_quiescent = Mock(return_value=True)
        with patch('trulab.engine.repl._watch', return_value=None):
            for reason, effect in [('converged', None), ('manual_stop', KeyboardInterrupt)]:
                session.is_quiescent.side_effect = effect
                session._halt_agents = Mock()
                result = _loop(session, stdout=io.StringIO(), idle_timeout=0.05, duration=2)
                self.assertEqual(result, reason)
                session._halt_agents.assert_called_once_with(reason)
            session._halt_agents = Mock()
            with patch('trulab.engine.repl.format_events', side_effect=RuntimeError('test')):
                with self.assertRaises(RuntimeError):
                    _loop(session, stdout=io.StringIO(), duration=0.01)
            session._halt_agents.assert_called_once_with('error')

    def test_only_explicitly_blocking_events_hold_the_run(self):
        self.install([timer("later", 60, self.create),
                      timer("required", 1, {"type":"agent_wake","agent":"Writer"}, blocking=True)])
        self.controller.set_agent_enabled = Mock()
        self.assertTrue(has_pending_blocking_events(self.registry.read()))
        tick_events(self.controller, now=10)
        tick_events(self.controller, now=11)
        self.assertFalse(has_pending_blocking_events(self.registry.read()))

    def test_rejects_missing_ambiguous_and_obsolete_targets(self):
        with self.assertRaisesRegex(RegistryError, "undeclared"):
            self.validate([timer("bad", 0, notice("Hi"))])
        with self.assertRaisesRegex(RegistryError, "unique"):
            self.validate([timer("dup", 0, self.create)], tasks=[{"ref":"case"}])
        with self.assertRaisesRegex(RegistryError, "repeatedly"):
            self.validate([{"id":"loop", "trigger":{"type":"task","state":"done"}, "actions":[self.create],
                            "max_fires":None}])
        with self.assertRaisesRegex(RegistryError, "unsupported"):
            self.validate([timer("old", 0, {"type":"channel_send","channel":"general","body":"Hi"})])
        with self.assertRaisesRegex(RegistryError, "cannot be empty"):
            self.validate([timer("empty", 0, notice(" "))], tasks=[{"ref":"case"}])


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
assert r['protocol']=='trulab-runtime-v1'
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

    def test_interrupt_is_scoped_to_one_process_adapter(self):
        adapter = self.adapter("""import json, sys, time
from pathlib import Path
request = json.loads(sys.stdin.readline())
if request['prompt'] == 'wait':
    Path(request['agent_id'] + '.ready').touch()
    while not Path('release').exists():
        time.sleep(.01)
print(json.dumps({'type':'result','status':'completed','text':'done'}))
""", timeout=5)
        router = RuntimeRouter({'default': adapter.config})
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(router.turn, 'a', 'wait', self.root)
            second = pool.submit(router.turn, 'b', 'wait', self.root)
            try:
                deadline = time.monotonic() + 3
                while not all((self.root / name).exists() for name in ('a.ready', 'b.ready')):
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.01)
                router.interrupt_agent('a')
                with self.assertRaises(HarnessError) as caught:
                    first.result(timeout=2)
                self.assertEqual(caught.exception.reason, 'cancelled')
                self.assertFalse(second.done())
                with self.assertRaises(HarnessError):
                    router.turn('a', 'new', self.root)
                router.allow_agent('a')
                self.assertEqual(router.turn('a', 'new', self.root).text, 'done')
            finally:
                (self.root / 'release').touch()
            self.assertEqual(second.result(timeout=2).text, 'done')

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

    def command_controller(self):
        from trulab.engine.controller import RunController
        adapter = self.adapter("""import json, sys
turn = json.loads(sys.stdin.readline())
print(json.dumps({'type':'result', 'status':'completed', 'text':'NO_REPLY',
                  'usage': {'input_tokens': 13, 'output_tokens': 2},
                  'session_id': turn['session_id'] or 'new-session'}))
""")
        controller = object.__new__(RunController)
        controller.harness = RuntimeRouter({'default': adapter.config})
        controller.api_keys = {}
        controller.lock = threading.RLock()
        controller._agent_locks = defaultdict(threading.RLock)
        controller._interrupted_agents = set()
        controller.registry = RunRegistry(self.root / 'Run', create=True)
        with controller.registry.transaction() as state:
            state['agents']['a'] = {'name': 'External'}
            state['channels']['c'] = {'name': 'general', 'kind': 'collab'}
        controller._note = Mock()
        controller._thinking_agents = set()
        controller._retry_after = {}
        controller._targets = Mock(return_value=[{'id': 'c'}])
        controller._eligible = Mock(return_value=True)
        controller.auto_run = True
        controller.stop_runs = threading.Event()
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
        return controller

    def discussion_controller(self):
        controller = self.command_controller()
        del controller._targets, controller._eligible, controller.require_member
        del controller._claim_queue_check, controller._actor_for, controller._deliver
        controller._poll_count = 1
        controller.raft_keys = {'a': 'test-key'}
        controller.tasks = Tasks(controller.registry, controller.client)
        controller.policy = ContextPolicy()
        with controller.registry.transaction() as state:
            state['agents']['a']['raft_name'] = 'external'
            state['channels']['c'].update(agents=['a'], archived=True, wake_mode='none')
        controller.client.agent_members.return_value = [{'id': 'a'}]
        controller.client.get_channel.return_value = {}
        controller.client.send_as_agent.return_value = {'seq': 1}
        logs = defaultdict(list)
        controller.client.messages.side_effect = lambda cid, after=0: [r for r in logs[cid] if r['seq'] > after]
        def post(cid, body, random_id):
            row = {'seq': len(logs[cid]) + 1, 'id': random_id, 'content': body}
            logs[cid].append(row)
            return row
        controller.client.post_message.side_effect = post
        return controller, logs

    def test_http_requests_overlap_and_refresh_expired_login_once(self):
        overlap = threading.Barrier(4)
        logins = []

        def transport(method, path, token, body, server):
            if path == '/api/auth/login':
                logins.append(path)
                return 200, {'accessToken': 'old' if len(logins) == 1 else 'fresh'}
            if token == 'old':
                overlap.wait(timeout=3)
                return 401, {}
            self.assertEqual(token, 'fresh')
            return 200, {'messages': []}

        client = RaftClient('run', transport)
        client.login('test', 'fake')
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(client.messages, 'abcd')), [[], [], [], []])
        self.assertEqual(len(logins), 2)  # Initial login plus a single refresh.

    def test_slow_send_orders_only_its_own_channel_against_archive(self):
        controller, _ = self.discussion_controller()
        controller.client.create_channel.return_value = {'id': 't'}
        task = controller.tasks.create('Review', 'Check', assignee_agent_id='a')
        with controller.registry.transaction() as state:
            state['channels']['c'].update(archived=False, agents=['b'])
            state['agents']['b'] = {'name': 'Peer', 'raft_name': 'peer'}
        controller.raft_keys['b'] = 'peer-key'
        entered, release = threading.Event(), threading.Event()
        order = []

        def transport(method, path, token, body, server):
            if path.endswith('/members'):
                return 200, {'agents': [{'id': 'a'}, {'id': 'b'}]}
            if path.startswith('/api/channels/'):
                return 200, {}
            if path.startswith('/api/messages/channel/'):
                return 200, {'messages': [{'seq': 1, 'id': 'm', 'content': 'hi'}]}
            if path == '/internal/agent-api/send':
                if body['content'] == 'slow':
                    entered.set()
                    self.assertTrue(release.wait(5))
                order.append(body['content'])
                return 200, {'seq': 2}
            if path == '/api/messages':
                order.append('status')
                return 200, {'id': 'done'}
            raise AssertionError(path)

        controller.client = controller.tasks.client = RaftClient('run', transport)
        target = controller.target('t')[0]

        def send(aid, cid, body):
            return controller.tool_dispatch(aid, {'action': 'send', 'target': cid, 'body': body,
                                                   'request_id': body})

        with ThreadPoolExecutor(max_workers=4) as pool:
            slow = pool.submit(send, 'a', 't', 'slow')
            try:
                self.assertTrue(entered.wait(2))
                closing = pool.submit(controller.execute, f"task transition {task['id']} complete a")
                read = pool.submit(controller.tool_dispatch, 'b', {'action': 'read', 'target': 'c'})
                self.assertEqual(read.result(timeout=2)['last_seq'], 1)
                self.assertEqual(controller.registry.progress('b', 'c')['read_seen'], 1)
                self.assertEqual(pool.submit(send, 'b', 'c', 'fast').result(timeout=2)['seq'], 2)
                self.assertFalse(closing.done())
            finally:
                release.set()
            slow.result(timeout=2)
            self.assertIn('done', closing.result(timeout=2))
        self.assertEqual(order, ['fast', 'slow', 'status'])
        with self.assertRaisesRegex(RegistryError, 'read-only'):
            controller._publish('a', target, {'id': 'late', 'body': 'late', 'seen': 1})

    def test_slow_cli_post_allows_agent_to_send_elsewhere(self):
        controller, _ = self.discussion_controller()
        controller.current = 'manual'
        with controller.registry.transaction() as state:
            state['channels']['manual'] = {'name': 'manual'}
            state['channels']['c']['archived'] = False
        entered, release = threading.Event(), threading.Event()

        def post(cid, body, random_id):
            entered.set()
            self.assertTrue(release.wait(5))
            return {'id': random_id}

        controller.client.post_message.side_effect = post
        with ThreadPoolExecutor(max_workers=2) as pool:
            manual = pool.submit(controller.execute, 'send slow')
            try:
                self.assertTrue(entered.wait(2))
                message = {'action': 'send', 'target': 'c', 'body': 'fast', 'request_id': 'fast'}
                self.assertEqual(pool.submit(controller.tool_dispatch, 'a', message).result(timeout=2), {'seq': 1})
            finally:
                release.set()
            manual.result(timeout=2)

    def test_complete_during_turn_suppresses_reply_then_reads_terminal_note(self):
        controller, logs = self.discussion_controller()
        with controller.registry.transaction() as state:
            state['channels']['c']['archived'] = False
        controller.client.create_channel.return_value = {'id': 't'}
        task = controller.tasks.create('Review', 'Check the draft', assignee_agent_id='a')
        def finish(*args, **kwargs):
            controller.tool_dispatch('a', {'action': 'transition', 'task': task['id'],
                                            'transition': 'complete', 'note': 'Verify figures'})
            return SimpleNamespace(session_id='one', text='Late reply')
        with patch.object(controller.harness, 'turn', side_effect=finish):
            controller.reply_once('a', controller.target('t')[0])
        self.assertEqual(controller.registry.progress('a', 't')['seen'], 1)
        self.assertFalse(controller.is_quiescent())
        controller.client.send_as_agent.assert_not_called()
        def follow_up(aid, prompt, *args, **kwargs):
            self.assertIn('Verify figures', prompt)
            self.assertIn('archived and read-only', prompt)
            self.assertNotIn('raft-send', prompt)
            controller.tool_dispatch(aid, {'action': 'send', 'target': 'general',
                                           'body': 'Please check figures', 'request_id': 'follow'})
            return SimpleNamespace(session_id='two', text='```raft-send\nDo not send\n```')
        with patch.object(controller.harness, 'turn', side_effect=follow_up):
            controller.reply_once('a', controller.target('t')[0])
        self.assertEqual(controller.client.send_as_agent.call_count, 1)
        self.assertEqual(controller.client.send_as_agent.call_args.args[1], 'general')
        self.assertEqual(controller.registry.progress('a', 't')['seen'], logs['t'][-1]['seq'])
        self.assertIsNone(controller.registry.progress('a', 't').get('pending'))
        self.assertTrue(controller.is_quiescent())

    def test_archived_scheduler_ignores_drafts_and_wakes_but_reads_other_members(self):
        controller, logs = self.discussion_controller()
        logs['c'] = [{'seq': 1, 'content': 'Already read'}, {'seq': 2, 'content': 'Mine', 'senderId': 'a'},
                     {'seq': 3, 'content': 'System', 'messageType': 'system'}, {'seq': 4, 'content': ' '}]
        draft = {'id': 'old', 'body': 'Unsent', 'seen': 1, 'held': True, 'held_needs_review': True, 'held_at_seq': 6}
        controller.registry.update_progress('a', 'c', pending=draft, wake=True, tool_seen=6)
        self.assertTrue(controller.is_quiescent())
        logs['c'].append({'seq': 5, 'content': 'Unmentioned update', 'senderId': 'b'})
        self.assertFalse(controller.is_quiescent())
        with patch('trulab.engine.controller.threading.Thread') as thread:
            controller._spawn_thinkers()
            args = thread.call_args.kwargs['args']
        self.assertEqual(args[1]['id'], 'c')
        with patch.object(controller.harness, 'turn', return_value=SimpleNamespace(session_id='s', text='Late')) as turn:
            controller._work(*args)
        self.assertIn('Unmentioned update', turn.call_args.args[1])
        self.assertNotIn('Unsent', turn.call_args.args[1])
        self.assertEqual(controller.registry.progress('a', 'c')['seen'], 5)
        self.assertTrue(controller.is_quiescent())
        controller.client.send_as_agent.assert_not_called()

    def test_archive_read_retry_and_batch_limit(self):
        controller, logs = self.discussion_controller()
        controller.policy = ContextPolicy(max_bytes=40)
        logs['c'] = [{'seq': 1, 'content': 'first'}, {'seq': 2, 'content': 'second'}]
        target = controller.target('c')[0]
        with patch.object(controller.harness, 'turn', side_effect=HarnessError('failed')):
            with self.assertRaises(HarnessError):
                controller.reply_once('a', target)
        self.assertNotIn('seen', controller.registry.progress('a', 'c'))
        self.assertFalse(controller.is_quiescent())
        for seq in (1, 2):
            controller.reply_once('a', target)
            self.assertEqual(controller.registry.progress('a', 'c')['seen'], seq)
            self.assertEqual(controller.is_quiescent(), seq == 2)
        controller.client.send_as_agent.assert_not_called()

    def test_archive_cursors_are_per_member_and_live_channels_take_priority(self):
        controller, logs = self.discussion_controller()
        with controller.registry.transaction() as state:
            state['agents']['b'] = {'name': 'Peer', 'raft_name': 'peer'}
            state['channels']['c']['agents'].append('b')
            state['channels']['open'] = {'name': 'active', 'agents': ['a']}
        controller.harness.bind(controller.registry.read())
        controller.client.agent_members.return_value = [{'id': 'a'}, {'id': 'b'}]
        logs['c'].append({'seq': 1, 'content': 'For everyone'})
        logs['open'].append({'seq': 1, 'content': 'Live update'})
        with patch('trulab.engine.controller.threading.Thread') as thread:
            controller._spawn_thinkers()
            choices = [(aid, target['id']) for call in thread.call_args_list
                       for aid, target in [call.kwargs['args']]]
        self.assertEqual(choices, [('a', 'open'), ('b', 'c')])
        controller._thinking_agents.clear()
        controller.registry.update_progress('a', 'open', seen=1)
        controller.tool_dispatch('a', {'action': 'read', 'target': 'c'})
        self.assertFalse(controller.is_quiescent())
        controller.reply_once('b', controller.target('c')[0])
        self.assertTrue(controller.is_quiescent())
        logs['c'].append({'seq': 2, 'content': 'New update', 'senderId': 'b'})
        self.assertFalse(controller.is_quiescent())
        controller.tool_dispatch('a', {'action': 'read', 'target': 'c', 'after': 1})
        self.assertTrue(controller.is_quiescent())

    def test_archive_tool_read_is_member_only_and_cannot_skip_unread(self):
        controller, logs = self.discussion_controller()
        logs['c'] = [{'seq': 1, 'content': 'first'}, {'seq': 3, 'content': 'last'}]
        read = {'action': 'read', 'target': 'general'}
        controller.client.agent_members.return_value = []
        with self.assertRaises(RegistryError):
            controller.tool_dispatch('a', read)
        self.assertTrue(controller.is_quiescent())
        controller.client.agent_members.return_value = [{'id': 'a'}]
        self.assertTrue(controller.tool_dispatch('a', {'action': 'channels'})[0]['archived'])
        for params in ({'after': 999}, {'after': 1}, {'limit': 1}):
            controller.tool_dispatch('a', {**read, **params})
            self.assertFalse(controller.is_quiescent())
        self.assertEqual(controller.tool_dispatch('a', {**read, 'after': 1})['last_seq'], 3)
        self.assertTrue(controller.is_quiescent())

    def test_local_and_live_archives_reject_writes_including_flush(self):
        controller, logs = self.discussion_controller()
        controller.current = 'c'
        controller.registry.update_progress('a', 'c', pending={'body': 'old', 'id': 'p', 'seen': 0})
        for local in (True, False):
            with controller.registry.transaction() as state:
                state['channels']['c']['archived'] = local
            controller.client.get_channel.return_value = {} if local else {'archivedAt': '2026-01-01'}
            with self.assertRaisesRegex(RegistryError, 'read-only'):
                controller.tool_dispatch('a', {'action': 'send', 'target': 'c', 'body': 'hi', 'request_id': 'n'})
            self.assertIn('read-only', controller.execute('flush a c'))
            self.assertIn('read-only', controller.execute('send hi'))
            self.assertTrue(controller.is_quiescent())
        controller.client.post_message.assert_not_called()
        controller.client.send_as_agent.assert_not_called()

    def test_world_calls_on_tool_thread_use_only_current_agent_turn(self):
        from trulab.observability.observer import Observer
        controller = self.command_controller()
        with controller.registry.transaction() as state:
            state['channels']['c'].update(kind='task', task_id='T')
            state['agents']['b'] = {'name': 'Other'}
        controller.observer = Observer(controller.registry, start_worker=False)
        controller.world = Mock(has_workspaces=False)
        controller.world.call.side_effect = [({}, {}), RegistryError('rejected'), ({}, {}), ({}, {})]
        with ThreadPoolExecutor(max_workers=1) as pool:
            def call(aid):
                return pool.submit(controller.tool_dispatch, aid, {'action':'world', 'op':'read'}).result()
            def turn(*args, **kwargs):
                call('a')
                with self.assertRaises(RegistryError):
                    call('a')
                call('b')
                return SimpleNamespace(session_id='session', text='NO_REPLY')
            with patch.object(controller.harness, 'turn', side_effect=turn), \
                 patch('trulab.engine.controller.build_turn_prompt', return_value=('prompt', lambda rows: ('', {}))):
                controller.reply_once('a', {'id': 'c'})
            call('a')
        controller.observer.close()
        path = controller.registry.directory / 'trace/controller.events.jsonl'
        events = [json.loads(line) for line in path.read_text().splitlines()]
        invocation = next(e['invocation_id'] for e in events if e['type']=='harness.started')
        calls = [e for e in events if e['type']=='resource.service_called']
        self.assertEqual([e['invocation_id'] for e in calls], [invocation, invocation, None, None])
        self.assertEqual([e['channel_id'] for e in calls], ['c', 'c', None, None])
        self.assertEqual([e['platform_task_id'] for e in calls], ['T', 'T', None, None])

    def test_cli_help_uses_program_name(self):
        result = subprocess.run([sys.executable, '-m', 'trulab', '--help'],
                                capture_output=True, text=True, check=True)
        self.assertIn('usage: trulab ', result.stdout)
        self.assertIn('TruLab', result.stdout)

    def test_claim_usage_without_synthetic_channel(self):
        from trulab.observability.observer import Observer
        controller = self.command_controller()
        controller.observer = Observer(controller.registry, start_worker=False)
        with patch('trulab.engine.controller.build_claim_prompt', return_value='check queue'):
            controller.claim_once('a')
        controller.observer.close()
        root = controller.registry.directory
        usage = json.loads((root / 'usage.json').read_text())
        self.assertEqual(usage['total_tokens'], 15)
        self.assertFalse(usage['partial'])
        events = json.loads((root / 'trace/merged.json').read_text())['events']
        starts = [e for e in events if e['type'] == 'harness.started']
        self.assertEqual([e['channel_id'] for e in starts], [None])
        self.assertEqual(list(controller.registry.read()['channels']), ['c'])

    def test_v3_claim_and_channel_turns_with_keyless_command(self):
        from trulab.engine.controller import CLAIM_TARGET_ID
        from trulab.protocol.policy import ContextPolicy
        controller = self.command_controller()
        with controller.registry.transaction() as state:
            state['agents']['a'].update(raft_name='external', role='Observer')
            state['config']['briefing'] = 'Scenario instructions.'
            state['channels']['c']['agents'] = ['a']
            state['tasks']['T'] = dict(id='T', title='Review', status='open', eligible=['*'])
        controller.client.agent_members.return_value = ['a']
        controller.policy = ContextPolicy()
        controller.tasks = Tasks(controller.registry, controller.client)
        del controller._actor_for, controller._claim_queue_check
        with patch.object(controller.harness, 'turn', wraps=controller.harness.turn) as turn:
            controller.claim_once('a')
            claim = turn.call_args.args[1]
            self.assertIn('Scenario instructions.', claim)
            self.assertIn('claim → claimed', claim)
            self.assertNotIn('general', claim)
            controller.client.messages.return_value = [
                {'seq': 1, 'content': 'earlier message'}, {'seq': 2, 'content': 'new message'}]
            controller.registry.update_progress('a', 'c', id='channel-session', seen=1)
            controller.reply_once('a', {'id': 'c'})
            channel = turn.call_args.args[1]
            self.assertIn('Scenario instructions.', channel)
            self.assertIn('[New Channel Messages]', channel)
            self.assertIn('new message', channel)
            self.assertNotIn('earlier message', channel)
        self.assertEqual(controller.registry.progress('a', CLAIM_TARGET_ID),
                         dict(id='new-session', queue_seen=1, recheck_seen=0))
        self.assertEqual(controller.registry.progress('a', 'c')['id'], 'channel-session')
        controller.env.write_key.assert_not_called()
        controller._deliver.assert_called_once()

    def test_suspend_then_wake_discards_old_channel_and_claim_results(self):
        from trulab.engine.controller import CLAIM_TARGET_ID
        controller = self.command_controller()
        for target in ({'id': 'c'}, None):
            with self.subTest(target=target):
                completed, release = threading.Event(), threading.Event()
                result = SimpleNamespace(text="late reply", session_id="late")
                def late_result(*args, **kwargs):
                    completed.set()
                    release.wait(3)
                    return result

                controller._thinking_agents.add('a')
                with patch.object(controller.harness, 'turn', side_effect=late_result), \
                     patch('trulab.engine.controller.build_claim_prompt', return_value='claim'), \
                     patch('trulab.engine.controller.build_turn_prompt', return_value=('turn', lambda rows: ('', {}))):
                    worker = threading.Thread(target=controller._work, args=('a', target))
                    worker.start()
                    try:
                        self.assertTrue(completed.wait(2))
                        controller.set_agent_enabled('a', False)
                        with self.assertRaisesRegex(RegistryError, 'paused'):
                            controller.tool_dispatch('a', {'action': 'list'})
                        controller.set_agent_enabled('a', True)
                        controller._spawn_thinkers()
                        self.assertIn('a', controller._interrupted_agents)
                    finally:
                        release.set()
                        worker.join(2)
                self.assertFalse(worker.is_alive())
                controller._deliver.assert_not_called()
                self.assertEqual(controller.registry.progress('a', 'c' if target else CLAIM_TARGET_ID), {})
                self.assertFalse(controller._retry_after)
                with patch.object(threading.Thread, 'start') as start:
                    controller._spawn_thinkers()
                    start.assert_called_once()
                self.assertNotIn('a', controller._interrupted_agents)
                controller._thinking_agents.clear()

    def test_event_lifecycle_survives_idle_and_reopen(self):
        controller = self.command_controller()
        controller.set_agent_enabled('a', False)
        rules = [{'id': kind, 'trigger': {'type': 'at', 'seconds': i + 1},
                  'actions': [{'type': kind, 'agent': 'External'}]}
                 for i, kind in enumerate(('agent_wake', 'agent_suspend'))]
        def validate(items):
            return validate_events(items, self.root, groups=set(), tasks=[], agent_names={'External'})
        with self.assertRaisesRegex(RegistryError, 'Agent'):
            validate([{**rules[0], 'actions': [{'type': 'agent_wake', 'agent': '*'}]}])
        staged = stage_events(self.root, controller.registry.directory, validate(rules),
                              agents={'External':'a'})
        with controller.registry.transaction() as state:
            state['config']['events'] = staged
        controller._poll_count = 1
        self.assertTrue(controller.is_quiescent())
        controller._spawn_thinkers(force=True)
        controller._eligible.assert_not_called()
        with patch.object(controller, 'runtime_ready', return_value=False):
            self.assertFalse(tick_events(controller, now=10))
            self.assertEqual(tick_events(controller, now=11)[0]['actions'][0]['agent_id'], 'a')
        self.assertTrue(controller.registry.read()['agents']['a']['enabled'])
        self.assertEqual(tick_events(controller, now=12)[0]['event_id'], 'agent_suspend')
        self.assertTrue(controller.is_quiescent())
        reopened = RunRegistry(controller.registry.directory)
        self.assertFalse(reopened.read()['agents']['a']['enabled'])

    def test_task_and_world_triggers_control_agent_availability(self):
        controller = self.command_controller()
        controller.set_agent_enabled('a', False)
        actions = [{'id': 'arrive', 'trigger': {'type': 'task', 'state': 'done'},
                    'actions': [{'type': 'agent_wake', 'agent': 'External'}]},
                   {'id': 'leave', 'trigger': {'type': 'world', 'op': 'shift_ended'},
                    'actions': [{'type': 'agent_suspend', 'agent': 'External'}]}]
        rules = validate_events(actions, self.root, groups=set(), agent_names={'External'},
                                tasks=[], task_states={'done'}, has_world=True)
        with controller.registry.transaction() as state:
            state['config']['events'] = stage_events(self.root, controller.registry.directory, rules,
                                                     agents={'External':'a'})
            state['tasks']['t'] = {'status':'done', 'assignee_agent_id':'a'}
        controller.check_world = Mock(return_value=False)
        self.assertEqual([e['event_id'] for e in tick_events(controller)], ['arrive'])
        self.assertTrue(controller.registry.read()['agents']['a']['enabled'])
        controller.check_world.return_value = True
        self.assertEqual([e['event_id'] for e in tick_events(controller)], ['leave'])
        state = controller.registry.read()
        self.assertFalse(state['agents']['a']['enabled'])
        self.assertEqual(state['tasks']['t']['assignee_agent_id'], 'a')
        self.assertEqual(tick_events(controller), [])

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

    @patch.dict(os.environ, TRULAB_SESSION_ADMIN='1')
    def test_session_admin_never_reads_or_writes_password(self):
        from trulab.runtime import environment as env
        sandbox = env.RunEnvironment(self.root / 'run', self.root / 'state')
        with patch.object(env, '_helper_current', return_value=True), \
             patch.object(env, 'SUDOERS', self.root / 'no-rule'), \
             patch.object(env, '_load_password', side_effect=AssertionError), \
             patch('subprocess.run', return_value=Mock(returncode=0, stdout='')) as call:
            sandbox.ensure_admin()
            self.assertEqual(call.call_args.args[0], ['/usr/bin/sudo', '-n', '-N', '-v'])
            sandbox._sudo('probe')
            self.assertEqual(call.call_args.args[0], ['/usr/bin/sudo', '-n', '/usr/bin/python3', str(env.HELPER), 'probe'])
        self.assertFalse(sandbox.password_path.exists())
        self.assertFalse(sandbox.askpass_path.exists())

    @patch.dict(os.environ, TRULAB_SESSION_ADMIN='1')
    def test_expired_session_does_not_fall_back_to_saved_grant(self):
        from trulab.runtime import environment as env
        sandbox = env.RunEnvironment(self.root / 'run', self.root / 'state')
        with patch.object(env, '_helper_current', return_value=True), \
             patch.object(env, 'SUDOERS', self.root / 'no-rule'), \
             patch.object(env, '_load_password', side_effect=AssertionError), \
             patch('subprocess.run', return_value=Mock(returncode=1)):
            with self.assertRaises(env.EnvError):
                sandbox.ensure_admin()
        with patch('subprocess.run', side_effect=subprocess.TimeoutExpired('sudo', 2)):
            self.assertFalse(env.admin_ready(self.root))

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
                    if finish:
                        chunk['usage'] = {'prompt_tokens': 100, 'completion_tokens': 12, 'total_tokens': 112,
                                          'prompt_tokens_details': {'cached_tokens': 25}}
                    self.wfile.write(('data: '+json.dumps(chunk)+'\n\n').encode())
                self.wfile.write(b'data: [DONE]\n\n')
        server=ThreadingHTTPServer(('127.0.0.1',0),Model)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            with tempfile.TemporaryDirectory() as folder:
                root=Path(folder).resolve()
                config=root/'.trulab/a/pi-config';config.mkdir(parents=True)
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
                from trulab.observability.usage import summarize
                trace = EventTrace(root / 'trace.jsonl')
                for event in events:
                    observe_runtime_event(trace, event, {'agent_id': 'a'}, 'first', 'pi')
                usage = summarize([json.loads(line) for line in trace.path.read_text().splitlines()])
                self.assertEqual(usage['records'], 2)
                self.assertEqual(usage['total_tokens'], 224)
                self.assertEqual(usage['cache_read_tokens'], 50)
                self.assertIn(provider + '/' + model, usage['by_model'])
        finally:
            server.shutdown();server.server_close();thread.join()
