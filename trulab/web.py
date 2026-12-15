"""Loopback-only Quick Start server: python3 -m trulab.web --port 8766."""
from __future__ import annotations
from contextlib import closing
import base64
import binascii
import io
import sqlite3
import stat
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
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse, parse_qs, unquote
from trulab.protocol.errors import RegistryError
from trulab.observability.run_artifacts import (
    VIEWER_DIR_NAME,
    delete_run_bundle,
    ensure_run_html_artifacts,
    inspect_run_bundle,
    list_run_files,
    list_runs,
    read_run_artifact,
    validate_run_id,
)
from trulab.runtime import catalog
from trulab.runtime.environment import admin_ready, authorize_session, EnvError, session_admin
from trulab.scenario import (
    list_catalog,
    load_manifest,
    parse_scenario_ref,
    save_case,
    save_scenario,
    scenario_path,
)
from trulab.scenario.catalog import SLUG_RE
from trulab.scenario.escape_hatch import (
    apply_escape_hatch_overrides,
    parse_escape_hatch,
    render_escape_hatch_template,
)
from trulab.scenario.package import safe_path

from trulab.paths import assets_root as _resolve_assets_root
from trulab.paths import frontend_root as _resolve_frontend_root
from trulab.paths import has_valid_scenarios as _has_valid_scenarios
from trulab.paths import load_viewer_module as _load_viewer_module
from trulab.paths import missing_frontend_guidance as _missing_frontend_guidance
from trulab.paths import scenarios_root as _resolve_scenarios_root

ROOT = Path(__file__).resolve().parents[1]


def _frontend_root():
    """Absolute frontend root, resolved at call time so tests can patch ROOT."""
    return _resolve_frontend_root(ROOT)


def _docs_assets_root():
    """Absolute asset root shared by the frontend pages."""
    return _resolve_assets_root(ROOT)


def _scenarios_root():
    """Absolute scenarios root, resolved at call time so tests can patch ROOT."""
    return _resolve_scenarios_root(ROOT)


JOBS = ROOT / 'state/web-runs'
LOCK = threading.Lock()
PROCESSES = {}
MAX_BODY = 80 * 1024 * 1024  # base64 of a 50 MiB scenario ZIP plus JSON overhead
MAX_ZIP_BYTES = 50 * 1024 * 1024
MAX_ZIP_FILE_BYTES = 20 * 1024 * 1024
MAX_ZIP_ENTRIES = 500
ALLOW_CUSTOM_HANDLER = False  # Operator switch; custom world/handler.py never runs by default.
CUSTOM_HANDLER_DISABLED = (
    'Custom world/handler.py execution is disabled. Restart the server with '
    '--allow-custom-handler or download the package to run via CLI.'
)
RUN_PATTERN = re.compile(r'web_[a-f0-9]{16}')
SCENARIO_FILE_LIMIT = 20 * 1024 * 1024


class BadRequest(ValueError):
    """A clean 400 response for a browser-supplied package or Custom Code."""


class NameConflict(ValueError):
    """A clean 409 response for an existing Scenario or Case name."""


def runs_root():
    """Absolute Runs root; resolved at call time so tests can patch ROOT."""
    return ROOT / 'runs'


def state_runs_root():
    """Absolute Web Run status root; resolved at call time so tests can patch ROOT."""
    return ROOT / 'state/web-runs'


def active_run_ids():
    ids = set()
    for run_id, process in PROCESSES.items():
        try:
            if process is not None and process.poll() is None:
                ids.add(run_id)
        except Exception:
            continue
    return ids


def _english_error(exc, fallback):
    text = str(exc).strip()
    return text if text and text.isascii() else fallback


def _scenario_handler_summary(target, manifest):
    config = manifest.get('config') if isinstance(manifest.get('config'), dict) else {}
    world = config.get('world') if isinstance(config.get('world'), dict) else {}
    declared = world.get('handler')
    handler = None
    if isinstance(declared, str) and declared:
        try:
            rel = safe_path(declared)
        except RegistryError:
            rel = None
        if rel is not None and rel.parts[:1] == ('world',):
            handler = target.joinpath(*rel.parts)
    if handler is None:
        handler = target / 'world' / 'handler.py'
    if not _regular_file(handler):
        return None
    try:
        return parse_escape_hatch(handler.read_text(encoding='utf-8'))['handler_summary']
    except (OSError, UnicodeError, ValueError):
        return None


def scenario_bundle(ref):
    """Full Scenario or Case bundle for the Web API."""
    scenario_name, case_name = parse_scenario_ref(ref)
    target = scenario_path(ref, _scenarios_root())
    manifest = load_manifest(target)
    files = []
    for path in sorted(target.rglob('*')):
        relative = path.relative_to(target)
        if relative.parts and relative.parts[0] == 'cases':
            continue
        if '__pycache__' in relative.parts or path.suffix == '.pyc' or path.name == '.DS_Store':
            continue
        if path.is_symlink() or not path.is_file():
            continue
        files.append(relative.as_posix())
    return {
        'kind': 'case' if case_name else 'scenario',
        'scenario': scenario_name,
        'case': case_name,
        'ref': f'{scenario_name}/{case_name}' if case_name else scenario_name,
        'manifest': manifest,
        'files': files,
        'handler_summary': _scenario_handler_summary(target, manifest),
    }


def scenario_asset(ref, relative):
    """Resolve one asset inside a Scenario or Case, with strict containment."""
    target = scenario_path(ref, _scenarios_root())
    try:
        rel = safe_path(unquote(relative))
    except RegistryError:
        raise FileNotFoundError() from None
    if rel.parts[:1] == ('cases',):
        raise FileNotFoundError()
    path = target.joinpath(*rel.parts)
    if not _regular_file(path):
        raise FileNotFoundError()
    try:
        if not path.resolve().is_relative_to(target.resolve()):
            raise FileNotFoundError()
        if path.stat().st_size > SCENARIO_FILE_LIMIT:
            raise ValueError('The file exceeds the download limit.')
    except OSError:
        raise FileNotFoundError() from None
    return path


