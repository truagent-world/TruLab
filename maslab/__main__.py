from __future__ import annotations

import argparse
import json
import re
from pathlib import Path


def _main() -> None:
    parser = argparse.ArgumentParser(description="Shared-context experiments on isolated Raft servers")
    sub = parser.add_subparsers(dest="command", required=True)
    chat = sub.add_parser("chat", help="Create channels and agents on the local Raft server")
    chat.add_argument("--timeout", type=float, default=None, help="Per-harness seconds; omit for no limit")
    chat.add_argument("--run", required=True, help="Open an existing Run")
    chat.add_argument("--duration", type=float, default=None, help="Run automatically for N seconds then exit cleanly")
    chat.add_argument("--idle-timeout", type=float, default=None, help="Exit cleanly once experiment is quiescent for N seconds")
    chat.add_argument("--non-interactive", action="store_true", help="Run watch/poll loop without requiring a TTY")
    experiment = sub.add_parser("run", help="Create/resume an isolated experiment")
    experiment.add_argument("id")
    experiment.add_argument("--scenario", help="scenarios/<name>/scenario.json")
    experiment.add_argument("--tasks-file", type=Path, help="Apply an external tasks/events JSON to this Run")
    experiment.add_argument("--timeout", type=float, default=None)
    experiment.add_argument("--init-only", action="store_true")
    experiment.add_argument("--key-from", help="Reuse a local key from Run/Agent, for example TauRetailRun/Support_1")
    experiment.add_argument("--duration", type=float, default=None, help="Run automatically for N seconds then exit cleanly")
    experiment.add_argument("--idle-timeout", type=float, default=None, help="Exit cleanly once experiment is quiescent for N seconds")
    experiment.add_argument("--non-interactive", action="store_true", help="Run watch/poll loop without requiring a TTY")
    deletion = sub.add_parser("delete", help="Delete a Run, its server and local data")
    deletion.add_argument("id")
    deletion.add_argument("--yes", action="store_true", help="Confirm permanent local data deletion")
    binding = sub.add_parser("bind", help="Bind a legacy Run to its existing exclusive server")
    binding.add_argument("id")
    binding.add_argument("--server", required=True)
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
    check.add_argument('--db',type=Path,default=None,help='Companion SQLite (.sqlite/.db/.sqlite3) or SQL (.sql) file for a scenario.json')
    upload=package_actions.add_parser('import');upload.add_argument('path',type=Path)
    upload.add_argument('--destination',type=Path,default=Path('scenarios'))
    upload.add_argument('--db',type=Path,default=None,help='Companion SQLite (.sqlite/.db/.sqlite3) or SQL (.sql) file for a scenario.json')
    validate = sub.add_parser("validate", help="Validate a scenario directory, ZIP, or scenario.json (+ --db) offline")
    validate.add_argument("path", type=Path)
    validate.add_argument("--db", type=Path, default=None, help="Companion SQLite (.sqlite/.db/.sqlite3) or SQL (.sql) file for a scenario.json")
    batch = sub.add_parser("batch", help="Execute a manifest of isolated Runs in parallel")
    batch.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.command in {"scenario", "validate"}:
        from maslab.app.scenario import load_template
        from maslab.app.scenario_package import import_files, import_zip, catalog_key
        from maslab.protocol.errors import RegistryError
        import tempfile
        import zipfile
        try:
            if args.db is not None and any(part.is_symlink() for part in (args.db, *args.db.absolute().parents)):
                raise RegistryError("数据库文件路径不能是符号链接")
            if args.command == "scenario" and args.scenario_action == "import":
                if not args.path.is_dir() and args.path.suffix.lower() == ".json":
                    if any(part.is_symlink() for part in (args.path, *args.path.absolute().parents)):
                        raise RegistryError("场景包路径不能是符号链接")
                    print("IMPORTED " + str(import_files(args.path, args.destination, db_path=args.db)))
                else:
                    if args.db is not None:
                        raise RegistryError("ZIP 场景包不支持与 --db 同用")
                    print("IMPORTED " + str(import_zip(args.path, args.destination)))
                return
            path = args.path
            if any(part.is_symlink() for part in (path, *path.absolute().parents)):
                raise RegistryError("场景包路径不能是符号链接")
            if not path.is_dir() and path.suffix.lower() == ".json":
                with tempfile.TemporaryDirectory(prefix="maslab-validate-") as temp:
                    config, fingerprint, manifest = load_template(import_files(path, Path(temp), db_path=args.db))
            elif path.is_file():
                if args.db is not None:
                    raise RegistryError("ZIP 场景包不支持与 --db 同用")
                with tempfile.TemporaryDirectory(prefix="maslab-validate-") as temp:
                    config, fingerprint, manifest = load_template(import_zip(path, Path(temp)))
            else:
                if args.db is not None:
                    raise RegistryError("目录场景包不支持与 --db 同用")
                config, fingerprint, manifest = load_template(path)
            print(f"VALID {catalog_key(manifest)}; fingerprint={fingerprint}")
            if args.command == "validate":
                world = config.get("world") or {}
                observers = {
                    ev["trigger"]["script"]
                    for ev in config.get("events", [])
                    if ev.get("trigger", {}).get("type") == "observer"
                }
                print(f"groups={len(config.get('groups', []))} agents={len(config['expanded_agents'])} "
                      f"channels={len(config.get('channels', []))} tasks={len(config.get('tasks', []))} "
                      f"task_templates={len(config.get('task_templates', {}))} events={len(config.get('events', []))}")
                print(f"database={int(world.get('database') is not None)} "
                      f"ops={len(world.get('operations') or {})} "
                      f"invariants={len((world.get('database') or {}).get('invariants') or [])} "
                      f"handler={int(bool(world.get('handler')))} "
                      f"mounts={len(world.get('mounts') or {})} event_observers={len(observers)}")
        except (RegistryError, OSError, ValueError, zipfile.BadZipFile) as exc:
            parser.error(str(exc))
        return
    if args.command == "batch":
        from maslab.app.batch import run_batch
        from maslab.protocol.errors import RegistryError
        try:
            results = run_batch(args.path)
        except (RegistryError, OSError, ValueError) as exc:
            parser.error(str(exc))
        print(json.dumps({"runs": results}, ensure_ascii=False))
        if any(run["exit_code"] != 0 for run in results):
            raise SystemExit(1)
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
    if args.command in {"delete", "bind"}:
        from maslab.app.controller import connect
        from maslab.app.lifecycle import delete_run, bind_existing
        directory = Path("runs") / args.id
        if args.command == "delete":
            if not args.yes:
                parser.error("删除会移除该 Run 的 server、文件和会话；确认后使用 --yes")
            delete_run(directory, connect())
            print(f"Run {args.id} 已删除")
        else:
            bind_existing(directory, connect(), args.server)
            print(f"Run {args.id} 已绑定现有 server {args.server}")
        return
    template = prepared = None
    if args.command == "run" and (args.scenario or args.tasks_file is not None):
        from maslab.app.batch import prepare_run
        from maslab.protocol.errors import RegistryError
        try:
            template, prepared = prepare_run(args.id, args.scenario, args.tasks_file)
        except (RegistryError, OSError, ValueError) as exc:
            parser.error(str(exc))
    if args.command in {"chat", "run"}:
        if args.duration is not None and args.duration <= 0:
            parser.error("--duration 必须大于 0")
        if args.idle_timeout is not None and args.idle_timeout <= 0:
            parser.error("--idle-timeout 必须大于 0")
    from maslab.app.controller import run_experiment, RunController, connect
    if args.command == "chat":
        run_experiment(
            Path("runs") / args.run,
            args.timeout,
            duration=args.duration,
            idle_timeout=args.idle_timeout,
            non_interactive=args.non_interactive,
        )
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
                from maslab.app.registry import RunRegistry, RegistryError
                from maslab.runtime.key_store import load_keys
                source_run, separator, source_name = args.key_from.partition("/")
                if not separator or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", source_run):
                    raise RegistryError("--key-from 使用 Run/Agent，例如 TradeTry2/east")
                source = RunRegistry(Path("runs") / source_run).read()
                matches = [aid for aid, agent in source["agents"].items() if agent["name"] == source_name]
                original_keys = load_keys(Path("state") / f"agent-keys-{source_run}.json", session.generation)
                if len(matches) != 1 or matches[0] not in original_keys:
                    raise RegistryError("指定 Agent 没有本机绑定的模型 key")
                key = original_keys[matches[0]]
            if template is not None:
                initialize(session, template, key, prepared=prepared)
            if key:
                for aid in session.registry.read()["agents"]:
                    session.bind_key(aid, key)
            if args.init_only:
                print(f"Run {args.id} 已初始化；文件和会话不会在恢复时重置。")
            else:
                controller._loop(session, duration=args.duration, idle_timeout=args.idle_timeout, non_interactive=args.non_interactive)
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
