"""Loopback-only Quick Start server: python3 -m maslab.web --port 8766."""
from __future__ import annotations
from contextlib import closing
import base64
import binascii
import sqlite3
import tempfile
import argparse
import json
import mimetypes
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs, quote
from maslab.protocol.errors import RegistryError
from maslab.runtime import catalog

ROOT = Path(__file__).resolve().parents[1]
JOBS = ROOT / 'state/web-runs'
LOCK = threading.Lock()
PROCESSES = {}
MAX_BODY = 30 * 1024 * 1024
RUN_PATTERN = re.compile(r'web_[a-f0-9]{16}')
RUNTIME_CONFIG = None  # Operator-selected startup configuration, never browser-supplied commands.


def runtime_specs(config=None):
    names = [a['name'] for a in preset_bundle()['manifest']['config']['agents']]
    config = config if config is not None else RUNTIME_CONFIG
    if config is None:
        return {name: {'kind': 'dsh'} for name in names}
    unknown = config['agents'].keys() - set(names)
    if unknown: raise ValueError('runtime 配置引用了未知 Agent：' + ', '.join(sorted(unknown)))
    return {name: config['agents'].get(name, config['default']) for name in names}


def requires_browser_key(config=None):
    return any(s['kind'] == 'dsh' and not s.get('credential_env') for s in runtime_specs(config).values())


def runtime_config(runtime=None):
    if RUNTIME_CONFIG is not None:
        if runtime is not None:
            raise ValueError('此服务已由操作者固定 Agent runtime，请使用页面显示的绑定')
        return RUNTIME_CONFIG
    return catalog.bindings(runtime)


def preset_bundle():
    """The installed scenario is authoritative, including runtime rules and assets."""
    source = ROOT / 'scenarios/openlibrary_sampled'
    files = sorted(path.relative_to(source).as_posix()
                   for folder in ('world', 'events')
                   for path in (source / folder).rglob('*')
                   if path.is_file() and not path.is_symlink()
                   and '__pycache__' not in path.parts and path.suffix != '.pyc')
    return {'manifest': json.loads((source / 'scenario.json').read_text()), 'files': files}


def readiness(runtime=None):
    from maslab.engine.repl import ENV_PATH
    from maslab.runtime.harness import DSH_BIN
    from maslab.runtime.environment import _helper_current, SUDOERS
    config = runtime_config(runtime)
    specs = runtime_specs(config)
    checks = []
    if any(s['kind'] == 'dsh' for s in specs.values()):
        checks += [('dsh', bool(shutil.which('dsh') or Path(DSH_BIN).is_file())), ('zstd', bool(shutil.which('zstd')))]
    seen_commands = set()
    for name, spec in specs.items():
        if spec['kind'] != 'dsh' and tuple(spec['command']) not in seen_commands:
            seen_commands.add(tuple(spec['command']))
            command = spec['command'][0]
            checks.append((('Pi (pi)' if spec['kind'] == 'pi' else name + ' · ' + spec['kind']), bool(shutil.which(command))))
        if spec.get('credential_env'):
            checks.append((name + ' · 模型凭据', bool(os.environ.get(spec['credential_env']))))
    checks += [
        ('Raft 配置', ENV_PATH.is_file()),
        ('隔离环境助手', _helper_current() and not SUDOERS.exists()),
        ('本机管理员授权', (ROOT / 'state/admin-password').is_file()),
    ]
    try:
        with socket.create_connection(('127.0.0.1', 13055), timeout=0.5):
            connected = True
    except OSError:
        connected = False
    checks.append(('Raft 服务 :13055', connected))
    if connected:
        from maslab.engine.repl import connect
        try:
            connect().list_servers()
            authenticated = True
        except Exception:
            authenticated = False
        checks.append(('Raft 登录与空间接口', authenticated))
    return {'workspace_note': '后端自带的私有引导频道会保留；实验只使用场景创建的成员和频道。', 'capabilities': {'database_upload': True}, 'requires_api_key': RUNTIME_CONFIG is None or requires_browser_key(config),
            'runtime_options': catalog.options(), 'runtime_locked': RUNTIME_CONFIG is not None,
            'runtimes': {name: spec['kind'] for name, spec in specs.items()},
            'ready': all(ok for _, ok in checks), 'checks': [{'name': n, 'ok': ok} for n, ok in checks]}


