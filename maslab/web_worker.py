"""Isolated local web Run worker. Credentials enter only over stdin."""
from __future__ import annotations
import json
import signal
import sys
import time
from pathlib import Path


def scenario_progress(state):
    """Count scenario work, including future deliveries, separate from agent follow-ups."""
    from maslab.workflow.events import has_pending_blocking_events
    delegated = {op['id'] for op in state.get('operations', {}).values()
                 if op.get('kind') == 'create_task' and op.get('requester_agent_id') and op.get('id')}
    tasks = [task for tid, task in state.get('tasks', {}).items() if tid not in delegated]
    done = sum(task.get('phase') == 'terminal' for task in tasks)
    fired = state.get('schedule', {}).get('fired', {})
    pending = 0
    for event in state.get('config', {}).get('events', []):
        if event['trigger']['type'] != 'at' or fired.get(event['id'], {}).get('count'):
            continue
        # Event actions can commit before the scheduler records the firing.
        offset = state.get('operations', {}).get(f"event:{event['id']}:1", {}).get('completed_steps', 0)
        pending += sum(a['type'] == 'task_create' for a in event['actions'][offset:])
    total = len(tasks) + pending
    complete = total > 0 and done == total and not has_pending_blocking_events(state)
    return {'done': done, 'total': total}, complete


def wait_for_tasks(session, stop, duration, status):
    """Use the web time limit as a ceiling, independent of chat activity."""
    deadline = time.monotonic() + duration
    previous = None
    while not stop.is_set():
        progress, complete = scenario_progress(session.registry.read())
        remaining = deadline - time.monotonic()
        if complete or remaining <= 0:
            session.auto_run = False
            stop.set()
            status('finalizing', selected_tasks=progress)
            return
        if progress != previous:
            status('running', selected_tasks=progress)
            previous = progress
        stop.wait(min(0.25, remaining))


def main():
    request = json.loads(sys.stdin.readline())
    from maslab.runtime.secrets import normalize_api_key
    raw_key = request.pop('api_key', '')
    from maslab.runtime.catalog import normalize_key, selection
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
        from maslab.engine.controller import RunController
        from maslab.engine.repl import connect, _loop
        from maslab.scenario import initialize
        def no_prompt(_):
            raise RuntimeError('Configure the sandbox administrator grant in a terminal first.')
        from maslab.runtime.router import for_run
        harness = for_run(run, request.get('runtimes'))
        session = RunController(connect(), harness, run, create=True, read_secret=no_prompt)
        stage = "Preparing the sandbox environment"
        from maslab.runtime.environment import RunEnvironment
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
        _loop(session, non_interactive=True, duration=request['duration'],
              headless_wait=lambda stop, duration: wait_for_tasks(session, stop, duration, status))
        session._halt_agents()
        if cancelled:
            raise KeyboardInterrupt()
        progress, complete = scenario_progress(session.registry.read())
        status('completed' if complete else 'incomplete', selected_tasks=progress,
               message='' if complete else 'The time limit was reached before all scheduled work finished.')
    except KeyboardInterrupt:
        status('cancelled', message='Run stopped.')
    except Exception as exc:
        # Do not expose arbitrary exception strings containing provider credentials.
        from maslab.engine.lifecycle import WorkspaceCompatibilityError
        detail = str(exc) if isinstance(exc, WorkspaceCompatibilityError) else f'{stage} failed ({type(exc).__name__}).'
        status('failed', stage=stage, message=detail + (' No model call was made.' if stage != 'Running the agents' else ' Check the execution trace.'))
    finally:
        if session:
            session._halt_agents()
        if staged:
            session.env.archive_web_sandbox(run)
        if (run / 'trace/controller.events.jsonl').exists():
            try:
                from maslab.observability.export import export_snapshot
                export_snapshot(run, sudo_read=True)
            except Exception:
                pass
        key = ''


if __name__ == '__main__':
    main()