def save_scenario_package(data):
    """Save an uploaded Scenario or Case ZIP through the shared catalog."""
    if not isinstance(data, dict):
        raise BadRequest('The save request must be a JSON object.')
    target_kind = data.get('target_kind')
    if target_kind not in ('scenario', 'case'):
        raise BadRequest('target_kind must be "scenario" or "case".')
    scenario_name = data.get('scenario_name')
    case_name = data.get('case_name')
    if not isinstance(scenario_name, str) or not SLUG_RE.fullmatch(scenario_name):
        raise BadRequest('Scenario name must be 1-40 lowercase letters, digits, underscores, or hyphens, and start with a letter.')
    if target_kind == 'case' and (not isinstance(case_name, str) or not SLUG_RE.fullmatch(case_name)):
        raise BadRequest('Case name must be 1-40 lowercase letters, digits, underscores, or hyphens, and start with a letter.')
    overwrite = bool(data.get('overwrite', False))
    origin = data.get('editing_origin') if isinstance(data.get('editing_origin'), dict) else {}
    raw = _decode_package(data.get('package_zip_base64'))
    root = _scenarios_root()
    editing_name = None
    editing_ref = None
    if target_kind == 'scenario':
        if origin.get('kind') == 'scenario' and isinstance(origin.get('scenario'), str):
            editing_name = origin['scenario']
        destination = root / scenario_name
        if (destination.exists() or destination.is_symlink()) and not (
            overwrite or editing_name == scenario_name
        ):
            raise NameConflict(f"Scenario '{scenario_name}' already exists.")
    else:
        parent = scenario_path(scenario_name, root)
        if origin.get('kind') == 'case' and isinstance(origin.get('scenario'), str) and isinstance(origin.get('case'), str):
            editing_ref = f"{origin['scenario']}/{origin['case']}"
        destination = parent / 'cases' / case_name
        if (destination.exists() or destination.is_symlink()) and not (
            overwrite or editing_ref == f'{scenario_name}/{case_name}'
        ):
            raise NameConflict(f"Case '{scenario_name}/{case_name}' already exists.")
    with tempfile.TemporaryDirectory(prefix='trulab-web-save-') as folder:
        stage = Path(folder) / 'package'
        _extract_scenario_zip(raw, stage)
        try:
            if target_kind == 'scenario':
                return save_scenario(
                    stage,
                    scenario_name,
                    root=root,
                    overwrite=overwrite,
                    editing_name=editing_name,
                )
            return save_case(
                stage,
                scenario_name,
                case_name,
                root=root,
                overwrite=overwrite,
                editing_ref=editing_ref,
            )
        except RegistryError as exc:
            raise BadRequest(_english_error(exc, 'The scenario package is invalid.')) from None


def _asset_mime(path):
    mapping = {
        '.md': 'text/markdown; charset=utf-8',
        '.markdown': 'text/markdown; charset=utf-8',
        '.txt': 'text/plain; charset=utf-8',
        '.json': 'application/json; charset=utf-8',
        '.html': 'text/html; charset=utf-8',
        '.css': 'text/css; charset=utf-8',
        '.js': 'text/javascript; charset=utf-8',
        '.py': 'text/x-python; charset=utf-8',
        '.yaml': 'text/yaml; charset=utf-8',
        '.yml': 'text/yaml; charset=utf-8',
        '.csv': 'text/csv; charset=utf-8',
    }
    return mapping.get(Path(path).suffix.lower()) or mimetypes.guess_type(str(path))[0] or 'application/octet-stream'


def _run_events(run, limit=200):
    """A bounded, redacted tail of Run events for the live board."""
    events = []
    path = run / 'trace/controller.events.jsonl'
    if _regular_file(path):
        with path.open('rb') as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - 1024 * 1024))
            raw = stream.read()
        for line in raw.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                events.append(event)
    else:
        merged = run / 'trace/merged.json'
        if _regular_file(merged):
            try:
                payload = json.loads(merged.read_text(encoding='utf-8'))
            except (OSError, ValueError, UnicodeError):
                payload = {}
            rows = payload.get('events') if isinstance(payload, dict) else None
            if isinstance(rows, list):
                events = [row for row in rows if isinstance(row, dict)]
    return events[-limit:]


RUNTIME_CONFIG = None  # Operator-selected startup configuration, never browser-supplied commands.
# The only browser-added world definition: task deliverables share one open collection.
DELIVERIES_POLICY = {
    'prefix': 'deliveries/',
    'read_by': ['*'],
    'create_by': ['*'],
    'write_by': ['*'],
    'concurrency': {'mode': 'none'},
}


def runtime_specs(config=None):
    config = config if config is not None else RUNTIME_CONFIG
    try:
        names = [a['name'] for a in preset_bundle()['manifest']['config']['agents']]
    except FileNotFoundError:
        names = sorted(config['agents'].keys()) if isinstance(config, dict) and config.get('agents') else ['default']
        if config is None:
            return {name: {'kind': 'dsh'} for name in names}
        return {name: config['agents'].get(name, config['default']) for name in names}
    if config is None:
        return {name: {'kind': 'dsh'} for name in names}
    unknown = config['agents'].keys() - set(names)
    if unknown: raise ValueError('The runtime config references unknown agents: ' + ', '.join(sorted(unknown)))
    return {name: config['agents'].get(name, config['default']) for name in names}


def requires_browser_key(config=None):
    return any(s['kind'] == 'dsh' and not s.get('credential_env') for s in runtime_specs(config).values())


def runtime_config(runtime=None):
    if RUNTIME_CONFIG is not None:
        if runtime is not None:
            raise ValueError('Agent runtimes are fixed by the operator; use the bindings shown on the page.')
        return RUNTIME_CONFIG
    return catalog.bindings(runtime)


def preset_bundle():
    """The installed scenario is authoritative, including runtime rules and assets."""
    source = _scenarios_root() / 'openlibrary_sampled'
    files = sorted(path.relative_to(source).as_posix()
                   for folder in ('world', 'events')
                   for path in (source / folder).rglob('*')
                   if path.is_file() and not path.is_symlink()
                   and '__pycache__' not in path.parts and path.suffix != '.pyc')
    handler_summary = None
    handler = source / 'world' / 'handler.py'
    if handler.is_file() and not handler.is_symlink():
        handler_summary = parse_escape_hatch(handler.read_text(encoding='utf-8'))['handler_summary']
    return {'manifest': json.loads((source / 'scenario.json').read_text()), 'files': files,
            'handler_summary': handler_summary}


