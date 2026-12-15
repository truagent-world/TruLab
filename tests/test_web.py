import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from trulab import web


def _openlibrary_dir():
    path = web._scenarios_root() / 'openlibrary_sampled'
    if not (path / 'scenario.json').is_file():
        raise unittest.SkipTest('External Scenarios repository (openlibrary_sampled) not available')
    return path


def _frontend_builder_dir():
    path = web._frontend_root() / 'builder'
    if not (path / 'custom-code.mjs').is_file():
        raise unittest.SkipTest('External Frontend repository (builder/) not available')
    return path


class WebTests(unittest.TestCase):
    def test_readiness_uses_current_modules(self):
        with patch('socket.create_connection', side_effect=OSError):
            result = web.readiness()
        self.assertFalse(result['ready'])
        self.assertIn({'name': 'Raft service :13051', 'ok': False}, result['checks'])

    def test_preset_bundle_includes_the_openlibrary_handler_summary(self):
        from trulab.scenario.escape_hatch import extract_handler_summary
        openlibrary = _openlibrary_dir()
        bundle = web.preset_bundle()
        summary = bundle['handler_summary']
        self.assertIsNotNone(summary)
        self.assertEqual(summary['class_name'], 'OpenLibraryWorldHandler')
        self.assertEqual(
            [action['name'] for action in summary['actions']],
            [
                'edit_record', 'relink_edition', 'redirect_record', 'delete_record',
                'batch_update', 'ingest_entities', 'ingest_recentchanges',
            ],
        )
        self.assertEqual([query['name'] for query in summary['queries']], ['get_record'])
        self.assertEqual(
            [invariant['id'] for invariant in summary['invariants']],
            ['positive_revisions', 'no_self_redirects'],
        )
        source = (openlibrary / 'world/handler.py').read_text(encoding='utf-8')
        self.assertEqual(summary, extract_handler_summary(source))

    def test_static_javascript_summary_matches_python_handler_summary(self):
        import os
        import subprocess
        from trulab.scenario.escape_hatch import extract_handler_summary
        openlibrary = _openlibrary_dir()
        builder = _frontend_builder_dir()
        source = (openlibrary / 'world/handler.py').read_text(encoding='utf-8')
        env = dict(os.environ)
        env['CUSTOM_CODE_URL'] = (builder / 'custom-code.mjs').as_uri()
        env['HANDLER_PATH'] = str(openlibrary / 'world/handler.py')
        script = (
            "const {extractHandlerSummary} = await import(process.env.CUSTOM_CODE_URL);"
            "import {readFileSync} from 'node:fs';"
            "const source = readFileSync(process.env.HANDLER_PATH, 'utf8');"
            "process.stdout.write(JSON.stringify(extractHandlerSummary(source)));"
        )
        output = subprocess.check_output(['node', '--input-type=module', '-e', script], env=env, text=True)
        self.assertEqual(json.loads(output), extract_handler_summary(source))

    def manifest(self):
        return json.loads((_openlibrary_dir() / 'scenario.json').read_text())

    def test_open_library_current_custom_code_round_trips(self):
        from trulab.scenario.escape_hatch import parse_escape_hatch
        source = _node_current_custom_code()
        self.assertEqual(len(re.findall(r'^OVERRIDES\s*=', source, flags=re.MULTILINE)), 1,
                         'the downloaded file has exactly one OVERRIDES assignment')
        self.assertIn('class OpenLibraryWorldHandler', source)
        self.assertIn('from __future__ import annotations', source)
        parsed = parse_escape_hatch(source)
        self.assertTrue(parsed['has_handler'])
        self.assertEqual(parsed['handler_class'], 'OpenLibraryWorldHandler')
        overrides = parsed['overrides']
        self.assertIn('task_machine', overrides)
        self.assertIn('events', overrides)
        self.assertEqual(len(overrides['events']), 4)
        self.assertEqual(overrides['world']['files']['collections']['incoming_reports']['max_files'], 50)
        self.assertNotIn('briefing', overrides, 'hydrated UI fields are not duplicated in OVERRIDES')
        self.assertNotIn('read_by', json.dumps(overrides['task_machine']))
        summary = parsed['handler_summary']
        self.assertEqual(summary['class_name'], 'OpenLibraryWorldHandler')
        self.assertEqual(len(summary['actions']), 7)
        self.assertEqual(len(summary['queries']), 1)
        self.assertEqual(len(summary['invariants']), 2)

    def test_database_upload_validation(self):
        import base64
        raw = (_openlibrary_dir() / 'world/openlibrary.sqlite').read_bytes()
        upload = {'base64': base64.b64encode(raw).decode()}
        self.assertEqual(web.validate_database(upload), raw)
        self.assertIsNone(web.validate_database(None))
        for bad in ({'base64': '!'}, {'base64': base64.b64encode(b'not sqlite').decode()}):
            with self.assertRaises(ValueError): web.validate_database(bad)
        import sqlite3
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'bad.sqlite'
            with sqlite3.connect(path) as db: db.execute('CREATE TABLE unrelated (id INTEGER)')
            with self.assertRaisesRegex(ValueError, 'incompatible'):
                web.validate_database({'base64': base64.b64encode(path.read_bytes()).decode()})

    def test_untrusted_runtime_is_never_used(self):
        original = self.manifest()
        submitted = self.manifest()
        submitted['config']['world']['handler'] = '../../evil.py'
        submitted['config']['task_machine']['states'] = {}
        result = web.prepare_manifest(submitted)
        self.assertEqual(result['config']['world']['handler'], 'world/handler.py')
        self.assertEqual(result['config']['task_machine']['states'], original['config']['task_machine']['states'])

    def test_browser_may_only_add_the_exact_deliveries_collection(self):
        submitted = self.manifest()
        submitted['config']['world']['files']['collections']['deliveries'] = {
            'prefix': 'deliveries/', 'read_by': ['*'], 'create_by': ['*'], 'write_by': ['*'],
            'concurrency': {'mode': 'none'}}
        result = web.prepare_manifest(submitted)
        self.assertEqual(result['config']['world']['files']['collections']['deliveries'], web.DELIVERIES_POLICY)
        unsafe = self.manifest()
        unsafe['config']['world']['files']['collections']['deliveries'] = {
            **web.DELIVERIES_POLICY, 'owner_policy': {'write_scope': 'owner_only'}}
        with self.assertRaises(ValueError): web.prepare_manifest(unsafe)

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

    def test_v3_file_downloads(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            rid = 'web_' + 'c' * 16
            job = root / 'jobs' / rid
            job.mkdir(parents=True)
            (job / 'status.json').write_text('{}')
            world = root / 'runs' / rid / 'world'
            blob = world / 'blobs' / ('a' * 64)
            blob.parent.mkdir(parents=True)
            blob.write_bytes(b'1,2')
            with sqlite3.connect(world / '.files.sqlite') as db:
                db.execute(
                    'CREATE TABLE files(file_id, updated_by, content, rel_blob_path, format)')
                db.executemany('INSERT INTO files VALUES (?, ?, ?, ?, ?)', [
                    ('initial', 'system', 'seed', None, 'text'),
                    ('report', 'Contributor', 'done', None, 'markdown'),
                    ('reports/result.csv', 'Contributor', '', 'blobs/' + 'a' * 64, 'binary'),
                ])
            with patch.object(web, 'ROOT', root), patch.object(web, 'JOBS', root / 'jobs'):
                self.assertEqual(web.read_artifact(rid, 'files/report'), b'done')
                self.assertEqual(web.read_artifact(rid, 'files/reports/result.csv'), b'1,2')
                with self.assertRaises(FileNotFoundError):
                    web.read_artifact(rid, 'files/initial')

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
    def run_with_clock(self, phase, quiescent):
        """Run the Web worker through the CLI loop without waiting 60 real seconds."""
        import io
        from threading import Event
        from trulab.engine.repl import _loop
        now = 100.0

        def wait(timeout):
            nonlocal now
            now += timeout
            return False

        def run(session, **kwargs):
            session.agents = []
            session._last_activity_at = 0
            session.is_quiescent.side_effect = quiescent
            stop = Event()
            with patch('trulab.engine.repl.threading.Thread'), \
                 patch('trulab.engine.repl.threading.Event', return_value=stop), \
                 patch.object(stop, 'wait', side_effect=wait), \
                 patch('trulab.engine.repl.time.monotonic', side_effect=lambda: now):
                reason = _loop(session, stdout=io.StringIO(), **kwargs)
            session._halt_agents.assert_called_once_with(reason)
            return reason

        result = self.run_worker(phase, run)
        return result, now - 100

    def test_web_uses_continuous_idle_window_even_after_all_tasks_finish(self):
        # Activity at 15s resets the idle window. The next quiet sample is at 16s.
        result, elapsed = self.run_with_clock('terminal', lambda now: now != 115)
        self.assertEqual(elapsed, 46)
        self.assertEqual(result['exit_reason'], 'converged')
        self.assertEqual(result['status'], 'completed')

    def test_web_activity_can_reach_time_limit_at_full_progress(self):
        result, elapsed = self.run_with_clock('terminal', lambda now: False)
        self.assertEqual(elapsed, 60)
        self.assertEqual(result['exit_reason'], 'duration_limit')
        self.assertEqual(result['selected_tasks'], {'done': 1, 'total': 1})

    def test_web_can_converge_with_unfinished_tasks(self):
        result, elapsed = self.run_with_clock('active', lambda now: True)
        self.assertEqual(elapsed, 31)
        self.assertEqual(result['exit_reason'], 'converged')
        self.assertEqual(result['status'], 'incomplete')

    def run_worker(self, phase, loop_error=None):
        import io
        from unittest.mock import MagicMock
        from trulab.web_worker import main
        with tempfile.TemporaryDirectory() as raw:
            job=Path(raw)/('web_'+'c'*16);job.mkdir()
            session=MagicMock()
            session.prepare_admin.return_value=None
            session.registry.read.return_value={'agents':{'a1':{'name':'ImportOp'}},'tasks':{'t1':{'phase':phase}}}
            session.api_keys={}
            payload={'job':str(job),'api_key':'sk-test-only-not-real','duration':60}
            with patch('sys.stdin',io.StringIO(json.dumps(payload)+'\n')),patch('signal.signal'),patch('trulab.engine.repl.connect'),patch('trulab.engine.controller.RunController',return_value=session),patch('trulab.scenario.initialize'),patch('trulab.engine.repl._loop',side_effect=loop_error,return_value='converged'):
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
        stopped = self.run_worker('active', lambda *args, **kwargs: 'manual_stop')
        self.assertEqual(stopped['status'], 'cancelled')
        self.assertEqual(stopped['exit_reason'], 'manual_stop')

    def test_stop_stays_cancelled_when_loop_consumes_interrupt(self):
        import signal
        def interrupted(*args, **kwargs):
            # The headless REPL handles KeyboardInterrupt and returns normally.
            try:
                signal.signal.call_args.args[1](signal.SIGTERM, None)
            except KeyboardInterrupt:
                pass
        self.assertEqual(self.run_worker('active', interrupted)['status'], 'cancelled')

    def test_provider_exception_does_not_expose_key(self):
        result=self.run_worker('active',RuntimeError('provider rejected sk-test-only-not-real'))
        self.assertEqual(result['status'],'failed')
        self.assertNotIn('sk-test',json.dumps(result))

class RuntimeSelectionTests(unittest.TestCase):
    def test_allowed_combinations_and_model_defaults(self):
        from trulab.runtime import catalog
        from trulab.runtime.router import RuntimeRouter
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

    def test_dsh_choices_reach_the_headless_profile(self):
        from trulab.runtime import catalog
        from trulab.runtime.router import RuntimeRouter
        from trulab.runtime.harness import render_cordis_patch
        choices = next(h for h in catalog.options()['harnesses'] if h['id'] == 'dsh')
        for model in choices['models']:
            router = RuntimeRouter(catalog.bindings({'harness': 'dsh', 'model': model}))
            adapter = router.adapter('a')
            config = render_cordis_patch(['example'], adapter.default_model)
            self.assertIn('disabled: true', config)
            self.assertIn('provider: deepseek-official', config)
            self.assertIn('model: ' + model, config)
        with self.assertRaises(ValueError):
            render_cordis_patch([], 'bad-model')

    def test_every_dropdown_model_can_be_submitted(self):
        from trulab.runtime import catalog
        choices=catalog.options()['providers']
        self.assertEqual(len(choices),4)
        for provider,item in choices.items():
            self.assertIn(item['model'],item['models'])
            for model in item['models']:
                selected=catalog.selection({'harness':'pi','provider':provider,'model':model})
                self.assertEqual(catalog.bindings(selected)['default']['model'],model)

    def test_provider_keys_are_not_all_deepseek_keys(self):
        from trulab.runtime.catalog import normalize_key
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
        self.assertFalse(any('Model credential' in name for name in names))
        self.assertFalse(result['runtime_locked'])
        with patch.object(web,'RUNTIME_CONFIG',{'default':{'kind':'dsh'},'agents':{}}):
            with self.assertRaises(ValueError): web.runtime_config({'harness':'pi'})

    def test_health_reports_custom_code_capabilities(self):
        with patch.object(web, 'RUNTIME_CONFIG', None), patch.object(web, 'ALLOW_CUSTOM_HANDLER', False), \
                patch('socket.create_connection', side_effect=OSError):
            result = web.readiness()
        self.assertEqual(result['capabilities'], {
            'database_upload': True,
            'custom_scenarios': True,
            'custom_handler': False,
            'custom_code': True,
            'scenario_catalog': True,
            'run_artifacts': True,
        })
        with patch.object(web, 'RUNTIME_CONFIG', None), patch.object(web, 'ALLOW_CUSTOM_HANDLER', True), \
                patch('socket.create_connection', side_effect=OSError):
            self.assertTrue(web.readiness()['capabilities']['custom_handler'])

    def test_browser_pi_key_only_enters_worker_stdin(self):
        import io
        from unittest.mock import MagicMock
        manifest=json.loads((_openlibrary_dir()/'scenario.json').read_text())
        key='AIza-test-only-not-real'
        stream=io.StringIO()
        process=MagicMock();process.stdin=stream
        # Preserve the stream for assertions after the producer closes it.
        stream.close=lambda:None
        with tempfile.TemporaryDirectory() as folder,patch.object(web,'JOBS',Path(folder)),patch.object(web,'PROCESSES',{}),patch.object(web,'RUNTIME_CONFIG',None),patch('trulab.scenario.load_template'),patch('subprocess.Popen',return_value=process) as launch:
            result=web.create_job(manifest,key,60,runtime={'harness':'pi','provider':'google'})
            payload=json.loads(stream.getvalue())
            job=Path(folder)/result['run_id']
            config=json.loads((job/'runtimes.json').read_text())
            self.assertEqual(config['default']['provider'],'google')
            self.assertNotIn(key,str(launch.call_args))
            for path in (job/'runtimes.json',job/'model.json',job/'status.json'):
                self.assertNotIn(key,path.read_text())
            self.assertEqual(payload['api_key'],key)
            self.assertEqual(payload['model']['model'], web.catalog.PROVIDERS['google']['model'])

    def test_worker_injects_browser_key_into_pi_without_saving(self):
        import io
        from unittest.mock import MagicMock
        from trulab.runtime.router import RuntimeRouter
        from trulab.runtime.catalog import bindings
        from trulab.web_worker import main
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
            with patch('sys.stdin',io.StringIO(json.dumps(payload)+'\n')),patch('signal.signal'),patch('trulab.runtime.router.for_run',return_value=router),patch('trulab.engine.repl.connect'),patch('trulab.engine.controller.RunController',return_value=session),patch('trulab.scenario.initialize'),patch('trulab.engine.repl._loop',side_effect=run_loop):
                main()
            self.assertEqual(json.loads((job/'status.json').read_text())['status'],'completed')
            session.bind_key.assert_not_called()
            self.assertNotIn(key,(job/'status.json').read_text())


class WorkspaceCompatibilityTests(unittest.TestCase):
    def test_backend_private_channels_are_not_scenario_channels(self):
        from uuid import uuid4
        from unittest.mock import Mock
        from trulab.runtime.registry import RunRegistry
        from trulab.engine.lifecycle import ensure_server, WorkspaceCompatibilityError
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
        from trulab.engine.lifecycle import workspace_channels, WorkspaceCompatibilityError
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
        with patch('socket.create_connection', return_value=MagicMock()), patch('trulab.engine.repl.connect', side_effect=RuntimeError):
            result = web.readiness()
        self.assertFalse(result['ready'])
        self.assertIn({'name': 'Raft login and space API', 'ok': False}, result['checks'])


def _sqlite_package_bytes():
    import sqlite3
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / 'data.sqlite'
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE items (id INTEGER PRIMARY KEY, title TEXT NOT NULL)')
        return path.read_bytes()


def _zip_base64(entries):
    import base64
    import io
    import zipfile
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for item in entries:
            if isinstance(item, zipfile.ZipInfo):
                archive.writestr(item, 'target')
            else:
                name, data = item
                archive.writestr(name, data)
    return base64.b64encode(buffer.getvalue()).decode()


# Node -> Python end-to-end fixture.  This script runs under
# `node --input-type=module -e` and imports the two real browser modules by
# absolute file URL, so the test exercises the shipped builder code without
# keeping a second copy of it.  stdin carries the Custom Code source and the
# uploaded SQLite bytes; stdout carries the built ZIP as package_zip_base64.
_NODE_PACKAGE_SCRIPT = r'''
import {readFileSync} from 'node:fs';
const {
  allAgents, buildManifest, buildPackageBytes, bytesToBase64, emptyDraft, serialize, validate,
} = await import(process.env.MODEL_MODULE_URL);
const {parseCustomCode, detectCustomCodeConflicts, stripOverridesFromPython} = await import(process.env.CUSTOM_CODE_MODULE_URL);
const {commitCustomCodeMerge} = await import(process.env.BUNDLE_MODULE_URL);

class MemoryFile {
  constructor(name, content) {
    this.name = name;
    this.bytes = typeof content === 'string' ? new TextEncoder().encode(content) : new Uint8Array(content);
    this.size = this.bytes.length;
  }
  async arrayBuffer() {
    return this.bytes.buffer.slice(this.bytes.byteOffset, this.bytes.byteOffset + this.bytes.byteLength);
  }
}

// The custom scenario intentionally types ZERO table names.  The uploaded
// SQLite file plus database.defaults.read_by = ["*"] must be enough for the
// backend to introspect every user table.
function customDraft() {
  const draft = emptyDraft();
  draft.title = 'Courier Dispatch Lab';
  draft.briefing = 'UI briefing: dispatch every parcel before the deadline.';
  draft.worldDescription = 'A shared courier dispatch world with a live catalog.';
  draft.agents = [
    {id: 'a1', name: 'Dispatcher', role: 'Plans routes and owns dispatch.', groups: [], enabled: true, poolCount: 1},
    {id: 'a2', name: 'Courier', role: 'Delivers parcels and files the delivery note.', groups: [], enabled: true, poolCount: 1},
  ];
  draft.channels = [{id: 'c1', name: 'dispatch-desk', wakeMode: 'all', access: allAgents()}];
  draft.defaultChannel = true;
  draft.adhocChannels = 'off';
  draft.tasks = [{
    id: 't1', ref: 'initial-0', title: 'Deliver the courier report',
    instruction: 'Read the catalog, then upload the delivery note.',
    acceptance: 'The report names every parcel.',
    assignment: 'eligible', assigneeId: '', allAgents: true, agentIds: [],
    collectFile: true, deliveryName: 'delivery.md',
  }];
  draft.files = [
    {id: 'public-brief', name: 'brief.md', visibility: 'public', ownerId: 'a1',
      readBy: allAgents(), accessMode: 'readonly', writeBy: {all: false, names: []},
      autoStampActor: false, concurrency: 'none'},
    {id: 'private-notes', name: 'notes.md', visibility: 'private', ownerId: 'a1',
      readBy: {all: false, names: ['Dispatcher']}, accessMode: 'readonly',
      writeBy: {all: false, names: []}, autoStampActor: false, concurrency: 'none'},
  ];
  draft.workspaces = [
    {id: 'shared_ws', mode: 'shared', access: allAgents(), branch: 'main',
      seeds: [{path: 'shared-plan.md'}]},
    {id: 'git_ws', mode: 'git', access: allAgents(), branch: 'release',
      seeds: [{path: 'docs/readme.md'}]},
  ];
  draft.database = {
    present: true,
    defaultsRead: allAgents(),
    concurrency: 'none',
    versionColumn: 'version',
    tables: [],
  };
  return draft;
}

const request = JSON.parse(readFileSync(0, 'utf8'));
const uploads = new Map();
uploads.set('database', new MemoryFile('data.sqlite', Buffer.from(request.database_base64, 'base64')));
const fileContents = new Map([
  ['public-brief', ['brief.md', '# Courier brief\n\nEvery parcel leaves before noon.\n']],
  ['private-notes', ['notes.md', '# Dispatcher notes\n\nPrioritise fragile parcels.\n']],
]);
for (const [key, [name, content]] of fileContents) {
  uploads.set('file:' + key, new MemoryFile(name, content));
}
uploads.set('workspace:shared_ws:shared-plan.md', new MemoryFile('shared-plan.md', '# Shared plan\n'));
uploads.set('workspace:git_ws:docs/readme.md', new MemoryFile('readme.md', '# Courier repo\n'));

const draft = customDraft();
const baseUiConfig = serialize(draft, uploads).config;
let customCode = null;
let conflicts = [];
let cancelUnchanged = null;
if (typeof request.source === 'string') {
  const source = request.source;
  const parsed = parseCustomCode(source);
  // Mirror the browser exactly: detect conflicts without mutating the draft,
  // pretend the user cancelled (draft must be byte-identical), then commit the
  // confirmed merge through the real shared pipeline.
  const before = JSON.stringify(serialize(draft, uploads));
  conflicts = detectCustomCodeConflicts(draft, uploads, parsed, source);
  cancelUnchanged = JSON.stringify(serialize(draft, uploads)) === before;
  commitCustomCodeMerge(draft, {
    reqId: 1, draftRev: 0, fileName: 'scenario_custom_code.py', source, parsed, conflicts,
  }, {uploads});
  customCode = {
    has_handler: parsed.has_handler,
    handler_class: parsed.handler_class,
    override_keys: parsed.override_keys,
    packaged_source_has_overrides: stripOverridesFromPython(String(draft.customCode.source || '')).includes('OVERRIDES'),
  };
  // A post-upload UI edit: the editable control changes after the merge and
  // must win in scenario.json without reviving the file's OVERRIDES.
  if (typeof request.post_upload_briefing === 'string') draft.briefing = request.post_upload_briefing;
}

const errors = validate(draft, uploads);
if (errors.length) {
  process.stderr.write(JSON.stringify({validate_errors: errors}));
  process.exit(2);
}
const uiConfig = serialize(draft, uploads).config;
const manifest = buildManifest(draft, uploads);
const bytes = await buildPackageBytes(draft, uploads);
process.stdout.write(JSON.stringify({
  package_zip_base64: bytesToBase64(bytes),
  custom_code: customCode,
  conflicts: conflicts.map(conflict => conflict.path),
  cancel_unchanged: cancelUnchanged,
  ui_config: {briefing: uiConfig.briefing, adhoc_channels: uiConfig.adhoc_channels},
  base_ui_config: {briefing: baseUiConfig.briefing, adhoc_channels: baseUiConfig.adhoc_channels},
  final_config: manifest.config,
}));
'''


def _node_package(source=None, post_upload_briefing=None):
    """Run the real browser builder modules through Node and return their output."""
    import base64
    import os
    import sqlite3
    import subprocess
    builder = _frontend_builder_dir()
    environment = dict(os.environ)
    environment['MODEL_MODULE_URL'] = (builder / 'model.mjs').as_uri()
    environment['CUSTOM_CODE_MODULE_URL'] = (builder / 'custom-code.mjs').as_uri()
    environment['BUNDLE_MODULE_URL'] = (builder / 'bundle.mjs').as_uri()
    environment['RESIDUAL_MODULE_URL'] = (builder / 'residual.mjs').as_uri()
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / 'data.sqlite'
        # Two user tables and ZERO table names in the draft: only the uploaded
        # database plus database.defaults.read_by can expose them.
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE parcels (id INTEGER PRIMARY KEY, title TEXT NOT NULL)')
            db.execute("INSERT INTO parcels (title) VALUES ('Fragile box')")
            db.execute('CREATE TABLE routes (id INTEGER PRIMARY KEY, zone TEXT NOT NULL)')
        request = {'database_base64': base64.b64encode(path.read_bytes()).decode()}
        if source is not None:
            request['source'] = source
        if post_upload_briefing is not None:
            request['post_upload_briefing'] = post_upload_briefing
        process = subprocess.run(
            ['node', '--input-type=module', '-e', _NODE_PACKAGE_SCRIPT],
            cwd=builder,
            env=environment,
            input=json.dumps(request),
            text=True,
            capture_output=True,
        )
    if process.returncode != 0:
        raise AssertionError('Node package builder failed: ' + (process.stderr or process.stdout))
    return json.loads(process.stdout)


_NODE_CURRENT_CUSTOM_CODE_SCRIPT = r'''
import {readFileSync, readdirSync} from 'node:fs';
const {draftFromBundle} = await import(process.env.BUNDLE_MODULE_URL);
const {buildCurrentCustomCodePy, extractHandlerSummary} = await import(process.env.CUSTOM_CODE_MODULE_URL);

const walk = (directory, prefix = '') => readdirSync(directory, {withFileTypes: true}).flatMap(entry => {
  const relative = prefix ? prefix + '/' + entry.name : entry.name;
  if (entry.isDirectory()) {
    return entry.name === 'cases' || entry.name === '__pycache__' ? [] : walk(directory + '/' + entry.name, relative);
  }
  if (entry.name.endsWith('.pyc') || entry.name === '.DS_Store') return [];
  return [relative];
});

const root = process.env.SCENARIO_DIR;
const paths = walk(root);
const manifest = JSON.parse(readFileSync(root + '/scenario.json', 'utf8'));
const assets = new Map(paths.map(path => [path, new Uint8Array(readFileSync(root + '/' + path))]));
const handler = assets.get('world/handler.py');
const bundle = {
  kind: 'scenario', scenario: 'openlibrary_sampled', case: null, manifest, files: paths,
  handler_summary: handler ? extractHandlerSummary(new TextDecoder().decode(handler)) : null,
};
const uploads = new Map();
const draft = draftFromBundle(bundle, assets, uploads);
process.stdout.write(buildCurrentCustomCodePy(draft, uploads));
'''


def _node_current_custom_code():
    """Ask the real browser modules for the current Open Library Custom Code."""
    import os
    import subprocess
    builder = _frontend_builder_dir()
    openlibrary = _openlibrary_dir()
    environment = dict(os.environ)
    environment['BUNDLE_MODULE_URL'] = (builder / 'bundle.mjs').as_uri()
    environment['CUSTOM_CODE_MODULE_URL'] = (builder / 'custom-code.mjs').as_uri()
    environment['SCENARIO_DIR'] = str(openlibrary)
    process = subprocess.run(
        ['node', '--input-type=module', '-e', _NODE_CURRENT_CUSTOM_CODE_SCRIPT],
        cwd=builder,
        env=environment,
        text=True,
        capture_output=True,
    )
    if process.returncode != 0:
        raise AssertionError('Node Custom Code builder failed: ' + (process.stderr or process.stdout))
    return process.stdout


def _package_entries(package):
    import base64
    import io
    import zipfile
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(package))) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _quiet_worker(job, rid, config, chosen, key, duration):
    """Stand-in for _start_worker: never starts a real agent subprocess."""
    (job / 'status.json').write_text(json.dumps({'run_id': rid, 'status': 'queued'}))
    return {'run_id': rid, 'status': 'queued'}