def prepare_manifest(submitted):
    """Only the installed Open Library runtime is executable through this local API."""
    base = json.loads((ROOT / 'scenarios/openlibrary_sampled/scenario.json').read_text())
    if not isinstance(submitted, dict) or not isinstance(submitted.get('config'), dict):
        raise ValueError('场景格式错误')
    config = submitted['config']
    # Runtime identities are referenced by the trusted Python handler and state machine.
    if submitted.get('schema_version') != '3.0':
        raise ValueError('场景版本必须为 3.0')
    for kind in ('agents', 'channels'):
        original = base['config'][kind]
        incoming = config.get(kind)
        if not isinstance(incoming, list):
            raise ValueError(f'{kind} 格式错误')
        expected = [x['name'] for x in original]
        received = [x.get('name') if isinstance(x, dict) else None for x in incoming]
        if expected != received:
            raise ValueError('在线运行暂限 Open Library 原有成员与空间；可修改职责、任务与共享说明。')
    for field in ('title', 'description'):
        base[field] = submitted.get(field)
    for field in ('briefing', 'agents', 'channels', 'tasks', 'events'):
        base['config'][field] = config.get(field, [] if field != 'briefing' else '')
    if not base['config']['tasks'] and not any(
        action.get('type') == 'task_create' for event in base['config']['events'] for action in event.get('actions', [])
    ):
        raise ValueError('请至少选择一项任务')
    base['config']['world']['description'] = config.get('world', {}).get('description', base['config']['world']['description'])
    # The browser may add empty delivery workspaces. Keep all seed paths,
    # executable handlers and other world definitions owned by the installed preset.
    proposed = config.get('world', {}).get('workspaces', {})
    if not isinstance(proposed, dict):
        raise ValueError('工作区配置格式错误')
    for name, workspace in proposed.items():
        if name in base['config']['world'].get('workspaces', {}):
            continue
        if not re.fullmatch(r'delivery_[A-Za-z0-9_-]{1,55}', name):
            raise ValueError('在线运行仅支持新增任务交付工作区')
        access = workspace.get('access_by') if isinstance(workspace, dict) else None
        if not isinstance(access, list) or not access or not all(isinstance(s, str) for s in access):
            raise ValueError('交付工作区缺少有效成员')
        policy = {'mode': 'isolated_copy', 'access_by': access,
                  'artifacts': {'submit_by': access, 'read_by': access}}
        if workspace != policy:
            raise ValueError('交付工作区配置与场景不兼容')
        base['config']['world'].setdefault('workspaces', {})[name] = policy
    base['config']['task_machine']['max_claims_per_turn'] = config.get('task_machine', {}).get('max_claims_per_turn', 1)
    return base


