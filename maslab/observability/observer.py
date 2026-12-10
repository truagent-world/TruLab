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
from maslab.observability.event_trace import EventTrace
from maslab.observability.resources import resource_manifest, observe_dsh_event
from maslab.observability.export import export_snapshot, collect_native

CURRENT=ContextVar('trace_invocation',default=None)


def observed_reply(method):
    @wraps(method)
    def wrapped(self,aid,target,*args,**kwargs):
        observer=getattr(self,'observer',None)
        if observer is None:return method(self,aid,target,*args,**kwargs)
        observer.observe_target(target)
        scope={'agent_id':aid,'channel_id':target['id'],'invocation_id':str(uuid4()),
               'parent_channel_id':target.get('parentChannelId') or target['id'],
               'thread_id':target['id'] if target.get('type')=='thread' else None,
               'started':False,'outcome':'skipped'}
        scope['platform_task_id']=next((t['id'] for t in self.registry.read()['tasks'].values() if t['thread_id']==target['id']),None)
        token=CURRENT.set(scope)
        try:return method(self,aid,target,*args,**kwargs)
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
        path=self.directory/'trace/controller.events.jsonl'
        if path.exists():
            from maslab.observability.trace import Trace
            Trace(path,recover=True)  # Run controller lease is already held.
        self.trace=EventTrace(path,experiment_id=self.directory.name)
        for secret in secrets:self.trace.register_secret(secret)
        self._targets={}
        self._message_cursor={}
        self._read_errors={}
        self._last={};self._messages=set();self._published=set();self._system_publications=set();self._results={};self._lock=threading.RLock()
        self._requested=threading.Event();self._stopped=threading.Event();self._native={};self._worker=None
        from maslab.observability.trace import read_trace
        previous,_,_=read_trace(path)
        for event in previous:
            if event.get('type')=='result.saved' and event.get('data',{}).get('result_id'):
                self._results[event['data']['result_id']]={k:event.get(k) for k in ('agent_id','channel_id','invocation_id')}
                self._results[event['data']['result_id']]['source_run_id']=event.get('run_id')
            if event.get('type')=='message.sent' and event.get('data',{}).get('sender_type')=='system':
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
        s=CURRENT.get() or {}
        return {k:s[k] for k in ('agent_id','channel_id','invocation_id','platform_task_id') if k in s}

    def business(self):
        state=self.registry.read();name=state.get('scenario')
        folder=Path(__file__).resolve().parents[2]/'scenarios'/str(name)
        public=folder/'scenario.json'
        if public.is_file():
            manifest=json.loads(public.read_text())
            self.trace.scenario_id=manifest['id'];self.trace.scenario_version=manifest['version']
        else:
            self.trace.scenario_id=name
        return state

    def snapshot(self):
        with self._lock:
            state=self.business()
            current={b:copy.deepcopy(state[b]) for b in ('agents','groups','channels','tasks')}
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
        with self._lock:
            after={k:target.get(k) for k in ('id','name','type','parentChannelId','parentMessageId','archivedAt')}
            if self._targets.get(target['id'])!=after:
                self.trace.emit('channel.observed',channel_id=target['id'],data={'after':after,'time_semantics':'first_or_changed_observation_not_remote_commit'})
                self._targets[target['id']]=after
                self.request_export()

    def system_changed(self):
        self.snapshot();self.request_export()

    def command(self,line):
        self.trace.emit('user.command',data={'command':line.strip().split(' ',1)[0],
            'phase':'requested_not_confirmed_success'})

    def observe_messages(self,rows,target_id,parent_id):
        changed=False
        with self._lock:
            for row in rows:
                key=(target_id,str(row.get('id') or row.get('seq')))
                if key in self._messages:continue
                self._messages.add(key);changed=True
                self._message_cursor[target_id]=max(self._message_cursor.get(target_id,0),int(row.get('seq') or 0))
                self.trace.emit('message.received',channel_id=target_id,data={'message_id':row.get('id'),
                    'seq':row.get('seq'),'sender':row.get('senderId'),'content':row.get('content') or row.get('text') or row.get('body'),
                    'server_created_at':row.get('createdAt'),'parent_channel_id':parent_id,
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
            self.observe_messages(rows,tid,target.get('parentChannelId') or tid)

    @contextmanager
    def attempt(self,aid,target,prompt,session_id,run,manifest,task,*,runtime_kind='dsh'):
        scope=CURRENT.get()
        if scope is None:raise RuntimeError('Trace attempt requires an invocation scope')
        self.snapshot()
        if not scope['started']:
            self.trace.begin_invocation(**self.meta());scope['started']=True
            self.trace.emit('agent.state_changed',**self.meta(),data={'from':None,'to':'running'})
        attempt_id=str(uuid4());state=self.registry.read();agent=state['agents'][aid]
        self.trace.emit('context.prepared',**self.meta(),session_id=session_id,data={
            'agent_name':agent['name'],'channel_name':state['channels'][scope['parent_channel_id']]['name']+(' / Thread' if scope['thread_id'] else ''),
            'target_id':target['id'],'parent_channel_id':scope['parent_channel_id'],'thread_id':scope['thread_id'],
            'platform_task_id':task.get('id') if task else None,'attempt_id':attempt_id,
            'prompt':prompt,'prompt_sha256':hashlib.sha256(prompt.encode()).hexdigest(),'message_slice':manifest,
            'cwd':str(run.cwd),'authorized_directories':[str(p) for p in run.add_dirs],
            'resource_manifest':resource_manifest([run.cwd,*run.add_dirs]),'resources_read':'not_observed',
            'runtime_kind':runtime_kind,'resumed':bool(session_id),'prior_session_context':'retained_by_runtime_not_reinjected' if session_id else None})
        self.trace.emit('harness.started',**self.meta(),session_id=session_id,data={'attempt_id':attempt_id,'resume_requested':bool(session_id),'runtime_kind':runtime_kind})
        native_session=[session_id]
        # Reader callbacks execute on a different thread: capture the explicit IDs now.
        captured=self.meta()
        def reader_sink(raw):
            if runtime_kind != 'dsh':
                from maslab.observability.runtime_events import observe_runtime_event
                if raw.get('type') == 'session' and isinstance(raw.get('id'), str):
                    native_session[0] = raw['id']
                observe_runtime_event(self.trace, raw, captured, attempt_id, runtime_kind, native_session[0])
                return
            from maslab.runtime.harness import extract_dsh_session_id
            native_session[0]=extract_dsh_session_id(json.dumps(raw)) or native_session[0]
            observe_dsh_event(self.trace,raw,captured,attempt_id,native_session[0])
        result=[None]
        try:
            yield reader_sink,result
            value=result[0]
            self.trace.emit('harness.session_bound',**self.meta(),session_id=value.session_id,data={'attempt_id':attempt_id})
            self.trace.emit('harness.ended',**self.meta(),session_id=value.session_id,data={'attempt_id':attempt_id,'outcome':'succeeded'})
            scope['outcome']='result_saved'
        except BaseException as exc:
            outcome='cancelled' if isinstance(exc,(KeyboardInterrupt,SystemExit)) or type(exc).__name__=='HarnessStopped' else getattr(exc,'reason','failed')
            self.trace.emit('harness.ended',**self.meta(),session_id=getattr(exc,'session_id',None) or session_id,
                data={'attempt_id':attempt_id,'outcome':outcome,'error_type':type(exc).__name__,
                      'exit_code':getattr(exc,'returncode',None),'stream_complete':getattr(exc,'stream_complete',None)})
            raise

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
        if pending['body'] and pending['id'] not in self._published:
            self.trace.emit('message.sent',**meta,data={'agent_name':self.registry.read()['agents'][aid]['name'],
                'content':pending['body'],'receipt':receipt,'result_id':pending['id'],'origin':origin,
                'parent_channel_id':target.get('parentChannelId') or target['id']})
            self._published.add(pending['id'])
        if scope and scope['started']:scope['outcome']='succeeded' if pending['body'] else 'no_reply'
        self.request_export()

    def system_publication(self,channel_id,body,receipt,**metadata):
        mid=receipt.get('messageId') or receipt.get('id')
        key=(channel_id,mid)
        with self._lock:
            if mid and key in self._system_publications:return
            self.trace.emit('message.sent',channel_id=channel_id,data={'sender':'system','sender_type':'system',
                'content':body,'receipt':receipt,**metadata})
            if mid:self._system_publications.add(key)
        self.request_export()

    def human_message(self,target,body,receipt):
        self.trace.emit('message.sent',channel_id=target['id'],data={'sender':'human','content':body,'receipt':receipt,
            'parent_channel_id':target.get('parentChannelId') or target['id']})
        self.request_export()

    def event_message(self,channel_id,body,receipt,**metadata):
        self.trace.emit('message.sent',channel_id=channel_id,data={'sender':'scheduled_event','sender_type':'scheduled_event',
            'content':body,'receipt':receipt,'parent_channel_id':channel_id,**metadata})
        self.request_export()

    def event_fired(self,detail):
        self.trace.emit('scenario.event_fired',channel_id=detail.get('channel_id'),
            platform_task_id=detail.get('task_id'),data=detail)
        self.request_export()

    def service_resource_call(self,aid,op,*,ok,mutated=False,error_code=None,target_keys=(),error=None,details=None,concurrency_signals=()):
        scope=CURRENT.get()
        meta=self.meta() if scope and scope['started'] and (aid is None or scope.get('agent_id')==aid) else {'agent_id':aid}
        data={'op':op,'ok':bool(ok),'mutated':bool(mutated),'target_keys':list(target_keys)}
        if error_code:data['error_code']=error_code
        if error:data['error']=str(error)[:400]
        if details:data['details']=details
        if concurrency_signals:data['concurrency_signals']=list(concurrency_signals)
        self.trace.emit('resource.service_called',**meta,data=data)
        self.request_export()

    def request_export(self):self._requested.set()

    def _export_loop(self):
        while not self._stopped.is_set():
            if not self._requested.wait(5):continue
            self._requested.clear()
            try:
                output,self._native=export_snapshot(self.directory,sudo_read=bool(os.environ.get('SUDO_ASKPASS')),cached_native=self._native)
                if output['auto_merge']['state']=='partial':
                    self._stopped.wait(5);self._requested.set()
            except Exception as exc:
                from maslab.observability.export import atomic_json
                atomic_json(self.directory/'trace/status.json',{'state':'error','error_type':type(exc).__name__,'error':str(exc)})
                self._stopped.wait(5);self._requested.set()

    def close(self,reason='controller_exit'):
        self.snapshot();self.trace.close(reason);self._stopped.set();self._requested.set()
        if self._worker:self._worker.join(timeout=2)
        # Do not race a still-running private-log collector; it will publish its own snapshot.
        try:
            # Final controller snapshot is immediate; a busy worker refreshes the source again before publishing.
            export_snapshot(self.directory,cached_native=self._native,collector=(lambda *a,**k:self._native) if self._worker and self._worker.is_alive() else collect_native,sudo_read=bool(os.environ.get('SUDO_ASKPASS')))
        except Exception:pass