L1_ONLY_CUSTOM_CODE = '''OVERRIDES = {
    "briefing": "Pure L1 hatch briefing: dispatch every parcel before noon.",
    "adhoc_channels": "shared_peers",
}
'''

L1_L2_CUSTOM_CODE = '''OVERRIDES = {
    "briefing": "L1+L2 hatch briefing: dispatch every parcel before noon.",
    "adhoc_channels": "any",
}

from trulab.world_sdk import WorldHandler, guard, query


class CourierWorld(WorldHandler):
    description = "Courier dispatch custom handler."

    @guard(roles=["*"], summary="A delivery note exists")
    def delivery_ready(self, file_id: str = "deliveries/delivery.md") -> bool:
        return self.files.exists(file_id)

    @query(roles=["*"], summary="Dispatch status")
    def dispatch_status(self, actor: str) -> dict:
        return {"actor": actor}
'''


# H2 fixture: a conflicting OVERRIDES assignment plus an L2 handler.  After the
# confirmed merge the browser changes briefing again (post-upload UI edit); the
# packaged world/handler.py must be clean so the backend can never revert it.
L1_L2_MERGE_CODE = '''OVERRIDES = {
    "briefing": "Code Briefing",
}

from trulab.world_sdk import WorldHandler, query


class PostUploadWorld(WorldHandler):
    description = "Handler that must survive the merge."

    @query(roles=["*"], summary="Readiness")
    def readiness(self, actor: str) -> dict:
        return {"actor": actor}
'''