def validate_database(upload):
    """Accept a bounded SQLite replacement compatible with the installed handler."""
    if upload is None:
        return None
    if not isinstance(upload, dict) or not isinstance(upload.get('base64'), str):
        raise ValueError('数据库上传格式错误')
    try:
        raw = base64.b64decode(upload['base64'], validate=True)
    except (ValueError, binascii.Error):
        raise ValueError('数据库编码无效') from None
    if not 16 <= len(raw) <= 20 * 1024 * 1024 or not raw.startswith(b'SQLite format 3\0'):
        raise ValueError('请上传不超过 20 MiB 的 SQLite 数据库')
    reference = ROOT / 'scenarios/openlibrary_sampled/world/openlibrary.sqlite'
    def structure(conn):
        return {name: conn.execute('SELECT name, type, pk FROM pragma_table_info(?)', (name,)).fetchall()
                for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / 'upload.sqlite'
        path.write_bytes(raw)
        try:
            with sqlite3.connect(reference.as_uri() + '?mode=ro', uri=True) as ref, sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
                db.execute('PRAGMA trusted_schema=OFF')
                db.set_progress_handler(lambda: 1, 2_000_000)
                if db.execute('PRAGMA quick_check').fetchone() != ('ok',):
                    raise ValueError('数据库完整性检查失败')
                if db.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger', 'view') OR sql LIKE '%VIRTUAL TABLE%' LIMIT 1").fetchone():
                    raise ValueError('上传数据库不能包含触发器、视图或虚拟表')
                expected, received = structure(ref), structure(db)
                if any(received.get(name) != columns for name, columns in expected.items()):
                    raise ValueError('数据库表结构与 Open Library 不兼容，请保留原有表、字段类型与主键')
        except sqlite3.Error:
            raise ValueError('无法校验数据库，请检查文件格式与完整性') from None
    return raw


def create_job(manifest, key, duration, database=None, runtime=None):
    from maslab.scenario import load_template
    config = runtime_config(runtime)
    chosen = catalog.selection(runtime) if RUNTIME_CONFIG is None else None
    key = catalog.normalize_key(key, chosen['provider'] if chosen else 'deepseek') if chosen or requires_browser_key(config) else ''
    if type(duration) is not int or not 60 <= duration <= 3600:
        raise ValueError('运行时长必须为 60–3600 秒')
    manifest = prepare_manifest(manifest)
    database_bytes = validate_database(database)
    with LOCK:
        if any(proc.poll() is None for proc in PROCESSES.values()):
            raise ValueError('已有运行正在进行，请先等待或停止它。')
        rid = 'web_' + uuid.uuid4().hex[:16]
        job = JOBS / rid
        job.mkdir(parents=True, mode=0o700)
        source = ROOT / 'scenarios/openlibrary_sampled'
        target = job / 'scenario'
        target.mkdir()
        for folder in ('world', 'events'):
            if (source / folder).is_dir():
                shutil.copytree(source / folder, target / folder, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        if database_bytes is not None:
            (target / 'world/openlibrary.sqlite').write_bytes(database_bytes)
        (target / 'scenario.json').write_text(json.dumps(manifest, ensure_ascii=False))
        try:
            load_template(target)
        except RegistryError as exc:
            shutil.rmtree(job)
            raise ValueError(str(exc)) from exc
        (job / 'runtimes.json').write_text(json.dumps(config))
        if chosen:
            (job / 'model.json').write_text(json.dumps(chosen))
        (job / 'status.json').write_text(json.dumps({'run_id': rid, 'status': 'queued'}))
        process = subprocess.Popen([sys.executable, '-m', 'maslab.web_worker'], cwd=ROOT,
                                   stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   text=True, start_new_session=True)
        PROCESSES[rid] = process
        process.stdin.write(json.dumps({'job': str(job), 'api_key': key, 'duration': duration,
                                       'runtimes': str(job / 'runtimes.json'), 'model': chosen}) + '\n')
        process.stdin.close()
        return {'run_id': rid, 'status': 'queued'}


def job_path(rid):
    if not RUN_PATTERN.fullmatch(rid):
        raise ValueError('无效运行 ID')
    job = JOBS / rid
    if not (job / 'status.json').is_file():
        raise FileNotFoundError('找不到运行')
    return job


def snapshot(rid):
    from maslab.observability.merge import redact
    job = job_path(rid)
    status = json.loads((job / 'status.json').read_text())
    proc = PROCESSES.get(rid)
    active = status['status'] in ('queued', 'initializing', 'running')
    if active and (proc is None or proc.poll() is not None):
        status.update(status='failed', message='运行进程已退出或服务已重启。')
    run = ROOT / 'runs' / rid
    state = {}
    try:
        state = json.loads((run / 'state.json').read_text())
    except (OSError, ValueError):
        pass
    events = []
    path = run / 'trace/controller.events.jsonl'
    if path.exists():
        # Bounded tail; ignore partial first/last records.
        with path.open('rb') as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - 1024 * 1024))
            raw = stream.read()
        for line in raw.splitlines():
            try:
                event = json.loads(line)
                if isinstance(event, dict): events.append(event)
            except ValueError:
                pass
    model = json.loads((job / 'model.json').read_text()) if (job / 'model.json').is_file() else None
    return redact({**status, 'model': model, 'tasks': list(state.get('tasks', {}).values()),
                   'agents': state.get('agents', {}), 'events': events[-200:],
                   'trace_ready': (run / 'trace/merged.json').is_file(),
                   'trace_url': f'/runs/{rid}/view/', 'worker_active': proc is not None and proc.poll() is None})


