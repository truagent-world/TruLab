from __future__ import annotations

"""Top-level argument parser and command dispatch."""

import argparse
import re
import signal
import threading

import trulab.cli.guide_cmd as guide_cmd
import trulab.cli.run_cmd as run_cmd
import trulab.cli.scenario_cmd as scenario_cmd
import trulab.cli.trace_cmd as trace_cmd
import trulab.cli.world_cmd as world_cmd


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="trulab",
        description="TruLab — Core Kernel & CLI of the TruAgent multi-agent experimentation platform",
        epilog=(
            "Need help? Run `trulab guide` (or `trulab guide <topic>`: quickstart, scenario, agents, "
            "world, tasks, custom-code, runs, artifacts, troubleshooting)."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)
    guide_cmd.add_guide(sub)
    run_cmd.add_chat(sub)
    run_cmd.add_run(sub)
    run_cmd.add_delete(sub)
    run_cmd.add_bind(sub)
    trace_cmd.add_report(sub)
    trace_cmd.add_trace(sub)
    trace_cmd.add_view(sub)
    scenario_cmd.add_scenario(sub)
    scenario_cmd.add_validate(sub)
    run_cmd.add_batch(sub)
    run_cmd.add_runs(sub)
    world_cmd.add_world(sub)
    return parser


def _main() -> None:
    parser = _build_parser()
    args = parser.parse_args()
    if args.command == "guide":
        guide_cmd.handle(args, parser)
        return
    if args.command == "world":
        world_cmd.handle(args, parser)
        return
    if args.command in {"scenario", "validate"}:
        scenario_cmd.handle(args, parser)
        return
    if args.command == "batch":
        run_cmd.handle_batch(args, parser)
        return
    if args.command == "runs":
        run_cmd.handle_runs(args, parser)
        return
    run_id = args.run if args.command == "chat" else args.id
    if run_id and not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", run_id):
        parser.error("Run ID must be 1–32 letters, digits, underscores, or hyphens")
    if args.command == "report":
        trace_cmd.handle_report(args, parser)
        return
    if args.command == "trace":
        trace_cmd.handle_trace(args, parser)
        return
    if args.command == "view":
        trace_cmd.handle_view(args, parser)
        return
    if args.command in {"delete", "bind"}:
        run_cmd.handle_admin(args, parser)
        return
    run_cmd.handle_session(args, parser)


def main() -> None:
    if threading.current_thread() is not threading.main_thread():
        return _main()

    def terminate(signum, frame):
        del signum, frame
        raise KeyboardInterrupt()

    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        _main()
    finally:
        signal.signal(signal.SIGTERM, previous)