def _l1_manifest():
    return {
        'schema_version': '3.0',
        'id': 'custom_l1_lab',
        'version': '1.0.0',
        'title': 'Custom L1 Lab',
        'description': 'Custom scenario package fixture.',
        'license': 'MIT',
        'config': {
            'briefing': 'Base briefing.',
            'agents': [{'name': 'UIOnly'}],
            'channels': [{'name': 'general', 'members': ['*'], 'wake_mode': 'all'}],
            'default_channel': True,
            'adhoc_channels': 'off',
            'task_templates': {},
            'tasks': [{'title': 'Write a report', 'instruction': 'Save it under reports/.', 'eligible': ['*']}],
            'events': [],
            'world': {
                'database': {
                    'db': 'world/data.sqlite',
                    'defaults': {'read_by': ['*']},
                    'tables': {'items': {'write_by': ['*'], 'concurrency': {'mode': 'none'}}},
                },
                'files': {
                    'collections': {
                        'deliveries': {'prefix': 'deliveries/', 'read_by': ['*'], 'create_by': ['*']},
                        'reports': {'prefix': 'reports/', 'read_by': ['*'], 'create_by': ['*']},
                    }
                },
                'workspaces': {
                    'shared_ws': {'mode': 'shared', 'access_by': ['*']},
                    'repo': {'mode': 'git', 'branch': 'main', 'src': 'world/workspaces/repo'},
                },
            },
        },
    }


