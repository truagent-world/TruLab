from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from maslab.app.registry import RunRegistry, RegistryError
from maslab.app.tasks import Tasks, FIELDS
from maslab.app.controller import RunController
from maslab.raft.client import RaftClient, RaftError
from maslab.runtime.harness import HarnessError
from maslab.app.models import HarnessResult


class FakeTaskBoard:
    """In-memory native board behind the real Raft client's HTTP contract."""
    def __init__(self):
        self.message_channels = {}
        self.tasks = {}
        self.client = RaftClient('server', self.request)

    def request(self, method, path, token, body, server_id):
        if method == 'GET' and path.startswith('/api/tasks/channel/'):
            cid = path.rsplit('/', 1)[1]
            return 200, {'tasks': [deepcopy(t) for t in self.tasks.values() if t['channelId'] == cid]}
        if method == 'POST' and path == '/api/tasks/convert-message':
            rid = body['messageId']
            if rid in self.tasks:
                return 409, {'error': 'already converted'}
            task = {'id': 'native-' + rid, 'messageId': rid, 'channelId': self.message_channels[rid],
                    'status': 'todo', 'claimedByType': None, 'claimedById': None}
            self.tasks[rid] = task
            return 201, {'task': deepcopy(task)}
        if method == 'PATCH':
            _, native_id, field = path.rsplit('/', 2)
            task = next(t for t in self.tasks.values() if t['id'] == native_id)
            if field == 'assignee':
                if task['status'] == 'done':
                    return 409, {'error': 'task is done'}
                assignee = body['assignee'] or {}
                task.update(claimedByType=assignee.get('type'), claimedById=assignee.get('id'))
            elif field == 'status':
                task['status'] = body['status']
            else:
                raise AssertionError(path)
            return 200, {'task': deepcopy(task)}
        raise AssertionError((method, path))


class FakeRaft:
    def __init__(self):
        self.roots = {}
        self.board = FakeTaskBoard()
        self.sync_native_task = self.board.client.sync_native_task
        self.thread_attempts = 0
        self.fail_thread = False
        self.fail_send = False
        self.sent = []
        self.rows = {'C': [{'id': 'root', 'seq': 1, 'content': 'FULL ROOT', 'senderId': 'human'}],
                     'T': [{'id': 'old', 'seq': 2, 'content': 'OLD CONTEXT', 'senderId': 'human'},
                           {'id': 'new', 'seq': 3, 'content': 'NEW CONTEXT', 'senderId': 'human'}]}

    def post_message(self, cid, content, random_id=None):
        message = self.roots.setdefault(random_id, {'id': 'root', 'content': content})
        self.board.message_channels[message['id']] = cid
        return message

    def create_thread(self, cid, rid):
        self.thread_attempts += 1
        if self.fail_thread:
            self.fail_thread = False
            raise RaftError('temporary thread error')
        return {'threadChannelId': 'T'}

    def get_channel(self, tid):
        return {'id': 'T', 'type': 'thread', 'parentChannelId': 'C', 'parentMessageId': 'root'}

    def agent_members(self, cid):
        return [{'id': 'A'}, {'id': 'B'}]

    def messages(self, tid, after=0):
        return [r for r in self.rows.get(tid, []) if r['seq'] > after]

    def mint_agent_key(self, aid):
        return 'fake-raft-key'

    def send_as_agent(self, *args, **kwargs):
        if self.fail_send:
            self.fail_send = False
            raise RaftError('network unavailable')
        self.sent.append((args, kwargs))
        return {'state': 'sent'}

    def thread_followers(self, tid):
        return []


class RunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'Rtest'
        self.store = RunRegistry(self.root, create=True)
        with self.store.transaction() as s:
            s['agents'] = {a: {'name': a, 'raft_name': a.lower(), 'role': 'role', 'groups': []} for a in ('A', 'B', 'X')}
            s['channels'] = {'C': {'name': 'channel', 'raft_name': 'channel', 'owner_group_id': None, 'members': ['A', 'B']}}
        self.client = FakeRaft()
        self.tasks = Tasks(self.store, self.client, lambda a, c: self.require_member(a))

    def require_member(self, aid):
        if aid not in {'A','B'}:
            raise RegistryError('not a member')

    def task(self):
        return self.tasks.create('C', 'title', 'instruction', request_id='op')

    def assert_native_task(self, status, owner):
        row = self.client.board.tasks['root']
        self.assertEqual((row['status'], row['claimedByType'], row['claimedById']),
                         (status, 'agent' if owner else None, owner))
        return row

    def test_task_creation_recovers_root_response_and_thread_failure(self):
        self.client.fail_thread = True
        with self.assertRaises(RaftError): self.task()
        self.assertEqual(self.store.read()['tasks'], {})
        self.tasks.recover()
        task = self.task()
        self.assertEqual(set(task), FIELDS)
        self.assertEqual(len(self.client.roots), 1)
        self.assertEqual(len(self.store.read()['tasks']), 1)
        native = self.assert_native_task('todo', None)
        thread = self.client.get_channel(task['thread_id'])
        self.assertEqual((native['channelId'], native['messageId']),
                         (thread['parentChannelId'], thread['parentMessageId']))
        self.assertEqual(self.store.read()['operations']['op']['native_task_id'], native['id'])

    def test_recover_links_a_completed_legacy_task_without_creating_new_discussion(self):
        root_id = self.client.post_message('C', 'legacy instruction', random_id='old')['id']
        task = dict(id='K-old', channel_id='C', thread_id='T', title='legacy',
                    status='done', assignee_agent_id='B')
        with self.store.transaction() as state:
            state['tasks'][task['id']] = task
            state['operations']['old'] = dict(kind='create_task', id=task['id'], channel_id='C',
                                               title='legacy', instruction='legacy instruction',
                                               root_id=root_id, complete=True)
        self.tasks.recover()
        self.tasks.recover()
        self.assert_native_task('done', 'B')
        self.assertEqual(self.store.read()['tasks'], {'K-old': task})
        self.assertEqual((len(self.client.roots), self.client.thread_attempts), (1, 0))

    def test_recovery_after_partial_native_claim_keeps_the_local_owner(self):
        task = self.task()
        board = self.client.board
        def unavailable_status(method, path, *args):
            if method == 'PATCH' and path.endswith('/status'):
                return 503, {'error': 'temporary outage'}
            return board.request(method, path, *args)
        with patch.object(board.client, 'transport', side_effect=unavailable_status):
            local = self.tasks.change(task['id'], 'B', 'claim')
        self.assertEqual((local['status'], local['assignee_agent_id']), ('claimed', 'B'))
        self.assert_native_task('todo', 'B')
        self.tasks.recover()
        self.assert_native_task('in_progress', 'B')
        self.assertEqual(len(board.tasks), 1)

    def test_only_one_concurrent_claimant_and_same_owner_idempotence(self):
        task = self.task()
        barrier = threading.Barrier(2)
        def claim(aid):
            barrier.wait()
            try: return self.tasks.change(task['id'], aid, 'claim')['assignee_agent_id']
            except RegistryError: return None
        with ThreadPoolExecutor(2) as pool:
            winners = list(pool.map(claim, ['A','B']))
        winner = next(w for w in winners if w)
        self.assertEqual(sum(w is not None for w in winners), 1)
        self.assertEqual(self.tasks.change(task['id'], winner, 'claim')['assignee_agent_id'], winner)
        self.assert_native_task('in_progress', winner)

    def test_membership_and_owner_enforced_and_done_keeps_owner(self):
        t = self.task()
        with self.assertRaises(RegistryError): self.tasks.list('C','X')
        with self.assertRaises(RegistryError): self.tasks.change(t['id'],'X','claim')
        self.tasks.change(t['id'],'A','claim')
        for action in ('release','complete'):
            with self.assertRaises(RegistryError): self.tasks.change(t['id'],'B',action)
        released = self.tasks.change(t['id'],'A','release')
        self.assertIsNone(released['assignee_agent_id'])
        self.assert_native_task('todo', None)
        self.assertFalse(self.store.progress('A','T')['wake'])
        self.tasks.change(t['id'],'B','claim')
        done = self.tasks.change(t['id'],'B','complete')
        self.assertEqual((done['status'],done['assignee_agent_id']),('done','B'))
        self.assert_native_task('done', 'B')
        self.assertEqual(done['thread_id'],t['thread_id'])

    def test_corrupt_state_is_not_overwritten(self):
        self.store.path.write_text('{broken')
        with self.assertRaises(RegistryError): RunRegistry(self.root,create=True)
        self.assertEqual(self.store.path.read_text(),'{broken')

    def test_transaction_rollback_and_controller_lease(self):
        original = self.store.read()
        with self.assertRaises(ValueError):
            with self.store.transaction() as state:
                state['tasks']['bad'] = {}
                raise ValueError('abort')
        self.assertEqual(self.store.read(),original)
        self.store.acquire_controller()
        self.addCleanup(self.store.close)
        with self.assertRaises(RegistryError): RunRegistry(self.root).acquire_controller()

    def controller(self):
        c = object.__new__(RunController)
        c.registry, c.client = self.store, self.client
        c.api_keys, c.raft_keys = {'A':'fake-model-key'}, {}
        c._note = Mock()
        c.lock = threading.RLock()
        c.trace = Mock()
        c.policy = SimpleNamespace(render=lambda rows:'\n'.join(r.body for r in rows), pending_batch=lambda rows: rows)
        run = SimpleNamespace(cwd=self.root/'channels/C', add_dirs=(), dsh_home=self.root/'agents/A/sessions/T')
        def key(value):
            p=self.root/'key'; p.write_text(value); return p
        c.env = SimpleNamespace(ensure_agent=Mock(), grant_channel=Mock(), sync_files=Mock(),
                                agent_run=Mock(return_value=run),write_key=key, data_root=self.root,
                                paths=lambda cid: SimpleNamespace(channel_dir=self.root/'channels'/cid))
        c.tasks = Tasks(self.store, self.client, c.require_member, c.trace)
        c.harness = Mock()
        c.harness.turn.return_value = HarnessResult('```raft-send\nRESULT\n```','raw',session_id='S')
        return c

    def test_result_outbox_retries_send_without_rerunning_tools(self):
        c=self.controller(); self.client.fail_send=True
        target=self.client.get_channel('T')
        with self.assertRaises(RaftError): c.reply_once('A',target)
        self.assertEqual(c.registry.progress('A','T').get('seen',0),0)
        pending=deepcopy(c.registry.progress('A','T')['pending'])
        c.registry=RunRegistry(self.root)  # process restart
        c.reply_once('A',target)
        c.harness.turn.assert_called_once()
        self.assertEqual(self.client.sent[0][1]['idempotency_key'],pending['id'])
        self.assertEqual(c.registry.progress('A','T')['seen'],3)
        self.assertIsNone(c.registry.progress('A','T')['pending'])

    def test_rejected_session_rebuilds_full_context_and_failed_turn_does_not_advance(self):
        c=self.controller(); self.store.update_progress('A','T',id='stale',seen=2)
        c.harness.turn.side_effect=[HarnessError('session does not exist'),HarnessResult('answer','raw',session_id='fresh')]
        c.reply_once('A',self.client.get_channel('T'))
        first,second=c.harness.turn.call_args_list
        self.assertNotIn('OLD CONTEXT',first.args[1])
        self.assertIn('OLD CONTEXT',second.args[1])
        self.assertIn('FULL ROOT',second.args[1])
        self.assertIsNone(second.kwargs['session_id'])
        c.harness.turn.side_effect=HarnessError('failed',session_id='fresh')
        self.client.rows['T'].append({'id':'later','seq':4,'content':'later','senderId':'human'})
        with self.assertRaises(HarnessError): c.reply_once('A',self.client.get_channel('T'))
        self.assertEqual(self.store.progress('A','T')['seen'],3)

    def test_progress_is_per_agent_and_target_and_survives_restart(self):
        self.store.update_progress('A','T',id='S1',seen=1)
        self.store.update_progress('A','T2',id='S2',seen=8)
        self.store.update_progress('B','T',id='S3',seen=4)
        resumed = RunRegistry(self.root)
        self.assertEqual({key: p['seen'] for key,p in resumed.read()['sessions'].items()}, {'A:T':1,'A:T2':8,'B:T':4})
        self.assertEqual(RunRegistry(self.root).progress('A','T')['id'],'S1')

    def test_context_budget_consumes_earliest_unread_batch_without_skipping(self):
        from maslab.app.policy import ContextPolicy
        from maslab.app.models import Message
        policy = ContextPolicy(max_bytes=100)
        messages = [Message(str(i), 'T', 'human', 'x'*40, i) for i in range(1, 5)]
        batch = policy.pending_batch(messages)
        self.assertEqual([m.seq for m in batch], [1])
        next_batch = policy.pending_batch([m for m in messages if m.seq > batch[-1].seq])
        self.assertEqual([m.seq for m in next_batch], [2])

    def test_task_thread_only_wakes_owner_followers_or_mentions(self):
        t=self.task(); self.tasks.change(t['id'],'A','claim')
        c=self.controller(); target=self.client.get_channel('T')
        self.assertTrue(c._eligible('A',target,self.store.read()))
        self.assertFalse(c._eligible('B',target,self.store.read()))
        message = self.client.rows['T'][-1]
        message['content'] = 'please confirm'
        for mentions in ([{'type': 'agent', 'id': 'B', 'name': 'b'}], [{'id': 'mention-row', 'targetId': 'B'}]):
            message['mentions'] = mentions
            self.assertTrue(c._eligible('B', target, self.store.read()))
        message['content'] = '@b help'
        for mentions in ([], [{'type': 'human', 'id': 'B'}], [{'id': 'B'}], [{'type': 'agent', 'id': 'A'}]):
            message['mentions'] = mentions
            self.assertFalse(c._eligible('B', target, self.store.read()))
        del message['mentions']
        self.assertTrue(c._eligible('B', target, self.store.read()))
        message['content'] = '@b-extra and user@b.example'
        self.assertFalse(c._eligible('B', target, self.store.read()))
        self.tasks.change(t['id'],'A','complete')
        self.assertFalse(c._eligible('A',target,self.store.read()))

    def test_oversized_unread_is_not_consumed_or_sent_to_model(self):
        from maslab.app.policy import ContextPolicy
        c = self.controller(); c.policy = ContextPolicy(100)
        self.client.rows['T'] = [{'id':'large','seq':4,'content':'x'*101,'senderId':'human'}]
        with self.assertRaisesRegex(ValueError, '超过上下文预算'):
            c.reply_once('A', self.client.get_channel('T'))
        c.harness.turn.assert_not_called()
        self.assertEqual(self.store.progress('A','T'), {})

    def test_board_checks_once_then_release_wakes_again_and_claim_enters_thread(self):
        task = self.task(); c = self.controller()
        channel = {'id':'C','type':'channel'}
        c.harness.turn.return_value = HarnessResult('NO_REPLY','raw',session_id='SC')
        self.assertTrue(c._eligible('A',channel,self.store.read()))
        c.reply_once('A', channel)
        self.assertIn('领取检查', c.harness.turn.call_args.args[1])
        self.assertIn('FULL ROOT', c.harness.turn.call_args.args[1])
        self.assertEqual(self.store.progress('A', 'C')['seen'], 1)
        self.assertFalse(c._eligible('A',channel,self.store.read()))
        self.assertEqual(self.client.sent, [])
        c.tasks.change(task['id'],'A','claim')
        self.assertTrue(c._eligible('A', self.client.get_channel('T'), self.store.read()))
        c.tasks.change(task['id'],'A','release')
        self.assertTrue(c._eligible('A',channel,self.store.read()))
        self.assertFalse(c._eligible('X',channel,self.store.read()))

    def test_cli_and_tool_record_only_actual_task_changes(self):
        task=self.task(); c=self.controller()
        c.execute(f"task claim {task['id']} A")
        c.tool_dispatch('A', {'action':'claim','task':task['id']})
        c.tool_dispatch('A', {'action':'complete','task':task['id']})
        c.execute(f"task complete {task['id']} A")
        changes=[call.args[0] for call in c.trace.append.call_args_list if call.args[0]['op']=='task_changed']
        self.assertEqual([e['action'] for e in changes], ['claim','complete'])

    def test_roster_and_session_rebuild_attempts_are_accurate(self):
        c=self.controller(); self.store.update_progress('A','T',id='stale',seen=2)
        c.harness.turn.side_effect=[HarnessError('session does not exist'), HarnessResult('NO_REPLY','raw',session_id='fresh')]
        c.reply_once('A',self.client.get_channel('T'))
        prompt=c.harness.turn.call_args.args[1]
        self.assertIn('@b',prompt)
        self.assertNotIn('@x',prompt)
        events=[call.args[0] for call in c.trace.append.call_args_list]
        self.assertEqual(sum(e['op']=='model_start' for e in events),2)
        self.assertFalse(next(e for e in events if e['op']=='delivered')['published'])

    def test_auto_off_keeps_manual_trigger_and_same_agent_is_serial(self):
        c=self.controller(); self.task()
        c.stop_runs=threading.Event(); c.auto_run=False; c._thinking_agents=set(); c._retry_after={}
        c._targets=lambda:[{'id':'C','type':'channel'}, self.client.get_channel('T')]
        with patch('maslab.app.controller.threading.Thread') as thread:
            c._spawn_thinkers()
            thread.assert_not_called()
            c._spawn_thinkers(force=True)
            c._spawn_thinkers(force=True)
            self.assertEqual(thread.call_count,1)


    def test_fake_agent_claims_via_tool_then_works_in_separate_thread_session(self):
        task=self.task(); c=self.controller(); channel={'id':'C','type':'channel'}
        def decide(*args,**kwargs):
            self.assertIn('领取检查',args[1])
            c.tool_dispatch('A',{'action':'claim','task':task['id']})
            return HarnessResult('NO_REPLY','raw',session_id='channel-session')
        c.harness.turn.side_effect=decide
        c.reply_once('A',channel)
        self.assertEqual(self.store.progress('A','C')['id'],'channel-session')
        self.assertTrue(c._eligible('A',self.client.get_channel('T'),self.store.read()))
        c.harness.turn.side_effect=None
        c.harness.turn.return_value=HarnessResult('NO_REPLY','raw',session_id='thread-session')
        c.reply_once('A',self.client.get_channel('T'))
        self.assertIsNone(c.harness.turn.call_args.kwargs['session_id'])
        self.assertEqual(self.store.progress('A','T')['id'],'thread-session')
        self.assertFalse(c._eligible('A',channel,self.store.read()))


    def test_session_retry_recreates_consumed_key_and_cleans_up(self):
        import stat
        from maslab.runtime.environment import RunEnvironment
        c=self.controller(); env=RunEnvironment(self.root,self.root/'state')
        c.env.write_key=env.write_key
        self.store.update_progress('A','T',id='stale')
        paths=[]
        def turn(*args,**kwargs):
            key=kwargs['key_file']; paths.append(key)
            self.assertEqual(stat.S_IMODE(key.stat().st_mode),0o600)
            if len(paths)==1:
                key.unlink()
                raise HarnessError('session does not exist')
            self.assertNotEqual(paths[0],paths[1])
            raise HarnessError('retry failed')
        c.harness.turn.side_effect=turn
        with self.assertRaises(HarnessError): c.reply_once('A',self.client.get_channel('T'))
        self.assertEqual(len(paths),2)
        self.assertTrue(all(not key.exists() for key in paths))

    def communication_controller(self):
        c = self.controller()
        original = self.client.get_channel
        self.client.get_channel = lambda tid: {'id': tid, 'type': 'channel'} if tid in {'C', 'FOREIGN'} else original(tid)
        return c

    def test_explicit_read_is_paginated_and_does_not_consume_scheduled_context(self):
        c = self.communication_controller()
        self.store.update_progress('A', 'T', seen=1, pending={'body': 'saved'})
        first = c.tool_dispatch('A', {'action': 'read', 'target': 'T', 'limit': 1})
        self.assertEqual((first['last_seq'], first['has_more']), (2, True))
        second = c.tool_dispatch('A', {'action': 'read', 'target': 'T', 'after': 2})
        self.assertEqual(second['messages'][0]['id'], 'new')
        progress = self.store.progress('A', 'T')
        self.assertEqual((progress['seen'], progress['tool_seen'], progress['pending']), (1, 3, {'body': 'saved'}))
        self.assertEqual(c.tool_dispatch('A', {'action': 'channels'})[0]['name'], 'channel')
        self.assertEqual(c.tool_dispatch('X', {'action': 'channels'}), [])

    def test_cross_channel_tools_recheck_membership_and_group_and_run_boundaries(self):
        c = self.communication_controller()
        for aid, target in [('X', 'C'), ('A', 'FOREIGN')]:
            for action in ('read', 'send'):
                with self.subTest(aid=aid, target=target, action=action), self.assertRaises(RegistryError):
                    c.tool_dispatch(aid, {'action': action, 'target': target, 'body': 'x', 'request_id': 'x'})
        with self.store.transaction() as state:
            state['channels']['C']['owner_group_id'] = 'G'
        with self.assertRaises(RegistryError):
            c.tool_dispatch('A', {'action': 'read', 'target': 'T'})
        self.assertEqual(self.client.sent, [])

    def test_send_retry_reuses_identity_and_does_not_touch_current_result_outbox(self):
        c = self.communication_controller()
        self.store.update_progress('A', 'T', pending={'body': 'current result'}, seen=2)
        c.tool_dispatch('A', {'action': 'read', 'target': 'channel'})
        payload = {'action': 'send', 'target': 'channel', 'body': 'offer.csv ready', 'request_id': 'offer-ready'}
        self.client.fail_send = True
        with self.assertRaises(RaftError):
            c.tool_dispatch('A', payload)
        saved = self.store.read()['operations']['send:A:offer-ready']['id']
        c.registry = RunRegistry(self.root)
        c.tool_dispatch('A', payload)
        c.tool_dispatch('A', payload)
        self.assertEqual(len(self.client.sent), 1)
        args, kw = self.client.sent[0]
        self.assertEqual((kw['target'], kw['idempotency_key'], args[-1]), ('#channel', saved, 1))
        self.assertEqual(self.store.progress('A', 'T')['pending'], {'body': 'current result'})
        with self.assertRaises(RegistryError):
            c.tool_dispatch('A', {**payload, 'body': 'changed'})
        self.client.agent_members = lambda _: []
        with self.assertRaises(RegistryError):
            c.tool_dispatch('A', payload)

    def test_delegation_completion_receipt_recovers_once_and_wakes_requester(self):
        c = self.communication_controller()
        payload = {'action': 'create', 'channel': 'channel', 'title': 'confirm', 'instruction': 'write offer',
                   'request_id': 'confirm', 'assignee': 'B', 'reply_to': 'C'}
        task = c.tool_dispatch('A', payload)
        self.assertEqual(set(task), FIELDS)
        self.assertEqual((task['status'], task['assignee_agent_id']), ('claimed', 'B'))
        self.assert_native_task('in_progress', 'B')
        self.assertTrue(self.store.progress('B', 'T')['wake'])
        with self.assertRaises(RegistryError):
            c.tool_dispatch('A', {'action': 'complete', 'task': task['id']})
        post = self.client.post_message
        with patch.object(self.client, 'post_message', side_effect=RaftError('offline')):
            result = c.tool_dispatch('B', {'action': 'complete', 'task': task['id']})
        self.assertEqual(result['status'], 'done')
        self.assertNotIn('receipt_sent', self.store.read()['operations']['create:A:confirm'])
        self.client.agent_members = lambda _: [{'id': 'B'}]
        c._task_receipts()
        self.assertNotIn('receipt_sent', self.store.read()['operations']['create:A:confirm'])
        self.client.agent_members = lambda _: [{'id': 'A'}, {'id': 'B'}]
        with patch.object(self.client, 'post_message', wraps=post) as published:
            c.registry = RunRegistry(self.root)
            c._task_receipts()
            c._task_receipts()
            published.assert_called_once()
        self.assertTrue(self.store.progress('A', 'C')['wake'])
        self.assertTrue(c._eligible('A', {'id': 'C', 'type': 'channel'}, self.store.read()))
        self.assertFalse(c._eligible('B', self.client.get_channel('T'), self.store.read()))

    def test_delegation_validates_targets_and_recovers_creation_metadata(self):
        c = self.communication_controller()
        payload = {'action': 'create', 'channel': 'channel', 'title': 'confirm', 'instruction': 'write offer',
                   'request_id': 'confirm', 'assignee': 'B', 'reply_to': 'C'}
        for extra in ({'assignee': 'X'}, {'reply_to': 'FOREIGN'}):
            with self.assertRaises(RegistryError):
                c.tool_dispatch('A', {**payload, **extra})
        self.assertFalse(self.store.read()['operations'])
        self.client.fail_thread = True
        with self.assertRaises(RaftError):
            c.tool_dispatch('A', payload)
        c.tasks.recover()
        task = c.tool_dispatch('A', payload)
        self.assertEqual(task['assignee_agent_id'], 'B')
        with self.assertRaises(RegistryError):
            c.tool_dispatch('A', {**payload, 'reply_to': 'T'})
        self.assertEqual(len(self.store.read()['tasks']), 1)

    def test_tool_notification_wakes_peer_to_continue_owned_task(self):
        c = self.communication_controller()
        task = self.task()
        c.tasks.change(task['id'], 'B', 'claim')
        self.store.update_progress('B', 'C', seen=1, board_seen=99)
        self.assertFalse(c._eligible('B', {'id': 'C', 'type': 'channel'}, self.store.read()))
        send = self.client.send_as_agent
        def publish(*args, **kwargs):
            result = send(*args, **kwargs)
            self.client.rows['C'].append({'id': 'ready', 'seq': 4, 'content': args[2], 'senderId': 'A'})
            return result
        self.client.send_as_agent = publish
        c.tool_dispatch('A', {'action': 'send', 'target': 'C', 'body': 'offer.csv ready', 'request_id': 'ready'})
        self.assertTrue(c._eligible('B', {'id': 'C', 'type': 'channel'}, self.store.read()))
        c.api_keys['B'] = 'fake-model-key'
        c.reply_once('B', {'id': 'C', 'type': 'channel'})
        prompt = c.harness.turn.call_args.args[1]
        self.assertIn(task['id'], prompt)
        self.assertIn('offer.csv ready', prompt)