def readiness(runtime=None):
    from trulab.engine.repl import ENV_PATH
    from trulab.runtime.harness import DSH_BIN
    from trulab.runtime.environment import _helper_current, SUDOERS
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
            checks.append((name + ' · Model credential', bool(os.environ.get(spec['credential_env']))))
    checks += [
        ('Scenario catalog', _has_valid_scenarios(_scenarios_root())),
        ('Raft config', ENV_PATH.is_file()),
        ('Sandbox helper', _helper_current() and not SUDOERS.exists()),
        ('Local admin grant', admin_ready(ROOT / 'state')),
    ]
    try:
        with socket.create_connection(('127.0.0.1', 13051), timeout=0.5):
            connected = True
    except OSError:
        connected = False
    checks.append(('Raft service :13051', connected))
    if connected:
        from trulab.engine.repl import connect
        try:
            connect().list_servers()
            authenticated = True
        except Exception:
            authenticated = False
        checks.append(('Raft login and space API', authenticated))
    return {'workspace_note': 'The backend private bootstrap channel stays; experiments only use scenario members and channels.',
            'capabilities': {
                'database_upload': True,
                'custom_scenarios': True,
                'custom_handler': bool(ALLOW_CUSTOM_HANDLER),
                'custom_code': True,
                'scenario_catalog': True,
                'run_artifacts': True,
            },
            'requires_api_key': RUNTIME_CONFIG is None or requires_browser_key(config),
            'runtime_options': catalog.options(), 'runtime_locked': RUNTIME_CONFIG is not None,
            'runtimes': {name: spec['kind'] for name, spec in specs.items()},
            'ready': all(ok for _, ok in checks), 'checks': [{'name': n, 'ok': ok} for n, ok in checks]}


def prepare_manifest(submitted):
    """Only the installed Open Library runtime is executable through this local API."""
    base = json.loads((_scenarios_root() / 'openlibrary_sampled/scenario.json').read_text())
    if not isinstance(submitted, dict) or not isinstance(submitted.get('config'), dict):
        raise ValueError('Invalid scenario format.')
    config = submitted['config']
    # Runtime identities are referenced by the trusted Python handler and state machine.
    if submitted.get('schema_version') != '3.0':
        raise ValueError('The scenario schema version must be 3.0.')
    for kind in ('agents', 'channels'):
        original = base['config'][kind]
        incoming = config.get(kind)
        if not isinstance(incoming, list):
            raise ValueError(f'Invalid {kind} format.')
        expected = [x['name'] for x in original]
        received = [x.get('name') if isinstance(x, dict) else None for x in incoming]
        if expected != received:
            raise ValueError('Online runs currently keep the Open Library members and spaces; roles, tasks, and shared notes may change.')
    for field in ('title', 'description'):
        base[field] = submitted.get(field)
    for field in ('briefing', 'agents', 'channels', 'tasks', 'events'):
        base['config'][field] = config.get(field, [] if field != 'briefing' else '')
    if not base['config']['tasks'] and not any(
        action.get('type') == 'task_create' for event in base['config']['events'] for action in event.get('actions', [])
    ):
        raise ValueError('Select at least one task.')
    base['config']['world']['description'] = config.get('world', {}).get('description', base['config']['world']['description'])
    # World topology (database, files, workspaces, handler, mounts) stays owned by
    # the installed preset. The single exception is the shared ``deliveries`` file
    # collection used by task deliverables: the browser may add it when the preset
    # does not declare it, and only with this exact safe policy.
    world = base['config']['world']
    files_cfg = world.get('files') if isinstance(world.get('files'), dict) else {}
    installed = files_cfg.get('collections') if isinstance(files_cfg.get('collections'), dict) else {}
    submitted_files = config.get('world', {}).get('files') if isinstance(config.get('world'), dict) else None
    submitted = submitted_files.get('collections') if isinstance(submitted_files, dict) else None
    requested = submitted.get('deliveries') if isinstance(submitted, dict) else None
    if requested is not None and 'deliveries' not in installed:
        if requested != DELIVERIES_POLICY:
            raise ValueError('The deliverables collection only supports the exact open deliveries/ policy.')
        files_cfg['collections'] = {**installed, 'deliveries': dict(DELIVERIES_POLICY)}
        world['files'] = files_cfg
    base['config']['task_machine']['max_claims_per_turn'] = config.get('task_machine', {}).get('max_claims_per_turn', 1)
    return base


def validate_database(upload):
    """Accept a bounded SQLite replacement compatible with the installed handler."""
    if upload is None:
        return None
    if not isinstance(upload, dict) or not isinstance(upload.get('base64'), str):
        raise ValueError('Invalid database upload format.')
    try:
        raw = base64.b64decode(upload['base64'], validate=True)
    except (ValueError, binascii.Error):
        raise ValueError('The database upload is not valid base64.') from None
    if not 16 <= len(raw) <= 20 * 1024 * 1024 or not raw.startswith(b'SQLite format 3\0'):
        raise ValueError('Upload a valid SQLite database no larger than 20 MiB.')
    reference = _scenarios_root() / 'openlibrary_sampled/world/openlibrary.sqlite'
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
                    raise ValueError('The database failed its integrity check.')
                if db.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger', 'view') OR sql LIKE '%VIRTUAL TABLE%' LIMIT 1").fetchone():
                    raise ValueError('The uploaded database cannot contain triggers, views, or virtual tables.')
                expected, received = structure(ref), structure(db)
                if any(received.get(name) != columns for name, columns in expected.items()):
                    raise ValueError('The database schema is incompatible with Open Library; keep the original tables, column types, and primary keys.')
        except sqlite3.Error:
            raise ValueError('The database could not be validated; check its format and integrity.') from None
    return raw


