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
    chat.add_argument('--agent-runtimes', type=Path, help='Per-Agent Agent Runtime bindings JSON (existing Runs keep theirs)')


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
    experiment.add_argument('--agent-runtimes', type=Path, help='Choose dsh, pi, or a custom command runtime per Agent name')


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


def add_runs(sub: argparse._SubParsersAction) -> None:
    runs = sub.add_parser("runs", help="List, inspect, or delete Run artifact bundles")
    actions = runs.add_subparsers(dest="runs_action", required=True)
    listing = actions.add_parser("list", help="List Run bundles")
    listing.add_argument("--scenario", help="Only Runs for this Scenario or Case (<scenario> or <scenario>/<case>)")
    listing.add_argument("--runs-dir", type=Path, default=Path("runs"))
    listing.add_argument("--state-dir", type=Path, default=None, help="Web Run status directory (default: state/web-runs)")
    show = actions.add_parser("show", help="Show one Run summary, refresh canonical artifacts, and list files")
    show.add_argument("run_id")
    show.add_argument("--runs-dir", type=Path, default=Path("runs"))
    show.add_argument("--state-dir", type=Path, default=None, help="Web Run status directory (default: state/web-runs)")
    chat_view = actions.add_parser("chat", help="Read Run channel conversations directly in the terminal")
    chat_view.add_argument("run_id")
    chat_view.add_argument("--channel", default=None, help="Filter by channel name or ID")
    chat_view.add_argument("--limit", type=int, default=None, help="Show only the last N messages")
    chat_view.add_argument("--runs-dir", type=Path, default=Path("runs"))
    trace_view = actions.add_parser("trace", help="Inspect Run turns, tool calls, conflicts, and revisions in the terminal")
    trace_view.add_argument("run_id")
    trace_view.add_argument("--agent", default=None, help="Filter events by agent name")
    trace_view.add_argument("--errors-only", action="store_true", help="Show only errors, rejections, and conflicts")
    trace_view.add_argument("--limit", type=int, default=None, help="Show only the last N matching events")
    trace_view.add_argument("--runs-dir", type=Path, default=Path("runs"))
    deletion = actions.add_parser("delete", help="Delete one entire Run artifact bundle")
    deletion.add_argument("run_id")
    deletion.add_argument("--yes", action="store_true", help="Confirm permanent deletion of the entire bundle")
    deletion.add_argument("--runs-dir", type=Path, default=Path("runs"))
    deletion.add_argument("--state-dir", type=Path, default=None, help="Web Run status directory (default: state/web-runs)")


def _runs_state_root(runs_dir: Path, explicit: Path | None) -> Path:
    if explicit is not None:
        return Path(explicit)
    runs_dir = Path(runs_dir)
    if runs_dir == Path("runs"):
        return Path("state/web-runs")
    return runs_dir.parent / "state/web-runs"


