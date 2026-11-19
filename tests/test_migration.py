"""Offline integration: no live Raft, model, sudo or private homes."""
import hashlib
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch
import test_run
from maslab.app.observability import Observer
from maslab.app.policy import ContextPolicy
from maslab.app.scenario import load_scenario
from maslab.analysis.export import export_snapshot
from maslab.analysis.format import load
from maslab.runtime.tools import peer_uid


class MigrationTests(unittest.TestCase):
    def controller(self):
        fixture=test_run.RunTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        controller=fixture.controller();controller.policy=ContextPolicy()
        controller.observer=Observer(controller.registry,start_worker=False)
        controller.observer.trace.register_secret('fake-model-key')
        controller.trace.on_append=controller.observer.legacy
        controller.trace.on_publication=controller.observer.system_publication
        return fixture,controller

    def test_thread_context_receipts_and_auto_merge_adapter(self):
        fixture,c=self.controller()
        c.client.send_as_agent=lambda *a,**k:{'messageId':'reply-1','seq':4}
        c.reply_once('A',c.client.get_channel('T'))
        source=c.registry.directory/'trace/controller.events.jsonl'
        rows=load(source)['events']
        calls=[r for r in rows if r['type']=='harness.started'];self.assertEqual(len(calls),1)
        context=next(r for r in rows if r['type']=='context.prepared')
        self.assertEqual(context['channel_id'],'T')
        self.assertEqual(context['data']['parent_channel_id'],'C')
        self.assertEqual(context['data']['message_slice']['thread_root']['message_id'],'root')
        self.assertTrue(context['data']['message_slice']['included'][0]['content_sha256'])
        sent=next(r for r in rows if r['type']=='message.sent')
        self.assertEqual(sent['data']['receipt']['messageId'],'reply-1')
        self.assertEqual(sent['invocation_id'],context['invocation_id'])
        end=next(r for r in rows if r['type']=='invocation.ended')
        self.assertEqual(end['data']['outcome'],'succeeded')
        start=next(r for r in rows if r['type']=='harness.started')
        from datetime import datetime
        ms=datetime.fromisoformat(start['occurred_at']).timestamp()*1000+.001
        raw={'type':'tool/call','seq':1,'time':ms,'data':{'callId':'x','name':'read','arguments':{'path':'file'}}}
        merged,_=export_snapshot(c.registry.directory,collector=lambda *a,**k:{'S':[raw]})
        self.assertEqual(merged['merge_stats']['native_events'],1)
        self.assertEqual(merged['auto_merge']['state'],'ready')
        self.assertTrue((c.registry.directory/'trace/merged.json').exists())
        self.assertEqual(next(r for r in merged['events'] if r.get('source')=='dsh')['channel_id'],'T')
        self.assertNotIn('fake-model-key',source.read_text())

    def test_partial_native_and_retry_outbox_without_duplicate_publication(self):
        fixture,c=self.controller();c.client.fail_send=True
        from maslab.raft.client import RaftError
        with self.assertRaises(RaftError):c.reply_once('A',c.client.get_channel('T'))
        count=c.harness.turn.call_count
        c.client.fail_send=False
        c.reply_once('A',c.client.get_channel('T'))
        self.assertEqual(c.harness.turn.call_count,count)
        rows=load(c.registry.directory/'trace/controller.events.jsonl')['events']
        sent=[r for r in rows if r['type']=='message.sent'];self.assertEqual(len(sent),1)
        # Same-process deferred delivery retains the exact original invocation.
        self.assertTrue(sent[0]['data']['origin']['invocation_id'])
        merged,_=export_snapshot(c.registry.directory,collector=lambda *a,**k:(_ for _ in ()).throw(PermissionError('private')))
        self.assertEqual(merged['auto_merge']['state'],'partial')
        self.assertTrue(any(r['type']=='harness.started' for r in merged['events']))

    def test_all_scenarios_valid_and_databases_match_manifest(self):
        root=Path(__file__).resolve().parents[1]
        if not all((root/'scenarios'/name/'channels/workroom'/task/'database.sqlite').exists() for name,task in [('administration','ADM_TRAVEL_001'),('ecommerce','EC_SUPPORT_001'),('finance','FIN_PAYMENT_001'),('medical','MED_HANDOVER_001'),('warehouse','WH_DISPATCH_001')]):
            self.skipTest('业务数据库单独分发；补库后运行本项')
        for name in ['administration','ecommerce','finance','medical','warehouse']:
            with self.subTest(scenario=name):
                config,_=load_scenario(root/'scenarios'/name)
                self.assertEqual(len(config['agents']),2)
                self.assertEqual(len(config['tasks']),1)
                business=json.loads((root/'scenarios'/name/'business.json').read_text())
                db=root/'scenarios'/name/'channels/workroom'/business['business_task_id']/'database.sqlite'
                h=hashlib.sha256()
                with db.open('rb') as f:
                    for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
                self.assertEqual(h.hexdigest(),business['database_sha256'])
                self.assertTrue((db.parent/'output').is_dir());self.assertTrue((db.parent/'work').is_dir())

    def test_native_peer_uid_on_this_host(self):
        left,right=socket.socketpair()
        try:self.assertEqual(peer_uid(left),os.getuid())
        finally:left.close();right.close()

    def test_background_auto_export_without_manual_merge(self):
        import threading
        from maslab.analysis.merge_traces import attempts
        fixture=test_run.RunTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        c=fixture.controller();c.policy=ContextPolicy();ready=threading.Event()
        def collect(controller,root,**kw):
            windows=attempts(controller['events'])
            if not windows:return {}
            w=windows[0]
            return {w['session_id']:[{'type':'step/start','seq':1,'time':(w['start_ms']+w['end_ms'])/2,'data':{'step':1}}]}
        def exported(directory,**kwargs):
            result,native=export_snapshot(directory,collector=collect,cached_native=kwargs.get('cached_native'))
            if result['merge_stats']['native_events']==1:ready.set()
            return result,native
        with patch('maslab.app.observability.export_snapshot',side_effect=exported):
            c.observer=Observer(c.registry)
            try:
                c.reply_once('A',c.client.get_channel('T'))
                self.assertTrue(ready.wait(3),'automatic post-invocation export did not happen')
            finally:c.observer.close()
            trace=load(c.registry.directory/'trace/merged.json')
            self.assertTrue(any(e['type']=='run.ended' for e in trace['events']))
            self.assertTrue(any(e.get('source')=='dsh' for e in trace['events']))

    def test_business_database_preflight_fails_before_external_entities(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);(root/'scenario.py').write_text('SCENARIO = {}')
            (root/'business.json').write_text(json.dumps({'business_task_id':'DEMO','database_sha256':'0'*64}))
            from maslab.app.registry import RegistryError
            with self.assertRaisesRegex(RegistryError,'缺少业务数据库'):load_scenario(root)

    def test_warehouse_template_initializes_with_files_and_one_owner_task(self):
        import test_scenario
        from maslab.app.scenario import initialize
        fixture=test_scenario.ScenarioTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        root=Path(__file__).resolve().parents[1]
        if not (root/'scenarios/warehouse/channels/workroom/WH_DISPATCH_001/database.sqlite').exists():
            self.skipTest('仓储数据库单独分发；补库后运行本项')
        initialize(fixture.c,root/'scenarios/warehouse')
        state=fixture.c.registry.read()
        self.assertEqual(len(state['tasks']),1)
        task=next(iter(state['tasks'].values()))
        channel=next(k for k,v in state['channels'].items() if v['name']=='workroom')
        self.assertEqual(task['channel_id'],channel)
        directory=fixture.c.env.paths(channel).channel_dir/'WH_DISPATCH_001'
        self.assertTrue((directory/'database.sqlite').exists())
        self.assertTrue((directory/'output').is_dir())
        self.assertTrue((directory/'work').is_dir())
        self.assertEqual((directory/'output').stat().st_mode&0o070,0o070)
        self.assertEqual({a['name'] for a in state['agents'].values()},{'planner','stock'})
        # Recovery does not reset the shared result, nor create a second Task.
        (directory/'output/result.txt').write_text('keep')
        if not (root/'scenarios/warehouse/channels/workroom/WH_DISPATCH_001/database.sqlite').exists():
            self.skipTest('仓储数据库单独分发；补库后运行本项')
        initialize(fixture.c,root/'scenarios/warehouse')
        self.assertEqual((directory/'output/result.txt').read_text(),'keep')
        self.assertEqual(len(fixture.c.registry.read()['tasks']),1)

    def test_native_cache_survives_permission_failure_and_stays_redacted(self):
        fixture,c=self.controller();c.reply_once('A',c.client.get_channel('T'))
        from maslab.analysis.merge_traces import attempts
        canonical=load(c.registry.directory/'trace/controller.events.jsonl')
        w=attempts(canonical['events'])[0]
        raw={'type':'tool/call','seq':1,'time':(w['start_ms']+w['end_ms'])/2,
             'data':{'callId':'x','name':'read','arguments':{'password':'DO-NOT-PUBLISH'}}}
        first,_=export_snapshot(c.registry.directory,collector=lambda *a,**k:{'S':[raw]})
        second,_=export_snapshot(c.registry.directory,collector=lambda *a,**k:(_ for _ in ()).throw(PermissionError('temporary')))
        self.assertEqual(second['auto_merge']['state'],'partial')
        self.assertEqual(sum(e.get('source')=='dsh' for e in first['events']),sum(e.get('source')=='dsh' for e in second['events']))
        cache=c.registry.directory/'trace/native-sessions.json'
        self.assertNotIn('DO-NOT-PUBLISH',cache.read_text())
        self.assertEqual(cache.stat().st_mode&0o777,0o600)

    def test_system_task_root_is_confirmed_and_deduplicated(self):
        fixture,c=self.controller()
        c.tasks.create('C','title','instruction',request_id='root-publication')
        c.tasks.create('C','title','instruction',request_id='root-publication')
        rows=load(c.registry.directory/'trace/controller.events.jsonl')['events']
        roots=[e for e in rows if e['type']=='message.sent' and e['data'].get('sender_type')=='system']
        self.assertEqual(len(roots),1)
        self.assertEqual(roots[0]['data']['receipt']['id'],'root')
        self.assertEqual(roots[0]['data']['system_kind'],'task_root')

    def test_message_collection_does_not_require_model_replies(self):
        fixture,c=self.controller();target=c.client.get_channel('T')
        mentions = [{'type': 'agent', 'id': 'B', 'name': 'stock-handle'}]
        c.client.rows['T'][-1]['mentions'] = mentions
        c.observer.scan_messages(c.client,[target])
        c.observer.scan_messages(c.client,[target])
        c.client.rows['T'].append({'id':'sys','seq':4,'content':'system change','senderType':'system'})
        c.observer.scan_messages(c.client,[target])
        rows=load(c.registry.directory/'trace/controller.events.jsonl')['events']
        received=[e for e in rows if e['type']=='message.received']
        self.assertEqual(len(received),3)
        self.assertEqual(received[1]['data']['mentions'], mentions)
        self.assertIsNone(received[-1]['data']['mentions'])
        self.assertEqual(received[-1]['data']['sender_type'],'system')
        self.assertEqual(c.harness.turn.call_count,0)
        self.assertEqual(c.observer._message_cursor['T'],4)