def _handler_manifest():
    return {
        'schema_version': '3.0',
        'id': 'custom_handler_lab',
        'version': '1.0.0',
        'title': 'Custom Handler Lab',
        'description': 'Custom handler fixture.',
        'license': 'MIT',
        'config': {
            'briefing': 'Handler scenario.',
            'agents': [{'name': 'Writer'}, {'name': 'Reviewer'}],
            'channels': [{'name': 'general', 'members': ['*']}],
            'tasks': [{'title': 'Do work', 'instruction': 'Use the world.', 'eligible': ['*']}],
            'events': [],
            'world': {'handler': 'world/handler.py'},
        },
    }


L1_CUSTOM_CODE = '''OVERRIDES = {
    "briefing": "Escape hatch briefing.",
    "agents": [{"name": "Writer"}, {"name": "Reviewer"}],
    "world": {"files": {"collections": {"deliveries": None}}},
}
'''

CUSTOM_HANDLER = '''
from trulab.world_sdk import WorldHandler

class CustomWorld(WorldHandler):
    pass
'''


class WebApiTests(unittest.TestCase):
    def setUp(self):
        import threading
        from http.server import ThreadingHTTPServer
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.jobs = self.root / 'jobs'
        for patcher in (
            patch.object(web, 'JOBS', self.jobs),
            patch.object(web, 'PROCESSES', {}),
            patch.object(web, 'RUNTIME_CONFIG', None),
            patch.object(web, 'ALLOW_CUSTOM_HANDLER', False),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), web.Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, payload=None):
        import http.client
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=15)
        headers = {'X-Quickstart-Request': '1'}
        body = None
        if payload is not None:
            body = json.dumps(payload)
            headers['Content-Type'] = 'application/json'
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            return {
                'status': response.status,
                'body': response.read(),
                'content_type': response.getheader('Content-Type'),
                'disposition': response.getheader('Content-Disposition'),
            }
        finally:
            connection.close()

    def post_run(self, payload, allow_custom_handler=False):
        from unittest.mock import MagicMock
        import io
        process = MagicMock()
        process.stdin = io.StringIO()
        process.stdin.close = lambda: None
        with patch.object(web, 'readiness', return_value={'ready': True}), \
                patch.object(web, 'ALLOW_CUSTOM_HANDLER', allow_custom_handler), \
                patch('subprocess.Popen', return_value=process), \
                patch('trulab.world.tooling.validator._run_smoke', return_value={'ok': True}):
            result = self.request('POST', '/api/runs', payload)
        return result, process

    def run_payload(self, package):
        return {
            'package_zip_base64': package,
            'api_key': 'AIza-test-only-not-real',
            'runtime': {'harness': 'pi', 'provider': 'google'},
            'duration': 600,
        }

    def test_custom_code_template_download(self):
        from trulab.scenario.escape_hatch import parse_escape_hatch
        response = self.request('GET', '/api/custom-code/template?title=Demo%20Scene')
        self.assertEqual(response['status'], 200)
        self.assertEqual(response['content_type'], 'text/x-python; charset=utf-8')
        self.assertIn('attachment; filename="scenario_custom_code.py"', response['disposition'])
        source = response['body'].decode('utf-8')
        self.assertIn('Demo Scene', source)
        self.assertIn('Custom Code', source)
        self.assertIn('scenario_custom_code.py', source)
        self.assertEqual(
            parse_escape_hatch(source),
            {'overrides': {}, 'has_handler': False, 'handler_class': None,
             'override_keys': [], 'handler_summary': None},
        )

    def test_custom_code_parse_endpoint(self):
        valid = 'OVERRIDES = {"briefing": "B", "world": {"description": "D"}}\n'
        response = self.request('POST', '/api/custom-code/parse', {'source': valid})
        self.assertEqual(response['status'], 200)
        payload = json.loads(response['body'])
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['override_keys'], ['briefing', 'world'])
        self.assertFalse(payload['has_handler'])
        self.assertIsNone(payload['handler_summary'])

        handler = 'from trulab.world_sdk import WorldHandler\nclass CustomWorld(WorldHandler):\n    pass\n'
        payload = json.loads(self.request('POST', '/api/custom-code/parse', {'source': handler})['body'])
        self.assertTrue(payload['has_handler'])
        self.assertEqual(payload['handler_class'], 'CustomWorld')
        self.assertEqual(payload['handler_summary'], {
            'class_name': 'CustomWorld', 'actions': [], 'queries': [], 'guards': [], 'invariants': [],
        })

        action_handler = (
            'from trulab.world_sdk import WorldHandler, action\n'
            'class Groups:\n'
            '    ADMINS = "group:admins"\n'
            'class SummarizedWorld(WorldHandler):\n'
            '    @action(roles=[Groups.ADMINS], dry_run=False, summary="Redirect one record")\n'
            '    def redirect_record(self, actor: Actor, from_key: str) -> dict:\n'
            '        return {}\n'
        )
        payload = json.loads(self.request('POST', '/api/custom-code/parse', {'source': action_handler})['body'])
        self.assertEqual(payload['handler_summary']['class_name'], 'SummarizedWorld')
        self.assertEqual(payload['handler_summary']['actions'], [{
            'name': 'redirect_record',
            'params': ['from_key: str'],
            'roles': ['group:admins'],
            'summary': 'Redirect one record',
            'dry_run': False,
        }])

        invalid = self.request('POST', '/api/custom-code/parse', {'source': 'OVERRIDES = {"agent": []}\n'})
        self.assertEqual(invalid['status'], 400)
        self.assertIn('Unknown OVERRIDES key', json.loads(invalid['body'])['error'])

        syntax = self.request('POST', '/api/custom-code/parse', {'source': 'OVERRIDES = {\n'})
        self.assertEqual(syntax['status'], 400)
        self.assertIn('syntax error', json.loads(syntax['body'])['error'].lower())

        missing = self.request('POST', '/api/custom-code/parse', {'source': 42})
        self.assertEqual(missing['status'], 400)

    def test_old_escape_hatch_routes_are_gone(self):
        self.assertEqual(self.request('GET', '/api/escape-hatch/template')['status'], 404)
        self.assertEqual(self.request('POST', '/api/escape-hatch/parse', {'source': 'OVERRIDES = {}\n'})['status'], 404)

    def test_custom_l1_package_creates_a_job(self):
        package = _zip_base64([
            ('scenario.json', json.dumps(_l1_manifest())),
            ('world/handler.py', L1_CUSTOM_CODE),
            ('world/public/guide.md', '# Guide\n'),
            ('world/data.sqlite', _sqlite_package_bytes()),
            ('world/workspaces/repo/readme.md', 'repo\n'),
        ])
        response, process = self.post_run(self.run_payload(package))
        self.assertEqual(response['status'], 202, response['body'])
        result = json.loads(response['body'])
        self.assertEqual(result['status'], 'queued')
        job = self.jobs / result['run_id']
        self.assertTrue((job / 'status.json').is_file())
        self.assertEqual(json.loads((job / 'status.json').read_text())['status'], 'queued')
        config = json.loads((job / 'scenario/scenario.json').read_text())['config']
        self.assertEqual(config['briefing'], 'Escape hatch briefing.')
        self.assertEqual([agent['name'] for agent in config['agents']], ['Writer', 'Reviewer'])
        self.assertNotIn('deliveries', config['world']['files']['collections'])
        self.assertEqual(config['world']['database']['defaults']['read_by'], ['*'])
        self.assertEqual(config['world']['workspaces']['shared_ws']['mode'], 'shared')
        self.assertEqual(config['world']['workspaces']['repo']['mode'], 'git')
        self.assertEqual(config['tasks'][0]['title'], 'Write a report')
        self.assertTrue((job / 'scenario/world/public/guide.md').is_file())
        payload = json.loads(process.stdin.getvalue())
        self.assertEqual(payload['api_key'], 'AIza-test-only-not-real')

    def test_custom_handler_package_is_rejected_by_default(self):
        package = _zip_base64([
            ('scenario.json', json.dumps(_handler_manifest())),
            ('world/handler.py', CUSTOM_HANDLER),
        ])
        response, _process = self.post_run(self.run_payload(package))
        self.assertEqual(response['status'], 400)
        self.assertEqual(json.loads(response['body'])['error'], web.CUSTOM_HANDLER_DISABLED)
        self.assertFalse(any(self.jobs.glob('web_*')))

    def test_custom_handler_package_runs_when_enabled(self):
        package = _zip_base64([
            ('scenario.json', json.dumps(_handler_manifest())),
            ('world/handler.py', CUSTOM_HANDLER),
        ])
        response, _process = self.post_run(self.run_payload(package), allow_custom_handler=True)
        self.assertEqual(response['status'], 202, response['body'])
        result = json.loads(response['body'])
        job = self.jobs / result['run_id']
        self.assertTrue((job / 'scenario/world/handler.py').is_file())
        config = json.loads((job / 'scenario/scenario.json').read_text())['config']
        self.assertEqual(config['world']['handler'], 'world/handler.py')

    def test_node_built_pure_l1_custom_package_end_to_end(self):
        from trulab.scenario import load_template
        built = _node_package(L1_ONLY_CUSTOM_CODE)
        self.assertEqual(built['custom_code'], {
            'has_handler': False,
            'handler_class': None,
            'override_keys': ['adhoc_channels', 'briefing'],
            'packaged_source_has_overrides': False,
        })
        self.assertTrue(built['cancel_unchanged'], 'conflict detection never mutates the draft')
        self.assertIn('briefing', built['conflicts'])
        entries = _package_entries(built['package_zip_base64'])
        self.assertIn('scenario.json', entries)
        self.assertIn('world/data.sqlite', entries)
        self.assertIn('world/public/brief.md', entries)
        self.assertIn('world/private/Dispatcher/notes.md', entries)
        self.assertIn('world/workspaces/shared_ws/shared-plan.md', entries)
        self.assertIn('world/workspaces/git_ws/docs/readme.md', entries)
        self.assertNotIn('world/handler.py', entries,
                         'a pure-L1 Custom Code file is merged into scenario.json, not shipped as a file')
        scenario = json.loads(entries['scenario.json'])
        config = scenario['config']
        self.assertEqual(config['briefing'], 'Pure L1 hatch briefing: dispatch every parcel before noon.')
        self.assertEqual(config['adhoc_channels'], 'shared_peers')
        self.assertEqual(config['briefing'], built['ui_config']['briefing'],
                         'upload hydration writes the Custom Code value into the editable UI state')
        self.assertNotEqual(config['briefing'], built['base_ui_config']['briefing'],
                            'the Custom Code override must win over the pre-upload UI value')
        self.assertNotEqual(config['adhoc_channels'], built['base_ui_config']['adhoc_channels'])
        self.assertNotIn('handler', config.get('world', {}))

        with patch.object(web, '_start_worker', side_effect=_quiet_worker):
            result = web.create_job(
                None, 'AIza-test-only-not-real', 600,
                runtime={'harness': 'pi', 'provider': 'google'},
                package_zip_base64=built['package_zip_base64'],
            )
        self.assertEqual(result['status'], 'queued')
        job = self.jobs / result['run_id']
        self.assertEqual(json.loads((job / 'status.json').read_text())['status'], 'queued')
        self.assertFalse((job / 'scenario/world/handler.py').exists())
        job_config = json.loads((job / 'scenario/scenario.json').read_text())['config']
        self.assertEqual(job_config['briefing'], 'Pure L1 hatch briefing: dispatch every parcel before noon.')
        self.assertEqual(job_config['adhoc_channels'], 'shared_peers')

        payload, _fingerprint, _manifest = load_template(job / 'scenario')
        self.assertEqual(payload['briefing'], 'Pure L1 hatch briefing: dispatch every parcel before noon.')
        self.assertEqual(payload['adhoc_channels'], 'shared_peers')
        self.assertFalse(payload['world'].get('handler'))
        self.assertEqual([agent['name'] for agent in payload['agents']], ['Dispatcher', 'Courier'])
        # Zero table names were typed in the browser: defaults.read_by must
        # introspect both user tables from the uploaded SQLite file.
        database = payload['world']['database']
        self.assertEqual(database['db'], 'world/data.sqlite')
        self.assertEqual(set(database['tables']), {'parcels', 'routes'})
        for table in database['tables'].values():
            self.assertEqual(table['read_by'], ['*'])
            self.assertEqual(table['write_by'], [])
        files = payload['world']['files']['items']
        self.assertEqual(files['public/brief.md']['read_by'], ['*'])
        self.assertEqual(files['private/Dispatcher/notes.md']['read_by'], ['agent:Dispatcher'])
        self.assertEqual(payload['world']['files']['collections']['deliveries']['prefix'], 'deliveries/')
        workspaces = payload['world']['workspaces']
        self.assertEqual(workspaces['shared_ws']['mode'], 'shared')
        self.assertEqual(workspaces['git_ws']['mode'], 'git')
        self.assertEqual(workspaces['git_ws']['branch'], 'release')
        self.assertIn('deliveries/delivery.md', payload['tasks'][0]['instruction'])

    def test_node_built_l1_l2_custom_package_requires_custom_handler_opt_in(self):
        from trulab.scenario import load_template
        built = _node_package(L1_L2_CUSTOM_CODE)
        self.assertEqual(built['custom_code'], {
            'has_handler': True,
            'handler_class': 'CourierWorld',
            'override_keys': ['adhoc_channels', 'briefing'],
            'packaged_source_has_overrides': False,
        })
        self.assertTrue(built['cancel_unchanged'], 'conflict detection never mutates the draft')
        entries = _package_entries(built['package_zip_base64'])
        self.assertIn('world/handler.py', entries, 'an L1+L2 Custom Code file must ship world/handler.py')
        handler_text = entries['world/handler.py'].decode('utf-8')
        self.assertNotRegex(handler_text, r'(?m)^\s*OVERRIDES\s*[:=]',
                            'the packaged handler carries no stale OVERRIDES assignment')
        self.assertIn('class CourierWorld(WorldHandler)', handler_text)
        from trulab.scenario.escape_hatch import parse_escape_hatch
        self.assertEqual(parse_escape_hatch(handler_text)['overrides'], {})
        scenario = json.loads(entries['scenario.json'])
        self.assertEqual(scenario['config']['world']['handler'], 'world/handler.py')
        self.assertEqual(scenario['config']['briefing'], 'L1+L2 hatch briefing: dispatch every parcel before noon.')
        self.assertEqual(scenario['config']['briefing'], built['ui_config']['briefing'],
                         'upload hydration writes the Custom Code value into the editable UI state')
        self.assertNotEqual(scenario['config']['briefing'], built['base_ui_config']['briefing'])

        with self.assertRaises(web.BadRequest) as raised:
            web.create_job(
                None, 'AIza-test-only-not-real', 600,
                runtime={'harness': 'pi', 'provider': 'google'},
                package_zip_base64=built['package_zip_base64'],
            )
        self.assertEqual(str(raised.exception), web.CUSTOM_HANDLER_DISABLED)
        self.assertFalse(self.jobs.exists() and any(self.jobs.glob('web_*')))

        reports = []
        with patch.object(web, 'ALLOW_CUSTOM_HANDLER', True), \
                patch.object(web, '_start_worker', side_effect=_quiet_worker):
            result = web.create_job(
                None, 'AIza-test-only-not-real', 600,
                runtime={'harness': 'pi', 'provider': 'google'},
                package_zip_base64=built['package_zip_base64'],
            )
        self.assertEqual(result['status'], 'queued')
        job = self.jobs / result['run_id']
        self.assertTrue((job / 'scenario/world/handler.py').is_file())
        job_config = json.loads((job / 'scenario/scenario.json').read_text())['config']
        self.assertEqual(job_config['world']['handler'], 'world/handler.py')
        self.assertEqual(job_config['briefing'], 'L1+L2 hatch briefing: dispatch every parcel before noon.')
        self.assertEqual(job_config['adhoc_channels'], 'any')

        payload, _fingerprint, _manifest = load_template(job / 'scenario', handler_report_out=reports)
        self.assertEqual(payload['briefing'], 'L1+L2 hatch briefing: dispatch every parcel before noon.')
        self.assertEqual(payload['world']['handler'], 'world/handler.py')
        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertTrue(report['ok'])
        self.assertEqual(report['class_name'], 'CourierWorld')
        self.assertEqual(set(report['ops']), {'delivery_ready', 'dispatch_status'})
        self.assertEqual(report['ops']['delivery_ready']['kind'], 'guard')
        self.assertEqual(report['ops']['dispatch_status']['kind'], 'query')
        self.assertTrue(report['smoke']['ok'])

    def test_node_built_merge_then_post_upload_ui_edit_wins_end_to_end(self):
        """H2: upload conflict -> confirm merge -> UI edit -> package -> run.

        scenario.json must keep the post-upload UI briefing and world/handler.py
        must be clean, otherwise _prepare_custom_package re-applies the file's
        OVERRIDES and silently reverts the UI edit.
        """
        from trulab.scenario import load_template
        from trulab.scenario.escape_hatch import parse_escape_hatch
        built = _node_package(L1_L2_MERGE_CODE, post_upload_briefing='Post-Upload UI Briefing')
        self.assertTrue(built['cancel_unchanged'], 'cancel leaves the draft byte-identical')
        self.assertIn('briefing', built['conflicts'], 'the conflicting briefing is detected')
        self.assertNotIn('world.handler', built['conflicts'],
                         'the first L2 handler on a handler-less draft is a pure addition, not a conflict')
        self.assertEqual(built['ui_config']['briefing'], 'Post-Upload UI Briefing',
                         'the post-upload UI edit wins in the editable state')
        self.assertFalse(built['custom_code']['packaged_source_has_overrides'],
                         'the stored handler source carries no OVERRIDES')

        entries = _package_entries(built['package_zip_base64'])
        scenario = json.loads(entries['scenario.json'])
        self.assertEqual(scenario['config']['briefing'], 'Post-Upload UI Briefing')
        self.assertEqual(scenario['config']['world']['handler'], 'world/handler.py')
        handler_text = entries['world/handler.py'].decode('utf-8')
        self.assertNotRegex(handler_text, r'(?m)^\s*OVERRIDES\s*[:=]',
                            'world/handler.py must not carry a stale OVERRIDES dict')
        self.assertIn('class PostUploadWorld(WorldHandler)', handler_text)
        parsed_handler = parse_escape_hatch(handler_text)
        self.assertEqual(parsed_handler['overrides'], {})
        self.assertTrue(parsed_handler['has_handler'])
        self.assertEqual(parsed_handler['handler_class'], 'PostUploadWorld')

        reports = []
        with patch.object(web, 'ALLOW_CUSTOM_HANDLER', True), \
                patch.object(web, '_start_worker', side_effect=_quiet_worker):
            result = web.create_job(
                None, 'AIza-test-only-not-real', 600,
                runtime={'harness': 'pi', 'provider': 'google'},
                package_zip_base64=built['package_zip_base64'],
            )
        self.assertEqual(result['status'], 'queued')
        job = self.jobs / result['run_id']
        # _prepare_custom_package must not revert the post-upload UI edit.
        job_config = json.loads((job / 'scenario/scenario.json').read_text())['config']
        self.assertEqual(job_config['briefing'], 'Post-Upload UI Briefing',
                         'the backend must not revert the UI edit through the packaged handler')
        self.assertEqual(job_config['world']['handler'], 'world/handler.py')
        job_handler = (job / 'scenario/world/handler.py').read_text(encoding='utf-8')
        self.assertNotRegex(job_handler, r'(?m)^\s*OVERRIDES\s*[:=]')

        payload, _fingerprint, _manifest = load_template(job / 'scenario', handler_report_out=reports)
        self.assertEqual(payload['briefing'], 'Post-Upload UI Briefing')
        self.assertEqual(payload['world']['handler'], 'world/handler.py')
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0]['ok'], 'the stripped world/handler.py validates cleanly')
        self.assertEqual(reports[0]['class_name'], 'PostUploadWorld')
        self.assertIn('readiness', reports[0]['ops'])

    def test_malicious_package_paths_are_rejected_cleanly(self):
        import stat
        symlink = zipfile_info('world/link')
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        cases = {
            'traversal': [('scenario.json', json.dumps(_handler_manifest())), ('../escape.txt', 'x')],
            'absolute': [('scenario.json', json.dumps(_handler_manifest())), ('/etc/passwd', 'x')],
            'hidden': [('scenario.json', json.dumps(_handler_manifest())), ('world/.secret', 'x')],
            'symlink': [('scenario.json', json.dumps(_handler_manifest())), symlink],
        }
        for label, entries in cases.items():
            with self.subTest(label=label):
                response, _process = self.post_run(self.run_payload(_zip_base64(entries)))
                self.assertEqual(response['status'], 400)
                self.assertTrue(json.loads(response['body'])['error'])
                self.assertFalse(any(self.jobs.glob('web_*')))

    def test_invalid_zip_and_missing_manifest_are_rejected(self):
        response, _process = self.post_run(self.run_payload('not-base64!'))
        self.assertEqual(response['status'], 400)
        self.assertIn('base64', json.loads(response['body'])['error'])

        response, _process = self.post_run(self.run_payload(_zip_base64([('world/handler.py', 'OVERRIDES = {}\n')])))
        self.assertEqual(response['status'], 400)
        self.assertIn('scenario.json', json.loads(response['body'])['error'])


