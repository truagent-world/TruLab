from __future__ import annotations

"""Offline trace export, viewer, and report commands."""

import argparse
from pathlib import Path


def add_report(sub: argparse._SubParsersAction) -> None:
    report = sub.add_parser("report", help="Generate an offline report.md snapshot")
    report.add_argument("id")


def add_trace(sub: argparse._SubParsersAction) -> None:
    detailed = sub.add_parser("trace", help="Export/merge the detailed analysis snapshot offline")
    detailed.add_argument("id")
    detailed.add_argument("--sudo-read", action="store_true")


def add_view(sub: argparse._SubParsersAction) -> None:
    view = sub.add_parser("view", help="Open a local viewer for the latest merged snapshot")
    view.add_argument("id")
    view.add_argument("--port", type=int, default=8771)


def handle_report(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    from trulab.observability.report import generate_report

    try:
        print(generate_report(Path("runs") / args.id))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


def handle_trace(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    del parser
    from trulab.observability.export import export_snapshot

    result, _ = export_snapshot(Path("runs") / args.id, sudo_read=args.sudo_read)
    print(str(Path("runs") / args.id / "trace/merged.json"))
    if result["auto_merge"]["state"] == "partial":
        print("Partial snapshot: " + str(result["auto_merge"]["error"]))


def handle_view(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    from trulab.paths import load_viewer_module

    try:
        viewer = load_viewer_module()
    except FileNotFoundError as exc:
        parser.error(str(exc))
    viewer.main(["--input", str(Path("runs") / args.id / "trace/merged.json"), "--reload-input", "--port", str(args.port)])
