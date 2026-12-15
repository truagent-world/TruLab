from __future__ import annotations

"""Validate Run inputs and schedule independent, non-interactive CLI processes."""

from collections import deque
import math
from pathlib import Path
import re
import subprocess
import sys
import time

from trulab.protocol.errors import RegistryError
from trulab.observability.run_artifacts import read_usage
from trulab.runtime.registry import RunRegistry
from trulab.scenario import check_binding, load_scenario, scenario_path, read_input_json


RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,32}")


def prepare_run(run_id, scenario, tasks_file):
    """Resolve and validate the effective scenario before contacting Raft."""
    directory = Path("runs") / run_id
    if directory.is_symlink() or directory.parent.is_symlink():
        raise RegistryError("Run path cannot traverse a symlink")
    state = RunRegistry(directory).read() if directory.exists() else {}
    scenario = scenario or state.get("scenario")
    if not scenario:
        raise RegistryError("A new Run using --tasks-file requires --scenario")
    template = scenario_path(scenario)
    check_binding(state, scenario)
    prepared = None
    if tasks_file is not None or not state.get("scenario_initialized"):
        prepared = load_scenario(template, tasks_file=tasks_file)
        fingerprint = state.get("scenario_fingerprint")
        if (fingerprint is not None or state.get("scenario_initialized")) and prepared[1] != fingerprint:
            raise RegistryError("Run scenario or task setup differs from the original fingerprint; use a new Run ID")
    return template, prepared


def _batch_plan(path):
    path = Path(path).absolute()
    batch = read_input_json(path, "batch")
    if not isinstance(batch, dict) or batch.keys() - {"runs", "max_parallel"}:
        raise RegistryError("Batch fields support only runs and max_parallel")
    runs = batch.get("runs")
    parallel = batch.get("max_parallel", 1)
    if not isinstance(runs, list) or not runs or type(parallel) is not int or parallel < 1:
        raise RegistryError("runs must be a non-empty list and max_parallel a positive integer")
    plan = []
    seen = set()
    for item in runs:
        if not isinstance(item, dict) or item.keys() - {
            "run_id", "scenario", "tasks_file", "duration", "idle_timeout", "key_from",
        }:
            raise RegistryError("Invalid batch Run configuration fields")
        run_id, scenario = item.get("run_id"), item.get("scenario")
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id) or run_id in seen:
            raise RegistryError("Invalid or duplicate batch Run ID")
        if not isinstance(scenario, str) or not scenario:
            raise RegistryError("Batch Runs must specify a scenario name")
        seen.add(run_id)
        argv = [sys.executable, "-m", "trulab", "run", "--scenario=" + scenario, "--non-interactive"]
        tasks_file = None
        if "tasks_file" in item:
            value = item["tasks_file"]
            if not isinstance(value, str) or not value:
                raise RegistryError("tasks_file must be a JSON file path")
            tasks_file = path.parent / value
            argv.extend(("--tasks-file", str(tasks_file)))
        if "key_from" in item:
            ref = item["key_from"]
            if not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}/[^/\\\x00-\x1f]+", ref):
                raise RegistryError("key_from must be a local Run/Agent reference")
            argv.append("--key-from=" + ref)
        for key in ("duration", "idle_timeout"):
            if key in item:
                seconds = item[key]
                if type(seconds) not in (int, float) or not (0 < seconds < math.inf):
                    raise RegistryError(f"{key} must be a finite positive number")
                argv.extend(("--" + key.replace("_", "-"), str(seconds)))
        if "duration" not in item and "idle_timeout" not in item:
            argv.extend(("--idle-timeout", "60"))
        # Finish validating the entire manifest before any Run gets started.
        prepare_run(run_id, scenario, tasks_file)
        plan.append((run_id, [*argv, "--", run_id]))
    return parallel, plan


def _launch(argv):
    # Keep stdout available for one machine-readable batch summary.
    return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=sys.stderr)


def run_batch(path, *, launch=None):
    parallel, plan = _batch_plan(path)
    launch = _launch if launch is None else launch
    pending = deque(plan)
    active = {}
    results = {}
    try:
        while pending or active:
            while pending and len(active) < parallel:
                run_id, argv = pending.popleft()
                try:
                    active[run_id] = launch(argv)
                except OSError:
                    results[run_id] = None
            for run_id, process in list(active.items()):
                code = process.poll()
                if code is not None:
                    results[run_id] = code
                    del active[run_id]
            if active and (not pending or len(active) == parallel):
                time.sleep(0.05)
    finally:
        # A terminated batch must leave neither queued jobs nor child controllers running.
        for process in active.values():
            process.terminate()
        for process in active.values():
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    return [{"run_id": run_id, "status": "succeeded" if results[run_id] == 0 else "failed",
             "exit_code": results[run_id], "path": str(Path("runs", run_id).absolute()),
             "usage": read_usage(Path("runs", run_id)) if results[run_id] is not None else None}
            for run_id, _ in plan]