def _web_scenario_manifest(scenario_id='demo'):
    return {
        'schema_version': '3.0',
        'id': scenario_id,
        'version': '1.0.0',
        'title': 'Demo Scenario',
        'description': 'A small valid v3 scenario.',
        'license': 'CC0-1.0',
        'config': {
            'briefing': 'Do the work.',
            'agents': [{'name': 'Operator', 'role': 'Do the work'}],
            'tasks': [{'title': 'Do', 'instruction': 'Do the task.'}],
        },
    }


class ScenarioCatalogAndArtifactApiTests(WebApiTests):
    def test_chat_sidebar_distinguishes_tasks_and_activity_from_channels(self):
        from trulab.observability.run_artifacts import _chat_html
        page = _chat_html(dict(channels=[dict(id='general'), dict(id='__run__')],
                               task_channels=[dict(id='task:k1', task_title='Check edition')]))
        self.assertIn('href="./trace.html">Trace</a>', page)
        self.assertIn('class="side-scroll"', page)
        self.assertIn('Channels <span class="side-count">1</span>', page)
        self.assertIn('Tasks <span class="side-count">1</span>', page)
        self.assertIn('Discussion opens when the task starts.', page)
        self.assertNotIn('Unassigned · 0 msg', page)

    def test_chat_role_labels_preserve_sender_ids(self):
        from trulab.observability.run_artifacts import _chat_html
        message = dict(kind='message', sender_type='agent', sender_name='LIT', sender_id='a1', content='<test>')
        payload = dict(scenario='openlibrary_sampled/demo', agents=[dict(id='a1', name='LIT')],
                       channels=[dict(id='general', messages=[message])])
        page = _chat_html(payload)
        self.assertIn('data-sender="a1"', page)
        self.assertIn('title="LIT">Librarian</span>', page)
        self.assertIn('class="avatar agent-icon"', page)
        self.assertIn('&lt;test&gt;', page)
        self.assertEqual(message['sender_name'], 'LIT')
        payload['scenario'] = 'other'
        self.assertIn('title="LIT">LIT</span>', _chat_html(payload))

    """C1 Web APIs for the Scenario catalog and per-Run artifacts."""

    def setUp(self):
        super().setUp()
        self.site = self.root.resolve()
        for patcher in (
            patch.object(web, 'ROOT', self.site),
            patch.object(web, 'JOBS', self.site / 'jobs'),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.scenarios = self.site / 'scenarios'
        self.scenarios.mkdir(parents=True)
        self.write_scenario('demo')
        self.write_scenario('alpha')

    # -- helpers -------------------------------------------------------
    def write_scenario(self, name='demo', *, with_case=False, notes='hello world\n'):
        package = self.scenarios / name
        (package / 'world' / 'public').mkdir(parents=True, exist_ok=True)
        (package / 'scenario.json').write_text(json.dumps(_web_scenario_manifest(name)))
        (package / 'world' / 'public' / 'notes.md').write_text(notes)
        if with_case:
            case = package / 'cases' / 'c1'
            (case / 'world' / 'public').mkdir(parents=True)
            (case / 'scenario.json').write_text(json.dumps(_web_scenario_manifest(name + '_case')))
            (case / 'world' / 'public' / 'case.md').write_text('case note\n')
        return package

    def scenario_zip(self, scenario_id='uploaded', *, content='note\n'):
        return _zip_base64([
            ('scenario.json', json.dumps(_web_scenario_manifest(scenario_id))),
            ('world/public/upload.md', content),
        ])

    def write_run(self, run_id='OLSampledRun4', *, scenario='demo', status='completed'):
        run = self.site / 'runs' / run_id
        (run / 'trace').mkdir(parents=True)
        state = {
            'version': 2,
            'id': run_id,
            'scenario': scenario,
            'agents': {'a1': {'name': 'Alice', 'groups': []}},
            'groups': {},
            'channels': {
                'c1': {
                    'id': 'c1',
                    'name': 'general',
                    'kind': 'collab',
                    'agents': ['a1'],
                    'wake_mode': 'all',
                }
            },
            'tasks': {
                'K1': {
                    'id': 'K1',
                    'title': 'Write the report',
                    'status': 'done',
                    'phase': 'terminal',
                    'assignee_agent_id': 'a1',
                }
            },
        }
        (run / 'state.json').write_text(json.dumps(state))
        events = [
            {
                'event_id': 'e1',
                'run_id': 'r',
                'type': 'message.sent',
                'occurred_at': '2026-01-01T00:00:00+00:00',
                'channel_id': 'c1',
                'agent_id': 'a1',
                'data': {
                    'content': 'Hello from the run.',
                    'receipt': {'messageId': 'm1'},
                    'agent_name': 'Alice',
                },
            }
        ]
        (run / 'trace' / 'controller.events.jsonl').write_text(
            '\n'.join(json.dumps(event) for event in events) + '\n'
        )
        (run / 'trace' / 'merged.json').write_text(json.dumps({'events': events}))
        (run / 'report.md').write_text('# Report\n')
        output = run / 'channels' / 'c1' / 'output'
        output.mkdir(parents=True)
        (output / 'note.md').write_text('legacy output\n')
        record = self.site / 'state' / 'web-runs' / run_id
        record.mkdir(parents=True)
        (record / 'status.json').write_text(
            json.dumps(
                {
                    'run_id': run_id,
                    'status': status,
                    'scenario': scenario,
                    'updated_at': '2026-01-02T03:04:05+00:00',
                }
            )
        )
        return run

    # -- Scenario catalog ---------------------------------------------
    def test_scenario_catalog_bundles_and_asset_files(self):
        self.write_scenario('demo', with_case=True)

        response = self.request('GET', '/api/scenarios')
        self.assertEqual(response['status'], 200)
        catalog = json.loads(response['body'])['scenarios']
        self.assertEqual([item['name'] for item in catalog], ['alpha', 'demo'])
        self.assertEqual([case['ref'] for case in catalog[1]['cases']], ['demo/c1'])

        response = self.request('GET', '/api/scenarios/demo')
        self.assertEqual(response['status'], 200)
        bundle = json.loads(response['body'])
        self.assertEqual(bundle['kind'], 'scenario')
        self.assertEqual(bundle['scenario'], 'demo')
        self.assertIsNone(bundle['case'])
        self.assertEqual(bundle['ref'], 'demo')
        self.assertEqual(bundle['manifest']['id'], 'demo')
        self.assertIn('scenario.json', bundle['files'])
        self.assertIn('world/public/notes.md', bundle['files'])
        self.assertFalse(any(path.startswith('cases/') for path in bundle['files']))
        self.assertIsNone(bundle['handler_summary'])

        response = self.request('GET', '/api/scenarios/demo/cases/c1')
        self.assertEqual(response['status'], 200)
        case_bundle = json.loads(response['body'])
        self.assertEqual(case_bundle['kind'], 'case')
        self.assertEqual(case_bundle['scenario'], 'demo')
        self.assertEqual(case_bundle['case'], 'c1')
        self.assertEqual(case_bundle['ref'], 'demo/c1')
        self.assertIn('world/public/case.md', case_bundle['files'])

        response = self.request('GET', '/api/scenarios/demo/files/world/public/notes.md')
        self.assertEqual(response['status'], 200)
        self.assertEqual(response['body'], b'hello world\n')
        self.assertIn('text/markdown', response['content_type'])

        response = self.request('GET', '/api/scenarios/demo/cases/c1/files/world/public/case.md')
        self.assertEqual(response['status'], 200)
        self.assertEqual(response['body'], b'case note\n')

        self.assertEqual(self.request('GET', '/api/scenarios/demo/files/../scenario.json')['status'], 404)
        self.assertEqual(
            self.request('GET', '/api/scenarios/demo/files/cases/c1/scenario.json')['status'], 404
        )
        self.assertEqual(self.request('GET', '/api/scenarios/missing')['status'], 404)
        self.assertEqual(self.request('GET', '/api/scenarios/missing/cases/x')['status'], 404)

    # -- Scenario save -------------------------------------------------
    def test_scenario_save_scenario_case_conflicts_and_duplicates(self):
        package = self.scenario_zip('uploaded')

        response = self.request('POST', '/api/scenarios/save', {
            'target_kind': 'scenario',
            'scenario_name': 'uploaded',
            'package_zip_base64': package,
        })
        self.assertEqual(response['status'], 200, response['body'])
        saved = json.loads(response['body'])
        self.assertTrue(saved['ok'])
        self.assertEqual(saved['kind'], 'scenario')
        self.assertEqual(saved['ref'], 'uploaded')
        self.assertEqual(saved['warnings'], [])
        self.assertTrue((self.scenarios / 'uploaded' / 'scenario.json').is_file())
        self.assertEqual(
            json.loads((self.scenarios / 'uploaded' / 'scenario.json').read_text())['id'],
            'uploaded',
        )

        conflict = self.request('POST', '/api/scenarios/save', {
            'target_kind': 'scenario',
            'scenario_name': 'uploaded',
            'package_zip_base64': package,
        })
        self.assertEqual(conflict['status'], 409)
        self.assertIn('already exists', json.loads(conflict['body'])['error'])

        duplicate = self.request('POST', '/api/scenarios/save', {
            'target_kind': 'scenario',
            'scenario_name': 'uploaded_copy',
            'package_zip_base64': package,
        })
        self.assertEqual(duplicate['status'], 200, duplicate['body'])
        duplicate_result = json.loads(duplicate['body'])
        self.assertTrue(duplicate_result['warnings'])
        self.assertEqual(
            duplicate_result['warnings'][0]['code'], 'DUPLICATE_SCENARIO_CONTENT'
        )

        case = self.request('POST', '/api/scenarios/save', {
            'target_kind': 'case',
            'scenario_name': 'uploaded',
            'case_name': 'case_one',
            'package_zip_base64': package,
        })
        self.assertEqual(case['status'], 200, case['body'])
        case_result = json.loads(case['body'])
        self.assertEqual(case_result['kind'], 'case')
        self.assertEqual(case_result['ref'], 'uploaded/case_one')
        self.assertTrue(
            (self.scenarios / 'uploaded' / 'cases' / 'case_one' / 'scenario.json').is_file()
        )

        case_conflict = self.request('POST', '/api/scenarios/save', {
            'target_kind': 'case',
            'scenario_name': 'uploaded',
            'case_name': 'case_one',
            'package_zip_base64': package,
        })
        self.assertEqual(case_conflict['status'], 409)

        overwrite = self.request('POST', '/api/scenarios/save', {
            'target_kind': 'case',
            'scenario_name': 'uploaded',
            'case_name': 'case_one',
            'overwrite': True,
            'package_zip_base64': package,
        })
        self.assertEqual(overwrite['status'], 200, overwrite['body'])

        bad_kind = self.request('POST', '/api/scenarios/save', {
            'target_kind': 'other',
            'scenario_name': 'uploaded',
            'package_zip_base64': package,
        })
        self.assertEqual(bad_kind['status'], 400)
        bad_zip = self.request('POST', '/api/scenarios/save', {
            'target_kind': 'scenario',
            'scenario_name': 'new_one',
            'package_zip_base64': 'not-base64!',
        })
        self.assertEqual(bad_zip['status'], 400)
        bad_name = self.request('POST', '/api/scenarios/save', {
            'target_kind': 'scenario',
            'scenario_name': 'Bad Name',
            'package_zip_base64': package,
        })
        self.assertEqual(bad_name['status'], 400)
        missing_parent = self.request('POST', '/api/scenarios/save', {
            'target_kind': 'case',
            'scenario_name': 'missing_parent',
            'case_name': 'c1',
            'package_zip_base64': package,
        })
        self.assertEqual(missing_parent['status'], 400)

    def test_custom_code_merge_then_ui_edit_round_trips_through_save(self):
        """H2: save the merged package as a Case-like Scenario and re-open it.

        GET /api/scenarios/<name> reads scenario.json straight back, so the
        post-upload UI briefing must survive both the save and the reload, and
        the persisted world/handler.py must still be free of OVERRIDES.
        """
        built = _node_package(L1_L2_MERGE_CODE, post_upload_briefing='Post-Upload UI Briefing')
        response = self.request('POST', '/api/scenarios/save', {
            'target_kind': 'scenario',
            'scenario_name': 'h2_roundtrip',
            'package_zip_base64': built['package_zip_base64'],
        })
        self.assertEqual(response['status'], 200, response['body'])
        saved = json.loads(response['body'])
        self.assertEqual(saved['ref'], 'h2_roundtrip')

        bundle = json.loads(self.request('GET', '/api/scenarios/h2_roundtrip')['body'])
        self.assertEqual(bundle['manifest']['config']['briefing'], 'Post-Upload UI Briefing',
                         'reloading the saved Scenario keeps the post-upload UI edit')
        self.assertEqual(bundle['manifest']['config']['world']['handler'], 'world/handler.py')
        self.assertEqual(bundle['handler_summary']['class_name'], 'PostUploadWorld',
                         'the saved bundle still summarizes the merged L2 handler')
        handler = self.request('GET', '/api/scenarios/h2_roundtrip/files/world/handler.py')
        self.assertEqual(handler['status'], 200)
        self.assertNotIn(b'OVERRIDES', handler['body'],
                         'the persisted world/handler.py has no stale UI OVERRIDES')

    # -- Run artifacts -------------------------------------------------
    def test_run_usage_with_download(self):
        from trulab.observability.usage import save_usage
        run = self.write_run()
        usage = save_usage(run, [dict(type='message.output', event_id='test', agent_id='a1',
                           data={'usage': {'input': 123, 'output': 5}})])
        self.assertEqual(json.loads(self.request('GET', '/api/runs')['body'])['runs'][0]['usage'], usage)
        self.assertEqual(json.loads(self.request('GET', '/api/runs/OLSampledRun4')['body'])['usage'], usage)
        url = '/api/runs/OLSampledRun4/artifact?path=usage.json'
        self.assertEqual(json.loads(self.request('GET', url)['body']), usage)

    def test_live_progress_counts_scheduled_tasks_without_stopping_the_worker(self):
        from unittest.mock import Mock
        run = self.write_run(status='running')
        state = json.loads((run / 'state.json').read_text())
        state['tasks']['extra'] = {'phase': 'active'}
        state['operations'] = {'create:agent': {'kind': 'create_task', 'requester_agent_id': 'a1', 'id': 'extra'}}
        state['config'] = {'events': [
            {'id': 'later', 'trigger': {'type': 'at', 'seconds': 90}, 'actions': [{'type': 'task_create'}]},
            {'id': 'notice', 'trigger': {'type': 'at', 'seconds': 120}, 'actions': [{'type': 'agent_wake'}]},
        ]}
        with patch.dict(web.PROCESSES, {run.name: Mock(poll=Mock(return_value=None))}):
            for delivered in (False, True):
                if delivered:
                    state['schedule'] = {'fired': {'later': {'count': 1}}}
                    state['tasks']['scheduled'] = {'phase': 'terminal'}
                (run / 'state.json').write_text(json.dumps(state))
                snapshot = json.loads(self.request('GET', '/api/runs/' + run.name)['body'])
                self.assertEqual(snapshot['status'], 'running')
                self.assertEqual(snapshot['selected_tasks'], {'done': 2 if delivered else 1, 'total': 2})
                self.assertEqual(snapshot['selected_tasks'], snapshot['task_summary'])

    def test_run_artifact_views_and_whole_bundle_delete(self):
        viewer_dir = self.site / 'frontend' / 'viewer'
        viewer_dir.mkdir(parents=True, exist_ok=True)
        (viewer_dir / 'index.html').write_text(
            '<!doctype html><html lang="en"><head><link rel="stylesheet" href="./styles.css"></head>'
            '<body><header><a id="run-back" href="/quick-start.html">Back</a></header>'
            '<script src="./trace-model.js"></script><script src="./app.js"></script></body></html>'
        )
        for name in ('styles.css', 'trace-model.js', 'app.js', 'message-links.js'):
            (viewer_dir / name).write_text(f'/* {name} */\n')
        run = self.write_run()

        response = self.request('GET', '/api/runs?scenario=demo')
        self.assertEqual(response['status'], 200)
        runs = json.loads(response['body'])['runs']
        self.assertEqual([item['run_id'] for item in runs], ['OLSampledRun4'])
        self.assertEqual(runs[0]['scenario'], 'demo')
        self.assertEqual(runs[0]['task_summary'], {'done': 1, 'total': 1})
        self.assertEqual(json.loads(self.request('GET', '/api/runs?scenario=other')['body'])['runs'], [])
        self.assertEqual(self.request('GET', '/api/runs?scenario=bad%2Fref%2Fextra')['status'], 400)

        response = self.request('GET', '/api/runs/OLSampledRun4')
        self.assertEqual(response['status'], 200)
        snapshot = json.loads(response['body'])
        self.assertEqual(snapshot['run_id'], 'OLSampledRun4')
        self.assertEqual(snapshot['scenario'], 'demo')
        self.assertEqual(snapshot['status'], 'completed')
        self.assertEqual(snapshot['chat_url'], '/runs/OLSampledRun4/chat.html')
        self.assertEqual(snapshot['trace_url'], '/runs/OLSampledRun4/trace.html')
        self.assertEqual(snapshot['trace_json_url'], '/runs/OLSampledRun4/trace.json')
        self.assertEqual(snapshot['task_summary'], {'done': 1, 'total': 1})
        self.assertTrue(snapshot['trace_ready'])
        self.assertGreater(snapshot['size_bytes'], 0)

        response = self.request('GET', '/runs/OLSampledRun4/chat.html')
        self.assertEqual(response['status'], 200)
        self.assertIn('text/html; charset=utf-8', response['content_type'])
        page = response['body'].decode()
        self.assertIn('Channels', page)
        self.assertIn('general', page)
        self.assertIn('Write the report', page)
        self.assertIn('Hello from the run.', page)
        self.assertIn('href="/quick-start.html#run/OLSampledRun4">Back</a>', page)

        response = self.request('GET', '/runs/OLSampledRun4/trace.html')
        self.assertEqual(response['status'], 200)
        self.assertIn('text/html; charset=utf-8', response['content_type'])
        trace_page = response['body'].decode()
        self.assertIn('data-trace-url="/runs/OLSampledRun4/trace.json"', trace_page)
        self.assertIn('/viewer/app.js', trace_page)
        self.assertIn('id="run-back"', trace_page)
        self.assertNotIn('./trace-viewer/', trace_page)

        self.assertEqual(self.request('GET', '/viewer/app.js')['status'], 200)
        self.assertEqual(self.request('GET', '/viewer/styles.css')['status'], 200)
        response = self.request('GET', '/runs/OLSampledRun4/trace.json')
        self.assertEqual(response['status'], 200)
        self.assertIn('events', json.loads(response['body']))

        response = self.request('GET', '/api/runs/OLSampledRun4/artifacts')
        self.assertEqual(response['status'], 200)
        files = {item['name']: item for item in json.loads(response['body'])['files']}
        self.assertEqual(files['artifacts/chat.html']['category'], 'html')
        self.assertEqual(files['artifacts/trace.html']['category'], 'html')
        self.assertEqual(files['report.md']['category'], 'report')
        self.assertIn('channels/c1/output/note.md', files)

        self.assertEqual(
            self.request('GET', '/api/runs/OLSampledRun4/artifact?path=report.md')['body'],
            b'# Report\n',
        )
        self.assertEqual(
            self.request('GET', '/api/runs/OLSampledRun4/artifact?path=channels%2Fc1%2Foutput%2Fnote.md')['body'],
            b'legacy output\n',
        )
        self.assertEqual(
            self.request('GET', '/api/runs/OLSampledRun4/artifact?path=..%2Fstate.json')['status'],
            404,
        )

        response = self.request('DELETE', '/api/runs/OLSampledRun4')
        self.assertEqual(response['status'], 200)
        deleted = json.loads(response['body'])
        self.assertTrue(deleted['deleted'])
        self.assertEqual(deleted['run_id'], 'OLSampledRun4')
        self.assertFalse(run.exists())
        self.assertFalse((self.site / 'state' / 'web-runs' / 'OLSampledRun4').exists())
        self.assertEqual(self.request('DELETE', '/api/runs/OLSampledRun4')['status'], 404)

        self.write_run('AnotherRun', scenario='alpha')
        response = self.request('POST', '/api/runs/AnotherRun/delete')
        self.assertEqual(response['status'], 200)
        self.assertFalse((self.site / 'runs' / 'AnotherRun').exists())
        self.assertFalse((self.site / 'state' / 'web-runs' / 'AnotherRun').exists())

    def test_frontend_static_routing_and_legacy_paths(self):
        import os
        frontend_dir = self.site / 'frontend'
        (frontend_dir / 'builder').mkdir(parents=True, exist_ok=True)
        (frontend_dir / 'viewer').mkdir(parents=True, exist_ok=True)
        (frontend_dir / 'assets').mkdir(parents=True, exist_ok=True)
        (frontend_dir / 'TruLab.html').write_text('<!doctype html><title>TruLab</title><main>TruLab home</main>')
        (frontend_dir / 'quick-start.html').write_text('<!doctype html><title>Quick Start · TruLab</title><main>Quick Start</main>')
        (frontend_dir / 'user-guide.html').write_text('<!doctype html><title>User Guide · TruLab</title>')
        (frontend_dir / 'case.html').write_text('<!doctype html><title>Case · TruLab</title>')
        (frontend_dir / 'viewer' / 'index.html').write_text('<!doctype html><html lang="en"><title>Trace · TruLab</title></html>')
        (frontend_dir / 'builder' / 'bundle.mjs').write_text('export function draftFromBundle() {}')
        (frontend_dir / 'assets' / 'platform-kernel-architecture.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"></svg>')
        with patch.dict(os.environ, {'TRULAB_FRONTEND_DIR': '', 'TRULAB_ASSETS_DIR': ''}):
            quick_start = self.request('GET', '/quick-start.html')
            self.assertEqual(quick_start['status'], 200)
            self.assertIn('text/html', quick_start['content_type'])
            self.assertIn(b'Quick Start', quick_start['body'])

            home = self.request('GET', '/')
            self.assertEqual(home['status'], 200)
            self.assertEqual(home['body'], self.request('GET', '/TruLab.html')['body'])
            self.assertIn(b'TruLab home', home['body'])
            for route in ('/quick-start.html', '/user-guide.html', '/case.html', '/viewer/index.html'):
                with self.subTest(route=route):
                    page = self.request('GET', route)
                    self.assertEqual(page['status'], 200)
                    self.assertRegex(page['body'], rb'<title>[^<]*TruLab[^<]*</title>')

            bundle = self.request('GET', '/builder/bundle.mjs')
            self.assertEqual(bundle['status'], 200)
            self.assertIn(b'draftFromBundle', bundle['body'])

            viewer = self.request('GET', '/viewer/index.html')
            self.assertEqual(viewer['status'], 200)
            self.assertIn(b'<html', viewer['body'])

            svg = self.request('GET', '/assets/platform-kernel-architecture.svg')
            self.assertEqual(svg['status'], 200)
            self.assertIn('image/svg+xml', svg['content_type'])
            self.assertIn(b'<svg', svg['body'])

            self.assertEqual(self.request('GET', '/builder/activity.mjs')['status'], 404)
            self.assertEqual(self.request('GET', '/builder/openlibrary.mjs')['status'], 404)
            self.assertEqual(self.request('GET', '/assets/../README.md')['status'], 404)

    def test_delete_active_run_is_blocked(self):
        run = self.write_run('ActiveRun', status='running')

        class LiveProcess:
            def poll(self):
                return None

        with patch.object(web, 'PROCESSES', {'ActiveRun': LiveProcess()}):
            response = self.request('DELETE', '/api/runs/ActiveRun')
        self.assertEqual(response['status'], 409)
        self.assertIn('currently active', json.loads(response['body'])['error'])
        self.assertTrue(run.exists())
        self.assertTrue((self.site / 'state' / 'web-runs' / 'ActiveRun' / 'status.json').is_file())

    # -- scenario association on POST /api/runs ------------------------
    def test_post_run_persists_scenario_ref_on_job_status(self):
        package = _zip_base64([
            ('scenario.json', json.dumps(_l1_manifest())),
            ('world/handler.py', L1_CUSTOM_CODE),
            ('world/public/guide.md', '# Guide\n'),
            ('world/data.sqlite', _sqlite_package_bytes()),
            ('world/workspaces/repo/readme.md', 'repo\n'),
        ])
        payload = self.run_payload(package)
        payload['scenario_ref'] = 'openlibrary_sampled/custom_case'
        response, process = self.post_run(payload)
        self.assertEqual(response['status'], 202, response['body'])
        job = self.jobs / json.loads(response['body'])['run_id']
        status = json.loads((job / 'status.json').read_text())
        self.assertEqual(status['scenario'], 'openlibrary_sampled/custom_case')
        self.assertEqual(
            json.loads(process.stdin.getvalue())['scenario_ref'],
            'openlibrary_sampled/custom_case',
        )

        response, process = self.post_run(self.run_payload(package))
        self.assertEqual(response['status'], 202, response['body'])
        job = self.jobs / json.loads(response['body'])['run_id']
        status = json.loads((job / 'status.json').read_text())
        self.assertEqual(status['scenario'], _l1_manifest()['id'])
        self.assertEqual(json.loads(process.stdin.getvalue())['scenario_ref'], _l1_manifest()['id'])

        invalid = self.run_payload(package)
        invalid['scenario_ref'] = '../escape'
        response, _process = self.post_run(invalid)
        self.assertEqual(response['status'], 400)

    def test_worker_persists_scenario_ref_into_run_state(self):
        import io
        from unittest.mock import MagicMock
        from trulab.web_worker import main

        with tempfile.TemporaryDirectory() as raw:
            job = Path(raw) / ('web_' + 'e' * 16)
            job.mkdir()
            session = MagicMock()
            session.prepare_admin.return_value = None
            session.registry.read.return_value = {
                'agents': {'a1': {'name': 'Operator'}},
                'tasks': {'t1': {'phase': 'terminal'}},
            }
            session.api_keys = {}
            captured = {}

            class Transaction:
                def __enter__(self):
                    return captured

                def __exit__(self, *args):
                    return False

            session.registry.transaction.return_value = Transaction()
            payload = {
                'job': str(job),
                'api_key': 'sk-test-only-not-real',
                'duration': 60,
                'scenario_ref': 'openlibrary_sampled/custom_case',
            }
            with patch('sys.stdin', io.StringIO(json.dumps(payload) + '\n')), \
                    patch('signal.signal'), \
                    patch('trulab.engine.repl.connect'), \
                    patch('trulab.engine.controller.RunController', return_value=session), \
                    patch('trulab.scenario.initialize'), \
                    patch('trulab.engine.repl._loop'):
                main()
            self.assertEqual(captured['scenario'], 'openlibrary_sampled/custom_case')
            status = json.loads((job / 'status.json').read_text())
            self.assertEqual(status['scenario'], 'openlibrary_sampled/custom_case')


def zipfile_info(name):
    import zipfile
    return zipfile.ZipInfo(name)


if __name__ == '__main__':
    unittest.main()
