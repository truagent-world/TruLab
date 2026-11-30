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
from maslab.protocol.models import HarnessResult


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
            s['channels'] = {'C': {'name': 'channel', 'raft_name': 'channel', 'groups': [], 'agents': ['A', 'B'], 'wake_mode': 'all'}}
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
                    status='done', phase='terminal', assignee_agent_id='B', eligible=None)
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
            local = self.tasks.transition(task['id'], 'B', 'claim')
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
            try: return self.tasks.transition(task['id'], aid, 'claim')['assignee_agent_id']
            except RegistryError: return None
        with ThreadPoolExecutor(2) as pool:
            winners = list(pool.map(claim, ['A','B']))
        winner = next(w for w in winners if w)
        self.assertEqual(sum(w is not None for w in winners), 1)
        self.assertEqual(self.tasks.transition(task['id'], winner, 'claim')['assignee_agent_id'], winner)
        self.assert_native_task('in_progress', winner)

    def test_membership_and_owner_enforced_and_done_keeps_owner(self):
        t = self.task()
        with self.assertRaises(RegistryError): self.tasks.list('C','X')
        with self.assertRaises(RegistryError): self.tasks.transition(t['id'],'X','claim')
        self.tasks.transition(t['id'],'A','claim')
        for action in ('release','complete'):
            with self.assertRaises(RegistryError): self.tasks.transition(t['id'],'B',action)
        released = self.tasks.transition(t['id'],'A','release')
        self.assertIsNone(released['assignee_agent_id'])
        self.assert_native_task('todo', None)
        self.assertFalse(self.store.progress('A','T')['wake'])
        self.tasks.transition(t['id'],'B','claim')
        done = self.tasks.transition(t['id'],'B','complete')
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
        import queue, time
        from maslab.app.runtime_config import RuntimeConfig
        c = object.__new__(RunController)
        c.registry, c.client = self.store, self.client
        c.runtime = RuntimeConfig()
        c.current = None
        c.world = None
        c.api_keys, c.raft_keys = {'A':'fake-model-key'}, {}
        c._note = Mock()
        c._notes = queue.Queue()
        c.lock = threading.RLock()
        c._poll_lock = threading.Lock()
        c._sync_lock = threading.Lock()
        c._key_lock = threading.Lock()
        c._world_lock = threading.RLock()
        c._thinking_agents = set()
        c._retry_after = {}
        c._last_file_sync = 0.0
        c._sync_thread_active = False
        c._schedule_elapsed = None
        c._schedule_last_tick = None
        c._schedule_last_saved = 0.0
        c._poll_count = 0
        c._last_activity_at = time.monotonic()
        c._agent_tool_send_count = {}
        c._active_prompt_seen = {}
        c.trace = Mock()
        c.observer = None
        c.policy = SimpleNamespace(render=lambda rows:'\n'.join(r.body for r in rows), pending_batch=lambda rows: rows)
        run = SimpleNamespace(cwd=self.root/'channels/C', add_dirs=(), dsh_home=self.root/'agents/A/sessions/T')
        def key(value):
            p=self.root/'key'; p.write_text(value); return p
        c.env = SimpleNamespace(ensure_agent=Mock(), grant_channel=Mock(), sync_files=Mock(),
                                agent_run=Mock(return_value=run),write_key=key, data_root=self.root,
                                paths=lambda cid: SimpleNamespace(channel_dir=self.root/'channels'/cid))
        c.tasks = Tasks(self.store, self.client, c.require_member, c.trace,
                        actor_resolver=c._actor_for, world_checker=c.check_world)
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
        from maslab.protocol.policy import ContextPolicy
        from maslab.protocol.models import Message
        policy = ContextPolicy(max_bytes=100)
        messages = [Message(str(i), 'T', 'human', 'x'*40, i) for i in range(1, 5)]
        batch = policy.pending_batch(messages)
        self.assertEqual([m.seq for m in batch], [1])
        next_batch = policy.pending_batch([m for m in messages if m.seq > batch[-1].seq])
        self.assertEqual([m.seq for m in next_batch], [2])

    def test_task_thread_only_wakes_owner_followers_or_mentions(self):
        t=self.task(); self.tasks.transition(t['id'],'A','claim')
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
        self.tasks.transition(t['id'],'A','complete')
        self.assertFalse(c._eligible('A',target,self.store.read()))

    def test_oversized_unread_is_not_consumed_or_sent_to_model(self):
        from maslab.protocol.policy import ContextPolicy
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
        c.tasks.transition(task['id'],'A','claim')
        self.assertTrue(c._eligible('A', self.client.get_channel('T'), self.store.read()))
        c.tasks.transition(task['id'],'A','release')
        self.assertTrue(c._eligible('A',channel,self.store.read()))
        self.assertFalse(c._eligible('X',channel,self.store.read()))

    def _enable_multi_task_raft(self):
        seq = {'msg': 0, 'thread': 0}
        threads = {}
        self.client.rows = {'C': [], 'C2': []}

        def post_message(cid, content, random_id=None):
            if random_id not in self.client.roots:
                seq['msg'] += 1
                mid = f'root-{seq["msg"]}'
                msg = {'id': mid, 'seq': len(self.client.rows.setdefault(cid, [])) + 1,
                       'content': content, 'senderId': 'human'}
                self.client.roots[random_id] = msg
                self.client.rows[cid].append(msg)
                self.client.board.message_channels[mid] = cid
            return self.client.roots[random_id]

        def create_thread(cid, rid):
            seq['thread'] += 1
            tid = f'T{seq["thread"]}'
            threads[tid] = {'id': tid, 'type': 'thread', 'parentChannelId': cid, 'parentMessageId': rid}
            self.client.rows[tid] = []
            return {'threadChannelId': tid}

        def get_channel(tid):
            if tid in threads:
                return threads[tid]
            return {'id': tid, 'type': 'channel'}

        self.client.post_message = post_message
        self.client.create_thread = create_thread
        self.client.get_channel = get_channel
        return threads

    def test_complete_rechecks_same_channel_backlog_only_for_finisher_and_stops_when_empty(self):
        with self.store.transaction() as s:
            s['channels']['C2'] = {'name': 'channel2', 'raft_name': 'channel2', 'groups': [], 'agents': ['A', 'B'], 'wake_mode': 'all'}
        self._enable_multi_task_raft()
        c = self.controller()
        c.api_keys = {'A': 'k1', 'B': 'k2'}
        t1 = c.tasks.create('C', 'task-1', 'instr-1', request_id='op-1')
        t2 = c.tasks.create('C', 'task-2', 'instr-2', request_id='op-2')
        c.tasks.create('C2', 'other-channel-task', 'instr-3', request_id='op-3')
        ch_c = {'id': 'C', 'type': 'channel'}
        ch_c2 = {'id': 'C2', 'type': 'channel'}

        def claim_t1(*args, **kwargs):
            c.tool_dispatch('A', {'action': 'transition', 'task': t1['id'], 'transition': 'claim'})
            return HarnessResult('NO_REPLY', 'raw', session_id='SC-A')

        c.harness.turn.side_effect = claim_t1
        c.reply_once('A', ch_c)
        c.harness.turn.side_effect = None
        c.harness.turn.return_value = HarnessResult('NO_REPLY', 'raw', session_id='SC-other')
        c.reply_once('B', ch_c)
        c.reply_once('A', ch_c2)

        state = self.store.read()
        self.assertFalse(c._eligible('A', ch_c, state))
        self.assertFalse(c._eligible('B', ch_c, state))
        self.assertFalse(c._eligible('A', ch_c2, state))
        self.assertTrue(state['sessions'][f"A:{t1['thread_id']}"]['wake'])

        # Completing t1 wakes only finisher A on same channel C, not B and not C2.
        c.tasks.transition(t1['id'], 'A', 'complete')
        state = self.store.read()
        self.assertFalse(state['sessions'][f"A:{t1['thread_id']}"]['wake'])
        self.assertEqual(state['sessions']['A:C']['board_recheck_rev'], 1)
        self.assertTrue(c._eligible('A', ch_c, state))
        self.assertFalse(c._eligible('B', ch_c, state))
        self.assertFalse(c._eligible('A', ch_c2, state))

        # Recheck turn claims t2; completing the last open task in C does not bump board_recheck_rev again.
        def claim_t2(*args, **kwargs):
            c.tool_dispatch('A', {'action': 'transition', 'task': t2['id'], 'transition': 'claim'})
            return HarnessResult('NO_REPLY', 'raw', session_id='SC-A')

        c.harness.turn.side_effect = claim_t2
        c.reply_once('A', ch_c)
        self.assertEqual(self.store.progress('A', 'C')['board_recheck_seen'], 1)
        self.assertFalse(c._eligible('A', ch_c, self.store.read()))

        c.tasks.transition(t2['id'], 'A', 'complete')
        state = self.store.read()
        self.assertFalse(state['sessions'][f"A:{t2['thread_id']}"]['wake'])
        self.assertEqual(state['sessions']['A:C']['board_recheck_rev'], 1)
        self.assertFalse(c._eligible('A', ch_c, state))

    def test_board_recheck_declining_remaining_open_task_converges_without_spin(self):
        threads = self._enable_multi_task_raft()
        c = self.controller()
        c._poll_count = 1
        c._thinking_agents = set()
        c._retry_after = {}
        t1 = c.tasks.create('C', 'task-1', 'instr-1', request_id='op-1')
        c.tasks.create('C', 'task-2', 'instr-2', request_id='op-2')
        ch_c = {'id': 'C', 'type': 'channel'}
        c._targets = lambda: [ch_c, *threads.values()]

        def claim_t1(*args, **kwargs):
            c.tool_dispatch('A', {'action': 'transition', 'task': t1['id'], 'transition': 'claim'})
            return HarnessResult('NO_REPLY', 'raw', session_id='SC-A')

        c.harness.turn.side_effect = claim_t1
        c.reply_once('A', ch_c)
        c.tasks.transition(t1['id'], 'A', 'complete')
        self.assertTrue(c._eligible('A', ch_c, self.store.read()))
        self.assertFalse(c.is_quiescent())

        # Declining the remaining open task advances board_recheck_seen and reaches quiescence.
        c.harness.turn.side_effect = None
        c.harness.turn.return_value = HarnessResult('NO_REPLY', 'raw', session_id='SC-A')
        c.reply_once('A', ch_c)
        self.assertEqual(self.store.progress('A', 'C')['board_recheck_seen'], 1)
        self.assertFalse(c._eligible('A', ch_c, self.store.read()))
        self.assertTrue(c.is_quiescent())

    def test_mid_turn_complete_recheck_is_not_clobbered_by_deliver(self):
        self._enable_multi_task_raft()
        c = self.controller()
        t1 = c.tasks.create('C', 'task-1', 'instr-1', request_id='op-1')
        c.tasks.create('C', 'task-2', 'instr-2', request_id='op-2')
        ch_c = {'id': 'C', 'type': 'channel'}
        rev = self.store.read()['board_revisions']['C']
        c.tasks.transition(t1['id'], 'A', 'claim')
        self.store.update_progress('A', 'C', seen=2, board_seen=rev)
        self.client.rows['C'].append({'id': 'chat-3', 'seq': 3, 'content': 'ping', 'senderId': 'human'})

        def complete_mid_turn(*args, **kwargs):
            c.tasks.transition(t1['id'], 'A', 'complete')
            return HarnessResult('NO_REPLY', 'raw', session_id='SC-A')

        c.harness.turn.side_effect = complete_mid_turn
        c.reply_once('A', ch_c)
        progress = self.store.progress('A', 'C')
        self.assertEqual(progress['board_seen'], rev)
        self.assertEqual(progress['board_recheck_rev'], 1)
        self.assertEqual(progress['board_recheck_seen'], 0)
        self.assertTrue(c._eligible('A', ch_c, self.store.read()))

    def test_spawn_thinkers_prefers_claimed_thread_over_channel_and_avoids_stale_state_race(self):
        threads = self._enable_multi_task_raft()
        c = self.controller()
        c.stop_runs = threading.Event()
        c.auto_run = True
        c._thinking_agents = set()
        c._retry_after = {}
        t1 = c.tasks.create('C', 'task-1', 'instr-1', request_id='op-1')
        c.tasks.create('C', 'task-2', 'instr-2', request_id='op-2')
        ch_c = {'id': 'C', 'type': 'channel'}
        t1_target = threads[t1['thread_id']]
        rev = self.store.read()['board_revisions']['C']
        c.tasks.transition(t1['id'], 'A', 'claim')

        # Both C (open task t2, board_seen=0) and T1 (wake=True) are eligible; Thread must win.
        c._targets = lambda: [ch_c, t1_target]
        with patch('maslab.app.controller.threading.Thread') as thread:
            c._spawn_thinkers()
            self.assertEqual(thread.call_count, 1)
            self.assertEqual(thread.call_args.kwargs['args'], ('A', t1_target))

        # Stale-state race: worker clears pending/board_seen and leaves _thinking_agents during _targets().
        c._thinking_agents = {'A'}
        self.store.update_progress('A', 'C', pending={'id': 'p1', 'body': '', 'seen': 2}, seen=0, board_seen=0)
        self.store.update_progress('A', t1['thread_id'], wake=False)

        def finishing_during_targets():
            self.store.update_progress('A', 'C', pending=None, seen=2, wake=False, board_seen=rev)
            with c.lock:
                c._thinking_agents.discard('A')
            return [ch_c, t1_target]

        c._targets = finishing_during_targets
        with patch('maslab.app.controller.threading.Thread') as thread:
            c._spawn_thinkers()
            thread.assert_not_called()

    def test_claim_check_enforces_at_most_one_claim_per_turn_and_allows_retry_and_release(self):
        self._enable_multi_task_raft()
        c = self.controller()
        t1 = c.tasks.create('C', 'task-1', 'instr-1', request_id='op-1')
        t2 = c.tasks.create('C', 'task-2', 'instr-2', request_id='op-2')
        t3 = c.tasks.create('C', 'task-3', 'instr-3', request_id='op-3')
        c.tasks.transition(t1['id'], 'B', 'claim')
        ch_c = {'id': 'C', 'type': 'channel'}

        def claim_turn(*args, **kwargs):
            self.assertIn('最多只能领取 1 个任务', args[1])
            # Failed competition claim does not burn the single-claim quota.
            with self.assertRaises(RegistryError):
                c.tool_dispatch('A', {'action': 'transition', 'task': t1['id'], 'transition': 'claim'})
            # First successful claim succeeds; same-task re-claim stays idempotent.
            self.assertEqual(c.tool_dispatch('A', {'action': 'transition', 'task': t2['id'], 'transition': 'claim'})['status'], 'claimed')
            self.assertEqual(c.tool_dispatch('A', {'action': 'transition', 'task': t2['id'], 'transition': 'claim'})['assignee_agent_id'], 'A')
            # Second distinct task claim in the same CLAIM_CHECK turn is rejected.
            with self.assertRaisesRegex(RegistryError, '最多只能领取 1 个任务'):
                c.tool_dispatch('A', {'action': 'transition', 'task': t3['id'], 'transition': 'claim'})
            self.assertEqual(self.store.read()['tasks'][t3['id']]['status'], 'open')
            # Releasing t2 frees the slot so A may claim t3 instead, then t2 is blocked.
            self.assertEqual(c.tool_dispatch('A', {'action': 'transition', 'task': t2['id'], 'transition': 'release'})['status'], 'open')
            self.assertEqual(c.tool_dispatch('A', {'action': 'transition', 'task': t3['id'], 'transition': 'claim'})['assignee_agent_id'], 'A')
            with self.assertRaisesRegex(RegistryError, '最多只能领取 1 个任务'):
                c.tool_dispatch('A', {'action': 'transition', 'task': t2['id'], 'transition': 'claim'})
            return HarnessResult('NO_REPLY', 'raw', session_id='SC-A')

        c.harness.turn.side_effect = claim_turn
        c.reply_once('A', ch_c)
        self.assertNotIn('A', getattr(c, '_active_claim_checks', {}))
        self.assertEqual(self.store.read()['tasks'][t2['id']]['status'], 'open')
        self.assertEqual(self.store.read()['tasks'][t3['id']]['assignee_agent_id'], 'A')
        failed = [call.args[0] for call in c.trace.append.call_args_list if call.args[0].get('op') == 'task_failed']
        self.assertGreaterEqual(len(failed), 2)

        # After completing t3, next CLAIM_CHECK turn can cleanly claim t2.
        c.tasks.transition(t3['id'], 'A', 'complete')
        self.assertTrue(c._eligible('A', ch_c, self.store.read()))

        def next_claim_turn(*args, **kwargs):
            self.assertEqual(c.tool_dispatch('A', {'action': 'transition', 'task': t2['id'], 'transition': 'claim'})['assignee_agent_id'], 'A')
            return HarnessResult('NO_REPLY', 'raw', session_id='SC-A')

        c.harness.turn.side_effect = next_claim_turn
        c.reply_once('A', ch_c)
        self.assertEqual(self.store.read()['tasks'][t2['id']]['assignee_agent_id'], 'A')

    def test_claim_check_blocks_concurrent_parallel_claims_in_same_turn(self):
        self._enable_multi_task_raft()
        c = self.controller()
        t1 = c.tasks.create('C', 'task-1', 'instr-1', request_id='op-1')
        t2 = c.tasks.create('C', 'task-2', 'instr-2', request_id='op-2')
        ch_c = {'id': 'C', 'type': 'channel'}

        entered = threading.Event()
        release_gate = threading.Event()
        real_transition = c.tasks.transition

        def slow_first_claim(task_id, aid, action, *args, **kwargs):
            if task_id == t1['id'] and action == 'claim':
                entered.set()
                release_gate.wait(timeout=5)
            return real_transition(task_id, aid, action, *args, **kwargs)

        c.tasks.transition = slow_first_claim
        results = {}

        def parallel_turn(*args, **kwargs):
            def claim_first():
                results['t1'] = c.tool_dispatch('A', {'action': 'transition', 'task': t1['id'], 'transition': 'claim'})

            worker = threading.Thread(target=claim_first)
            worker.start()
            self.assertTrue(entered.wait(timeout=5))
            try:
                with self.assertRaisesRegex(RegistryError, '并发领取'):
                    c.tool_dispatch('A', {'action': 'transition', 'task': t2['id'], 'transition': 'claim'})
            finally:
                release_gate.set()
                worker.join(timeout=5)
            return HarnessResult('NO_REPLY', 'raw', session_id='SC-A')

        c.harness.turn.side_effect = parallel_turn
        c.reply_once('A', ch_c)
        self.assertEqual(results['t1']['assignee_agent_id'], 'A')
        self.assertEqual(self.store.read()['tasks'][t2['id']]['status'], 'open')

    def test_cli_and_tool_record_only_actual_task_changes(self):
        task=self.task(); c=self.controller()
        c.execute(f"task transition {task['id']} A claim")
        c.tool_dispatch('A', {'action':'transition','task':task['id'],'transition':'claim'})
        c.tool_dispatch('A', {'action':'transition','task':task['id'],'transition':'complete'})
        c.execute(f"task transition {task['id']} A complete")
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
            c.tool_dispatch('A',{'action':'transition','task':task['id'],'transition':'claim'})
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
            state['groups']['G'] = {'name': 'ops'}
            state['channels']['C']['agents'] = []
            state['channels']['C']['groups'] = ['G']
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
            c.tool_dispatch('A', {'action': 'transition', 'task': task['id'], 'transition': 'complete'})
        post = self.client.post_message
        with patch.object(self.client, 'post_message', side_effect=RaftError('offline')):
            result = c.tool_dispatch('B', {'action': 'transition', 'task': task['id'], 'transition': 'complete'})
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
        c.tasks.transition(task['id'], 'B', 'claim')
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

    def test_send_held_does_not_starve_other_targets_and_rereviews_bounded(self):
        c = self.communication_controller()
        c.stop_runs = threading.Event()
        c.auto_run = True
        c._thinking_agents = set()
        c._retry_after = {}
        c._agent_tool_send_count = {}
        with self.store.transaction() as state:
            state['channels']['C2'] = {'name': 'channel2', 'raft_name': 'channel2', 'groups': [], 'agents': ['A', 'B'], 'wake_mode': 'all'}
        self.client.rows['C2'] = [{'id': 'm2', 'seq': 1, 'content': 'peer ping', 'senderId': 'B'}]
        original_get = self.client.get_channel
        self.client.get_channel = lambda tid: {'id': 'C2', 'type': 'channel'} if tid == 'C2' else original_get(tid)

        def send_with_hold(*args, **kwargs):
            if not kwargs.get('continue_anyway'):
                raise RaftError('消息被 Raft 暂缓', status=200, code='send_held')
            self.client.sent.append((args, kwargs))
            return {'state': 'sent'}

        self.client.send_as_agent = send_with_hold
        def emit_and_reply(*args, **kwargs):
            if len(self.client.rows['C']) == 1:
                self.client.rows['C'].append({'id': 'm-new', 'seq': 2, 'content': 'new message during turn', 'senderId': 'B'})
            return HarnessResult('```raft-send\nRESULT\n```', 'raw', session_id='SC')
        c.harness.turn.side_effect = emit_and_reply

        with self.assertRaises(RaftError):
            c.reply_once('A', self.client.get_channel('C'))
        held_pending = self.store.progress('A', 'C')['pending']
        self.assertTrue(held_pending['held'])
        self.assertTrue(held_pending['held_needs_review'])
        self.assertEqual(held_pending['held_count'], 1)
        self.assertEqual(held_pending['held_at_seq'], 2)
        self.assertTrue(any(call.args[0].get('op') == 'result_held' for call in c.trace.append.call_args_list))

        # Other eligible targets take precedence over held re-review.
        c._targets = lambda: [self.client.get_channel('C'), self.client.get_channel('C2')]
        with patch('maslab.app.controller.threading.Thread') as thread:
            c._spawn_thinkers()
            thread.assert_called_once()
            self.assertEqual(thread.call_args.kwargs['args'], ('A', {'id': 'C2', 'type': 'channel'}))

        # Re-review turn receives the held draft + new messages and clears pending on NO_REPLY.
        c.harness.turn.side_effect = None
        c.harness.turn.return_value = HarnessResult('NO_REPLY', 'raw', session_id='SC')
        c.reply_once('A', self.client.get_channel('C'))
        review_prompt = c.harness.turn.call_args.args[1]
        self.assertIn('暂缓结果复核', review_prompt)
        self.assertIn('RESULT', review_prompt)
        self.assertIn('new message during turn', review_prompt)
        self.assertIsNone(self.store.progress('A', 'C')['pending'])
        self.assertEqual(self.store.progress('A', 'C')['seen'], 2)

        # Repeated send_held stops automatic re-review after MAX_HELD_REREVIEWS, while flush still works.
        c.harness.turn.return_value = HarnessResult('```raft-send\nRETRY\n```', 'raw', session_id='SC')
        for expected_count in (1, 2, 3):
            self.client.rows['C'].append({'id': f'extra-{expected_count}', 'seq': 2 + expected_count, 'content': f'msg {expected_count}', 'senderId': 'B'})
            with self.assertRaises(RaftError):
                c.reply_once('A', self.client.get_channel('C'))
            p = self.store.progress('A', 'C')['pending']
            self.assertEqual(p['held_count'], expected_count)
            self.assertEqual(p['held_needs_review'], expected_count <= 2)
        self.assertFalse(c._eligible('A', self.client.get_channel('C'), self.store.read()))
        flushed = c.execute('flush A C')
        self.assertIn('已发送', flushed)
        self.assertTrue(self.client.sent[-1][1]['continue_anyway'])
        self.assertIsNone(self.store.progress('A', 'C')['pending'])

    def test_tool_send_or_claim_check_suppresses_accidental_plain_text_publish(self):
        c = self.communication_controller()
        c._agent_tool_send_count = {}
        def turn_using_tool_send(*args, **kwargs):
            c.tool_dispatch('A', {'action': 'send', 'target': 'C', 'body': 'thread update', 'request_id': 'req-1'})
            return HarnessResult('本轮已完成并通过 tools.py send 发送通知。', 'raw', session_id='ST')
        c.harness.turn.side_effect = turn_using_tool_send
        c.reply_once('A', self.client.get_channel('T'))
        self.assertEqual(len(self.client.sent), 1)
        self.assertEqual(self.client.sent[0][0][2], 'thread update')

        # Explicit raft-send block still publishes even after tools.py send.
        self.client.rows['T'].append({'id': 'm4', 'seq': 4, 'content': 'follow up', 'senderId': 'B'})
        def turn_with_explicit_block(*args, **kwargs):
            c.tool_dispatch('A', {'action': 'send', 'target': 'C', 'body': 'second update', 'request_id': 'req-2'})
            return HarnessResult('```raft-send\nEXPLICIT\n```', 'raw', session_id='ST')
        c.harness.turn.side_effect = turn_with_explicit_block
        c.reply_once('A', self.client.get_channel('T'))
        self.assertEqual(self.client.sent[-1][0][2], 'EXPLICIT')

        # Claim-check only turn suppresses accidental plain-text publish on parent channel.
        self.client.sent.clear()
        self.task()
        c2 = self.controller()
        c2._agent_tool_send_count = {}
        c2.harness.turn.return_value = HarnessResult('我已检查公告栏，暂不认领或已认领。', 'raw', session_id='SC')
        c2.reply_once('A', {'id': 'C', 'type': 'channel'})
        self.assertIn('【仅领取检查轮】', c2.harness.turn.call_args.args[1])
        self.assertEqual(self.client.sent, [])

    def test_tool_send_inherits_seen_advances_cursor_and_reports_agent_guidance(self):
        from maslab.app.trace import Trace
        c = self.communication_controller()
        c.trace = Trace(self.root / 'events.jsonl')
        # Inside reply_once on Thread T (max seq=3), tool_dispatch('send', T) inherits active consumed=3 (not 0).
        def send_with_seq(*args, **kwargs):
            self.client.sent.append((args, kwargs))
            return {'id': 'm-sent', 'messageSeq': 10}
        self.client.send_as_agent = send_with_seq
        def turn_in_thread(*args, **kwargs):
            c.tool_dispatch('A', {'action': 'send', 'target': 'T', 'body': 'progress', 'request_id': 'req-a1'})
            return HarnessResult('NO_REPLY', 'raw', session_id='ST')
        c.harness.turn.side_effect = turn_in_thread
        c.reply_once('A', self.client.get_channel('T'))
        self.assertEqual(self.client.sent[0][0][3], 3)
        self.assertEqual(self.store.progress('A', 'T')['tool_seen'], 10)
        self.assertEqual(c._active_prompt_seen, {})

        # True send_held in tools.py send records tool_send_held and returns agent-oriented message (no flush).
        def hold_send(*args, **kwargs):
            raise RaftError('消息被 Raft 暂缓，结果已保留。检查 log 后可用 flush <agent> <target-id> 发送，不会重跑模型', status=200, code='send_held')
        self.client.send_as_agent = hold_send
        with self.assertRaises(RaftError) as ctx:
            c.tool_dispatch('A', {'action': 'send', 'target': 'T', 'body': 'stale', 'request_id': 'req-a2'})
        self.assertEqual(ctx.exception.code, 'send_held')
        self.assertIn('tools.py read', str(ctx.exception))
        self.assertNotIn('flush', str(ctx.exception))
        events = [json.loads(line) for line in (self.root / 'events.jsonl').read_text().splitlines() if line.strip()]
        self.assertTrue(any(e.get('op') == 'tool_send_held' and e.get('target_id') == 'T' for e in events))

    def test_named_resolves_raft_name_and_at_handle_and_claim_advances_system_only_seq(self):
        c = self.communication_controller()
        with self.store.transaction() as state:
            state['agents']['B']['name'] = 'SuperLib'
            state['agents']['B']['raft_name'] = 'superlib-3d958f29'
        self.assertEqual(c._named('agents', 'SuperLib'), 'B')
        self.assertEqual(c._named('agents', 'superlib-3d958f29'), 'B')
        self.assertEqual(c._named('agents', '@superlib-3d958f29'), 'B')
        self.assertEqual(c._named('agents', 'B'), 'B')

        orig_post = self.client.post_message
        def post_with_seq(cid, body, random_id=None):
            res = orig_post(cid, body, random_id=random_id)
            res['seq'] = 25
            return res
        self.client.post_message = post_with_seq
        created = c.tool_dispatch('A', {
            'action': 'create', 'channel': 'C', 'title': 'Review', 'instruction': 'Check',
            'request_id': 'cr-1', 'assignee': '@superlib-3d958f29',
        })
        self.assertEqual(created['assignee_agent_id'], 'B')
        self.assertEqual(self.store.progress('A', 'C')['tool_seen'], 25)

        # Claiming a task whose thread only has system messages advances claimant tool_seen.
        created_open = c.tool_dispatch('A', {
            'action': 'create', 'channel': 'C', 'title': 'OpenTask', 'instruction': 'Do it',
            'request_id': 'cr-2',
        })
        th = created_open['thread_id']
        self.client.rows[th] = [{'id': 'sys1', 'seq': 30, 'senderId': 'system', 'senderType': 'system', 'content': 'claimed'}]
        c.tool_dispatch('B', {'action': 'transition', 'task': created_open['id'], 'transition': 'claim'})
        self.assertEqual(self.store.progress('B', th)['tool_seen'], 30)

        # If a non-system peer message already exists in the thread, claim must NOT skip over it.
        created_peer = c.tool_dispatch('A', {
            'action': 'create', 'channel': 'C', 'title': 'PeerTask', 'instruction': 'Peer msg',
            'request_id': 'cr-3',
        })
        th2 = created_peer['thread_id']
        self.store.update_progress('B', th2, tool_seen=0)
        self.client.rows[th2] = [{'id': 'peer1', 'seq': 35, 'senderId': 'A', 'senderType': 'agent', 'content': 'heads up'}]
        c.tool_dispatch('B', {'action': 'transition', 'task': created_peer['id'], 'transition': 'claim'})
        self.assertEqual(self.store.progress('B', th2).get('tool_seen', 0), 0)

    def test_poll_does_not_block_tool_dispatch_and_headless_duration_exits(self):
        import io
        import queue
        import threading
        import time
        from maslab.app.controller import _loop

        c = self.communication_controller()
        c.stop_runs = threading.Event()
        c.auto_run = True
        c._thinking_agents = set()
        c._retry_after = {}
        c._notes = queue.Queue()
        self.client.threads = lambda cid: []
        entered = threading.Event()
        release = threading.Event()
        orig_messages = self.client.messages
        def slow_messages(tid, after=0):
            if tid == 'C' and not entered.is_set():
                entered.set()
                release.wait(timeout=3)
            return orig_messages(tid, after)
        self.client.messages = slow_messages
        poll_thread = threading.Thread(target=c.poll, daemon=True)
        poll_thread.start()
        self.assertTrue(entered.wait(timeout=2))
        t0 = time.monotonic()
        channels = c.tool_dispatch('A', {'action': 'channels'})
        dt = time.monotonic() - t0
        release.set()
        poll_thread.join(timeout=2)
        self.assertLess(dt, 1.0)
        self.assertTrue(any(ch['id'] == 'C' for ch in channels))

        # Headless timed _loop runs poll even without a TTY and exits cleanly after duration.
        self.client.messages = orig_messages
        c.prepare_admin = Mock(return_value='')
        c.agents = [{'id': 'A', 'name': 'Alice'}]
        c.poll = Mock(return_value='')
        c._halt_agents = Mock()
        out = io.StringIO()
        t_start = time.monotonic()
        _loop(c, stdout=out, duration=0.15, non_interactive=True)
        elapsed = time.monotonic() - t_start
        self.assertLess(elapsed, 2.0)
        self.assertGreaterEqual(c.poll.call_count, 1)
        c._halt_agents.assert_called_once()
        self.assertIn('非交互自动调度模式', out.getvalue())

    def test_headless_idle_timeout_waits_for_quiescence_and_converges_cleanly(self):
        import io
        import queue
        import time
        from maslab.app.controller import _loop

        c = self.controller()
        c._thinking_agents = set()
        c._retry_after = {}
        c._notes = queue.Queue()
        orig_get_channel = self.client.get_channel
        self.client.get_channel = lambda tid: {'id': 'C', 'type': 'channel'} if tid == 'C' else orig_get_channel(tid)
        self.client.threads = lambda cid: []
        # Before first poll(), controller is not quiescent.
        self.assertFalse(c.is_quiescent())
        c.api_keys = {'A': 'k-a', 'B': 'k-b'}
        c._poll_count = 1
        # Active agent thinking prevents quiescence.
        c._thinking_agents.add('A')
        self.assertFalse(c.is_quiescent())
        c._thinking_agents.clear()
        # Active retry backoff prevents quiescence.
        c._retry_after['A'] = time.monotonic() + 30.0
        self.assertFalse(c.is_quiescent())
        c._retry_after.clear()
        # Unfired blocking event prevents quiescence.
        with c.registry.transaction() as st:
            st['config']['events'] = [
                {
                    'id': 'ev1',
                    'blocking': True,
                    'trigger': {'type': 'at', 'seconds': 5.0},
                    'actions': [{'type': 'message_send', 'channel': 'channel', 'body': 'ping'}],
                }
            ]
        self.assertFalse(c.is_quiescent())
        with c.registry.transaction() as st:
            st['schedule'] = {'elapsed_seconds': 6.0, 'fired': {'ev1': {'count': 1, 'last_fired_at_elapsed': 5.1}}}
        # Pending eligible board task (A/B haven't checked board yet) prevents quiescence.
        self.task()
        self.assertFalse(c.is_quiescent())
        # Once board is seen (or no eligible targets) and nothing active, becomes quiescent.
        c._eligible = Mock(return_value=False)
        self.assertTrue(c.is_quiescent())
        # Completed scenario/system task (handoff=None) must NOT block quiescence.
        with c.registry.transaction() as st:
            st['tasks']['Ksys'] = {'id': 'Ksys', 'channel_id': 'C', 'thread_id': 'T', 'title': 'sys', 'status': 'done', 'phase': 'terminal', 'assignee_agent_id': 'A', 'eligible': None}
            st['operations']['scenario-0'] = {'kind': 'create_task', 'id': 'Ksys', 'handoff': None}
        self.assertTrue(c.is_quiescent())
        # Delegated task (handoff present) without receipt_sent MUST block quiescence until receipt is sent.
        with c.registry.transaction() as st:
            st['tasks']['Kdel'] = {'id': 'Kdel', 'channel_id': 'C', 'thread_id': 'T', 'title': 'del', 'status': 'done', 'phase': 'terminal', 'assignee_agent_id': 'B', 'eligible': None}
            st['operations']['create:A:r1'] = {'kind': 'create_task', 'id': 'Kdel', 'handoff': {'requester_agent_id': 'A', 'reply_to': 'C'}}
        self.assertFalse(c.is_quiescent())
        with c.registry.transaction() as st:
            st['operations']['create:A:r1']['receipt_sent'] = {'id': 'msg-1'}
        self.assertTrue(c.is_quiescent())

        # _loop waits while not quiescent, then exits cleanly after idle_timeout once quiescent.
        c.prepare_admin = Mock(return_value='')
        c.agents = [{'id': 'A', 'name': 'Alice'}]
        c.poll = Mock(return_value='')
        c._halt_agents = Mock()
        calls = {'n': 0}

        def fake_quiescent(now=None):
            calls['n'] += 1
            if calls['n'] >= 2:
                c._last_activity_at = time.monotonic() - 5.0
                return True
            return False

        c.is_quiescent = fake_quiescent
        out = io.StringIO()
        t_start = time.monotonic()
        _loop(c, stdout=out, duration=5.0, idle_timeout=0.2, non_interactive=True)
        elapsed = time.monotonic() - t_start
        self.assertLess(elapsed, 2.0)
        self.assertGreaterEqual(calls['n'], 3)
        c._halt_agents.assert_called_once()
        self.assertIn('实验已自然收敛并安全退出', out.getvalue())
        trace_ops = [call.args[0].get('op') for call in c.trace.append.call_args_list if call.args]
        self.assertIn('run_converged', trace_ops)

    def test_tools_cli_file_and_stdin_and_broken_pipe(self):
        import io
        from maslab.runtime import tools as rt_tools

        msg_file = self.root / 'msg.txt'
        msg_file.write_text('line1 $HOME `cmd`\nline2', encoding='utf-8')
        sent_payloads = []
        def fake_req(sock, payload):
            sent_payloads.append(payload)
            return {'ok': True, 'result': {}}
        with patch.object(rt_tools, 'request', side_effect=fake_req):
            rc1 = rt_tools.main(['/tmp/s.sock', 'send', 'C', '--message-file', str(msg_file), '--request-id', 'r1'])
            with patch('sys.stdin', io.StringIO('from stdin\nline2')):
                rc2 = rt_tools.main(['/tmp/s.sock', 'create', 'C', '--title', 'T', '--instruction-file', '-', '--request-id', 'r2'])
        self.assertEqual((rc1, rc2), (0, 0))
        self.assertEqual(sent_payloads[0]['body'], 'line1 $HOME `cmd`\nline2')
        self.assertEqual(sent_payloads[1]['instruction'], 'from stdin\nline2')

        # Handler.handle swallows BrokenPipeError cleanly.
        handler = object.__new__(rt_tools.Handler)
        handler.connection = Mock()
        handler.server = SimpleNamespace(identify=lambda uid: 'A', dispatch=lambda aid, req: {'ok': True})
        handler.rfile = io.BytesIO(b'{"action":"channels"}\n')
        handler.wfile = Mock()
        handler.wfile.write.side_effect = BrokenPipeError()
        with patch.object(rt_tools, 'peer_uid', return_value=1500):
            handler.handle()  # Must not raise.

    def test_runtime_config_controls_max_held_rereviews_and_context_budget(self):
        from maslab.protocol.policy import ContextPolicy
        from maslab.app.runtime_config import RuntimeConfig

        c = self.communication_controller()
        c.runtime = RuntimeConfig(context_max_bytes=50, max_held_rereviews=1)
        c.policy = ContextPolicy(max_bytes=c.runtime.context_max_bytes)

        self.client.rows['T'] = [{'id': 'big', 'seq': 4, 'content': 'x' * 51, 'senderId': 'human'}]
        with self.assertRaisesRegex(ValueError, '超过上下文预算'):
            c.reply_once('A', self.client.get_channel('T'))
        self.assertEqual(self.store.progress('A', 'T'), {})

        def hold_send(*args, **kwargs):
            raise RaftError('消息被 Raft 暂缓', status=200, code='send_held')

        self.client.send_as_agent = hold_send
        c.harness.turn.return_value = HarnessResult('```raft-send\nRETRY\n```', 'raw', session_id='SC')
        for expected_count in (1, 2):
            self.client.rows['C'].append({'id': f'm-{expected_count}', 'seq': 1 + expected_count, 'content': 'update', 'senderId': 'B'})
            with self.assertRaises(RaftError):
                c.reply_once('A', self.client.get_channel('C'))
            pending = self.store.progress('A', 'C')['pending']
            self.assertEqual(pending['held_count'], expected_count)
            self.assertEqual(pending['held_needs_review'], expected_count <= 1)

    def test_custom_task_machine_four_state_review_flow_and_task_schema_tool(self):
        from maslab.protocol.task_machine import validate_task_machine

        machine = validate_task_machine(
            {
                'max_claims_per_turn': 1,
                'initial': 'open',
                'states': {
                    'open': {'phase': 'unassigned', 'requires_assignee': False},
                    'claimed': {'phase': 'active', 'requires_assignee': True},
                    'in_review': {'phase': 'active', 'requires_assignee': True},
                    'done': {'phase': 'terminal', 'requires_assignee': False},
                },
                'transitions': {
                    'claim': {
                        'from': ['open'], 'to': 'claimed', 'by': ['eligible'],
                        'assignee': 'set_caller', 'wake': ['assignee'], 'counts_as_claim': True,
                    },
                    'release': {
                        'from': ['claimed'], 'to': 'open', 'by': ['assignee'],
                        'assignee': 'clear', 'wake': ['board'], 'counts_as_claim': False,
                    },
                    'submit_review': {
                        'from': ['claimed'], 'to': 'in_review', 'by': ['assignee'],
                        'assignee': 'keep', 'wake': ['group:super'], 'counts_as_claim': False,
                    },
                    'approve': {
                        'from': ['in_review'], 'to': 'done', 'by': ['group:super'],
                        'assignee': 'clear', 'wake': [], 'counts_as_claim': False,
                        'guard': {'type': 'world', 'op': 'can_approve', 'params': {'min': 1}},
                    },
                    'reopen': {
                        'from': ['in_review'], 'to': 'open', 'by': ['group:super'],
                        'assignee': 'clear', 'wake': ['board'], 'counts_as_claim': False,
                    },
                },
            },
            groups={'super'},
            agent_names={'A', 'B', 'X'},
            has_world=True,
        )
        with self.store.transaction() as st:
            st['groups']['Gsup'] = {'name': 'super'}
            st['agents']['B']['groups'] = ['Gsup']
            st['config']['task_machine'] = machine
            st['config']['world'] = {'handler': 'world/handler.py', 'expose_to_agents': True}

        threads = self._enable_multi_task_raft()
        c = self.controller()

        schema_a = c.tool_dispatch('A', {'action': 'task-schema'})
        schema_b = c.tool_dispatch('B', {'action': 'task-schema'})
        self.assertEqual(set(schema_a['states']), {'open', 'claimed', 'in_review', 'done'})
        self.assertTrue(schema_a['transitions']['approve']['has_guard'])
        self.assertEqual(schema_a['actor']['groups'], [])
        self.assertEqual(schema_b['actor']['groups'], ['super'])

        t1 = c.tasks.create('C', 'review-1', 'draft', request_id='rv-1')
        claimed = c.tool_dispatch('A', {'action': 'transition', 'task': t1['id'], 'transition': 'claim'})
        self.assertEqual((claimed['status'], claimed['phase'], claimed['assignee_agent_id']), ('claimed', 'active', 'A'))

        reviewed = c.tool_dispatch('A', {'action': 'transition', 'task': t1['id'], 'transition': 'submit_review', 'note': 'pls check'})
        self.assertEqual((reviewed['status'], reviewed['phase'], reviewed['assignee_agent_id']), ('in_review', 'active', 'A'))
        self.assertTrue(self.store.progress('B', t1['thread_id'])['wake'])

        with self.assertRaises(RegistryError):
            c.tool_dispatch('A', {'action': 'transition', 'task': t1['id'], 'transition': 'approve'})

        c.world = SimpleNamespace(check=Mock(return_value=False))
        with self.assertRaises(RegistryError):
            c.tool_dispatch('B', {'action': 'transition', 'task': t1['id'], 'transition': 'approve'})

        c.world = SimpleNamespace(check=Mock(return_value=True))
        approved = c.tool_dispatch('B', {'action': 'transition', 'task': t1['id'], 'transition': 'approve'})
        self.assertEqual((approved['status'], approved['phase'], approved['assignee_agent_id']), ('done', 'terminal', None))
        self.assertFalse(self.store.progress('A', t1['thread_id'])['wake'])
        c.world.check.assert_called_with(
            {'agent_id': None, 'name': 'system', 'role': 'system', 'groups': [], 'group_names': [], 'is_system': True},
            'can_approve',
            {'min': 1},
        )

        # Second task: submit_review -> reopen resets to unassigned open
        t2 = c.tasks.create('C', 'review-2', 'draft 2', request_id='rv-2')
        c.tool_dispatch('A', {'action': 'transition', 'task': t2['id'], 'transition': 'claim'})
        c.tool_dispatch('A', {'action': 'transition', 'task': t2['id'], 'transition': 'submit_review'})
        reopened = c.tool_dispatch('B', {'action': 'transition', 'task': t2['id'], 'transition': 'reopen'})
        self.assertEqual((reopened['status'], reopened['phase'], reopened['assignee_agent_id']), ('open', 'unassigned', None))
        self.assertEqual(len(threads), 2)

    def test_eligible_selector_scopes_task_visibility_and_claim(self):
        self._enable_multi_task_raft()
        c = self.controller()
        created = c.tool_dispatch('A', {
            'action': 'create', 'channel': 'C', 'title': 'Targeted', 'instruction': 'Only B can claim',
            'request_id': 'el-1', 'eligible': ['agent:B'],
        })
        self.assertEqual(created['eligible'], ['agent:B'])
        ch_c = {'id': 'C', 'type': 'channel'}
        state = self.store.read()
        self.assertFalse(c._eligible('A', ch_c, state))
        self.assertTrue(c._eligible('B', ch_c, state))
        self.assertEqual(c.tool_dispatch('A', {'action': 'list', 'channel': 'C'})[0]['eligible'], ['agent:B'])
        self.assertEqual([t['id'] for t in c.tool_dispatch('B', {'action': 'list', 'channel': 'C'})], [created['id']])
        with self.assertRaises(RegistryError):
            c.tool_dispatch('A', {'action': 'transition', 'task': created['id'], 'transition': 'claim'})
        claimed = c.tool_dispatch('B', {'action': 'transition', 'task': created['id'], 'transition': 'claim'})
        self.assertEqual(claimed['assignee_agent_id'], 'B')

    def test_max_claims_per_turn_configurable_and_unlimited(self):
        from maslab.protocol.task_machine import validate_task_machine

        self._enable_multi_task_raft()
        c = self.controller()
        ch_c = {'id': 'C', 'type': 'channel'}
        t1 = c.tasks.create('C', 't1', 'i1', request_id='mc-1')
        t2 = c.tasks.create('C', 't2', 'i2', request_id='mc-2')
        t3 = c.tasks.create('C', 't3', 'i3', request_id='mc-3')

        with self.store.transaction() as st:
            st['config']['task_machine'] = validate_task_machine({'max_claims_per_turn': 2}, groups=set(), agent_names={'A', 'B', 'X'})

        def two_claim_turn(*args, **kwargs):
            self.assertEqual(c.tool_dispatch('A', {'action': 'transition', 'task': t1['id'], 'transition': 'claim'})['status'], 'claimed')
            self.assertEqual(c.tool_dispatch('A', {'action': 'transition', 'task': t2['id'], 'transition': 'claim'})['status'], 'claimed')
            with self.assertRaises(RegistryError):
                c.tool_dispatch('A', {'action': 'transition', 'task': t3['id'], 'transition': 'claim'})
            return HarnessResult('NO_REPLY', 'raw', session_id='SC-2')

        c.harness.turn.side_effect = two_claim_turn
        c.reply_once('A', ch_c)
        self.assertIsNone(self.store.read()['tasks'][t3['id']]['assignee_agent_id'])

        # Reset t1/t2 and set max_claims_per_turn=None (unlimited)
        for tid in (t1['id'], t2['id']):
            c.tasks.transition(tid, 'A', 'release')
        with self.store.transaction() as st:
            st['config']['task_machine'] = validate_task_machine({'max_claims_per_turn': None}, groups=set(), agent_names={'A', 'B', 'X'})

        def unlimited_claim_turn(*args, **kwargs):
            for tid in (t1['id'], t2['id'], t3['id']):
                self.assertEqual(c.tool_dispatch('A', {'action': 'transition', 'task': tid, 'transition': 'claim'})['status'], 'claimed')
            return HarnessResult('NO_REPLY', 'raw', session_id='SC-unlim')

        c.harness.turn.side_effect = unlimited_claim_turn
        c.reply_once('A', ch_c)
        state = self.store.read()['tasks']
        self.assertTrue(all(state[tid]['assignee_agent_id'] == 'A' for tid in (t1['id'], t2['id'], t3['id'])))

    def test_channel_wake_mode_controls_unread_eligibility(self):
        c = self.controller()
        with self.store.transaction() as st:
            st['channels']['C_all'] = {'name': 'allch', 'raft_name': 'allch', 'groups': [], 'agents': ['A', 'B'], 'wake_mode': 'all'}
            st['channels']['C_mention'] = {'name': 'mentch', 'raft_name': 'mentch', 'groups': [], 'agents': ['A', 'B'], 'wake_mode': 'mention_only'}
            st['channels']['C_none'] = {'name': 'nonech', 'raft_name': 'nonech', 'groups': [], 'agents': ['A', 'B'], 'wake_mode': 'none'}
        for cid in ('C_all', 'C_mention', 'C_none'):
            self.client.rows[cid] = [{'id': f'msg-{cid}', 'seq': 1, 'content': '@a please check', 'senderId': 'human'}]
        state = self.store.read()
        self.assertTrue(c._eligible('A', {'id': 'C_all', 'type': 'channel'}, state))
        self.assertTrue(c._eligible('B', {'id': 'C_all', 'type': 'channel'}, state))
        self.assertTrue(c._eligible('A', {'id': 'C_mention', 'type': 'channel'}, state))
        self.assertFalse(c._eligible('B', {'id': 'C_mention', 'type': 'channel'}, state))
        self.assertFalse(c._eligible('A', {'id': 'C_none', 'type': 'channel'}, state))
        self.assertFalse(c._eligible('B', {'id': 'C_none', 'type': 'channel'}, state))

    def test_tools_cli_transition_task_schema_and_eligible_roundtrip(self):
        from maslab.runtime import tools as rt_tools

        sent_payloads = []
        def fake_req(sock, payload):
            sent_payloads.append(payload)
            return {'ok': True, 'result': {}}
        with patch.object(rt_tools, 'request', side_effect=fake_req):
            self.assertEqual(rt_tools.main(['/tmp/s.sock', 'task-schema']), 0)
            self.assertEqual(rt_tools.main(['/tmp/s.sock', 'transition', 'K1', 'submit_review', '--assignee', 'B', '--note', 'ready']), 0)
            self.assertEqual(
                rt_tools.main(['/tmp/s.sock', 'create', 'C', '--title', 'T', '--instruction', 'I', '--eligible', 'group:ops', '--eligible', 'agent:B', '--request-id', 'r-el']),
                0,
            )
        self.assertEqual(sent_payloads[0], {'action': 'task-schema'})
        self.assertEqual(sent_payloads[1], {'action': 'transition', 'task': 'K1', 'transition': 'submit_review', 'assignee': 'B', 'note': 'ready'})
        self.assertEqual(sent_payloads[2]['eligible'], ['group:ops', 'agent:B'])


