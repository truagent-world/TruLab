"""Live three-arm experiment. Importing this module does not start a run."""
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
from experiments.openlibrary_years.run import record_error
from experiments.openlibrary_duplicates.controller import ObservedRuntime
from .controller import ConflictController
from .evaluate import evaluate
from .prepare import ARMS, REPORTS, build


def run_arm(directory, template, fingerprint, arm, key, *, duration, turn_timeout, gate_timeout):
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "trace").mkdir(mode=0o700)
    journal = Journal(directory / "experiment", secrets=(key,))
    out = journal.directory
    runtime = ObservedRuntime(journal, turn_timeout)
    write_json(directory / "runtime-bindings.json", runtime.config)
    source = Path(__file__).resolve().parent
    meta = {"arm": arm, "status": "initializing", "runtime": runtime.config,
            "duration": duration, "gate_timeout": gate_timeout, "scenario_sha256": fingerprint,
            "code_sha256": digest({str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                                   for package in (source, source.parent / "openlibrary_handoff",
                                                   source.parent / "openlibrary_years",
                                                   source.parent / "openlibrary_duplicates")
                                   for p in package.glob("*.py")})}
    write_json(out / "manifest.json", meta)
    controller = None
    ready = stopped = captured = False
    try:
        meta["executable"] = runtime_preflight()
        meta["platform_sha256"] = source_fingerprint()
        config, actual, _ = load_template(template, run_handler_smoke=False)
        if actual != fingerprint:
            raise ValueError("模板发生变化")
        controller = ConflictController(connect(), runtime, directory, create=True,
                                         state_dir=ROOT / "state", journal=journal,
                                         arm=arm, gate_timeout=gate_timeout)
        note = controller.prepare_admin()
        if note:
            raise RuntimeError(note)
        initialize(controller, template, None, prepared=(config, actual))
        meta["seed_sha256"] = controller.prepare_tickets(template)
        if meta["seed_sha256"] != digest(database(template / config["world"]["database"]["db"])):
            raise RuntimeError("运行数据库与模板不一致")
        for aid in (controller.importer, controller.lit):
            controller.bind_key(aid, key)
        controller.start_tickets()
        ready = True
        meta["status"] = "running"
        write_json(out / "manifest.json", meta)
        controller.auto_run = True
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline:
            controller.poll()
            if controller.advance():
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
        meta["run_status"] = meta["status"]
        if controller:
            try:
                controller.stop_experiment()
                if controller._has_active_agents():
                    raise RuntimeError("仍有工作线程，不能确认最终状态")
                stopped = True
            except Exception as exc:
                record_error(meta, journal, "shutdown_failed", exc, key)
        meta["stopped"] = stopped
        if ready and stopped:
            try:
                backup(controller.db, out / "final.sqlite")
                write_json(out / "final-state.json", controller.registry.read())
                captured = True
            except Exception as exc:
                record_error(meta, journal, "evidence_incomplete", exc, key)
            try:
                write_json(out / "discussions.json", {
                    t["id"]: controller.client.messages(t["id"]) for t in controller._targets()})
            except Exception as exc:
                record_error(meta, journal, "evidence_incomplete", exc, key)
        journal.emit("run_ended", status=meta["status"])
        write_json(out / "manifest.json", meta)
    if captured:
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
    results, manifests = {}, []
    for arm, directory in directories.items():
        out = directory / "experiment"
        if (out / "result.json").is_file():
            results[arm] = read_json(out / "result.json")
            manifests.append(read_json(out / "manifest.json"))
    fields = ("seed_sha256", "scenario_sha256", "platform_sha256", "code_sha256",
              "runtime", "duration", "gate_timeout", "executable")
    matched = set(results) == set(ARMS) and all(
        manifests[0].get(k) is not None and all(m.get(k) == manifests[0][k] for m in manifests)
        for k in fields) and all(r["arm"] == arm for arm, r in results.items())
    baseline = results.get("a", {}).get("process", {}).get("seconds_to_close")
    deltas = {}
    if matched and results["a"]["automatic_checks_passed"] and baseline is not None:
        for arm in ("b", "c"):
            process = results[arm].get("process", {})
            elapsed = process.get("seconds_to_close")
            if elapsed is not None:
                deltas[arm] = {"seconds_vs_a": elapsed - baseline,
                               "calls_vs_a": process["calls"] - results["a"]["process"]["calls"],
                               "conflict_observed": process["controlled_conflict"]}
    return {"results": results, "matched_controls": matched, "observed_deltas": deltas,
            "note": "A 为顺序基准。B、C 单列等待和冲突恢复时间。未形成冲突的样本不能作为恢复成功。"}


def main():
    parser = argparse.ArgumentParser(description="依次运行三组真实模型实验，或仅汇总本地结果。")
    parser.add_argument("--series-id", required=True)
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--duration", type=positive, default=1800)
    parser.add_argument("--turn-timeout", type=positive, default=600)
    parser.add_argument("--gate-timeout", type=positive, default=120)
    parser.add_argument("--summarize", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,22}", args.series_id):
        parser.error("series-id 必须为 1–22 位字母、数字、下划线或短横线")
    report = REPORTS / args.series_id
    directories = {arm: ROOT / "runs" / f"{args.series_id}-edit-{arm}" for arm in ARMS}
    output = report / "comparison.json"
    if args.summarize:
        if not report.is_dir() or not any((d / "experiment/result.json").exists()
                                         for d in directories.values()):
            parser.error("没有可汇总的结果")
        write_json(output, summary(directories))
        print(output)
        return
    if any(p.exists() for p in (report, *directories.values())):
        parser.error("此 ID 已使用，改用新 ID 以保留现场")
    if args.gate_timeout >= min(args.duration, args.turn_timeout):
        parser.error("同步等待时间须小于单回合和整组时限")
    if not args.key_file:
        parser.error("真实运行需要 --key-file")
    with args.key_file.expanduser().open(encoding="utf-8") as stream:
        key = stream.read(16385).strip()
    if not key or len(key) > 16384 or any(c.isspace() for c in key):
        parser.error("Key 文件只能包含一个 Key")
    Path(__file__).resolve().parent.chmod(0o700)
    report.mkdir(parents=True, mode=0o700)
    template = build(report / "ol_edits")
    fingerprint = load_template(template, run_handler_smoke=False)[1]
    for arm, directory in directories.items():
        print("启动", directory.name, flush=True)
        result = run_arm(directory, template, fingerprint, arm, key, duration=args.duration,
                         turn_timeout=args.turn_timeout, gate_timeout=args.gate_timeout)
        comparison = summary(directories)
        write_json(output, comparison)
        print(directory.name, result["execution_status"], result["verdict"], flush=True)
        meta = read_json(directory / "experiment/manifest.json")
        if (not meta["stopped"]
                or meta["run_status"] in {"setup_failed", "operator_cancelled"}):
            break
    print(output)
    if not comparison["matched_controls"] or not all(
            r["automatic_checks_passed"] for r in comparison["results"].values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