class GroupLaunchTests(unittest.TestCase):
    def setUp(self):
        import os
        self.uid = os.getuid()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_run_accepts_group_and_channel_cwd_but_rejects_other_scopes(self):
        import argparse
        from maslab.runtime import env_admin as admin
        env = self.root / 'run'
        for name in ('public', 'channels/c', 'groups/g', 'groups/g/nested', 'agents/a', 'other/o'):
            (env / name).mkdir(parents=True, exist_ok=True)
        outside = self.root / 'outside'
        outside.mkdir()
        (env / 'groups/escape').symlink_to(outside, target_is_directory=True)
        args = argparse.Namespace(api_key_env='TEST_API_KEY', profile_file=None, user='test',
            lab_uid=self.uid, data_root=env, env_root=env, home=env / 'agents/a')
        class CwdAccepted(Exception):
            pass
        with patch.object(admin, '_channel_user', return_value=object()), \
             patch.object(admin.pwd, 'getpwuid', return_value=argparse.Namespace(pw_dir=str(self.root))), \
             patch.object(admin, '_leaf', side_effect=CwdAccepted):
            for name in ('channels/c', 'groups/g'):
                with self.subTest(name=name), self.assertRaises(CwdAccepted):
                    args.cwd = env / name
                    admin.run_dsh(args)
            for name in ('public', 'groups', 'groups/g/nested', 'agents/a', 'other/o', 'groups/escape'):
                with self.subTest(name=name), self.assertRaises(admin.AdminError):
                    args.cwd = env / name
                    admin.run_dsh(args)



