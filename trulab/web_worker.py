"""Isolated local web Run worker. Credentials enter only over stdin."""
from __future__ import annotations
import json
import signal
import sys
from pathlib import Path


def main():
    request = json.loads(sys.stdin.readline())
    from trulab.runtime.secrets import normalize_api_key
    raw_key = request.pop('api_key', '')
    from trulab.runtime.catalog import normalize_key, selection
    chosen = selection(request['model']) if request.get('model') else None
    key = normalize_key(raw_key, chosen['provider']) if chosen else normalize_api_key(raw_key) if raw_key else ''
    root = Path(request['job'])
    run = Path('runs') / root.name
    scenario_ref = request.get('scenario_ref')
    if not isinstance(scenario_ref, str) or not scenario_ref:
        scenario_ref = None
        marker = root / 'scenario.json'
        if marker.is_file():
            try:
                value = json.loads(marker.read_text(encoding='utf-8')).get('scenario')
                scenario_ref = value if isinstance(value, str) and value else None
            except (OSError, ValueError, AttributeError):
                scenario_ref = None
    session = None
    reason = 'error'
    stage = "Creating the experiment workspace"

    def status(state, **extra):
        target = root / 'status.json'
        temporary = root / 'status.tmp'
        payload = {'run_id': root.name, 'status': state, **extra}
        if scenario_ref:
            payload['scenario'] = scenario_ref
        temporary.write_text(json.dumps(payload, ensure_ascii=False))
        temporary.replace(target)

    staged = False
    cancelled = False
    def stop(*_):
        nonlocal cancelled
        if cancelled:
            return
        cancelled = True
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, stop)
    try:
        status('initializing')
        from trulab.engine.controller import RunController
        from trulab.engine.repl import connect, _loop
        from trulab.scenario import initialize
        def no_prompt(_):
            raise RuntimeError('Configure the sandbox administrator grant in a terminal first.')
        from trulab.runtime.router import for_run
        harness = for_run(run, request.get('runtimes'))
        session = RunController(connect(), harness, run, create=True, read_secret=no_prompt)
        stage = "Preparing the sandbox environment"
        from trulab.runtime.environment import RunEnvironment
        if sys.platform == 'darwin' and isinstance(session.env, RunEnvironment):
            session.env.stage_web_sandbox()
            staged = True
            session.observer.runtime_dir = session.env.data_root
        note = session.prepare_admin()
        if note:
            raise RuntimeError(note)
        stage = 'Initializing the scenario'
        initialize(session, root / 'scenario')
        if scenario_ref:
            # The template directory name is an implementation detail. The
            # associated Scenario or Case reference is the durable identity.
            try:
                with session.registry.transaction() as state:
                    state['scenario'] = scenario_ref
            except Exception:
                pass
        harness.validate_agents()
        # Use existing runtime's short-lived protected key files, without bind_key's saved key store.
        session.observer.trace.register_secret(key)
        for aid in session.registry.read()['agents']:
            if key and (chosen is not None or harness.kind_for(aid) == 'dsh'):
                session.api_keys[aid] = key
                session.harness.set_api_key(aid, key)
        stage = 'Running the agents'
        status('running')
        reason = _loop(session, non_interactive=True, duration=request['duration'], idle_timeout=30)
        if cancelled or reason == 'manual_stop':
            raise KeyboardInterrupt()
        from trulab.observability.run_artifacts import selected_task_summary
        from trulab.workflow.events import has_pending_blocking_events
        state = session.registry.read()
        progress = selected_task_summary(state)
        complete = (progress['total'] > 0 and progress['done'] == progress['total']
                    and not has_pending_blocking_events(state))
        status('finalizing', selected_tasks=progress, exit_reason=reason)
    except KeyboardInterrupt:
        reason = 'manual_stop'
        status('cancelled', exit_reason=reason, message='Run stopped.')
        return
    except Exception as exc:
        # Do not expose arbitrary exception strings containing provider credentials.
        from trulab.engine.lifecycle import WorkspaceCompatibilityError
        detail = str(exc) if isinstance(exc, WorkspaceCompatibilityError) else f'{stage} failed ({type(exc).__name__}).'
        status('failed', exit_reason='error', stage=stage, message=detail + (' No model call was made.' if stage != 'Running the agents' else ' Check the execution trace.'))
        return
    finally:
        if session:
            session._halt_agents(reason)
        if staged:
            session.env.archive_web_sandbox(run)
        if (run / 'trace/controller.events.jsonl').exists():
            try:
                from trulab.observability.export import export_snapshot
                export_snapshot(run, sudo_read=True)
            except Exception:
                pass
        key = ''
    status('completed' if complete else 'incomplete', selected_tasks=progress, exit_reason=reason)


if __name__ == '__main__':
    main()