def _decode_package(package_zip_base64):
    """Decode a browser-supplied scenario ZIP without touching disk."""
    if not isinstance(package_zip_base64, str) or not package_zip_base64:
        raise BadRequest('package_zip_base64 must be a base64-encoded ZIP archive.')
    try:
        raw = base64.b64decode(package_zip_base64, validate=True)
    except (ValueError, binascii.Error):
        raise BadRequest('The scenario package is not valid base64.') from None
    if not raw:
        raise BadRequest('The scenario package ZIP is empty.')
    if len(raw) > MAX_ZIP_BYTES:
        raise BadRequest('The scenario package ZIP exceeds the 50 MiB limit.')
    return raw


def _zip_member_name(name):
    """Validate one ZIP entry name and return it as a relative POSIX path."""
    if not isinstance(name, str) or not name or '\x00' in name or '\\' in name or ':' in name:
        raise BadRequest('The scenario package contains an unsafe path.')
    raw = name[:-1] if name.endswith('/') else name
    if not raw or len(raw) > 1024:
        raise BadRequest('The scenario package contains an unsafe path.')
    path = PurePosixPath(raw)
    if path.is_absolute() or path.as_posix() != raw:
        raise BadRequest('The scenario package contains an absolute or non-canonical path.')
    parts = raw.split('/')
    if any(part in ('', '.', '..') for part in parts):
        raise BadRequest('The scenario package contains a path traversal.')
    if any(part.startswith('.') for part in parts):
        raise BadRequest('The scenario package cannot contain hidden files.')
    try:
        return safe_path(raw)
    except RegistryError:
        raise BadRequest('The scenario package contains an unsafe path.') from None


