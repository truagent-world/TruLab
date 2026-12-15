import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trulab.observability.event_trace import EventTrace
from trulab.observability.export import export_snapshot
from trulab.observability.report import generate_report
from trulab.observability.run_artifacts import inspect_run_bundle
from trulab.observability.runtime_events import observe_runtime_event
from trulab.observability.usage import save_usage, summarize
from trulab.runtime.registry import RunRegistry


def response(eid, **data):
    return dict(event_id=eid, run_id='r', type='message.output', agent_id='a', data=data,
                occurred_at='2026-12-14T01:00:00Z', source='pi', platform_task_id='K1')


class UsageTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / 'runs' / 'Demo'
        RunRegistry(self.root, create=True)
        self.trace = EventTrace(self.root / 'trace/controller.events.jsonl')

    def test_dsh_cache_retry_and_native_duplicate(self):
        data = dict(message={'source': {'provider': 'deepseek-official', 'model': 'deepseek-v4-pro'}},
                    usage=dict(inputTokens=1000, cacheReadTokens=500, outputTokens=100,
                               totalTokens=1600, reasoningTokens=60), attempt_id='one')
        live = dict(response('one', **data), source='dsh', source_seq=1)
        native = dict(live, event_id='dsh:s:1', attempt_id='one',
                      data={k: v for k, v in data.items() if k != 'attempt_id'})
        retry = dict(live, event_id='two', data={**data, 'attempt_id': 'two'},
                     occurred_at='2026-12-14T04:00:00Z')
        usage = summarize([live, native, retry])
        self.assertEqual(usage['records'], 2)
        self.assertEqual(usage['total_tokens'], 3200)
        self.assertEqual(usage['by_task']['K1']['cache_read_tokens'], 1000)
        self.assertEqual(usage['output_tokens'], 200)
        self.assertFalse(usage['partial'])

    def test_pi_and_command_no_echo_double_counting(self):
        meta = {'agent_id': 'a', 'platform_task_id': 'K1'}
        message = {'role': 'assistant', 'model': 'mini', 'provider': 'openai',
                   'usage': {'input': 11, 'output': 2, 'cacheRead': 50, 'cacheWrite': 7,
                             'totalTokens': 70, 'cost': {'total': .0025}}}
        for kind in ['message_update', 'message_end', 'turn_end']:
            observe_runtime_event(self.trace, {'type': kind, 'message': message}, meta, 'x', 'pi')
        for kind in ['usage', 'result']:
            observe_runtime_event(self.trace, {'type': kind, 'model': 'private',
                'usage': {'prompt_tokens': 30, 'completion_tokens': 5, 'cost_usd': .01,
                          'prompt_tokens_details': {'cached_tokens': 20}}}, {'agent_id': 'b'}, 'y', 'command')
        observe_runtime_event(self.trace, {'type': 'result',
            'usage': {'input_tokens': 24, 'output_tokens': 1, 'cost_usd': 0}}, {'agent_id': 'b'}, 'z', 'command')
        self.trace.close()
        export_snapshot(self.root)
        usage = json.loads((self.root / 'usage.json').read_text())
        self.assertEqual(usage['records'], 3)
        self.assertEqual(usage['metered'], 3)
        self.assertEqual(usage['total_tokens'], 130)
        self.assertEqual(usage['by_model']['openai/mini']['cache_write_tokens'], 7)
        self.assertEqual(usage['by_agent']['b']['input_tokens'], 34)
        self.assertEqual(usage['by_task']['unknown']['total_tokens'], 60)
        self.assertNotRegex(json.dumps(usage), r'cost|_usd|currency|pric[ei]|billed')
        self.assertFalse(usage['partial'])
        info = inspect_run_bundle('Demo', runs_root=self.root.parent)
        self.assertEqual(info['usage'], usage)
        self.assertIn('usage.json', [f['name'] for f in info['files']])
        report = generate_report(self.root).read_text()
        self.assertIn('openai/mini', report)
        self.assertIn('Total Tokens', report)
        self.assertNotRegex(report, r'bill|cost|USD|charge|price')
        self.assertEqual(json.loads((self.root / 'usage.json').read_text()), usage)
        resumed = EventTrace(self.trace.path)
        resumed.emit('message.output', source='pi', agent_id='a',
                     data={'usage': {'input': 3, 'output': 2}})
        resumed.close()
        export_snapshot(self.root)
        self.assertEqual(json.loads((self.root / 'usage.json').read_text())['total_tokens'], 135)

    def test_missing_session_does_not_discard_readable_usage(self):
        from unittest.mock import patch
        from trulab.observability.merge import stamp
        for sid in ('available', 'missing'):
            meta = dict(agent_id='a', invocation_id=sid, data={'attempt_id': sid})
            start = self.trace.emit('harness.started', **meta)
            if sid == 'available':
                record = dict(type='assistant/message', seq=1, time=stamp(start['occurred_at']),
                              data={'usage': {'input': 7, 'output': 3}})
            self.trace.emit('harness.ended', session_id=sid, **meta)
        self.trace.close()
        path = self.root / 'sandboxes/a/sessions/available/session.v4.jsonl.zstd'
        with patch('trulab.observability.export._zstd_bin', return_value='zstd'), \
             patch('trulab.observability.export.subprocess.check_output',
                   side_effect=[str(path), json.dumps(record).encode()]):
            output, _ = export_snapshot(self.root)
        usage = json.loads((self.root / 'usage.json').read_text())
        self.assertEqual(output['auto_merge']['state'], 'partial')
        self.assertEqual(usage['missing_attempts'], 1)
        self.assertEqual(usage['total_tokens'], 10)

    def test_only_cancellation_before_launch_excludes_missing_usage(self):
        start = dict(response('start', attempt_id='t'), type='harness.started')
        end = dict(response('end', attempt_id='t', reason='cancelled'), type='harness.ended')
        self.assertEqual(summarize([start, end])['missing_attempts'], 1)
        end['data']['reason'] = 'cancelled_before_start'
        self.assertEqual(summarize([start, end])['missing_attempts'], 0)

    def test_artifacts_are_private_on_create_and_reuse(self):
        from trulab.observability.run_artifacts import _artifacts_dir
        path = _artifacts_dir(self.root)
        self.assertEqual(path.stat().st_mode & 0o777, 0o700)
        path.chmod(0o755)
        self.assertEqual(_artifacts_dir(self.root).stat().st_mode & 0o777, 0o700)

    def test_missing_and_invalid_usage_is_unknown(self):
        events = [response(str(i), usage=u) for i, u in enumerate([
            {}, {'input': True, 'output': 1}, {'input': -1, 'output': 5},
            {'input': 0, 'output': 0},
            {'prompt_tokens': 5, 'completion_tokens': 1, 'prompt_cache_hit_tokens': 6},
            {'inputTokens': 5, 'outputTokens': 2, 'totalTokens': 4}])]
        events.append(dict(response('no', attempt_id='t'), type='harness.started'))
        result = summarize(events)
        self.assertIsNone(result['total_tokens'])
        self.assertEqual(result['missing_attempts'], 1)
        self.assertTrue(result['partial'])
        events.append(response('valid', usage={'input': 1, 'output': 2}))
        result = summarize(events)
        self.assertEqual(result['total_tokens'], 3)
        self.assertEqual(result['metered'], 1)

    def test_mixed_models_keep_separate_token_counts(self):
        events = [response('1', provider='p', model='m', usage={'input': 20, 'cacheRead': 5, 'output': 10}),
                  response('2', provider='p', model='n', usage={'input': 8, 'cacheWrite': 3, 'output': 2}),
                  response('3', provider='q', model='m', usage={'input': 5, 'output': 4})]
        snapshot = save_usage(self.root, events)
        self.assertEqual(snapshot['total_tokens'], 57)
        self.assertEqual(snapshot['by_agent']['a']['total_tokens'], 57)
        self.assertEqual(snapshot['by_model']['p/m']['total_tokens'], 35)
        self.assertEqual(snapshot['by_model']['p/n']['total_tokens'], 13)
        self.assertEqual(snapshot['by_model']['q/m']['total_tokens'], 9)
        self.assertFalse(snapshot['partial'])
        self.assertEqual(snapshot, save_usage(self.root, events))

    def test_offline_controller_only_and_truncated_tail(self):
        self.trace.emit('message.output', source='pi', agent_id='a',
                        data={'usage': {'input': 1, 'output': 2}})
        with self.trace.path.open('ab') as handle:
            handle.write(b'{"type":')
        generate_report(self.root)
        saved = json.loads((self.root / 'usage.json').read_text())
        self.assertEqual(saved['total_tokens'], 3)
        self.assertTrue(saved['partial'])

    def test_incomplete_stream_marks_known_counts_partial(self):
        stream = dict(response('stream', complete=False), type='harness.stream_ended')
        usage = save_usage(self.root, [response('1', usage={'input': 5, 'output': 4}), stream])
        self.assertTrue(usage['partial'])
        self.assertEqual(usage['total_tokens'], 9)