class GroupLaunchTests(unittest.TestCase):
    def setUp(self):
        import os
        self.uid = os.getuid()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_run_accepts_channel_cwd_but_rejects_groups_and_other_scopes(self):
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
            with self.subTest(name='channels/c'), self.assertRaises(CwdAccepted):
                args.cwd = env / 'channels/c'
                admin.run_dsh(args)
            for name in ('public', 'groups', 'groups/g', 'groups/g/nested', 'agents/a', 'other/o', 'groups/escape'):
                with self.subTest(name=name), self.assertRaises(admin.AdminError):
                    args.cwd = env / name
                    admin.run_dsh(args)

    def test_harness_adds_tmpdir_and_disables_web_and_subagent_plugins(self):
        import argparse
        import os
        import pwd
        import stat
        from maslab.runtime import env_admin as admin
        from maslab.runtime.environment import AgentRun
        from maslab.runtime.harness import DEFAULT_DISABLED_PLUGINS, DshHarness

        run_root = self.root / 'repo' / 'runs' / 'R1'
        for rel in ('maslab', 'docs', 'scenarios', 'runs/R1/public', 'runs/R1/channels/c',
                    'runs/R1/agents/a/tmp', 'runs/R1/agents/a/sessions/t'):
            (self.root / 'repo' / rel).mkdir(parents=True, exist_ok=True)
        for p in (self.root / 'repo', self.root / 'repo/runs', self.root / 'repo/maslab',
                  self.root / 'repo/docs', self.root / 'repo/scenarios'):
            os.chmod(p, 0o755)
        self.addCleanup(lambda: [os.chmod(p, 0o755) for p in (self.root / 'repo/maslab', self.root / 'repo/docs',
                                                             self.root / 'repo/scenarios', self.root / 'repo/runs',
                                                             self.root / 'repo') if p.exists()])

        key_file = self.root / 'key'
        key_file.write_text('sk-test')
        run = AgentRun(
            user='maslaba00000001',
            cwd=run_root / 'channels/c',
            home=run_root / 'agents/a',
            tmpdir=run_root / 'agents/a/tmp',
            dsh_home=run_root / 'agents/a/sessions/t',
            add_dirs=(run_root / 'public',),
            lab_uid=self.uid,
            data_root=run_root,
            env_root=run_root,
        )
        fake_dsh = self.root / 'fake_dsh'
        fake_dsh.write_text('#!/bin/sh\n')
        os.chmod(fake_dsh, 0o755)
        harness = DshHarness(binary=str(fake_dsh))
        harness.set_api_key('A', 'sk-test')
        completed = SimpleNamespace(stdout='{"type":"final","sessionId":"S1","text":"ok"}\n', stderr='', returncode=0)
        with patch('maslab.runtime.harness._run', return_value=completed) as run_mock:
            res = harness.turn('A', 'hello', run.cwd, run=run, key_file=key_file)
        self.assertEqual(res.text, 'ok')
        self.assertEqual(run.add_dirs, (run_root / 'public',))
        launched_cmd = run_mock.call_args.args[0]
        self.assertIn(str(run.tmpdir), launched_cmd)
        self.assertIn(str(run_root / 'public'), launched_cmd)
        self.assertGreaterEqual(
            set(DEFAULT_DISABLED_PLUGINS),
            {'tool-web', 'tool-subagent', 'tool-subagent-fork', 'tool-subagent-control', 'tool-agent-team', 'tool-workflow'},
        )
        for plugin_id in DEFAULT_DISABLED_PLUGINS:
            idx = launched_cmd.index(plugin_id)
            self.assertEqual(launched_cmd[idx - 1], '--disable-plugin')

        # Non-privileged turn writes cordis.patch.yml directly in dsh_home.
        nonpriv_home = self.root / 'nonpriv-dsh'
        with patch('maslab.runtime.harness._run', return_value=completed):
            harness.turn('A', 'hello', run.cwd, dsh_home=nonpriv_home)
        patch_text = (nonpriv_home / 'profiles/headless/cordis.patch.yml').read_text(encoding='utf-8')
        for plugin_id in DEFAULT_DISABLED_PLUGINS:
            self.assertIn(f'- id: {plugin_id}\n  disabled: true', patch_text)

        # env_admin parses --disable-plugin, writes 0600 patch, and hardens repo layout.
        parsed = admin._run_args([
            '--user', 'test', '--cwd', str(run.cwd), '--home', str(run.home),
            '--tmpdir', str(run.tmpdir), '--dsh-home', str(run.dsh_home),
            '--key-file', str(key_file), '--lab-uid', str(self.uid),
            '--path', '/usr/bin', '--data-root', str(run_root), '--env-root', str(run_root),
            '--disable-plugin', 'tool-web', '--disable-plugin', 'tool-subagent',
            '--', str(fake_dsh),
        ])
        self.assertEqual(parsed.disable_plugins, ['tool-web', 'tool-subagent'])
        pw = pwd.getpwuid(self.uid)
        patch_path = admin._write_headless_patch(run.dsh_home, pw, parsed.disable_plugins)
        self.assertEqual(stat.S_IMODE(patch_path.stat().st_mode), 0o600)
        self.assertIn('- id: tool-web\n  disabled: true', patch_path.read_text(encoding='utf-8'))
        with self.assertRaises(admin.AdminError):
            admin._write_headless_patch(run.dsh_home, pw, ['bad plugin!'])

        admin._harden_workspace_layout(run_root, pw)
        self.assertEqual(stat.S_IMODE((self.root / 'repo').stat().st_mode), 0o711)
        self.assertEqual(stat.S_IMODE((self.root / 'repo/runs').stat().st_mode), 0o711)
        for sensitive in ('maslab', 'docs', 'scenarios'):
            self.assertEqual(stat.S_IMODE((self.root / 'repo' / sensitive).stat().st_mode), 0o700)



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