def _regular_file(path):
    return path.is_file() and not any(p.is_symlink() for p in (path, *path.parents))


def _world_rows(run, database, query, params=()):
    path = run / 'world' / database
    if not _regular_file(path):
        return []
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        return db.execute(query, params).fetchall()


def artifacts(rid):
    job_path(rid)
    run = ROOT / 'runs' / rid
    names = ['documents/' + doc for (doc,) in _world_rows(run, '.documents.sqlite',
        "SELECT doc_id FROM documents WHERE updated_by != 'system' ORDER BY doc_id LIMIT 200")]
    for (relative,) in _world_rows(run, '.workspaces.sqlite',
            'SELECT rel_blob_path FROM artifacts ORDER BY workspace_id, artifact_id LIMIT 200'):
        blob = Path(relative)
        if blob.parts[:1] == ('artifacts',) and '..' not in blob.parts and _regular_file(run / 'world' / blob):
            names.append('world/' + relative)
    for path in sorted((run / 'channels').glob('*/output/**/*')):
        if _regular_file(path):
            names.append(path.relative_to(run).as_posix())
    return {'files': [{'name': name, 'url': f'/api/runs/{rid}/artifact?path=' + quote(name)}
                      for name in names[:200]]}


def read_artifact(rid, name):
    if name not in {item['name'] for item in artifacts(rid)['files']}:
        raise FileNotFoundError()
    run = ROOT / 'runs' / rid
    if name.startswith('documents/'):
        rows = _world_rows(run, '.documents.sqlite',
            "SELECT content FROM documents WHERE doc_id=? AND updated_by != 'system'",
            (name[len('documents/'):],))
        if not rows:
            raise FileNotFoundError()
        return rows[0][0].encode('utf-8')
    path = run / name
    if path.stat().st_size > 20 * 1024 * 1024:
        raise ValueError('文件超过下载上限')
    return path.read_bytes()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass  # Never log requests or credentials.

    def allowed(self, mutation=False):
        host = self.headers.get('Host', '')
        expected = {f'localhost:{self.server.server_port}', f'127.0.0.1:{self.server.server_port}'}
        if host not in expected:
            return False
        origin = self.headers.get('Origin')
        if origin and origin not in {'http://' + h for h in expected}:
            return False
        return not mutation or self.headers.get('X-Quickstart-Request') == '1'

    def respond(self, value, code=200, mime='application/json; charset=utf-8'):
        raw = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Frame-Options', 'SAMEORIGIN')
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if not self.allowed():
            return self.respond({'error': '仅允许本机同源访问'}, 403)
        route = urlparse(self.path).path
        try:
            if route == '/api/health':
                query = parse_qs(urlparse(self.path).query)
                runtime = {'harness': query['harness'][0]} if 'harness' in query else None
                return self.respond(readiness(runtime))
            prefix = '/builder/presets/openlibrary/'
            if route.startswith(prefix):
                name = route[len(prefix):]
                bundle = preset_bundle()
                if name == 'manifest.json': return self.respond(bundle)
                if name not in bundle['files']: raise FileNotFoundError()
                path = ROOT / 'scenarios/openlibrary_sampled' / name
                return self.respond(path.read_bytes(), mime=mimetypes.guess_type(str(path))[0] or 'application/octet-stream')
            if route == '/api/runs':
                jobs = sorted(JOBS.glob('web_*/status.json'), key=lambda p:p.stat().st_mtime, reverse=True) if JOBS.exists() else []
                return self.respond({'runs': [snapshot(p.parent.name) for p in jobs[:20]]})
            match = re.fullmatch(r'/api/runs/(web_[a-f0-9]{16})/artifacts', route)
            if match: return self.respond(artifacts(match[1]))
            match = re.fullmatch(r'/api/runs/(web_[a-f0-9]{16})/artifact', route)
            if match:
                rid = match[1]
                name = parse_qs(urlparse(self.path).query).get('path', [''])[0]
                return self.respond(read_artifact(rid, name), mime='application/octet-stream')
            match = re.fullmatch(r'/api/runs/(web_[a-f0-9]{16})', route)
            if match: return self.respond(snapshot(match[1]))
            match = re.fullmatch(r'/runs/(web_[a-f0-9]{16})/view/(.*)', route)
            if match:
                rid, name = match.groups()
                job_path(rid)
                if name == 'trace.json':
                    from docs.viewer.viewer import load
                    return self.respond(load(ROOT / 'runs' / rid / 'trace/merged.json'))
                if name not in ('', 'app.js', 'styles.css', 'trace-model.js', 'message-links.js'):
                    raise FileNotFoundError()
                path = ROOT / 'docs/viewer' / (name or 'index.html')
                raw = path.read_bytes()
                if name == '':
                    raw = raw.replace(b'<html ', b'<html data-trace-url="./trace.json" ', 1)
                return self.respond(raw, mime=mimetypes.guess_type(str(path))[0] or 'application/octet-stream')
            if route == '/trace-explorer.html':
                self.send_response(302)
                query = urlparse(self.path).query
                self.send_header('Location', '/viewer/index.html' + ('?' + query if query else ''))
                self.end_headers()
                return
            if route == '/viewer/': route = '/viewer/index.html'
            if route == '/': route = '/TruAgent.html'
            path = (ROOT / 'docs' / route.lstrip('/')).resolve()
            if not path.is_relative_to(ROOT / 'docs') or not path.is_file(): raise FileNotFoundError()
            return self.respond(path.read_bytes(), mime=mimetypes.guess_type(str(path))[0] or 'application/octet-stream')
        except ValueError as exc:
            self.respond({'error': str(exc)}, 422)
        except FileNotFoundError:
            self.respond({'error': '尚无记录或页面不存在'}, 404)
        except Exception:
            self.respond({'error': '读取失败'}, 500)

    def do_POST(self):
        if not self.allowed(mutation=True): return self.respond({'error': '拒绝跨站请求'}, 403)
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= MAX_BODY: return self.respond({'error': '请求大小超限'}, 413)
            data = json.loads(self.rfile.read(length))
            route = urlparse(self.path).path
            if route == '/api/runs':
                ready = readiness(data.get('runtime'))
                if not ready['ready']: return self.respond({'error': '运行环境未就绪', **ready}, 503)
                return self.respond(create_job(data.get('manifest'), data.get('api_key', ''), data.get('duration', 600), data.get('database'), data.get('runtime')), 202)
            match = re.fullmatch(r'/api/runs/(web_[a-f0-9]{16})/stop', route)
            if match:
                job_path(match[1])
                proc = PROCESSES.get(match[1])
                if proc and proc.poll() is None: proc.terminate()
                return self.respond({'status': 'stopping'})
            self.respond({'error': '接口不存在'}, 404)
        except (ValueError, TypeError, AttributeError) as exc:
            # Validation messages do not echo credentials.
            self.respond({'error': str(exc) if not isinstance(exc, json.JSONDecodeError) else '无效 JSON'}, 422)
        except Exception:
            self.respond({'error': '无法创建运行，请检查场景配置与运行环境'}, 422)


def main():
    global RUNTIME_CONFIG
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--agent-runtimes', type=Path, help='本机操作员配置的 Agent runtime 绑定')
    parser.add_argument('--setup', action='store_true', help='在本机终端配置隔离助手与管理员授权，再启动网页服务')
    args = parser.parse_args()
    if args.agent_runtimes:
        from maslab.runtime.router import load_config
        RUNTIME_CONFIG = load_config(args.agent_runtimes)
        runtime_specs()
    if args.setup:
        from maslab.runtime.environment import RunEnvironment
        print('将安装项目隔离助手。沿用项目现有机制：管理员密码保存在本机 state/admin-password（权限 0600），供隔离运行时 sudo 使用；不会发给模型。', flush=True)
        RunEnvironment(ROOT / 'runs/web_setup', ROOT / 'state').ensure_admin()
        print('隔离环境配置完成。', flush=True)
    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    print(f'Quick Start: http://localhost:{args.port}/quick-start.html', flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally:
        server.server_close()
        for process in PROCESSES.values():
            if process.poll() is None: process.terminate()


if __name__ == '__main__': main()