def _extract_scenario_zip(raw, target):
    """Safely unpack a scenario package into ``target`` with strict limits."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except (zipfile.BadZipFile, OSError, ValueError):
        raise BadRequest('The scenario package is not a valid ZIP archive.') from None
    with archive:
        infos = archive.infolist()
        if not infos:
            raise BadRequest('The scenario package ZIP is empty.')
        if len(infos) > MAX_ZIP_ENTRIES:
            raise BadRequest('The scenario package contains more than 500 entries.')
        if sum(info.file_size for info in infos) > MAX_ZIP_BYTES:
            raise BadRequest('The scenario package expands beyond the 50 MiB limit.')
        target.mkdir(parents=True)
        seen = set()
        files = 0
        total = 0
        for info in infos:
            path = _zip_member_name(info.filename)
            name = path.as_posix()
            if name in seen:
                raise BadRequest('The scenario package contains duplicate paths.')
            seen.add(name)
            mode = info.external_attr >> 16
            kind = stat.S_IFMT(mode)
            if stat.S_ISLNK(mode):
                raise BadRequest('The scenario package cannot contain symbolic links.')
            if info.is_dir():
                if kind not in (0, stat.S_IFDIR):
                    raise BadRequest('The scenario package cannot contain special files.')
                try:
                    target.joinpath(*path.parts).mkdir(parents=True, exist_ok=True)
                except OSError:
                    raise BadRequest('The scenario package contains conflicting paths.') from None
                continue
            if kind not in (0, stat.S_IFREG):
                raise BadRequest('The scenario package cannot contain special files.')
            if info.flag_bits & 1:
                raise BadRequest('Encrypted scenario packages are not supported.')
            if info.file_size > MAX_ZIP_FILE_BYTES:
                raise BadRequest('A scenario package file exceeds the 20 MiB limit.')
            files += 1
            if files > MAX_ZIP_ENTRIES:
                raise BadRequest('The scenario package contains more than 500 files.')
            destination = target.joinpath(*path.parts)
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
                written = 0
                with archive.open(info) as source, destination.open('xb') as sink:
                    for block in iter(lambda: source.read(1024 * 1024), b''):
                        written += len(block)
                        total += len(block)
                        if written > MAX_ZIP_FILE_BYTES:
                            raise BadRequest('A scenario package file exceeds the 20 MiB limit.')
                        if total > MAX_ZIP_BYTES:
                            raise BadRequest('The scenario package expands beyond the 50 MiB limit.')
                        sink.write(block)
            except BadRequest:
                raise
            except (OSError, RuntimeError, zipfile.BadZipFile, ValueError):
                raise BadRequest('The scenario package ZIP could not be read.') from None
        if not (target / 'scenario.json').is_file():
            raise BadRequest('The scenario package root must contain scenario.json.')


def _load_package_manifest(target):
    path = target / 'scenario.json'
    if path.is_symlink() or not path.is_file():
        raise BadRequest('The scenario package root must contain scenario.json.')
    if path.stat().st_size > 1024 * 1024:
        raise BadRequest('scenario.json cannot exceed 1 MiB.')
    try:
        manifest = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, UnicodeError):
        raise BadRequest('scenario.json is not valid UTF-8 JSON.') from None
    if not isinstance(manifest, dict):
        raise BadRequest('scenario.json must be a JSON object.')
    return manifest


def _handler_rel(target, manifest):
    """Return the package-relative handler file, or None, plus whether it is declared."""
    config = manifest.get('config') if isinstance(manifest.get('config'), dict) else {}
    world = config.get('world') if isinstance(config.get('world'), dict) else {}
    declared = world.get('handler')
    if isinstance(declared, str) and declared:
        try:
            rel = safe_path(declared)
        except RegistryError:
            raise BadRequest('config.world.handler is not a safe package path.') from None
        if rel.parts[:1] != ('world',):
            raise BadRequest('config.world.handler must point inside the world/ directory.')
        source = target.joinpath(*rel.parts)
        if source.is_symlink() or not source.is_file():
            raise BadRequest('config.world.handler file is missing: ' + rel.as_posix())
        return rel.as_posix(), True
    default = target / 'world' / 'handler.py'
    if default.is_file() and not default.is_symlink():
        return 'world/handler.py', False
    return None, False


def _prepare_custom_package(target, allow_custom_handler):
    """Apply Custom Code overrides and enforce the custom-handler switch."""
    manifest = _load_package_manifest(target)
    rel, declared = _handler_rel(target, manifest)
    parsed = None
    if rel is not None:
        source = target.joinpath(*PurePosixPath(rel).parts)
        try:
            parsed = parse_escape_hatch(source.read_text(encoding='utf-8'))
        except UnicodeError:
            raise BadRequest('The Custom Code file must be valid UTF-8.') from None
        except OSError:
            raise BadRequest('The Custom Code file could not be read.') from None
        except ValueError as exc:
            raise BadRequest(str(exc)) from None

    config = manifest.get('config')
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise BadRequest('scenario.json config must be a JSON object.')
    changed = False
    if parsed is not None and parsed['overrides']:
        try:
            config = apply_escape_hatch_overrides(config, parsed['overrides'])
        except ValueError as exc:
            raise BadRequest(str(exc)) from None
        changed = True
    has_handler = declared or bool(parsed and parsed['has_handler'])
    if has_handler:
        if not allow_custom_handler:
            raise BadRequest(CUSTOM_HANDLER_DISABLED)
        world = config.get('world')
        if not isinstance(world, dict):
            world = {}
        world['handler'] = rel
        config['world'] = world
        changed = True
    if changed:
        manifest['config'] = config
        try:
            (target / 'scenario.json').write_text(json.dumps(manifest, ensure_ascii=False))
        except OSError:
            raise BadRequest('scenario.json could not be updated.') from None


def _start_worker(job, rid, config, chosen, key, duration):
    (job / 'runtimes.json').write_text(json.dumps(config))
    if chosen:
        (job / 'model.json').write_text(json.dumps(chosen))
    scenario_ref = None
    marker = job / 'scenario.json'
    if marker.is_file():
        try:
            scenario_ref = json.loads(marker.read_text(encoding='utf-8')).get('scenario')
        except (OSError, ValueError, AttributeError):
            scenario_ref = None
    status = {'run_id': rid, 'status': 'queued'}
    if scenario_ref:
        status['scenario'] = scenario_ref
    (job / 'status.json').write_text(json.dumps(status))
    process = subprocess.Popen([sys.executable, '-m', 'trulab.web_worker'], cwd=ROOT,
                               stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               text=True, start_new_session=not session_admin())
    PROCESSES[rid] = process
    process.stdin.write(json.dumps({'job': str(job), 'api_key': key, 'duration': duration,
                                   'runtimes': str(job / 'runtimes.json'), 'model': chosen,
                                   'scenario_ref': scenario_ref}) + '\n')
    process.stdin.close()
    return {'run_id': rid, 'status': 'queued'}


def _validated_scenario_ref(value, default):
    """Normalize an optional ``<scenario>`` or ``<scenario>/<case>`` reference."""
    candidate = value if isinstance(value, str) and value.strip() else default
    if not isinstance(candidate, str) or not candidate.strip():
        raise BadRequest('scenario_ref must be a Scenario or Case reference.')
    candidate = candidate.strip()
    try:
        parse_scenario_ref(candidate)
    except RegistryError:
        raise BadRequest('scenario_ref must be <scenario> or <scenario>/<case>.') from None
    return candidate


def create_job(manifest, key, duration, database=None, runtime=None, package_zip_base64=None, scenario_ref=None):
    from trulab.scenario import load_template
    config = runtime_config(runtime)
    chosen = catalog.selection(runtime) if RUNTIME_CONFIG is None else None
    key = catalog.normalize_key(key, chosen['provider'] if chosen else 'deepseek') if chosen or requires_browser_key(config) else ''
    if type(duration) is not int or not 60 <= duration <= 3600:
        raise ValueError('The run duration must be between 60 and 3600 seconds.')
    package_bytes = _decode_package(package_zip_base64) if package_zip_base64 is not None else None
    if package_bytes is None:
        manifest = prepare_manifest(manifest)
        database_bytes = validate_database(database)
    with LOCK:
        if any(proc.poll() is None for proc in PROCESSES.values()):
            raise ValueError('Another run is active; wait for it to finish or stop it first.')
        rid = 'web_' + uuid.uuid4().hex[:16]
        job = JOBS / rid
        job.mkdir(parents=True, mode=0o700)
        target = job / 'scenario'
        try:
            if package_bytes is not None:
                _extract_scenario_zip(package_bytes, target)
                _prepare_custom_package(target, ALLOW_CUSTOM_HANDLER)
                try:
                    manifest_config = _load_package_manifest(target)
                    load_template(target)
                except (RegistryError, ValueError, OSError) as exc:
                    raise BadRequest('Invalid scenario package: %s' % exc) from None
                default_ref = manifest_config.get('id') if isinstance(manifest_config.get('id'), str) else rid
            else:
                target.mkdir()
                source = _scenarios_root() / 'openlibrary_sampled'
                for folder in ('world', 'events'):
                    if (source / folder).is_dir():
                        shutil.copytree(source / folder, target / folder, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
                if database_bytes is not None:
                    (target / 'world/openlibrary.sqlite').write_bytes(database_bytes)
                (target / 'scenario.json').write_text(json.dumps(manifest, ensure_ascii=False))
                try:
                    load_template(target)
                except RegistryError as exc:
                    raise ValueError(str(exc)) from exc
                default_ref = manifest.get('id') if isinstance(manifest.get('id'), str) else rid
            resolved_ref = _validated_scenario_ref(scenario_ref, default_ref)
            (job / 'scenario.json').write_text(json.dumps({'scenario': resolved_ref}))
            (job / 'status.json').write_text(
                json.dumps({'run_id': rid, 'status': 'queued', 'scenario': resolved_ref})
            )
        except BaseException:
            shutil.rmtree(job, ignore_errors=True)
            raise
        return _start_worker(job, rid, config, chosen, key, duration)



def job_path(rid):
    if not RUN_PATTERN.fullmatch(rid):
        raise ValueError('Invalid run ID.')
    job = JOBS / rid
    if not (job / 'status.json').is_file():
        raise FileNotFoundError('Run not found.')
    return job


def _job_status(rid):
    try:
        value = json.loads((JOBS / rid / 'status.json').read_text(encoding='utf-8'))
    except (OSError, ValueError, AttributeError):
        return {}
    return value if isinstance(value, dict) else {}


def _job_model(rid):
    try:
        return json.loads((JOBS / rid / 'model.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def snapshot(rid):
    from trulab.observability.merge import redact
    validate_run_id(rid)
    run = runs_root() / rid
    job_status = _job_status(rid)
    status = dict(job_status)
    process = PROCESSES.get(rid)
    active = status.get('status') in ('queued', 'initializing', 'running', 'finalizing')
    if active and (process is None or process.poll() is not None):
        status.update(status='failed', message='The run process exited or the server restarted.')
    try:
        info = inspect_run_bundle(
            rid,
            runs_root=runs_root(),
            state_root=state_runs_root(),
            active_ids=active_run_ids(),
        )
    except FileNotFoundError:
        if not status:
            raise
        info = {
            'run_id': rid,
            'scenario': status.get('scenario'),
            'status': status.get('status') or 'queued',
            'agents': [],
            'task_summary': {'done': 0, 'total': 0},
            'updated_at': status.get('updated_at'),
            'worker_active': rid in active_run_ids(),
            'size_bytes': 0,
            'has_chat_html': False,
            'has_trace': False,
            'chat_url': f'/runs/{rid}/chat.html',
            'trace_url': f'/runs/{rid}/trace.html',
            'files': [],
        }
    state = {}
    try:
        state = json.loads((run / 'state.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        pass
    if not isinstance(state, dict):
        state = {}
    tasks = [task for task in state.get('tasks', {}).values() if isinstance(task, dict)]
    agents = state.get('agents', {}) if isinstance(state.get('agents'), dict) else {}
    events = _run_events(run)
    result = {
        **info,
        **status,
        'run_id': rid,
        'status': status.get('status') or info.get('status'),
        'scenario': status.get('scenario') or info.get('scenario'),
        'model': _job_model(rid),
        'tasks': tasks,
        'agents': agents,
        'events': events[-200:],
        'trace_ready': info.get('has_trace', False),
        'trace_url': info.get('trace_url', f'/runs/{rid}/trace.html'),
        'trace_json_url': f'/runs/{rid}/trace.json',
        'chat_url': info.get('chat_url', f'/runs/{rid}/chat.html'),
        'worker_active': info.get('worker_active', False),
        'task_summary': info.get('task_summary') or {'done': 0, 'total': len(tasks)},
        'size_bytes': info.get('size_bytes', 0),
        'files': info.get('files') or [],
    }
    if result['status'] == 'running':
        result['selected_tasks'] = result['task_summary']
    return redact(result)


def _regular_file(path):
    """A regular file with no user-controlled symlink in its path.

    macOS direct OS aliases under ``/`` (``/var``, ``/tmp``, ``/etc``) are not
    user-controlled; ignoring them keeps ordinary temporary directories usable.
    """
    path = Path(path)
    try:
        if not path.is_file():
            return False
    except OSError:
        return False
    cursor = path if path.is_absolute() else path.absolute()
    anchor = Path(cursor.anchor)
    while cursor != anchor:
        try:
            if cursor.is_symlink() and not (
                sys.platform == 'darwin'
                and cursor.parent == anchor
                and cursor.name in {'var', 'tmp', 'etc'}
            ):
                return False
        except OSError:
            return False
        parent = cursor.parent
        if parent == cursor:
            break
        cursor = parent
    return True


def _world_rows(run, database, query, params=()):
    path = run / 'world' / database
    if not _regular_file(path):
        return []
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        return db.execute(query, params).fetchall()


def artifacts(rid):
    validate_run_id(rid)
    run = runs_root() / rid
    return {'files': list_run_files(run, rid)}


def read_artifact(rid, name):
    validate_run_id(rid)
    return read_run_artifact(
        rid,
        name,
        runs_root=runs_root(),
        state_root=state_runs_root(),
    )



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

    def respond(self, value, code=200, mime='application/json; charset=utf-8', headers=None):
        raw = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Frame-Options', 'SAMEORIGIN')
        for name, header_value in (headers or {}).items():
            self.send_header(name, header_value)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if not self.allowed():
            return self.respond({'error': 'Only same-origin loopback access is allowed.'}, 403)
        route = urlparse(self.path).path
        try:
            if route == '/api/health':
                query = parse_qs(urlparse(self.path).query)
                runtime = {'harness': query['harness'][0]} if 'harness' in query else None
                return self.respond(readiness(runtime))
            if route == '/api/custom-code/template':
                title = parse_qs(urlparse(self.path).query).get('title', [''])[0]
                raw = render_escape_hatch_template(title).encode('utf-8')
                return self.respond(raw, mime='text/x-python; charset=utf-8',
                                    headers={'Content-Disposition': 'attachment; filename="scenario_custom_code.py"'})
            prefix = '/builder/presets/openlibrary/'
            if route.startswith(prefix):
                name = route[len(prefix):]
                bundle = preset_bundle()
                if name == 'manifest.json': return self.respond(bundle)
                if name not in bundle['files']: raise FileNotFoundError()
                path = _scenarios_root() / 'openlibrary_sampled' / name
                return self.respond(path.read_bytes(), mime=mimetypes.guess_type(str(path))[0] or 'application/octet-stream')
            if route == '/api/scenarios':
                try:
                    return self.respond({'scenarios': list_catalog(_scenarios_root())})
                except RegistryError as exc:
                    return self.respond({'error': _english_error(exc, 'The scenario catalog is unavailable.')}, 404)
            match = re.fullmatch(r'/api/scenarios/([^/]+)/cases/([^/]+)/files/(.+)', route)
            if match:
                scenario_name, case_name, relative = match.groups()
                try:
                    path = scenario_asset(f'{unquote(scenario_name)}/{unquote(case_name)}', relative)
                except RegistryError:
                    raise FileNotFoundError() from None
                return self.respond(path.read_bytes(), mime=_asset_mime(path))
            match = re.fullmatch(r'/api/scenarios/([^/]+)/files/(.+)', route)
            if match:
                scenario_name, relative = match.groups()
                try:
                    path = scenario_asset(unquote(scenario_name), relative)
                except RegistryError:
                    raise FileNotFoundError() from None
                return self.respond(path.read_bytes(), mime=_asset_mime(path))
            match = re.fullmatch(r'/api/scenarios/([^/]+)/cases/([^/]+)', route)
            if match:
                scenario_name, case_name = match.groups()
                try:
                    bundle = scenario_bundle(f'{unquote(scenario_name)}/{unquote(case_name)}')
                except RegistryError as exc:
                    return self.respond({'error': _english_error(exc, 'Scenario or Case not found.')}, 404)
                return self.respond(bundle)
            match = re.fullmatch(r'/api/scenarios/([^/]+)', route)
            if match:
                try:
                    bundle = scenario_bundle(unquote(match[1]))
                except RegistryError as exc:
                    return self.respond({'error': _english_error(exc, 'Scenario not found.')}, 404)
                return self.respond(bundle)
            if route == '/api/runs':
                query = parse_qs(urlparse(self.path).query)
                scenario_filter = query.get('scenario', [None])[0]
                try:
                    entries = list_runs(
                        runs_root=runs_root(),
                        state_root=state_runs_root(),
                        scenario=scenario_filter,
                        active_ids=active_run_ids(),
                    )
                except ValueError as exc:
                    return self.respond({'error': str(exc)}, 400)
                return self.respond({'runs': entries})
            match = re.fullmatch(r'/api/runs/([A-Za-z0-9_-]{1,64})/artifacts', route)
            if match:
                return self.respond(artifacts(match[1]))
            match = re.fullmatch(r'/api/runs/([A-Za-z0-9_-]{1,64})/artifact', route)
            if match:
                rid = match[1]
                name = parse_qs(urlparse(self.path).query).get('path', [''])[0]
                return self.respond(
                    read_artifact(rid, name),
                    mime=mimetypes.guess_type(name)[0] or 'application/octet-stream',
                )
            match = re.fullmatch(r'/api/runs/([A-Za-z0-9_-]{1,64})', route)
            if match:
                return self.respond(snapshot(match[1]))
            match = re.fullmatch(r'/runs/([A-Za-z0-9_-]{1,64})/chat.html', route)
            if match:
                rid = match[1]
                run = runs_root() / rid
                if not run.is_dir() or run.is_symlink():
                    raise FileNotFoundError()
                ensure_run_html_artifacts(run, viewer_dir=_frontend_root() / 'viewer')
                path = run / 'artifacts' / 'chat.html'
                if not _regular_file(path):
                    raise FileNotFoundError()
                return self.respond(path.read_bytes(), mime='text/html; charset=utf-8')
            match = re.fullmatch(r'/runs/([A-Za-z0-9_-]{1,64})/trace.html', route)
            if match:
                rid = match[1]
                run = runs_root() / rid
                if not run.is_dir() or run.is_symlink():
                    raise FileNotFoundError()
                ensure_run_html_artifacts(run, viewer_dir=_frontend_root() / 'viewer')
                path = run / 'artifacts' / 'trace.html'
                if not _regular_file(path):
                    raise FileNotFoundError()
                page = path.read_text(encoding='utf-8')
                page = page.replace(f'./{VIEWER_DIR_NAME}/', '/viewer/')
                target = f'/runs/{rid}/trace.json'
                if 'data-trace-url=' in page:
                    page = re.sub(r'data-trace-url="[^"]*"', f'data-trace-url="{target}"', page, count=1)
                else:
                    page = page.replace('<html ', f'<html data-trace-url="{target}" ', 1)
                return self.respond(page.encode('utf-8'), mime='text/html; charset=utf-8')
            match = re.fullmatch(r'/runs/([A-Za-z0-9_-]{1,64})/trace.json', route)
            if match:
                path = runs_root() / match[1] / 'trace' / 'merged.json'
                if not _regular_file(path):
                    raise FileNotFoundError()
                return self.respond(path.read_bytes(), mime='application/json; charset=utf-8')
            match = re.fullmatch(r'/runs/(web_[a-f0-9]{16})/view/(.*)', route)
            if match:
                rid, name = match.groups()
                job_path(rid)
                if name == 'trace.json':
                    viewer_mod = _load_viewer_module(ROOT)
                    return self.respond(viewer_mod.load(ROOT / 'runs' / rid / 'trace/merged.json'))
                if name not in ('', 'app.js', 'styles.css', 'trace-model.js', 'message-links.js'):
                    raise FileNotFoundError()
                path = _frontend_root() / 'viewer' / (name or 'index.html')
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
            if route.startswith('/assets/'):
                assets_root = _docs_assets_root()
                path = (assets_root / route[len('/assets/'):]).resolve()
                if not path.is_relative_to(assets_root.resolve()) or not path.is_file(): raise FileNotFoundError()
                return self.respond(path.read_bytes(), mime=mimetypes.guess_type(str(path))[0] or 'application/octet-stream')
            if route == '/viewer/': route = '/viewer/index.html'
            if route == '/': route = '/TruLab.html'
            frontend_root = _frontend_root()
            path = (frontend_root / route.lstrip('/')).resolve()
            if not path.is_relative_to(frontend_root.resolve()) or not path.is_file(): raise FileNotFoundError()
            return self.respond(path.read_bytes(), mime=mimetypes.guess_type(str(path))[0] or 'application/octet-stream')
        except ValueError as exc:
            self.respond({'error': str(exc)}, 422)
        except FileNotFoundError:
            self.respond({'error': 'No record or page was found.'}, 404)
        except Exception:
            self.respond({'error': 'The request could not be read.'}, 500)

    def delete_run(self, rid):
        try:
            validate_run_id(rid)
        except ValueError as exc:
            return self.respond({'error': str(exc)}, 400)
        try:
            delete_run_bundle(
                rid,
                runs_root=runs_root(),
                state_root=state_runs_root(),
                is_active=rid in active_run_ids(),
            )
        except ValueError as exc:
            if 'currently active' in str(exc):
                return self.respond({'error': str(exc)}, 409)
            return self.respond({'error': str(exc)}, 400)
        except FileNotFoundError:
            return self.respond({'error': 'Run not found.'}, 404)
        PROCESSES.pop(rid, None)
        return self.respond({'deleted': True, 'run_id': rid})

    def do_DELETE(self):
        if not self.allowed(mutation=True):
            return self.respond({'error': 'Cross-site requests are not allowed.'}, 403)
        route = urlparse(self.path).path
        match = re.fullmatch(r'/api/runs/([A-Za-z0-9_-]{1,64})', route)
        if match:
            return self.delete_run(match[1])
        self.respond({'error': 'The endpoint does not exist.'}, 404)

    def do_POST(self):
        route = urlparse(self.path).path
        # Parsing Custom Code has no side effects, so it needs no mutation header.
        if not self.allowed(mutation=route != '/api/custom-code/parse'):
            return self.respond({'error': 'Cross-site requests are not allowed.'}, 403)
        match = re.fullmatch(r'/api/runs/([A-Za-z0-9_-]{1,64})/delete', route)
        if match:
            return self.delete_run(match[1])
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= MAX_BODY: return self.respond({'error': 'The request body is too large.'}, 413)
            data = json.loads(self.rfile.read(length))
            if route == '/api/custom-code/parse':
                source = data.get('source')
                if not isinstance(source, str):
                    return self.respond({'error': 'source must be a string.'}, 400)
                try:
                    result = parse_escape_hatch(source)
                except ValueError as exc:
                    return self.respond({'error': str(exc)}, 400)
                return self.respond({'ok': True, **result})
            if route == '/api/scenarios/save':
                try:
                    result = save_scenario_package(data)
                except NameConflict as exc:
                    return self.respond({'error': str(exc)}, 409)
                except BadRequest as exc:
                    return self.respond({'error': str(exc)}, 400)
                except RegistryError as exc:
                    return self.respond(
                        {'error': _english_error(exc, 'The scenario package is invalid.')},
                        400,
                    )
                return self.respond({'ok': True, **result})
            if route == '/api/runs':
                ready = readiness(data.get('runtime'))
                if not ready['ready']: return self.respond({'error': 'The run environment is not ready.', **ready}, 503)
                return self.respond(create_job(data.get('manifest'), data.get('api_key', ''), data.get('duration', 600),
                                               data.get('database'), data.get('runtime'), data.get('package_zip_base64'),
                                               data.get('scenario_ref')), 202)
            match = re.fullmatch(r'/api/runs/(web_[a-f0-9]{16})/stop', route)
            if match:
                job_path(match[1])
                proc = PROCESSES.get(match[1])
                if proc and proc.poll() is None: proc.terminate()
                return self.respond({'status': 'stopping'})
            self.respond({'error': 'The endpoint does not exist.'}, 404)
        except BadRequest as exc:
            self.respond({'error': str(exc)}, 400)
        except (ValueError, TypeError, AttributeError) as exc:
            # Validation messages do not echo credentials.
            self.respond({'error': str(exc) if not isinstance(exc, json.JSONDecodeError) else 'Invalid JSON'}, 422)
        except Exception:
            self.respond({'error': 'The run could not be created; check the scenario config and the run environment.'}, 422)


def serve_with_terminal(server):
    # Keep the UI available while the operator authenticates or renews access.
    os.environ['TRULAB_SESSION_ADMIN'] = '1'
    os.environ.pop('SUDO_ASKPASS', None)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        print('TruLab uses sudo to install the sandbox helper and run isolated agents. '
              'Your password is not saved. Keep this terminal open.', flush=True)
        while True:
            try:
                authorize_session()
                print('Sandbox ready. Select Environment in Quick Start.', flush=True)
            except (EnvError, subprocess.CalledProcessError) as exc:
                print(f'Sandbox unavailable. {exc}', flush=True)
            input('Press Return to renew access, or Ctrl+C to stop Quick Start.\n')
    except EOFError:
        pass
    finally:
        server.shutdown()
        thread.join()
        subprocess.run(['/usr/bin/sudo', '-k'])


def main():
    global RUNTIME_CONFIG, ALLOW_CUSTOM_HANDLER
    parser = argparse.ArgumentParser(prog="trulab-web", description="Start the TruLab web interface")
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--agent-runtimes', type=Path, help='Operator-provided Agent runtime bindings for this machine')
    auth = parser.add_mutually_exclusive_group()
    auth.add_argument('--setup', action='store_true', help='Install the sandbox helper and save the local admin password on disk')
    auth.add_argument('--session-admin', action='store_true', help='Use terminal sudo without saving the password (Python 3.11+)')
    parser.add_argument('--allow-custom-handler', action='store_true',
                        help='Allow scenarios to execute their own world/handler.py (disabled by default)')
    args = parser.parse_args()
    fe_root = _frontend_root()
    if not fe_root.is_dir() or not (fe_root / 'TruLab.html').is_file():
        parser.error(_missing_frontend_guidance(fe_root))
    if args.session_admin and (not sys.stdin.isatty() or sys.version_info < (3, 11)):
        parser.error('--session-admin needs an interactive terminal and Python 3.11 or later.')
    ALLOW_CUSTOM_HANDLER = bool(args.allow_custom_handler)
    if args.agent_runtimes:
        from trulab.runtime.router import load_config
        RUNTIME_CONFIG = load_config(args.agent_runtimes)
        runtime_specs()
    if args.setup:
        from trulab.runtime.environment import RunEnvironment
        print('Installing the project sandbox helper. The admin password stays in local state/admin-password (mode 0600) for the sandbox runtime; it is never sent to models.', flush=True)
        RunEnvironment(ROOT / 'runs/web_setup', ROOT / 'state').ensure_admin()
        print('Sandbox environment configured.', flush=True)
    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    print(f'TruLab Quick Start: http://localhost:{args.port}/quick-start.html', flush=True)
    try:
        if args.session_admin:
            serve_with_terminal(server)
        else:
            server.serve_forever()
    except KeyboardInterrupt: pass
    finally:
        server.server_close()
        for process in PROCESSES.values():
            if process.poll() is None: process.terminate()


if __name__ == '__main__': main()
