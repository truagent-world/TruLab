"""Isolated local web Run worker. Credentials enter only over stdin."""
from __future__ import annotations
import json
import signal
import sys
from pathlib import Path


def main():
    request = json.loads(sys.stdin.readline())
    from maslab.runtime.secrets import normalize_api_key
    raw_key = request.pop('api_key', '')
    from maslab.runtime.catalog import normalize_key, selection
    chosen = selection(request['model']) if request.get('model') else None
    key = normalize_key(raw_key, chosen['provider']) if chosen else normalize_api_key(raw_key) if raw_key else ''
    root = Path(request['job'])
    run = Path('runs') / root.name
    session = None
    stage = "创建实验空间"

    def status(state, **extra):
        target = root / 'status.json'
        temporary = root / 'status.tmp'
        temporary.write_text(json.dumps({'run_id': root.name, 'status': state, **extra}, ensure_ascii=False))
        temporary.replace(target)

    def stop(*_):
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, stop)
    try:
        status('initializing')
        from maslab.engine.controller import RunController
        from maslab.runtime.harness import DshHarness
        from maslab.engine.repl import connect, _loop
        from maslab.scenario import initialize
        def no_prompt(_):
            raise RuntimeError('请先在终端完成隔离环境的管理员权限配置')
        from maslab.runtime.router import for_run
        harness = for_run(run, request['runtimes']) if request.get('runtimes') else DshHarness()
        session = RunController(connect(), harness, run, create=True, read_secret=no_prompt)
        stage = "准备隔离环境"
        note = session.prepare_admin()
        if note:
            raise RuntimeError(note)
        stage = '初始化场景'
        initialize(session, root / 'scenario')
        if hasattr(harness, 'validate_agents'): harness.validate_agents()
        # Use existing runtime's short-lived protected key files, without bind_key's saved key store.
        session.observer.trace.register_secret(key)
        for aid in session.registry.read()['agents']:
            if key and (chosen is not None or not hasattr(harness, 'kind_for') or harness.kind_for(aid) == 'dsh'):
                session.api_keys[aid] = key
                session.harness.set_api_key(aid, key)
        stage = '执行 Agent'
        status('running')
        _loop(session, non_interactive=True, duration=request['duration'], idle_timeout=30)
        session._halt_agents()
        from maslab.workflow.events import has_pending_blocking_events
        state = session.registry.read()
        tasks = list(state.get('tasks', {}).values())
        complete = bool(tasks) and not has_pending_blocking_events(state) and all(t.get('phase') == 'terminal' for t in tasks)
        status('completed' if complete else 'incomplete', message='' if complete else '调度已结束，仍有未完成任务。')
    except KeyboardInterrupt:
        status('cancelled', message='运行已停止')
    except Exception as exc:
        # Do not expose arbitrary exception strings containing provider credentials.
        from maslab.engine.lifecycle import WorkspaceCompatibilityError
        detail = str(exc) if isinstance(exc, WorkspaceCompatibilityError) else f'{stage}失败（{type(exc).__name__}）。'
        status('failed', stage=stage, message=detail + ('本次尚未调用模型。' if stage != '执行 Agent' else '请检查执行记录。'))
    finally:
        if session:
            session._halt_agents()
        if (run / 'trace/controller.events.jsonl').exists():
            try:
                from maslab.observability.export import export_snapshot
                export_snapshot(run, sudo_read=True)
            except Exception:
                pass
        key = ''


if __name__ == '__main__':
    main()
