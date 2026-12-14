"""Trace capture, native-session merge, export, and offline reports."""
from __future__ import annotations

from trulab.observability.event_trace import EventTrace
from trulab.observability.export import export_snapshot
from trulab.observability.merge import merge as merge_run
from trulab.observability.observer import Observer
from trulab.observability.report import generate_report
from trulab.observability.run_artifacts import (
    RUN_ID_RE,
    delete_run_bundle,
    ensure_run_html_artifacts,
    generate_chat_html,
    generate_trace_html,
    inspect_run_bundle,
    list_run_files,
    list_runs,
)
from trulab.observability.trace import Trace, read_trace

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
