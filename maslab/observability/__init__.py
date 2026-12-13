"""Trace capture, native-session merge, export, and offline reports."""
from __future__ import annotations

from maslab.observability.event_trace import EventTrace
from maslab.observability.export import export_snapshot
from maslab.observability.merge import merge as merge_run
from maslab.observability.observer import Observer
from maslab.observability.report import generate_report
from maslab.observability.run_artifacts import (
    RUN_ID_RE,
    delete_run_bundle,
    ensure_run_html_artifacts,
    generate_chat_html,
    generate_trace_html,
    inspect_run_bundle,
    list_run_files,
    list_runs,
)
from maslab.observability.trace import Trace, read_trace

merge_traces = merge_run

__all__ = [
    "EventTrace",
    "Observer",
    "RUN_ID_RE",
    "Trace",
    "delete_run_bundle",
    "ensure_run_html_artifacts",
    "export_snapshot",
    "generate_chat_html",
    "generate_report",
    "generate_trace_html",
    "inspect_run_bundle",
    "list_run_files",
    "list_runs",
    "merge_run",
    "merge_traces",
    "read_trace",
]
