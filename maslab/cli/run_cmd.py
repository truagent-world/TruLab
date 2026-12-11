from __future__ import annotations

"""Run, chat, batch, delete, and bind commands."""

import argparse
import json
import re
from pathlib import Path


def add_chat(sub: argparse._SubParsersAction) -> None:
    chat = sub.add_parser("chat", help="Create channels and agents on the local Raft server")
    chat.add_argument("--timeout", type=float, default=None, help="Per-harness seconds; omit for no limit")
    chat.add_argument("--run", required=True, help="Open an existing Run")
    chat.add_argument("--duration", type=float, default=None, help="Run automatically for N seconds then exit cleanly")
    chat.add_argument("--idle-timeout", type=float, default=None, help="Exit cleanly once experiment is quiescent for N seconds")
    chat.add_argument("--non-interactive", action="store_true", help="Run watch/poll loop without requiring a TTY")
    chat.add_argument('--agent-runtimes', type=Path, help='每个 Agent 的 runtime 绑定 JSON（已有 Run 自动沿用）')


def add_run(sub: argparse._SubParsersAction) -> None:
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
    experiment.add_argument('--agent-runtimes', type=Path, help='按 Agent 名称选择 dsh、pi 或自有 command runtime')


def add_delete(sub: argparse._SubParsersAction) -> None:
    deletion = sub.add_parser("delete", help="Delete a Run, its server and local data")
    deletion.add_argument("id")
    deletion.add_argument("--yes", action="store_true", help="Confirm permanent local data deletion")


def add_bind(sub: argparse._SubParsersAction) -> None:
    binding = sub.add_parser("bind", help="Bind a legacy Run to its existing exclusive server")
    binding.add_argument("id")
    binding.add_argument("--server", required=True)


def add_batch(sub: argparse._SubParsersAction) -> None:
    batch = sub.add_parser("batch", help="Execute a manifest of isolated Runs in parallel")
    batch.add_argument("path", type=Path)


def handle_batch(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    from maslab.engine.batch import run_batch
    from maslab.protocol.errors import RegistryError

    try:
        results = run_batch(args.path)
    except (RegistryError, OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps({"runs": results}, ensure_ascii=False))
    if any(run["exit_code"] != 0 for run in results):
        raise SystemExit(1)


def handle_admin(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    from maslab.engine.controller import connect
    from maslab.engine.lifecycle import bind_existing, delete_run

    directory = Path("runs") / args.id
    if args.command == "delete":
        if not args.yes:
            parser.error("删除会移除该 Run 的 server、文件和会话；确认后使用 --yes")
        delete_run(directory, connect())
        print(f"Run {args.id} 已删除")
    else:
        bind_existing(directory, connect(), args.server)
        print(f"Run {args.id} 已绑定现有 server {args.server}")


def handle_session(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    template = prepared = None
    if args.command == "run" and (args.scenario or args.tasks_file is not None):
        from maslab.engine.batch import prepare_run
        from maslab.protocol.errors import RegistryError

        try:
            template, prepared = prepare_run(args.id, args.scenario, args.tasks_file)
        except (RegistryError, OSError, ValueError) as exc:
            parser.error(str(exc))
    if args.duration is not None and args.duration <= 0:
        parser.error("--duration 必须大于 0")
    if args.idle_timeout is not None and args.idle_timeout <= 0:
        parser.error("--idle-timeout 必须大于 0")
    from maslab.engine.controller import RunController, connect, run_experiment
    from maslab.engine.repl import _loop

    if args.command == "chat":
        run_experiment(
            Path("runs") / args.run,
            args.timeout,
            duration=args.duration,
            idle_timeout=args.idle_timeout,
            non_interactive=args.non_interactive,
            agent_runtimes=args.agent_runtimes,
        )
        return
    from maslab.scenario import initialize

    directory = Path("runs") / args.id
    from maslab.runtime.router import for_run
    harness = for_run(directory, args.agent_runtimes, timeout=args.timeout)
    session = RunController(connect(), harness, directory, create=bool(args.scenario))
    try:
        note = session.prepare_admin()
        if note:
            raise RuntimeError(note)
        key = None
        if args.key_from:
            from maslab.protocol.errors import RegistryError
            from maslab.runtime.key_store import load_keys
            from maslab.runtime.registry import RunRegistry

            source_run, separator, source_name = args.key_from.partition("/")
            if not separator or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", source_run):
                raise RegistryError("--key-from 使用 Run/Agent，例如 TauRetailRun/Support_1")
            source = RunRegistry(Path("runs") / source_run).read()
            matches = [aid for aid, agent in source["agents"].items() if agent["name"] == source_name]
            original_keys = load_keys(Path("state") / f"agent-keys-{source_run}.json", session.generation)
            if len(matches) != 1 or matches[0] not in original_keys:
                raise RegistryError("指定 Agent 没有本机绑定的模型 key")
            key = original_keys[matches[0]]
        if template is not None:
            initialize(session, template, None, prepared=prepared)
        if hasattr(harness, 'validate_agents'):
            harness.validate_agents()
        if key:
            for aid in session.registry.read()["agents"]:
                if not hasattr(harness, 'kind_for') or harness.kind_for(aid) == 'dsh':
                    session.bind_key(aid, key)
        if args.init_only:
            print(f"Run {args.id} 已初始化；文件和会话不会在恢复时重置。")
        else:
            _loop(session, duration=args.duration, idle_timeout=args.idle_timeout, non_interactive=args.non_interactive)
    finally:
        session._halt_agents()
