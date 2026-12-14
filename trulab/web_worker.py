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

    def stop(*_):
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
        if reason == 'manual_stop':
            status('cancelled', message='Run stopped.')
            return
        from trulab.workflow.events import has_pending_blocking_events
        state = session.registry.read()
        tasks = list(state.get('tasks', {}).values())
        complete = bool(tasks) and not has_pending_blocking_events(state) and all(t.get('phase') == 'terminal' for t in tasks)
        status('completed' if complete else 'incomplete', message='' if complete else 'Scheduling ended with unfinished tasks.')
    except KeyboardInterrupt:
        reason = 'manual_stop'
        status('cancelled', message='Run stopped.')
    except Exception as exc:
        # Do not expose arbitrary exception strings containing provider credentials.
        from trulab.engine.lifecycle import WorkspaceCompatibilityError
        detail = str(exc) if isinstance(exc, WorkspaceCompatibilityError) else f'{stage} failed ({type(exc).__name__}).'
        status('failed', stage=stage, message=detail + (' No model call was made.' if stage != 'Running the agents' else ' Check the execution trace.'))
    finally:
        if session:
            session._halt_agents(reason)
        if (run / 'trace/controller.events.jsonl').exists():
            try:
                from trulab.observability.export import export_snapshot
                export_snapshot(run, sudo_read=True)
            except Exception:
                pass
        key = ''


if __name__ == '__main__':
    main()