class ClientTests(unittest.TestCase):
    def test_concurrent_native_conversion_reuses_the_task_for_the_same_message(self):
        board = FakeTaskBoard()
        board.message_channels['root'] = 'C'
        def concurrent_convert(method, path, *args):
            if method == 'POST':
                board.request(method, path, *args)  # another writer converts just before us
            return board.request(method, path, *args)
        board.client.transport = concurrent_convert
        native_id = board.client.sync_native_task('C', 'root', 'claimed', 'B')
        self.assertEqual(native_id, board.tasks['root']['id'])
        self.assertEqual((board.tasks['root']['status'], board.tasks['root']['claimedById']),
                         ('in_progress', 'B'))

    def test_paginates_beyond_200(self):
        calls=[]
        def transport(method,path,*args):
            calls.append(path)
            after=int(path.split('after=')[1])
            return 200, {'messages':[{'id':str(i),'seq':i} for i in range(after+1,min(after+201,451))]}
        c=RaftClient('server',transport)
        self.assertEqual(len(c.messages('C')),450)
        self.assertEqual(len(calls),3)

    def test_held_200_is_not_success(self):
        c=RaftClient('server',lambda *args:(200,{'state':'held'}))
        with self.assertRaises(RaftError): c.send_as_agent('key','c','text',2)

    def test_native_null_parent_resolves_from_root(self):
        def transport(method,path,*args):
            return (200,{'id':'T','type':'thread','parentChannelId':None,'parentMessageId':'M'}) if '/channels/' in path else (200,{'targetMessageId':'M','channelId':'C'})
        self.assertEqual(RaftClient('server',transport).get_channel('T')['parentChannelId'],'C')


if __name__ == '__main__': unittest.main()
