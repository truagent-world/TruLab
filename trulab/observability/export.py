"""Automatic, atomic analysis snapshots. Raw operational and private logs are unchanged."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from trulab.runtime.environment import session_admin
from trulab.observability.format import load
from trulab.observability.merge import attempts, merge, TYPES, redact


def atomic_json(path, payload):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix='.'+path.name+'.',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            json.dump(payload,f,ensure_ascii=False,indent=2);f.flush();os.fsync(f.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)


def _zstd_bin():
    found = shutil.which('zstd')
    if found:
        return found
    for candidate in ('/usr/bin/zstd', '/usr/local/bin/zstd', '/opt/homebrew/bin/zstd'):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    raise RuntimeError('zstd binary not found; install zstd (e.g. apt-get install -y zstd or brew install zstd)')


def sandbox_root(directory):
    """v3 native dsh homes live at sandboxes/<agent_id>/sessions/<channel_id>/."""
    return Path(directory) / 'sandboxes'


def _matches_session(path, root, required):
    path=Path(path).resolve();root=Path(root).resolve()
    if not path.is_relative_to(root):
        return False
    parts=path.relative_to(root).parts
    if 'sessions' not in parts:
        return False
    tail=parts[parts.index('sessions')+1:-1]
    return any(part in required for part in tail)


def collect_native(controller, root, *, sudo_read=False):
    required={a['session_id'] for a in attempts(controller['events'])}
    if not required:return {}
    root=Path(root).resolve();prefix=['/usr/bin/sudo', '-n' if session_admin() else '-A'] if sudo_read else []
    paths=subprocess.check_output(prefix+['/usr/bin/find',str(root),'-name','session.v4.jsonl.zstd','-type','f'],text=True,timeout=30).splitlines()
    native={};zstd=_zstd_bin()
    for name in paths:
        path=Path(name)
        if not _matches_session(path, root, required):continue
        parts=path.resolve().relative_to(root).parts
        tail=parts[parts.index('sessions')+1:-1]
        session_id=next(part for part in reversed(tail) if part in required)
        raw=subprocess.check_output(prefix+[zstd,'-dcq',str(path)],stderr=subprocess.DEVNULL,timeout=30)
        records=[json.loads(line) for line in raw.splitlines() if line.strip()]
        native.setdefault(session_id,[]).extend(redact(e) for e in records if isinstance(e,dict) and e.get('type') in TYPES)
    # export_snapshot marks missing sessions as partial after merging the readable ones.
    return native


def export_snapshot(directory, *, sudo_read=False, collector=collect_native, cached_native=None, runtime_dir=None):
    directory=Path(directory);source=directory/'trace/controller.events.jsonl'
    controller=load(source)
    native=dict(cached_native or {});error=None
    native_path=directory/'trace/native-sessions.json'
    if native_path.exists():
        for sid,records in json.loads(native_path.read_text()).items():
            native.setdefault(sid,records)
    try:
        native.update(collector(controller,sandbox_root(runtime_dir or directory),sudo_read=sudo_read))
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as exc:
        error=type(exc).__name__+': '+str(exc)
    # The source may have advanced during private-log decompression.
    controller=load(source)
    required={a['session_id'] for a in attempts(controller['events'])}
    if required-set(native) and not error:error='Additional completed native sessions are pending collection'
    output=merge(controller,native)
    previous_path=directory/'trace/merged.json'
    if error and previous_path.exists():
        previous=json.loads(previous_path.read_text())
        known={(e.get('run_id'),e['event_id']) for e in output['events']}
        allowed={e.get('run_id') for e in controller['events']}
        output['events'].extend(e for e in previous.get('events',[]) if e.get('source')=='dsh' and e.get('run_id') in allowed and (e.get('run_id'),e['event_id']) not in known)
        output['events'].sort(key=lambda e:e.get('occurred_at') or e.get('observed_at') or '')
        output['merge_stats']['retained_prior_native_events']=sum(e.get('source')=='dsh' for e in output['events'])-sum(e.get('source')=='dsh' for e in controller['events'])-output['merge_stats']['native_events']
    output['label']=directory.name
    output['auto_merge']={'enabled':True,'state':'partial' if error else 'ready',
        'error':error,'semantics':'completed_mapped_attempts_only',
        'raw_operational_log':'events.jsonl','canonical_log':'trace/controller.events.jsonl'}
    if error:output['warnings'].append('Native logs are not readable yet; the controller events and readable native records are included, and reading will be retried automatically. '+error)
    atomic_json(native_path,redact(native))
    atomic_json(directory/'trace/merged.json',output)
    from trulab.observability.usage import save_usage
    save_usage(directory, output['events'], partial=bool(error or controller['integrity']['truncated_final_record']))
    from datetime import datetime,timezone
    atomic_json(directory/'trace/status.json',{**output['auto_merge'],'updated_at':datetime.now(timezone.utc).isoformat(),'event_count':len(output['events'])})
    try:
        from trulab.observability.run_artifacts import ensure_run_html_artifacts
        ensure_run_html_artifacts(directory)
    except Exception:
        # The trace snapshot is authoritative; HTML rendering must never make
        # an otherwise successful export fail.
        pass
    return output,native
