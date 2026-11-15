from __future__ import annotations

import argparse
import re
from pathlib import Path


def _main() -> None:
    parser = argparse.ArgumentParser(description="Shared-context session on the local Raft server")
    sub = parser.add_subparsers(dest="command", required=True)
    chat = sub.add_parser("chat", help="Create channels and agents on the local Raft server")
    chat.add_argument("--timeout", type=float, default=None, help="Per-harness seconds; omit for no limit")
    chat.add_argument("--run", required=True, help="Open an existing Run")
    experiment = sub.add_parser("run", help="Create/resume an isolated experiment")
    experiment.add_argument("id")
    experiment.add_argument("--scenario", help="scenarios/<name>/scenario.py")
    experiment.add_argument("--timeout", type=float, default=None)
    experiment.add_argument("--init-only", action="store_true")
    experiment.add_argument("--key-from", help="Reuse a locally bound model key by existing Agent display name")
    report = sub.add_parser("report", help="Generate an offline report.md snapshot")
    report.add_argument("id")
    detailed=sub.add_parser('trace',help='Export/merge the detailed analysis snapshot offline')
    detailed.add_argument('id')
    detailed.add_argument('--sudo-read',action='store_true')
    view=sub.add_parser('view',help='Open a local viewer for the latest merged snapshot')
    view.add_argument('id')
    view.add_argument('--port',type=int,default=8771)
    packages=sub.add_parser('scenario',help='Validate/import declarative public scenario packages')
    package_actions=packages.add_subparsers(dest='scenario_action',required=True)
    check=package_actions.add_parser('validate');check.add_argument('path',type=Path)
    upload=package_actions.add_parser('import');upload.add_argument('path',type=Path)
    upload.add_argument('--destination',type=Path,default=Path('scenarios'))
    args = parser.parse_args()
    if args.command=='scenario':
        from maslab.app.scenario import load_scenario
        from maslab.app.scenario_package import import_zip,validate_package,catalog_key
        from maslab.app.registry import RegistryError
        import zipfile
        try:
            if args.scenario_action=='validate':
                config,fingerprint=load_scenario(args.path,allow_python=False)
                manifest=validate_package(args.path)
                print('VALID '+catalog_key(manifest)+'; fingerprint='+fingerprint)
            else:
                print('IMPORTED '+str(import_zip(args.path,args.destination)))
        except (RegistryError,OSError,ValueError,zipfile.BadZipFile) as exc:parser.error(str(exc))
        return
    run_id = args.run if args.command == "chat" else args.id
    if run_id and not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", run_id):
        parser.error("Run ID 必须是 1–32 位字母、数字、下划线或短横线")
    if args.command == "report":
        from maslab.app.report import generate_report
        print(generate_report(Path("runs") / args.id))
        return
    if args.command == 'trace':
        from maslab.analysis.export import export_snapshot
        result,_=export_snapshot(Path('runs')/args.id,sudo_read=args.sudo_read)
        print(str(Path('runs')/args.id/'trace/merged.json'))
        if result['auto_merge']['state']=='partial': print('Partial snapshot: '+str(result['auto_merge']['error']))
        return
    if args.command == 'view':
        from trace_viewer.viewer import main as view_main
        view_main(['--input',str(Path('runs')/args.id/'trace/merged.json'),'--reload-input','--port',str(args.port)])
        return
    prepared = None
    if args.command == "run" and args.scenario:
        from maslab.app.scenario import scenario_path, load_scenario, check_binding
        from maslab.app.registry import RunRegistry
        template = scenario_path(args.scenario)
        directory = Path("runs") / args.id
        state = RunRegistry(directory).read() if directory.exists() else {}
        check_binding(state, args.scenario)
        if not state.get("scenario_initialized"):
            prepared = load_scenario(template)
    from maslab.app.controller import run_experiment, RunController, connect
    if args.command == "chat":
        run_experiment(Path("runs") / args.run, args.timeout)
    elif args.command == "run":
        from maslab.app.scenario import initialize
        from maslab.app import controller
        directory = Path("runs") / args.id
        session = RunController(connect(), controller.DshHarness(timeout=args.timeout), directory, create=bool(args.scenario))
        try:
            note = session.prepare_admin()
            if note:
                raise RuntimeError(note)
            key = None
            if args.key_from:
                match = [a for a in session.client.list_agents() if a.get("name") == args.key_from]
                from maslab.runtime.key_store import load_keys
                original_keys = load_keys(Path("state/agent-keys.json"), session.generation)
                if len(match) != 1 or match[0]["id"] not in original_keys:
                    raise RuntimeError("指定 Agent 没有本机绑定的模型 key")
                key = original_keys[match[0]["id"]]
            if args.scenario:
                initialize(session, template, key, prepared=prepared)
            if key:
                for aid in session.registry.read()["agents"]:
                    session.bind_key(aid, key)
            if args.init_only:
                print(f"Run {args.id} 已初始化；文件和会话不会在恢复时重置。")
            else:
                controller._loop(session)
        finally:
            session._halt_agents()


def main() -> None:
    import signal
    import threading
    if threading.current_thread() is not threading.main_thread():
        return _main()
    def terminate(signum,frame):raise KeyboardInterrupt()
    previous=signal.signal(signal.SIGTERM,terminate)
    try:_main()
    finally:signal.signal(signal.SIGTERM,previous)


if __name__ == "__main__":
    main()
