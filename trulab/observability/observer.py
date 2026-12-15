"""Detailed trace sidecar; does not replace the Run registry or operational event log."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import copy
import hashlib
import json
import os
from pathlib import Path
import threading
from uuid import uuid4
from trulab.runtime.environment import session_admin
from trulab.observability.event_trace import EventTrace
from trulab.observability.resources import resource_manifest, observe_dsh_event, resource_kind_for
from trulab.observability.export import export_snapshot

CURRENT=ContextVar('trace_invocation',default=None)


def _scope_data(fields):
    return {
        'channel_id': fields['channel_id'],
        'channel_name': fields['channel_name'],
        'channel_kind': fields['channel_kind'],
        'platform_task_id': fields['platform_task_id'],
        'target_id': fields['target_id'],
    }


def turn_workspace_roots(sandbox_root=None, readonly_roots=()):
    """Sandbox cwd plus readonly workspace projections. No shared directory layout is assumed."""
    roots = []
    if sandbox_root:
        roots.append({'role': 'sandbox', 'path': str(sandbox_root)})
    for root in readonly_roots or ():
        roots.append({'role': 'readonly_workspace', 'path': str(root)})
    return roots


def observed_reply(method):
    @wraps(method)
    def wrapped(self, aid, *args, **kwargs):
        observer=getattr(self,'observer',None)
        if observer is None:return method(self,aid,*args,**kwargs)
        target = args[0] if args else kwargs.get('target')
        if target is not None:
            observer.observe_target(target)
        fields=observer.channel_scope(target['id'] if target else None, target)
        scope={'agent_id':aid,'channel_id':fields['channel_id'],'invocation_id':str(uuid4()),
               'platform_task_id':fields['platform_task_id'],
               'channel_name':fields['channel_name'],'channel_kind':fields['channel_kind'],
               'target_id':fields['target_id'],
               'started':False,'outcome':'skipped'}
        token=CURRENT.set(scope)
        try:return method(self,aid,*args,**kwargs)
        except BaseException as exc:
            scope['outcome']='publication_failed' if scope['outcome']=='publication_failed' else ('cancelled' if isinstance(exc,(KeyboardInterrupt,SystemExit)) or type(exc).__name__=='HarnessStopped' else getattr(exc,'reason','failed'))
            raise
        finally:
            if scope['started']:
                observer.trace.emit('agent.state_changed',**observer.meta(),data={'from':'running','to':'stopped','outcome':scope['outcome']})
                observer.trace.end_invocation(scope['outcome'],**observer.meta())
            CURRENT.reset(token);observer.snapshot();observer.request_export()
    return wrapped


class Observer:
    def __init__(self,registry, *, start_worker=True, secrets=()):
        self.registry=registry;self.directory=registry.directory
        self.runtime_dir = None
        path=self.directory/'trace/controller.events.jsonl'
        if path.exists():
            from trulab.observability.trace import Trace
            Trace(path,recover=True)  # Run controller lease is already held.
        self.trace=EventTrace(path,experiment_id=self.directory.name)
        for secret in secrets:self.trace.register_secret(secret)
        self._targets={}
        self._active_turns={}
        self._message_cursor={}
        self._read_errors={}
        self._last={};self._messages=set();self._published=set();self._system_publications=set();self._results={};self._lock=threading.RLock()
        self._requested=threading.Event();self._stopped=threading.Event();self._native={};self._worker=None
        from trulab.observability.trace import read_trace
        previous,_,_=read_trace(path)
        for event in previous:
            if event.get('type')=='result.saved' and event.get('data',{}).get('result_id'):
                self._results[event['data']['result_id']]={k:event.get(k) for k in ('agent_id','channel_id','invocation_id')}
                self._results[event['data']['result_id']]['source_run_id']=event.get('run_id')
            if event.get('type')=='message.sent' and event.get('data',{}).get('sender_type') in ('scheduled_event','system'):
                receipt=event['data'].get('receipt') or {}
                mid=receipt.get('messageId') or receipt.get('id')
                if mid:self._system_publications.add((event.get('channel_id'),mid))
            if event.get('type')=='message.sent' and event.get('data',{}).get('result_id'):
                self._published.add(event['data']['result_id'])
        self.snapshot()
        if start_worker:
            self._worker=threading.Thread(target=self._export_loop,name='trace-snapshot',daemon=True);self._worker.start()
            self.request_export()

    def meta(self):
        scope=CURRENT.get() or {}
        out={}
        for key in ('agent_id','channel_id','invocation_id','platform_task_id'):
            if key in scope:
                out[key]=scope[key]
        for key in ('channel_kind','channel_name'):
            if scope.get(key):
                out[key]=scope[key]
        return out

    def channel_scope(self, channel_id, target=None):
        """Flat Channel scope: kind is task or collab, and the bound task id when one exists."""
        if channel_id is None:  # Claim turns have no channel or assigned task.
            return dict(channel_id=None, channel_name=None, channel_kind=None,
                        platform_task_id=None, target_id=None)
        state=self.registry.read()
        channels=state.get('channels') or {}
        tasks=state.get('tasks') or {}
        meta=channels.get(channel_id) or {}
        if not isinstance(meta, dict):
            meta={}
        name=meta.get('name')
        if not name and isinstance(target, dict):
            name=target.get('name')
        kind=meta.get('kind')
        if kind not in ('task','collab') and isinstance(target, dict) and target.get('kind') in ('task','collab'):
            kind=target.get('kind')
        if kind not in ('task','collab'):
            kind='collab'
        task_id=meta.get('task_id')
        if not task_id and isinstance(target, dict):
            task_id=target.get('task_id')
        if not task_id:
            task_id=next((task.get('id') for task in tasks.values() if isinstance(task, dict) and task.get('channel_id')==channel_id), None)
        return {
            'channel_id': channel_id,
            'channel_name': name or channel_id,
            'channel_kind': kind,
            'platform_task_id': task_id,
            'target_id': channel_id,
        }

    def business(self):
        from trulab.paths import scenarios_root

        state=self.registry.read();name=state.get('scenario')
        folder=scenarios_root()/str(name)
        public=folder/'scenario.json'
        if public.is_file():
            manifest=json.loads(public.read_text())
            self.trace.scenario_id=manifest['id'];self.trace.scenario_version=manifest['version']
        else:
            self.trace.scenario_id=name
        return state

    def snapshot(self):
        state=self.business()
        current={b:copy.deepcopy(state[b]) for b in ('agents','groups','channels','tasks')}
        with self._lock:
            # Pending private result bodies are deliberately not included in system snapshots.
            if not self._last:self.trace.emit('registry.snapshot',data={'snapshot':current})
            else:
                for bucket,items in current.items():
                    for key in set(items)|set(self._last.get(bucket,{})):
                        before=self._last.get(bucket,{}).get(key);after=items.get(key)
                        if before!=after:
                            self.trace.emit('channel.registry_changed' if bucket=='channels' else 'registry.changed',
                                channel_id=key if bucket=='channels' else None,
                                data={'bucket':bucket,'id':key,'before':before,'after':after,'semantics':'post_operation_observation_not_registry_commit_time'})
            self._last=current

    def legacy(self,event):
        if event.get('op') in {'task_changed','task_failed','work_failed'}:
            self.trace.emit('task.state_changed' if event['op']=='task_changed' else 'operation.failed',
                agent_id=event.get('agent_id'),platform_task_id=event.get('task_id'),data={**event,'platform_task_id':event.get('task_id')})
        self.snapshot();self.request_export()

    def observe_target(self,target):
        fields=self.channel_scope(target['id'], target)
        meta=(self.registry.read().get('channels') or {}).get(target['id']) or {}
        after={'id':fields['channel_id'],'name':fields['channel_name'],'kind':fields['channel_kind'],'task_id':fields['platform_task_id']}
        if isinstance(meta, dict) and 'adhoc' in meta:
            after['adhoc']=bool(meta.get('adhoc'))
        changed=False
        with self._lock:
            if self._targets.get(target['id'])!=after:
                self.trace.emit('channel.observed',channel_id=fields['channel_id'],
                    platform_task_id=fields['platform_task_id'],channel_kind=fields['channel_kind'],
                    channel_name=fields['channel_name'],
                    data={'after':after,'time_semantics':'first_or_changed_observation_not_remote_commit',**_scope_data(fields)})
                self._targets[target['id']]=after
                changed=True
        if changed:
            self.request_export()

    def system_changed(self):
        self.snapshot();self.request_export()

    def command(self,line):
        self.trace.emit('user.command',data={'command':line.strip().split(' ',1)[0],
            'phase':'requested_not_confirmed_success'})

    def observe_messages(self,rows,target_id,*_unused):
        changed=False
        fields=self.channel_scope(target_id)
        with self._lock:
            for row in rows:
                key=(target_id,str(row.get('id') or row.get('seq')))
                if key in self._messages:continue
                self._messages.add(key);changed=True
                self._message_cursor[target_id]=max(self._message_cursor.get(target_id,0),int(row.get('seq') or 0))
                self.trace.emit('message.received',channel_id=target_id,
                    platform_task_id=fields['platform_task_id'],channel_kind=fields['channel_kind'],
                    channel_name=fields['channel_name'],
                    data={'message_id':row.get('id'),
                    'seq':row.get('seq'),'sender':row.get('senderId'),'content':row.get('content') or row.get('text') or row.get('body'),
                    'server_created_at':row.get('createdAt'),
                    **_scope_data(fields),
                    'sender_type':'system' if row.get('messageType')=='system' or row.get('senderType')=='system' else row.get('senderType'),
                    'message_type':row.get('messageType'),'mentions':row.get('mentions'),
                    'time_semantics':'controller_first_observation_not_publication'})

        if changed:self.request_export()

    def scan_messages(self,client,targets):
        # Independent of auto-run/keys: collect Run messages even when no model replies.
        for target in targets:
            tid=target['id'];self.observe_target(target)
            try:
                rows=client.messages(tid,self._message_cursor.get(tid,0))
            except Exception as exc:
                error=type(exc).__name__
                if self._read_errors.get(tid)!=error:
                    self.trace.emit('channel.read_failed',channel_id=tid,data={'error_type':error})
                    self._read_errors[tid]=error;self.request_export()
                continue
            if tid in self._read_errors:
                self.trace.emit('channel.read_recovered',channel_id=tid);del self._read_errors[tid]
            self.observe_messages(rows,tid)

    def observe_turn_prepared(self, aid, channel_id, *, sandbox_root=None, workspace_roots=(), session_id=None, platform_task_id=None):
        """Record the sandbox and readonly workspace roots visible to this turn."""
        fields=self.channel_scope(channel_id)
        if platform_task_id:
            fields['platform_task_id']=platform_task_id
        roots=turn_workspace_roots(sandbox_root, workspace_roots)
        data={**_scope_data(fields),'workspace_roots':roots}
        self.trace.emit('turn.prepared',agent_id=aid,channel_id=channel_id,session_id=session_id,
            platform_task_id=fields['platform_task_id'],channel_kind=fields['channel_kind'],
            channel_name=fields['channel_name'],data=data)
        self.request_export()
        return data

    @contextmanager
    def attempt(self,aid,target,prompt,session_id,run,manifest,task,*,runtime_kind='dsh'):
        scope=CURRENT.get()
        if scope is None:raise RuntimeError('Trace attempt requires an invocation scope')
        self.snapshot()
        fields=self.channel_scope(scope['channel_id'], target)
        if task and task.get('id'):
            fields['platform_task_id']=task['id']
        scope['platform_task_id']=fields['platform_task_id']
        scope['channel_name']=fields['channel_name']
        scope['channel_kind']=fields['channel_kind']
        scope['target_id']=fields['target_id']
        if not scope['started']:
            self.trace.begin_invocation(**self.meta());scope['started']=True
            self.trace.emit('agent.state_changed',**self.meta(),data={'from':None,'to':'running'})
        attempt_id=str(uuid4());state=self.registry.read();agent=state['agents'][aid]
        readonly=tuple(getattr(run,'add_dirs',()) or ())
        prepared=self.observe_turn_prepared(aid,scope['channel_id'],sandbox_root=getattr(run,'cwd',None),workspace_roots=readonly,session_id=session_id,platform_task_id=fields['platform_task_id'])
        self.trace.emit('context.prepared',**self.meta(),session_id=session_id,data={
            'agent_name':agent['name'],**_scope_data(fields),
            'attempt_id':attempt_id,
            'prompt':prompt,'prompt_sha256':hashlib.sha256(prompt.encode()).hexdigest(),'message_slice':manifest,
            'cwd':str(run.cwd),'authorized_directories':[str(p) for p in readonly],
            'workspace_roots':prepared['workspace_roots'],
            'resource_manifest':resource_manifest([run.cwd,*readonly]),'resources_read':'not_observed',
            'runtime_kind':runtime_kind,'resumed':bool(session_id),'prior_session_context':'retained_by_runtime_not_reinjected' if session_id else None})
        self.trace.emit('harness.started',**self.meta(),session_id=session_id,data={'attempt_id':attempt_id,'resume_requested':bool(session_id),'runtime_kind':runtime_kind})
        native_session=[session_id]
        # Reader callbacks execute on a different thread: capture the explicit IDs now.
        captured=self.meta()
        def reader_sink(raw):
            if runtime_kind != 'dsh':
                from trulab.observability.runtime_events import observe_runtime_event
                if raw.get('type') == 'session' and isinstance(raw.get('id'), str):
                    native_session[0] = raw['id']
                observe_runtime_event(self.trace, raw, captured, attempt_id, runtime_kind, native_session[0])
                return
            from trulab.runtime.harness import extract_dsh_session_id
            native_session[0]=extract_dsh_session_id(json.dumps(raw)) or native_session[0]
            observe_dsh_event(self.trace,raw,captured,attempt_id,native_session[0])
        result=[None]
        with self._lock:
            self._active_turns[aid] = {**captured, 'started': True}
        try:
            yield reader_sink,result
            value=result[0]
            self.trace.emit('harness.session_bound',**self.meta(),session_id=value.session_id,data={'attempt_id':attempt_id})
            self.trace.emit('harness.ended',**self.meta(),session_id=value.session_id,data={'attempt_id':attempt_id,'outcome':'succeeded'})
            scope['outcome']='result_saved'
        except BaseException as exc:
            outcome='cancelled' if isinstance(exc,(KeyboardInterrupt,SystemExit)) or type(exc).__name__=='HarnessStopped' else getattr(exc,'reason','failed')
            self.trace.emit('harness.ended',**self.meta(),session_id=getattr(exc,'session_id',None) or native_session[0],
                data={'attempt_id':attempt_id,'outcome':outcome,'error_type':type(exc).__name__,
                      'reason':getattr(exc,'reason',None),
                      'exit_code':getattr(exc,'returncode',None),'stream_complete':getattr(exc,'stream_complete',None)})
            raise
        finally:
            with self._lock:
                self._active_turns.pop(aid, None)

    @contextmanager
    def world_scope(self, aid):
        # TaskServer handles requests on separate threads. Capture the Agent's
        # single active turn at dispatch, without holding a lock during world I/O.
        with self._lock:
            scope = self._active_turns.get(aid)
        token = CURRENT.set(scope)
        try:
            yield
        finally:
            CURRENT.reset(token)

    def archive_read(self):
        scope = CURRENT.get()
        if scope and scope['started']:
            scope['outcome'] = 'no_reply'

    def saved(self,result_id):
        s=CURRENT.get()
        if s:
            self._results[result_id]={**self.meta(),'source_run_id':self.trace.run_id}
            self.trace.emit('result.saved',**self.meta(),data={'result_id':result_id})

    @contextmanager
    def submission(self,aid,target,pending):
        meta=self.meta() if CURRENT.get() and CURRENT.get()['started'] else {'agent_id':aid,'channel_id':target['id']}
        self.trace.emit('message.submit_started',**meta,data={'result_id':pending['id']})
        try:yield
        except Exception as exc:
            if CURRENT.get():CURRENT.get()['outcome']='publication_failed'
            fail_data={'result_id':pending['id'],'error_type':type(exc).__name__}
            if getattr(exc,'code',None):fail_data['error_code']=exc.code
            if getattr(exc,'status',None) is not None:fail_data['http_status']=exc.status
            self.trace.emit('message.submit_failed',**meta,data=fail_data)
            raise

    def delivered(self,aid,target,pending,receipt):
        scope=CURRENT.get();origin=self._results.get(pending['id'],{})
        meta=self.meta() if scope and scope['started'] else ({k:origin[k] for k in ('agent_id','channel_id','invocation_id')} if origin.get('source_run_id')==self.trace.run_id else {'agent_id':aid,'channel_id':target['id']})
        fields=self.channel_scope(target['id'], target)
        if pending['body'] and pending['id'] not in self._published:
            sent=dict(meta)
            sent.setdefault('platform_task_id', fields['platform_task_id'])
            sent['channel_kind']=fields['channel_kind']
            sent['channel_name']=fields['channel_name']
            self.trace.emit('message.sent',**sent,
                data={'agent_name':self.registry.read()['agents'][aid]['name'],
                'content':pending['body'],'receipt':receipt,'result_id':pending['id'],'origin':origin,
                **_scope_data(fields)})
            self._published.add(pending['id'])
        if scope and scope['started']:scope['outcome']='succeeded' if pending['body'] else 'no_reply'
        self.request_export()

    def system_publication(self,channel_id,body,receipt,**metadata):
        mid=receipt.get('messageId') or receipt.get('id')
        key=(channel_id,mid)
        fields=self.channel_scope(channel_id)
        with self._lock:
            if mid and key in self._system_publications:return
            self.trace.emit('message.sent',channel_id=channel_id,
                platform_task_id=metadata.get('platform_task_id') or fields['platform_task_id'],
                channel_kind=fields['channel_kind'],channel_name=fields['channel_name'],
                data={'sender':'system','sender_type':'system',
                'content':body,'receipt':receipt,**_scope_data(fields),**metadata})
            if mid:self._system_publications.add(key)
        self.request_export()

    def human_message(self,target,body,receipt):
        fields=self.channel_scope(target['id'], target)
        self.trace.emit('message.sent',channel_id=target['id'],platform_task_id=fields['platform_task_id'],
            channel_kind=fields['channel_kind'],channel_name=fields['channel_name'],
            data={'sender':'human','content':body,'receipt':receipt,**_scope_data(fields)})
        self.request_export()

    def event_message(self,channel_id,body,receipt,**metadata):
        self.system_publication(channel_id, body, receipt, sender='scheduled_event',
                                sender_type='scheduled_event', **metadata)

    def event_fired(self,detail):
        self.trace.emit('scenario.event_fired',channel_id=detail.get('channel_id'),
            platform_task_id=detail.get('task_id'),data=detail)
        self.request_export()

    def observe_workspace_fs_changed(self, workspace, actor, *, created=(), modified=(), deleted=(), changes=(), concurrency_signals=(), agent_id=None):
        """Record a turn-boundary filesystem diff for one shared writable workspace."""
        meta = self.meta()
        if agent_id:
            meta['agent_id'] = agent_id
        data = {
            'workspace': workspace,
            'actor': actor,
            'created': list(created),
            'modified': list(modified),
            'deleted': list(deleted),
            'changes': [dict(change) for change in (changes or ())],
            'concurrency_signals': [dict(signal) for signal in (concurrency_signals or ())],
        }
        self.trace.emit('workspace.fs_changed', **meta, data=data)
        self.request_export()
        return data

    def observe_service_call(self,aid,op,*,ok,mutated=False,error_code=None,target_keys=(),error=None,details=None,concurrency_signals=(),resource_kind=None,revisions=()):
        scope=CURRENT.get()
        meta=self.meta() if scope and scope['started'] and (aid is None or scope.get('agent_id')==aid) else {'agent_id':aid}
        data={'op':op,'ok':bool(ok),'mutated':bool(mutated),'target_keys':list(target_keys)}
        kind=resource_kind_for(op, resource_kind)
        if kind:
            data['resource_kind']=kind
        if error_code:data['error_code']=error_code
        if error:data['error']=str(error)[:400]
        if details:data['details']=details
        if ok and revisions:data['revisions']=list(revisions)
        if concurrency_signals:data['concurrency_signals']=list(concurrency_signals)
        self.trace.emit('resource.service_called',**meta,data=data)
        self.request_export()
        return data

    def service_resource_call(self,aid,op,*,ok,mutated=False,error_code=None,target_keys=(),error=None,details=None,concurrency_signals=(),resource_kind=None,revisions=()):
        """Dispatch entry used by the controller. Records the same flat service event."""
        return self.observe_service_call(aid,op,ok=ok,mutated=mutated,error_code=error_code,target_keys=target_keys,error=error,details=details,concurrency_signals=concurrency_signals,resource_kind=resource_kind,revisions=revisions)

    def request_export(self):self._requested.set()

    def _export_loop(self):
        while not self._stopped.is_set():
            if not self._requested.wait(5):continue
            if self._stopped.is_set():break
            self._requested.clear()
            try:
                output,self._native=export_snapshot(self.directory,runtime_dir=self.runtime_dir,sudo_read=session_admin() or bool(os.environ.get('SUDO_ASKPASS')),cached_native=self._native)
                if output['auto_merge']['state']=='partial':
                    self._stopped.wait(5);self._requested.set()
            except Exception as exc:
                from trulab.observability.export import atomic_json
                atomic_json(self.directory/'trace/status.json',{'state':'error','error_type':type(exc).__name__,'error':str(exc)})
                self._stopped.wait(5);self._requested.set()

    def close(self,reason='controller_exit'):
        self.snapshot();self.trace.close(reason);self._stopped.set();self._requested.set()
        # A snapshot started before the final turn cannot publish over its usage.
        if self._worker:self._worker.join()
        try:
            export_snapshot(self.directory, runtime_dir=self.runtime_dir, cached_native=self._native,
                            sudo_read=session_admin() or bool(os.environ.get('SUDO_ASKPASS')))
        except Exception as exc:
            from trulab.observability.export import atomic_json
            atomic_json(self.directory/'trace/status.json',{'state':'error','error_type':type(exc).__name__,'error':str(exc)})