def handle_runs(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    from trulab.observability.run_artifacts import (
        delete_run_bundle,
        ensure_run_html_artifacts,
        format_run_chat_cli,
        format_run_trace_cli,
        inspect_run_bundle,
        list_run_files,
        list_runs,
        validate_run_id,
    )

    state_root = _runs_state_root(args.runs_dir, getattr(args, "state_dir", None))
    try:
        if args.runs_action == "list":
            entries = list_runs(
                runs_root=args.runs_dir,
                state_root=state_root,
                scenario=args.scenario,
            )
            if not entries:
                print("No runs found.")
                return
            for entry in entries:
                summary = entry.get("task_summary") or {}
                usage = entry.get("usage") or {}
                metrics = " ".join(f"{key}={usage[key] if usage.get(key) is not None else '-'}"
                                   for key in ("total_tokens", "partial"))
                print(
                    f"RUN {entry['run_id']} status={entry.get('status')} "
                    f"scenario={entry.get('scenario') or 'unknown'} "
                    f"tasks={summary.get('done', 0)}/{summary.get('total', 0)} "
                    f"{metrics} "
                    f"updated_at={entry.get('updated_at') or '-'}"
                )
            return

        run_id = validate_run_id(args.run_id)
        run_dir = Path(args.runs_dir) / run_id
        if args.runs_action == "chat":
            print(format_run_chat_cli(run_dir, channel=args.channel, limit=args.limit))
            return
        if args.runs_action == "trace":
            print(
                format_run_trace_cli(
                    run_dir,
                    agent=args.agent,
                    errors_only=args.errors_only,
                    limit=args.limit,
                )
            )
            return
        if args.runs_action == "show":
            generated = ensure_run_html_artifacts(run_dir)
            info = inspect_run_bundle(
                run_id,
                runs_root=args.runs_dir,
                state_root=state_root,
            )
            summary = info.get("task_summary") or {}
            print(f"RUN {run_id}")
            print(f"Scenario: {info.get('scenario') or 'unknown'}")
            print(f"Status: {info.get('status')}")
            print(f"Tasks: {summary.get('done', 0)}/{summary.get('total', 0)} complete")
            usage = info.get("usage") or {}
            total = usage.get("total_tokens")
            suffix = " (partial)" if usage.get("partial") else ""
            print(f"Tokens: {total if total is not None else 'unknown'}{suffix}")
            if total is not None:
                print(f"  Uncached input: {usage['input_tokens']}  Cache read: {usage['cache_read_tokens']}  "
                      f"Cache write: {usage['cache_write_tokens']}  Output: {usage['output_tokens']}")
            print(f"Size: {info.get('size_bytes', 0)} bytes")
            print("Agents: " + (", ".join(agent["name"] for agent in info.get("agents") or []) or "none"))
            chat = generated.get("chat")
            trace_html = generated.get("trace")
            merged_trace = run_dir / "trace" / "merged.json"
            controller_trace = run_dir / "trace" / "controller.events.jsonl"
            trace_data = merged_trace if merged_trace.is_file() else (controller_trace if controller_trace.is_file() else None)
            report_md = run_dir / "report.md"
            print("Chat HTML:  " + (str(Path(chat).resolve()) if chat else "Not available"))
            print("Trace data: " + (str(trace_data.resolve()) if trace_data else "Not available"))
            print(
                "Trace HTML: "
                + (
                    str(Path(trace_html).resolve())
                    if trace_html
                    else f"Not generated (optional: clone truagent-world/Frontend for interactive viewer; inspect with 'trulab runs trace {run_id}')"
                )
            )
            if report_md.is_file():
                print(f"Report:     {report_md.resolve()}")
            print(f"CLI views:  trulab runs chat {run_id}  |  trulab runs trace {run_id}")
            print("Artifacts:")
            for item in list_run_files(run_dir, run_id):
                local = run_dir / item["name"]
                location = str(local.resolve()) if local.is_file() else item["url"]
                print(
                    f"  [{item['category']}] {item['name']} "
                    f"({item['size_bytes']} bytes) {location}"
                )
            return

        if not args.yes:
            parser.error("Deleting a Run removes its entire artifact bundle; pass --yes to confirm.")
        result = delete_run_bundle(
            run_id,
            runs_root=args.runs_dir,
            state_root=state_root,
        )
        print(f"DELETED {run_id}")
        for path in result["removed"]:
            print(path)
    except (ValueError, FileNotFoundError, OSError) as exc:
        parser.error(str(exc))


def handle_batch(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    from trulab.engine.batch import run_batch
    from trulab.protocol.errors import RegistryError

    try:
        results = run_batch(args.path)
    except (RegistryError, OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps({"runs": results}, ensure_ascii=False))
    if any(run["exit_code"] != 0 for run in results):
        raise SystemExit(1)


def handle_admin(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    from trulab.engine.controller import connect
    from trulab.engine.lifecycle import bind_existing, delete_run

    directory = Path("runs") / args.id
    if args.command == "delete":
        if not args.yes:
            parser.error("Deleting removes this Run's server, files, and sessions; pass --yes to confirm")
        delete_run(directory, connect())
        print(f"Run {args.id} deleted")
    else:
        bind_existing(directory, connect(), args.server)
        print(f"Run {args.id} bound to existing server {args.server}")


def handle_session(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    template = prepared = None
    if args.command == "run" and (args.scenario or args.tasks_file is not None):
        from trulab.engine.batch import prepare_run
        from trulab.protocol.errors import RegistryError

        try:
            template, prepared = prepare_run(args.id, args.scenario, args.tasks_file)
        except (RegistryError, OSError, ValueError) as exc:
            parser.error(str(exc))
    if args.duration is not None and args.duration <= 0:
        parser.error("--duration must be greater than 0")
    if args.idle_timeout is not None and args.idle_timeout <= 0:
        parser.error("--idle-timeout must be greater than 0")
    from trulab.engine.controller import RunController, connect, run_experiment
    from trulab.engine.repl import _loop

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
    from trulab.scenario import initialize

    directory = Path("runs") / args.id
    from trulab.runtime.router import for_run
    harness = for_run(directory, args.agent_runtimes, timeout=args.timeout)
    session = RunController(connect(), harness, directory, create=bool(args.scenario))
    try:
        note = session.prepare_admin()
        if note:
            raise RuntimeError(note)
        key = None
        if args.key_from:
            from trulab.protocol.errors import RegistryError
            from trulab.runtime.key_store import load_keys
            from trulab.runtime.registry import RunRegistry

            source_run, separator, source_name = args.key_from.partition("/")
            if not separator or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", source_run):
                raise RegistryError("--key-from expects Run/Agent, for example TauRetailRun/Support_1")
            source = RunRegistry(Path("runs") / source_run).read()
            matches = [aid for aid, agent in source["agents"].items() if agent["name"] == source_name]
            original_keys = load_keys(Path("state") / f"agent-keys-{source_run}.json", session.generation)
            if len(matches) != 1 or matches[0] not in original_keys:
                raise RegistryError("The specified Agent has no locally bound model key")
            key = original_keys[matches[0]]
        if template is not None:
            initialize(session, template, None, prepared=prepared)
        harness.validate_agents()
        if key:
            for aid in session.registry.read()["agents"]:
                if harness.kind_for(aid) == 'dsh':
                    session.bind_key(aid, key)
        if args.init_only:
            session._halt_agents("initialized")
            print(f"Run {args.id} initialized; files and sessions are not reset on resume.")
        else:
            _loop(session, duration=args.duration, idle_timeout=args.idle_timeout, non_interactive=args.non_interactive)
    finally:
        session._halt_agents()
