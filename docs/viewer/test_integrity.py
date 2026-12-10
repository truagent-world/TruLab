import json
from pathlib import Path
import tempfile
import unittest
from viewer import load, integrity

class IntegrityTests(unittest.TestCase):
    def test_tail_only_salvage_and_unknown_not_failure(self):
        row={'event_id':'a','run_id':'r','type':'run.started','occurred_at':'2026-01-01T00:00:00Z'}
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'events.jsonl';p.write_text(json.dumps(row)+'\n{"event_id":')
            trace=load(p)
            self.assertTrue(trace['integrity']['truncated_final_record'])
            self.assertEqual(trace['integrity']['runs'][0]['status'],'open_or_interrupted_unknown')
            p.write_text(json.dumps(row)+'\n{broken\n'+json.dumps({**row,'event_id':'b'}))
            with self.assertRaises(json.JSONDecodeError):load(p)
            p.write_text('['+json.dumps(row)+',')
            with self.assertRaises(json.JSONDecodeError):load(p)

    def test_transport_and_lifecycle_independent(self):
        base={'run_id':'r','invocation_id':'i'}
        rows=[{**base,'event_id':'1','type':'invocation.started'},
              {**base,'event_id':'2','type':'run.ended'}]
        self.assertEqual(integrity(rows)[0]['status'],'incomplete')
        rows.append({**base,'event_id':'3','type':'invocation.ended'})
        self.assertEqual(integrity(rows)[0]['status'],'closed')
        rows.append({**base,'event_id':'4','type':'harness.stream_ended','data':{'complete':False}})
        self.assertEqual(integrity(rows)[0]['status'],'incomplete')
