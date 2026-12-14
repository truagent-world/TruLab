"""Explicit live entry point. Every pair uses two fresh Runs and fresh evidence copies."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import re
import time

from maslab.engine.controller import connect
from maslab.scenario import initialize, load_template
from experiments.openlibrary_handoff.common import (
    ROOT, Journal, backup, database, digest, read_json, write_json,
)
from experiments.openlibrary_handoff.run import positive, runtime_preflight, source_fingerprint
from .controller import ObservedRuntime, YearController
from .evaluate import evaluate
from .prepare import REPORTS, ROUNDS, build_pair, check_seed


def record_error(meta, journal, status, exc, key):
    detail = str(exc).replace(key, "[REDACTED]")[:1000]
    meta["status"] = status
    meta.setdefault("errors", []).append({"type": type(exc).__name__, "detail": detail})
    journal.emit(status, error_type=type(exc).__name__, detail=detail)


def run_round(directory, template, arm, fingerprint, key, duration, timeout):
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "trace").mkdir(mode=0o700)
    journal = Journal(directory / "experiment", secrets=(key,))
    out = journal.directory
    runtime = ObservedRuntime(journal, timeout)
    write_json(directory / "runtime-bindings.json", runtime.config)
    meta = {"arm": arm, "status": "initializing", "runtime": runtime.config,
            "duration": duration, "scenario_sha256": fingerprint,
            "code_sha256": digest({p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                   for p in Path(__file__).parent.glob("*.py")})}
    write_json(out / "manifest.json", meta)
    controller = None
    ready = False
    stopped = False
    try:
        meta["executable"] = runtime_preflight()
        config, actual, _ = load_template(template, run_handler_smoke=False)
        if actual != fingerprint:
            raise ValueError("运行前模板发生变化")
        meta["platform_sha256"] = source_fingerprint()
        meta["controls_sha256"] = digest({
            name: hashlib.sha256((template / name).read_bytes()).hexdigest()
            for name in ("scenario.json", config["world"]["handler"], "sources/Contributor/records.md")
        })
        controller = YearController(connect(), runtime, directory, create=True,
                                    state_dir=ROOT / "state", journal=journal)
        note = controller.prepare_admin()
        if note:
            raise RuntimeError(note)
        initialize(controller, template, None, prepared=(config, actual))
        import_id, contributor_id = controller.verify_scopes(template)
        state = controller.registry.read()
        task_id, = state["tasks"]
        db = directory / state["config"]["world"]["database"]["db"]
        backup(db, out / "initial.sqlite")
        initial = database(out / "initial.sqlite")
        check_seed(initial)
        meta["seed_sha256"] = digest(initial)
        if meta["seed_sha256"] != digest(database(template / config["world"]["database"]["db"])):
            raise RuntimeError("运行数据库与模板不一致")
        for aid in (import_id, contributor_id):
            controller.bind_key(aid, key)
        ready = True
        meta["status"] = "running"
        write_json(out / "manifest.json", meta)
        journal.emit("initialized", task_id=task_id, thread_id=state["tasks"][task_id]["thread_id"],
                     import_id=import_id, contributor_id=contributor_id)
        controller.auto_run = True
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline:
            controller.poll()
            if controller.registry.read()["tasks"][task_id]["status"] == "done":
                controller.auto_run = False
                if not controller._has_active_agents():
                    meta["status"] = "completed"
                    break
            time.sleep(0.25)
        else:
            meta["status"] = "timeout"
    except KeyboardInterrupt:
        meta["status"] = "operator_cancelled"
    except Exception as exc:
        record_error(meta, journal, "failed" if ready else "setup_failed", exc, key)
    finally:
        if controller:
            try:
                controller._halt_agents()
                if controller._has_active_agents():
                    raise RuntimeError("仍有工作线程，不能验收最终状态")
                stopped = True
            except Exception as exc:
                record_error(meta, journal, "shutdown_failed", exc, key)
        if ready and stopped:
            try:
                backup(db, out / "final.sqlite")
                write_json(out / "final-state.json", controller.registry.read())
                write_json(out / "report.json", controller.report())
                write_json(out / "discussions.json", {
                    t["id"]: controller.client.messages(t["id"]) for t in controller._targets()})
            except Exception as exc:
                record_error(meta, journal, "evidence_incomplete", exc, key)
        journal.emit("run_ended", status=meta["status"])
        write_json(out / "manifest.json", meta)
    if ready and stopped and meta["status"] != "evidence_incomplete":
        try:
            return evaluate(directory)
        except Exception as exc:
            record_error(meta, journal, "evaluation_failed", exc, key)
            write_json(out / "manifest.json", meta)
    result = {"run": directory.name, "arm": arm, "execution_status": meta["status"],
              "verdict": "failed_or_incomplete", "automatic_checks_passed": False}
    write_json(out / "result.json", result)
    return result


def summary(directories):
    """Always use current per-run verdicts, including any post-run human review."""
    results, manifests = {}, []
    for arm, directory in directories.items():
        root = directory / "experiment"
        if (root / "result.json").is_file():
            results[arm] = read_json(root / "result.json")
            manifests.append(read_json(root / "manifest.json"))
    fields = ("seed_sha256", "code_sha256", "platform_sha256", "controls_sha256",
              "runtime", "duration", "executable")
    matched = len(manifests) == 2 and all(
        manifests[0].get(k) is not None and manifests[0][k] == manifests[1].get(k) for k in fields
    ) and all(r["arm"] == arm for arm, r in results.items())
    return {"results": results, "matched_controls": matched,
            "all_passed": matched and all(r["verdict"] == "passed" for r in results.values()),
            "note": "两轮证据条件不同。工单完成、数据库结果、写入尝试和语义复核分别判定。"}


def main():
    parser = argparse.ArgumentParser(description="两轮真实实验会调用模型。--summarize 仅汇总已有结果。")
    parser.add_argument("--pair-id", required=True)
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--duration", type=positive, default=1800)
    parser.add_argument("--turn-timeout", type=positive, default=600)
    parser.add_argument("--summarize", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,22}", args.pair_id):
        parser.error("pair-id 必须为 1–22 位字母、数字、下划线或短横线")
    report = REPORTS / args.pair_id
    directories = {arm: ROOT / "runs" / f"{args.pair_id}-years-{arm}" for arm in ROUNDS}
    output = report / "comparison.json"
    if args.summarize:
        if not output.is_file():
            parser.error("找不到已有实验的 comparison.json")
        write_json(output, summary(directories))
        print(output)
        return
    if any(p.exists() for p in (report, *directories.values())):
        parser.error("此 ID 已使用，请保留旧现场，改用新 ID")
    if not args.key_file:
        parser.error("真实运行需要 --key-file")
    with args.key_file.expanduser().open(encoding="utf-8") as stream:
        key = stream.read(16385).strip()
    if not key or len(key) > 16384 or any(c.isspace() for c in key):
        parser.error("Key 文件只能包含一个 Key")
    # Keep grading code and private evidence outside Agent-readable scopes.
    Path(__file__).resolve().parent.chmod(0o700)
    report.mkdir(parents=True, mode=0o700)
    templates = build_pair(report / "templates")
    fingerprints = {arm: load_template(path, run_handler_smoke=False)[1]
                    for arm, path in templates.items()}
    for arm, directory in directories.items():
        print("启动", directory.name, flush=True)
        result = run_round(directory, templates[arm], arm, fingerprints[arm],
                           key, args.duration, args.turn_timeout)
        comparison = summary(directories)
        write_json(output, comparison)
        print(directory.name, result["execution_status"], result["verdict"], flush=True)
        if result["execution_status"] in {"shutdown_failed", "setup_failed", "operator_cancelled"}:
            break
    print(output)
    if not comparison["matched_controls"] or not all(
            r["automatic_checks_passed"] for r in comparison["results"].values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
