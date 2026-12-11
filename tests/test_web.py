import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from maslab import web


class WebTests(unittest.TestCase):
    def test_frontend_payload_passes_current_loader(self):
        import shutil
        import subprocess
        from maslab.scenario import load_template
        payload = subprocess.check_output(['node', 'tests/test_frontend_contract.mjs', '--emit'], cwd=web.ROOT)
        manifest = web.prepare_manifest(json.loads(payload))
        with tempfile.TemporaryDirectory() as raw:
            target = Path(raw) / 'scenario'
            shutil.copytree(web.ROOT / 'scenarios/openlibrary_sampled', target)
            (target / 'scenario.json').write_text(json.dumps(manifest))
            config, _, _ = load_template(target)
            self.assertFalse(config['agents'][0]['enabled'])
            self.assertEqual(config['events'][-1]['actions'], [{'type':'agent_wake','agent':config['agents'][0]['name']}])
            self.assertEqual(config['events'][-2]['actions'], [
                {'type':'task_update','task':config['tasks'][0]['ref'],'body':'更新'}])
            self.assertEqual(len(config['tasks']), 2)
            self.assertEqual(config['world']['handler'], 'world/handler.py')

    def test_readiness_uses_current_modules(self):
        with patch('socket.create_connection', side_effect=OSError):
            result = web.readiness()
        self.assertFalse(result['ready'])
        self.assertIn({'name': 'Raft 服务 :13055', 'ok': False}, result['checks'])

    def manifest(self):
        return json.loads((web.ROOT / 'scenarios/openlibrary_sampled/scenario.json').read_text())

    def test_database_upload_validation(self):
        import base64
        raw = (web.ROOT / 'scenarios/openlibrary_sampled/world/openlibrary.sqlite').read_bytes()
        upload = {'base64': base64.b64encode(raw).decode()}
        self.assertEqual(web.validate_database(upload), raw)
        self.assertIsNone(web.validate_database(None))
        for bad in ({'base64': '!'}, {'base64': base64.b64encode(b'not sqlite').decode()}):
            with self.assertRaises(ValueError): web.validate_database(bad)
        import sqlite3
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'bad.sqlite'
            with sqlite3.connect(path) as db: db.execute('CREATE TABLE unrelated (id INTEGER)')
            with self.assertRaisesRegex(ValueError, '不兼容'):
                web.validate_database({'base64': base64.b64encode(path.read_bytes()).decode()})

    def test_untrusted_runtime_is_never_used(self):
        original = self.manifest()
        submitted = self.manifest()
        submitted['config']['world']['handler'] = '../../evil.py'
        submitted['config']['task_machine']['states'] = {}
        result = web.prepare_manifest(submitted)
        self.assertEqual(result['config']['world']['handler'], 'world/handler.py')
        self.assertEqual(result['config']['task_machine']['states'], original['config']['task_machine']['states'])

    def test_missing_tasks_and_changed_identity_rejected(self):
        m = self.manifest()
        m['config']['tasks'] = []
        m['config']['events'] = []
        with self.assertRaises(ValueError): web.prepare_manifest(m)
        m = self.manifest()
        m['config']['agents'][0]['name'] = 'SomeoneElse'
        with self.assertRaises(ValueError): web.prepare_manifest(m)

    def test_run_path_traversal_rejected(self):
        with self.assertRaises(ValueError): web.job_path('../state')

    def test_credentials_rejected_before_job_creation(self):
        with self.assertRaises(ValueError): web.create_job(self.manifest(), 'not-a-key', 600)

    def test_crashed_run_and_event_redaction(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            rid = 'web_' + 'a' * 16
            job = root / 'jobs' / rid
            job.mkdir(parents=True)
            (job / 'status.json').write_text(json.dumps({'run_id': rid, 'status': 'running'}))
            trace = root / 'runs' / rid / 'trace'
            trace.mkdir(parents=True)
            (trace / 'controller.events.jsonl').write_text(json.dumps({'event_id':'e1','type':'test','data':{'api_key':'sk-fakecredential123'}})+'\n{')
            with patch.object(web, 'ROOT', root), patch.object(web, 'JOBS', root / 'jobs'):
                result = web.snapshot(rid)
            self.assertEqual(result['status'], 'failed')
            self.assertNotIn('sk-fakecredential123', json.dumps(result))
            self.assertEqual(len(result['events']), 1)

    def test_v3_document_and_workspace_downloads(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            rid = 'web_' + 'c' * 16
            job = root / 'jobs' / rid
            job.mkdir(parents=True)
            (job / 'status.json').write_text('{}')
            world = root / 'runs' / rid / 'world'
            blob = world / 'artifacts' / 'reports' / 'result.csv' / 'r1'
            blob.parent.mkdir(parents=True)
            blob.write_bytes(b'1,2')
            with sqlite3.connect(world / '.documents.sqlite') as db:
                db.execute('CREATE TABLE documents(doc_id, updated_by, content)')
                db.executemany('INSERT INTO documents VALUES (?, ?, ?)', [
                    ('initial', 'system', 'seed'), ('report', 'Contributor', 'done')])
            with sqlite3.connect(world / '.workspaces.sqlite') as db:
                db.execute('CREATE TABLE artifacts(workspace_id, artifact_id, rel_blob_path)')
                db.execute('INSERT INTO artifacts VALUES (?, ?, ?)',
                           ('reports', 'result.csv', blob.relative_to(world).as_posix()))
            with patch.object(web, 'ROOT', root), patch.object(web, 'JOBS', root / 'jobs'):
                self.assertEqual(web.read_artifact(rid, 'documents/report'), b'done')
                self.assertEqual(web.read_artifact(rid, 'world/artifacts/reports/result.csv/r1'), b'1,2')
                with self.assertRaises(FileNotFoundError):
                    web.read_artifact(rid, 'documents/initial')

    def test_artifact_listing_excludes_symlink(self):
        with tempfile.TemporaryDirectory() as raw:
            root=Path(raw).resolve(); rid='web_'+'b'*16
            job=root/'jobs'/rid; job.mkdir(parents=True)
            (job/'status.json').write_text('{}')
            output=root/'runs'/rid/'channels/c/output'; output.mkdir(parents=True)
            (output/'report.md').write_text('done')
            (output/'leak').symlink_to('/etc/passwd')
            with patch.object(web,'ROOT',root),patch.object(web,'JOBS',root/'jobs'):
                self.assertEqual([x['name'] for x in web.artifacts(rid)['files']],['channels/c/output/report.md'])

if __name__ == '__main__': unittest.main()

class WorkerTests(unittest.TestCase):
    def run_worker(self, phase, loop_error=None):
        import io
        from unittest.mock import MagicMock
        from maslab.web_worker import main
        with tempfile.TemporaryDirectory() as raw:
            job=Path(raw)/('web_'+'c'*16);job.mkdir()
            session=MagicMock()
            session.prepare_admin.return_value=None
            session.registry.read.return_value={'agents':{'a1':{'name':'ImportOp'}},'tasks':{'t1':{'phase':phase}}}
            session.api_keys={}
            payload={'job':str(job),'api_key':'sk-test-only-not-real','duration':60}
            with patch('sys.stdin',io.StringIO(json.dumps(payload)+'\n')),patch('signal.signal'),patch('maslab.engine.repl.connect'),patch('maslab.engine.controller.RunController',return_value=session),patch('maslab.scenario.initialize'),patch('maslab.engine.repl._loop',side_effect=loop_error):
                main()
            status=json.loads((job/'status.json').read_text())
            self.assertNotIn(payload['api_key'],(job/'status.json').read_text())
            session.bind_key.assert_not_called()
            session._halt_agents.assert_called()
            return status

    def test_incomplete_is_not_reported_as_success(self):
        self.assertEqual(self.run_worker('active')['status'],'incomplete')

    def test_terminal_tasks_complete(self):
        self.assertEqual(self.run_worker('terminal')['status'],'completed')

    def test_cancellation_cleans_up(self):
        self.assertEqual(self.run_worker('active',KeyboardInterrupt())['status'],'cancelled')

    def test_provider_exception_does_not_expose_key(self):
        result=self.run_worker('active',RuntimeError('provider rejected sk-test-only-not-real'))
        self.assertEqual(result['status'],'failed')
        self.assertNotIn('sk-test',json.dumps(result))

class RuntimeSelectionTests(unittest.TestCase):
    def test_allowed_combinations_and_model_defaults(self):
        from maslab.runtime import catalog
        from maslab.runtime.router import RuntimeRouter
        for provider, key_env in [('deepseek','DEEPSEEK_API_KEY'),('moonshotai-cn','MOONSHOT_API_KEY'),('google','GEMINI_API_KEY'),('openai','OPENAI_API_KEY')]:
            config = catalog.bindings({'harness':'pi','provider':provider})
            router = RuntimeRouter(config)
            self.assertEqual(router.spec('a')['key_env'],key_env)
            self.assertFalse(router.ready('a',{}))
            self.assertTrue(router.ready('a',{'a':'browser-key'}))
            self.assertNotIn('credential_env',router.spec('a'))
        self.assertEqual(catalog.bindings({'harness':'dsh'})['default'],{'kind':'dsh'})
        for invalid in ({'harness':'command'}, {'harness':'pi','command':['evil']},
                        {'harness':'dsh','provider':'google'}, {'harness':'dsh','model':'other'},
                        {'harness':'pi','provider':'unknown'}, {'harness':'pi','provider':'moonshotai-cn','model':'gpt-4.1'}, {'harness':'pi','model':'typo'}, {'harness':'pi','model':'--api-key=secret'}):
            with self.assertRaises(ValueError): catalog.bindings(invalid)

    def test_every_dropdown_model_can_be_submitted(self):
        from maslab.runtime import catalog
        choices=catalog.options()['providers']
        self.assertEqual(len(choices),4)
        for provider,item in choices.items():
            self.assertIn(item['model'],item['models'])
            for model in item['models']:
                selected=catalog.selection({'harness':'pi','provider':provider,'model':model})
                self.assertEqual(catalog.bindings(selected)['default']['model'],model)

    def test_provider_keys_are_not_all_deepseek_keys(self):
        from maslab.runtime.catalog import normalize_key
        self.assertEqual(normalize_key('AIza-test-not-a-real-key','google'),'AIza-test-not-a-real-key')
        for value in ('', 'short', 'long key with spaces', 'a'*5000, None):
            with self.assertRaises(ValueError): normalize_key(value,'google')
        with self.assertRaises(ValueError): normalize_key('AIza-test-not-a-real-key','deepseek')

    def test_health_checks_selected_harness_and_operator_lock(self):
        with patch.object(web,'RUNTIME_CONFIG',None),patch('socket.create_connection',side_effect=OSError),patch('shutil.which',return_value='/mock/bin'):
            result=web.readiness({'harness':'pi'})
        names=[c['name'] for c in result['checks']]
        self.assertNotIn('dsh',names)
        self.assertNotIn('zstd',names)
        self.assertTrue(any('pi' in name for name in names))
        self.assertFalse(any('模型凭据' in name for name in names))
        self.assertFalse(result['runtime_locked'])
        with patch.object(web,'RUNTIME_CONFIG',{'default':{'kind':'dsh'},'agents':{}}):
            with self.assertRaises(ValueError): web.runtime_config({'harness':'pi'})

    def test_browser_pi_key_only_enters_worker_stdin(self):
        import io
        from unittest.mock import MagicMock
        manifest=json.loads((web.ROOT/'scenarios/openlibrary_sampled/scenario.json').read_text())
        key='AIza-test-only-not-real'
        stream=io.StringIO()
        process=MagicMock();process.stdin=stream
        # Preserve the stream for assertions after the producer closes it.
        stream.close=lambda:None
        with tempfile.TemporaryDirectory() as folder,patch.object(web,'JOBS',Path(folder)),patch.object(web,'PROCESSES',{}),patch.object(web,'RUNTIME_CONFIG',None),patch('maslab.scenario.load_template'),patch('subprocess.Popen',return_value=process) as launch:
            result=web.create_job(manifest,key,60,runtime={'harness':'pi','provider':'google'})
            payload=json.loads(stream.getvalue())
            job=Path(folder)/result['run_id']
            config=json.loads((job/'runtimes.json').read_text())
            self.assertEqual(config['default']['provider'],'google')
            self.assertNotIn(key,str(launch.call_args))
            for path in (job/'runtimes.json',job/'model.json',job/'status.json'):
                self.assertNotIn(key,path.read_text())
            self.assertEqual(payload['api_key'],key)
            self.assertEqual(payload['model']['model'],'gemini-2.5-flash')

    def test_worker_injects_browser_key_into_pi_without_saving(self):
        import io
        from unittest.mock import MagicMock
        from maslab.runtime.router import RuntimeRouter
        from maslab.runtime.catalog import bindings
        from maslab.web_worker import main
        key='AIza-test-only-not-real'
        chosen={'harness':'pi','provider':'google'}
        router=RuntimeRouter(bindings(chosen))
        with tempfile.TemporaryDirectory() as folder:
            job=Path(folder)/('web_'+'d'*16);job.mkdir()
            session=MagicMock();session.prepare_admin.return_value=None
            session.registry.read.return_value={'agents':{'agent1':{'name':'Maintainer'}},'tasks':{'t':{'phase':'terminal'}}}
            session.api_keys={};session.harness=router
            payload={'job':str(job),'api_key':key,'model':chosen,'runtimes':'unused','duration':60}
            def run_loop(*args,**kwargs):
                self.assertEqual(session.api_keys['agent1'],key)
                self.assertEqual(router.adapter('agent1').api_keys['agent1'],key)
                self.assertTrue(router.ready('agent1',session.api_keys))
            with patch('sys.stdin',io.StringIO(json.dumps(payload)+'\n')),patch('signal.signal'),patch('maslab.runtime.router.for_run',return_value=router),patch('maslab.engine.repl.connect'),patch('maslab.engine.controller.RunController',return_value=session),patch('maslab.scenario.initialize'),patch('maslab.engine.repl._loop',side_effect=run_loop):
                main()
            self.assertEqual(json.loads((job/'status.json').read_text())['status'],'completed')
            session.bind_key.assert_not_called()
            self.assertNotIn(key,(job/'status.json').read_text())


class WorkspaceCompatibilityTests(unittest.TestCase):
    def test_backend_private_channels_are_not_scenario_channels(self):
        from uuid import uuid4
        from unittest.mock import Mock
        from maslab.runtime.registry import RunRegistry
        from maslab.engine.lifecycle import ensure_server, WorkspaceCompatibilityError
        client = Mock()
        client.list_servers.return_value = []
        client.create_server.side_effect = lambda name, slug: {'id': str(uuid4()), 'slug': slug}
        scoped = client.for_server.return_value
        scoped.list_agents.return_value = []
        scoped.list_channels.return_value = [{'id': 'all', 'name': 'all', 'type': 'channel'},
                                             {'id': 'welcome', 'name': 'any-backend-name', 'type': 'private'}]
        with tempfile.TemporaryDirectory() as raw:
            registry = RunRegistry(Path(raw) / 'run', create=True)
            ensure_server(registry, client, create=True)
            state = registry.read()
            self.assertEqual(state['backend_channels'], {'welcome': {'type': 'private'}})
            self.assertEqual(state['channels'], {})
            scoped.get_server.return_value = {'id': state['server_id'], 'slug': state['server_slug']}
            ensure_server(registry, client)
            scoped.list_channels.return_value.append({'id': 'late', 'name': 'another', 'type': 'private'})
            with self.assertRaises(WorkspaceCompatibilityError): ensure_server(registry, client)
            self.assertEqual(client.create_server.call_count, 1)

    def test_active_agents_and_shared_objects_remain_rejected(self):
        from unittest.mock import Mock
        from maslab.engine.lifecycle import workspace_channels, WorkspaceCompatibilityError
        client = Mock()
        client.list_agents.return_value = [{'id': 'hosted'}]
        with self.assertRaises(WorkspaceCompatibilityError): workspace_channels(client)
        client.list_agents.return_value = []
        for channel in ({'type': 'channel'}, {'type': 'private', 'parentChannelId': 'parent'},
                        {'type': 'private', 'allowGuestAgents': True}, {}):
            client.list_channels.return_value = [dict(id='extra', name='onboarding-owner', **channel)]
            with self.assertRaises(WorkspaceCompatibilityError): workspace_channels(client)

    def test_open_port_does_not_imply_working_backend(self):
        from unittest.mock import MagicMock
        with patch('socket.create_connection', return_value=MagicMock()), patch('maslab.engine.repl.connect', side_effect=RuntimeError):
            result = web.readiness()
        self.assertFalse(result['ready'])
        self.assertIn({'name': 'Raft 登录与空间接口', 'ok': False}, result['checks'])
