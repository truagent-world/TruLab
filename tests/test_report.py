import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from maslab.app.registry import RunRegistry, RegistryError
from maslab.app.report import generate_report
from maslab.app.trace import Trace, read_trace


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)/'runs'/'R'
        self.store=RunRegistry(self.root,create=True)

    def test_report_is_offline_and_does_not_take_a_lease_or_expose_pending(self):
        self.store.update_progress('A','T',id='session',seen=2,pending={'body':'SECRET PRIVATE BODY'})
        trace=Trace(self.root/'events.jsonl')
        trace.append({'op':'model_start'})
        trace.append({'op':'delivered','result_id':'one','published':False})
        trace.append({'op':'delivered','result_id':'one','published':False})
        self.store.acquire_controller(); self.addCleanup(self.store.close)
        before=self.store.path.read_bytes()
        with patch.object(RunRegistry,'acquire_controller',side_effect=AssertionError('lease')):
            report=generate_report(self.root).read_text()
        self.assertNotIn('SECRET PRIVATE BODY',report)
        self.assertIn('| 无公开回复结果 | 1 |',report)
        self.assertIn('| 已确认公开发送（按 result_id 去重） | 0 |',report)
        self.assertEqual(self.store.path.read_bytes(),before)
        # A fresh process proves report does not even import the controller.
        code="import sys; from maslab.__main__ import main; sys.argv=['maslab','report','R']; main(); assert 'maslab.app.controller' not in sys.modules"
        import os
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]))
        result=subprocess.run([sys.executable,'-c',code],cwd=self.root.parent.parent,env=env,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_missing_and_corrupt_run_do_not_create_or_repair(self):
        absent=self.root.parent/'absent'
        with self.assertRaises(RegistryError): generate_report(absent)
        self.assertFalse(absent.exists())
        self.store.path.write_text('{broken')
        with self.assertRaises(RegistryError): generate_report(self.root)
        self.assertEqual(self.store.path.read_text(),'{broken')

    def test_old_damaged_and_incomplete_logs_are_explicit_and_read_only(self):
        path=self.root/'events.jsonl'
        for raw, expected in [(b'', '没有完整事件'), (b'{"op":"delivered"}\n','无时间戳'),
                              (b'{"op":"old"}\n{"partial":', '未完成片段'),
                              (b'broken\n{"op":"old"}\n','第 1 行损坏')]:
            path.write_bytes(raw)
            self.assertIn(expected,generate_report(self.root).read_text())
            self.assertEqual(path.read_bytes(),raw)

    def test_recovery_preserves_tail_and_new_records_do_not_join_partial_json(self):
        self.store.acquire_controller(); self.addCleanup(self.store.close)
        path=self.root/'events.jsonl'; path.write_bytes(b'{"op":"old"}\n{"tail":')
        with self.assertRaises(ValueError): Trace(path).append({'op':'new'})
        trace=Trace(path,recover=True); trace.append({'op':'new'})
        records, notes, tail=read_trace(path)
        self.assertEqual([e['op'] for e in records],['old','new'])
        self.assertEqual(next(self.root.glob('events.jsonl.tail-*')).read_bytes(),b'{"tail":')
        self.assertEqual(tail,b'')
        self.assertIn('+00:00',records[-1]['timestamp'])
        path.write_bytes(b'bad\n{"op":"good"}\n')
        with self.assertRaises(ValueError): Trace(path,recover=True)

    def test_report_counts_tool_sends_and_held_results_without_leaking_pending_body(self):
        self.store.update_progress('A', 'T', id='session', seen=2, pending={'body': 'SECRET HELD BODY', 'held': True})
        trace = Trace(self.root / 'events.jsonl')
        trace.append({'op': 'model_start'})
        trace.append({'op': 'delivered', 'result_id': 'r-auto', 'published': True})
        trace.append({'op': 'message_tool_sent', 'result_id': 'r-tool'})
        trace.append({'op': 'message_tool_sent', 'result_id': 'r-tool'})
        trace.append({'op': 'result_held', 'result_id': 'r-held'})
        trace.append({'op': 'tool_send_held', 'result_id': 'r-tool-held'})
        trace.append({'op': 'tool_send_held', 'result_id': 'r-tool-held'})
        trace.append({'op': 'model_failed', 'error_type': 'HarnessStopped'})
        trace.append({'op': 'work_failed', 'error_type': 'HarnessStopped'})
        trace.append({'op': 'task_failed', 'error_type': 'RegistryError'})
        report = generate_report(self.root).read_text()
        self.assertNotIn('SECRET HELD BODY', report)
        self.assertIn('暂缓 (held)', report)
        self.assertIn('| 已处理结果（按 result_id 去重） | 2 |', report)
        self.assertIn('| 已确认公开发送（按 result_id 去重） | 2 |', report)
        self.assertIn('| 其中协作工具发送（按 result_id 去重） | 1 |', report)
        self.assertIn('| 已暂缓结果（send_held，按 result_id 去重） | 2 |', report)
        self.assertIn('| 失败事件 | 1 |', report)
        self.assertIn('| 主动停机中断轮次 | 1 |', report)
