import hashlib
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from maslab.app.event_trace import EventTrace
from maslab.app.trace_resources import resource_manifest, observe_dsh_event
from maslab.runtime.harness import _run, HarnessError, HarnessStopped, DshHarness

class ObservabilityTests(unittest.TestCase):
    def test_ids_and_separate_clocks(self):
        with tempfile.TemporaryDirectory() as d:
            trace = EventTrace(Path(d)/'trace.jsonl', task_id='WH-1',experiment_id='experiment-1')
            observe_dsh_event(trace, {'type':'tool/call','seq':7,'time':1000,'data':{'callId':'c','name':'read'}},
                              {'agent_id':'a','channel_id':'c','invocation_id':'i'},'attempt','s')
            row = json.loads(trace.path.read_text().splitlines()[-1])
            self.assertEqual((row['task_id'],row['experiment_id']),('WH-1','experiment-1'))
            self.assertEqual(row['source_seq'],7)
            self.assertIsNone(row['clock_id'])
            self.assertIsNone(row['monotonic_ns'])
            self.assertEqual(row['observer_clock_id'],trace.clock_id)
            self.assertEqual(row['occurred_at'],'1970-01-01T00:00:01.000+00:00')
            self.assertGreater(row['observed_monotonic_ns'],0)
            observe_dsh_event(trace, {'type':'step/start','data':{}},{},'a')
            self.assertIsNone(json.loads(trace.path.read_text().splitlines()[-1])['occurred_at'])

    def test_versions_limits_and_sensitive_exclusion(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); file=root/'task.txt'; file.write_text('v1')
            (root/'.env').write_text('not for tracing')
            (root/'credentials.json').write_text('not for tracing')
            (root/'alias').symlink_to(file)
            first=resource_manifest([root]); entries=first['entries']
            self.assertEqual(len(entries),1)
            self.assertEqual(entries[0]['version'],'sha256:'+hashlib.sha256(b'v1').hexdigest())
            file.write_text('v2')
            self.assertNotEqual(resource_manifest([root])['entries'][0]['version'], entries[0]['version'])
            self.assertFalse(first['complete'])
            self.assertEqual(resource_manifest([root],max_bytes=1)['entries'][0]['status'],'byte_budget_exceeded')
            self.assertEqual(resource_manifest([root],max_files=0)['entries'],[])

    def test_observation_before_exit_and_stream_integrity(self):
        with tempfile.TemporaryDirectory() as d:
            observed=threading.Event(); records=[]; result=[]
            def sink(raw): records.append(raw); observed.set()
            command=[sys.executable,'-u','-c',"import time; print('{\"type\":\"step/start\",\"seq\":1,\"time\":1000,\"data\":{}}',flush=True); time.sleep(.8)"]
            worker=threading.Thread(target=lambda:result.append(_run(command,None,Path(d),3,event_sink=sink,api_key='test-only')))
            worker.start()
            self.assertTrue(observed.wait(.6),'must observe native event while child still running')
            self.assertTrue(worker.is_alive())
            worker.join(4)
            self.assertEqual(result[0].returncode,0)
            self.assertTrue(records[-1]['data']['complete'])
            records=[]
            _run([sys.executable,'-c',"print('{broken',end='')"],None,Path(d),2,event_sink=records.append,api_key='test-only')
            self.assertFalse(records[-1]['data']['complete'])
            self.assertTrue(records[-1]['data']['partial_final_line'])

    def test_timeout_and_nonzero_exit(self):
        with tempfile.TemporaryDirectory() as d:
            for code,timeout,reason in [('import time; time.sleep(5)',.05,'timeout'),('raise SystemExit(3)',2,'process_exit')]:
                with self.subTest(reason=reason), self.assertRaises(HarnessError) as caught:
                    _run([sys.executable,'-c',code],None,Path(d),timeout,event_sink=lambda e:None,api_key='test-only')
                self.assertEqual(caught.exception.reason,reason)
                self.assertIsNotNone(caught.exception.returncode)

    def test_cancellation_preserves_outcome_and_reaps_child(self):
        with tempfile.TemporaryDirectory() as d:
            harness=DshHarness(); observed=threading.Event(); errors=[]
            def run():
                try:
                    _run([sys.executable,'-u','-c',"import time; print('{}',flush=True); time.sleep(10)"],
                         None,Path(d),5,api_key='test-only',harness=harness,event_sink=lambda e:observed.set())
                except HarnessError as exc:
                    errors.append(exc)
            worker=threading.Thread(target=run)
            worker.start()
            self.assertTrue(observed.wait(2))
            harness.cancel_all()
            worker.join(4)
            self.assertFalse(worker.is_alive())
            self.assertIsInstance(errors[0],HarnessStopped)
            self.assertEqual(errors[0].reason,'cancelled')
            self.assertEqual(harness._procs,[])

    def test_submission_records_raft_error_code_and_status(self):
        from maslab.app.observability import Observer
        from maslab.app.registry import RunRegistry
        from maslab.raft.client import RaftError

        with tempfile.TemporaryDirectory() as d:
            run_dir = Path(d) / 'runs' / 'R'
            store = RunRegistry(run_dir, create=True)
            with store.transaction() as s:
                s['agents']['A'] = {'name': 'A', 'raft_name': 'a', 'role': 'r', 'groups': []}
                s['channels']['C'] = {'name': 'c', 'raft_name': 'c', 'groups': [], 'agents': ['A'], 'members': ['A'], 'wake_mode': 'all'}
            obs = Observer(store, start_worker=False)
            with self.assertRaises(RaftError):
                with obs.submission('A', {'id': 'C'}, {'id': 'res-1'}):
                    raise RaftError('held', status=200, code='send_held')
            events = [json.loads(line) for line in (run_dir / 'trace/controller.events.jsonl').read_text().splitlines() if line.strip()]
            failed = next(e for e in events if e['type'] == 'message.submit_failed')
            self.assertEqual(failed['data']['error_type'], 'RaftError')
            self.assertEqual(failed['data']['error_code'], 'send_held')
            self.assertEqual(failed['data']['http_status'], 200)
