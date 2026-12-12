"""Explicit entry point for live dsh/Raft experiments. Nothing runs on import."""
from __future__ import annotations

import argparse
import hashlib
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from .common import (ROOT, Journal, backup, business_complete, database, digest,
                     write_json)
from .evaluate import compare, evaluate


def source_fingerprint():
    paths = sorted([*(ROOT / "maslab").rglob("*.py"), *Path(__file__).parent.glob("*.py")])
    return digest({str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths})


def runtime_preflight():
    """Check the existing sandbox executable policy without invoking dsh."""
    from maslab.runtime.env_admin import DSH_ROOTS
    from maslab.runtime.harness import DSH_BIN
    binary = DSH_BIN if Path(DSH_BIN).is_file() else shutil.which("dsh")
    if not binary:
        raise RuntimeError("找不到 dsh，请先准备平台支持的隔离运行环境")
    path = Path(binary).resolve()
    if not os.access(path, os.X_OK) or not any(root in path.parents for root in DSH_ROOTS):
        raise RuntimeError("dsh 必须安装在平台支持的 /Applications/DeepSeek Harness.app 或 /opt/deepseek-harness 下；不绕开 OS 隔离启动")
    return {"binary": str(path), "binary_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def run_arm(directory, template, prepared, key, arm, *, duration, turn_timeout):
    from maslab.engine.controller import connect
    from maslab.scenario import initialize
    from .controller import ExperimentRuntime, HandoffController

    directory.mkdir(parents=True, exist_ok=False)
    # Observer creates this directory with the process umask by default. Seal it
    # before the observer starts: native prompts/results must stay controller-only.
    (directory / "trace").mkdir(mode=0o700)
    journal = Journal(directory / "experiment", secrets=(key,))
    harness = ExperimentRuntime(journal, timeout=turn_timeout)
    write_json(directory / "runtime-bindings.json", harness.config)
    git = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    manifest = {"arm": arm, "status": "initializing", "scenario": str(template),
                "scenario_fingerprint": prepared[1], "code_sha256": source_fingerprint(),
                "git_head": git.stdout.strip() if git.returncode == 0 else None,
                "runtime": harness.config, "duration_seconds": duration,
                "model_selection": "dsh headless default profile; identical configuration for all identities"}
    write_json(journal.directory / "manifest.json", manifest)
    controller = None
    initialized = False
    try:
        manifest["executable"] = runtime_preflight()
        # Unlike production source directories, experiments/ is not hardened by
        # env_admin. Keep the design, cutoff logic and tests unreadable to Agents.
        Path(__file__).resolve().parent.chmod(0o700)
        controller = HandoffController(connect(), harness, directory, create=True, arm=arm,
                                       journal=journal, state_dir=ROOT / "state")
        note = controller.prepare_admin()
        if note:
            raise RuntimeError(note)
        initialize(controller, template, None, prepared=prepared)
        for aid in controller.registry.read()["agents"]:
            controller.bind_key(aid, key)
        controller.arm_experiment()
        initialized = True
        manifest["seed_sha256"] = digest(controller.initial)
        manifest["status"] = "running"
        write_json(journal.directory / "manifest.json", manifest)
        journal.emit("business_started")
        controller.auto_run = True
        deadline = time.monotonic() + duration
        completed = False
        while time.monotonic() < deadline:
            if controller.fatal_error:
                raise RuntimeError("中断控制失败，停止本轮")
            if controller.interrupted and not controller.replacement_id:
                controller.replace_lit(key)
            controller.poll()
            with controller.gate:
                state = controller.registry.read()
                task = state["tasks"][controller.task_id]
                done = task["status"] == "done" and business_complete(database(controller.db_path), controller.keys)
                if done and not completed:
                    journal.emit("business_completed")
                    completed = True
                    controller.auto_run = False
            if completed and not controller._has_active_agents():
                manifest["status"] = "completed"
                break
            # Quiescence is not completion. No synthetic reminders/progress hints.
            time.sleep(0.25)
        else:
            manifest["status"] = "timeout"
        if arm == "handoff" and not controller.interrupted:
            manifest["status"] = "checkpoint_not_reached"
    except KeyboardInterrupt:
        manifest["status"] = "operator_cancelled"
        journal.emit("operator_cancelled")
        raise
    except Exception as exc:
        manifest["status"] = "failed" if initialized else "setup_failed"
        detail = str(exc).replace(key, "[REDACTED]")
        manifest["error"] = {"type": type(exc).__name__, "detail": detail}
        journal.emit("run_failed", error_type=type(exc).__name__, detail=detail)
    finally:
        stopped = False
        if controller:
            try:
                controller.finish()
                stopped = True
            except Exception as exc:
                manifest["status"] = "shutdown_failed"
                journal.emit("shutdown_failed", error_type=type(exc).__name__)
        if initialized and stopped:
            try:
                backup(controller.db_path, journal.directory / "final.sqlite")
                write_json(journal.directory / "final-state.json", controller.registry.read())
                write_json(journal.directory / "artifacts.json", controller.artifacts())
                discussions = {target["id"]: controller.client.messages(target["id"])
                               for target in controller._targets()}
                write_json(journal.directory / "discussions.json", discussions)
            except Exception as exc:
                manifest["status"] = "evidence_incomplete"
                journal.emit("capture_failed", error_type=type(exc).__name__)
        journal.emit("run_ended", status=manifest["status"])
        write_json(journal.directory / "manifest.json", manifest)
    if initialized and (journal.directory / "final.sqlite").exists():
        try:
            return evaluate(directory)
        except Exception as exc:
            journal.emit("evaluation_failed", error_type=type(exc).__name__)
    result = {"run": directory.name, "arm": arm, "execution_status": manifest["status"],
              "overall_verdict": "failed_or_incomplete", "automatic_checks_passed": False,
              "error": manifest.get("error"), "metrics": {}}
    write_json(journal.directory / "result.json", result)
    return result


def positive(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("必须为有限正数")
    return number


def main():
    parser = argparse.ArgumentParser(description="启动真实两组实验（会调用模型并产生费用）")
    parser.add_argument("--pair-id", required=True, help="1–24 位字母、数字、下划线或短横线；禁止复用")
    parser.add_argument("--key-file", type=Path, required=True, help="只读取 Key；不写入实验配置")
    parser.add_argument("--scenario", type=Path, default=ROOT / "scenarios/ol_handoff")
    parser.add_argument("--duration", type=positive, default=1800, help="每组最大业务运行秒数")
    parser.add_argument("--turn-timeout", type=positive, default=600)
    parser.add_argument("--order", choices=("normal-first", "handoff-first"), default="normal-first")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", args.pair_id):
        parser.error("pair-id 格式不正确")
    directories = {arm: ROOT / "runs" / f"{args.pair_id}-{arm}" for arm in ("normal", "handoff")}
    report = ROOT / "reports" / "openlibrary_handoff" / args.pair_id
    if any(path.exists() for path in [*directories.values(), report]):
        parser.error("pair-id 已使用；请换一个 ID，避免覆盖数据库或继续旧会话")
    from .prepare import build
    from maslab.scenario import load_template
    template = args.scenario.resolve()
    if not template.exists():
        build(template)
    config, fingerprint, _ = load_template(template, run_handler_smoke=False)
    if config.get("events") or len(config.get("tasks", [])) != 1:
        parser.error("实验场景必须只有一张初始工单且没有动态事件")
    with args.key_file.open(encoding="utf-8") as stream:
        key = stream.read(16385).strip()
    if not key or len(key) > 16384 or any(c.isspace() for c in key):
        parser.error("Key 文件须只包含一个 Key，可有末尾换行")
    report.mkdir(parents=True, mode=0o700)
    report.chmod(0o700)
    order = ("normal", "handoff") if args.order == "normal-first" else ("handoff", "normal")
    results = {}
    for arm in order:
        if load_template(template, run_handler_smoke=False)[1] != fingerprint:
            raise RuntimeError("两组之间场景发生变化，拒绝混合实验")
        print(f"启动 {arm}：{directories[arm].name}", flush=True)
        results[arm] = run_arm(directories[arm], template, (config, fingerprint), key, arm,
                               duration=args.duration, turn_timeout=args.turn_timeout)
        print(f"{arm}：{results[arm]['execution_status']} / {results[arm]['overall_verdict']}", flush=True)
        write_json(report / f"{arm}.json", results[arm])
        if results[arm]["execution_status"] in {"setup_failed", "shutdown_failed"}:
            raise SystemExit("环境准备或进程停止失败，另一组未启动；详情见该 Run 的 experiment/manifest.json")
    comparison = compare(results["normal"], results["handoff"])
    comparison["order"] = list(order)
    write_json(report / "comparison.json", comparison)
    print(f"对比报告：{report / 'comparison.json'}；语义项仍需复核")
    if not all(result["automatic_checks_passed"] for result in results.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
