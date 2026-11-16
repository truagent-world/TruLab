import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from viewer import load

class RecoveryReceiptTests(unittest.TestCase):
    def test_read_only_supplement(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            events=[
                dict(event_id='s',run_id='r',type='result.saved',agent_id='a',channel_id='c',invocation_id='i',data=dict(result_id='result')),
                dict(event_id='m',run_id='r',type='message.received',agent_id=None,channel_id='c',data=dict(message_id='msg',sender='a',content='PASS'))]
            path=root/'merged.json';path.write_text(json.dumps(dict(events=events)))
            before=path.read_bytes()
            receipt=dict(action='release_saved_review',result_id='result',agent_id='a',thread_id='c',server_message_id='msg',content_sha256=hashlib.sha256(b'PASS').hexdigest())
            other=root/'review-release.json';other.write_text(json.dumps(receipt))
            loaded=load(path)
            self.assertEqual(loaded['events'],events)
            self.assertEqual(len(loaded['recovery_receipts']),1)
            self.assertEqual(path.read_bytes(),before)
            receipt['content_sha256']='wrong';other.write_text(json.dumps(receipt))
            self.assertNotIn('recovery_receipts',load(path))
