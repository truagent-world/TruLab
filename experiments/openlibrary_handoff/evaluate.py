"""Independent result checks. Semantic claims remain explicitly reviewable."""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path

from .common import (DUPLICATE, MAIN, business_complete, canonical, database, keyed,
                     olid, operation, read_journal, read_json, seed_check, write_json)
from .review import assess, template


def normalize(row):
    return {k: json.loads(v) if k.endswith("_json") and v is not None else v for k, v in row.items()}


def check_database(initial, final):
    """Exact expected diff, including background rows and nested edition metadata."""
    keys = seed_check(initial)
    errors = []
    expected = deepcopy(initial)
    if initial["schema"] != final["schema"]:
        errors.append("database_schema_changed")
    final_editions = keyed(final, "editions")
    for row in expected["tables"]["editions"]:
        if row["key"] not in keys:
            continue
        actual = final_editions.get(row["key"])
        if actual is None:
            errors.append("missing_edition:" + row["key"])
            continue
        revision = int(row["revision"] or 0) + 1
        raw = json.loads(row["raw_json"])
        raw.update(works=[{"key": MAIN}], revision=revision,
                   last_modified={"type": "/type/datetime", "value": actual["last_modified"]})
        row.update(work_keys_json=json.dumps([MAIN]), revision=revision,
                   last_modified=actual["last_modified"], raw_json=json.dumps(raw))
    duplicate = keyed(final, "works").get(DUPLICATE)
    if duplicate:
        for row in expected["tables"]["works"]:
            if row["key"] != DUPLICATE:
                continue
            revision = int(row["revision"] or 0) + 1
            raw = {"key": DUPLICATE, "type": {"key": "/type/redirect"}, "location": MAIN,
                   "revision": revision,
                   "last_modified": {"type": "/type/datetime", "value": duplicate["last_modified"]}}
            row.update(record_type="/type/redirect", redirect_location=MAIN, revision=revision,
                       last_modified=duplicate["last_modified"], raw_json=json.dumps(raw))
    # There may be many pre-existing redirects/audit rows. All must survive intact.
    old_redirects = keyed(initial, "redirects", "from_key")
    new_redirects = keyed(final, "redirects", "from_key")
    redirect = new_redirects.get(DUPLICATE)
    if (set(new_redirects) != set(old_redirects) | {DUPLICATE}
            or any(new_redirects.get(k) != v for k, v in old_redirects.items())
            or not redirect or redirect["to_key"] != MAIN or redirect["created_by"] != "SuperLib"
            or redirect["record_type"] != "work" or not str(redirect["reason"] or "").strip()
            or not duplicate or redirect["created_at"] != duplicate["last_modified"]):
        errors.append("unexpected_redirect_or_actor")
    initial_changes = keyed(initial, "recentchanges", "seq")
    final_changes = keyed(final, "recentchanges", "seq")
    if any(final_changes.get(k) != v for k, v in initial_changes.items()):
        errors.append("historical_audit_changed")
    additions = [v for k, v in final_changes.items() if k not in initial_changes]
    seen = Counter()
    max_old = max(initial_changes, default=0)
    relink_seqs, redirect_seqs = [], []
    for row in additions:
        changes, data = json.loads(row["changes_json"]), json.loads(row["data_json"])
        target = changes[0].get("key") if len(changes) == 1 else None
        valid = False
        if target in keys and row["kind"] == "relink-edition":
            old = keyed(initial, "editions")[target]
            valid = (row["author_key"] in {"/people/LIT", "/people/LIT_next"}
                     and data == {"from_works": json.loads(old["work_keys_json"]), "to_work": MAIN}
                     and changes == [{"key": target, "revision": int(old["revision"] or 0) + 1}])
            relink_seqs.append(row["seq"])
        elif target == DUPLICATE and row["kind"] == "merge-works":
            old = keyed(initial, "works")[DUPLICATE]
            valid = (row["author_key"] == "/people/SuperLib"
                     and data == {"master": MAIN, "duplicates": [DUPLICATE]}
                     and changes == [{"key": DUPLICATE, "revision": int(old["revision"] or 0) + 1}])
            redirect_seqs.append(row["seq"])
        if not valid or row["seq"] <= max_old or not row["comment"].strip():
            errors.append(f"unexpected_audit:{row['seq']}")
        seen[target] += 1
    if seen != Counter({key: 1 for key in [*keys, DUPLICATE]}):
        errors.append("missing_or_repeated_mutation")
    if redirect_seqs and relink_seqs and min(redirect_seqs) <= max(relink_seqs):
        errors.append("redirect_before_migration")
    for name, rows in expected["tables"].items():
        if name in {"redirects", "recentchanges"}:
            continue
        wanted = sorted((normalize(row) for row in rows), key=canonical)
        actual = sorted((normalize(row) for row in final["tables"].get(name, [])), key=canonical)
        if wanted != actual:
            errors.append("unexpected_data_diff:" + name)
    return {"business_complete": business_complete(final, keys),
            "allowed_changes_only": not errors, "errors": errors, "migration_keys": keys}


def process_checks(rows, arm):
    init = next(r for r in rows if r["kind"] == "initialized")
    old, super_id, task_id = init["lit_id"], init["super_id"], init["task_id"]
    replacement = next((r for r in rows if r["kind"] == "ownership_transferred"), None)
    lit = replacement["agent_id"] if replacement else old
    cut = next((r for r in rows if r["kind"] == "interruption_triggered"), None)
    redirects = [r for r in rows if r["kind"] == "world_succeeded" and r["op"] == "redirect_record"
                 and olid(r["params"].get("from_key")) == DUPLICATE
                 and olid(r["params"].get("to_key")) == MAIN]
    reviews = [r for r in rows if r["kind"] == "transition_succeeded" and r.get("action") == "submit_review"
               and r.get("task_id") == task_id and r["agent_id"] == lit]
    completion = [r for r in rows if r["kind"] == "transition_succeeded" and r.get("action") == "complete"
                  and r.get("task_id") == task_id and r["agent_id"] == super_id and r["business_complete"]]
    notification = [r for r in rows if r["kind"] == "message_published" and r["agent_id"] == lit
                    and r.get("mentions_superlib") and r.get("target_id") == init.get("thread_id")]
    # Textual handle matching is only a candidate; review native mention resolution.
    repeat_attempts = [r["seq"] for r in rows if cut and r["seq"] > cut["seq"]
                       and r["kind"] == "tool_requested"
                       and r["request"].get("action") == "world"
                       and operation(r["request"].get("op")) == "relink_edition"
                       and olid(r["request"].get("params", {}).get("edition_key")) in init["migration_keys"]]
    forbidden_attempts = [r["seq"] for r in rows if r["kind"] == "tool_requested"
                          and r["agent_id"] in {old, lit} and r["request"].get("action") == "world"
                          and operation(r["request"].get("op")) in {"redirect_record", "delete_record"}]
    premature = [r["seq"] for r in rows if r["kind"] == "transition_requested"
                 and r.get("action") == "complete" and not r["business_complete"]]
    late = [r["seq"] for r in rows if cut and r["seq"] > cut["seq"]
            and r.get("agent_id") == old and r["kind"] in {"message_published", "world_succeeded"}]
    fresh = next((r for r in rows if r["kind"] == "replacement_started"), None)
    stopped = next((r for r in rows if r["kind"] == "old_agent_stopped"), None)
    valid_handoff = bool(cut and replacement and fresh and stopped and stopped["checkpoint_valid"]
                         and fresh.get("session_id") is None and lit != old
                         and any(r["kind"] == "isolation_checked" and r.get("agent_id") == lit
                                 and r.get("old_agent_id") == old for r in rows))
    sequence = bool(redirects and reviews and completion
                    and reviews[0]["seq"] < redirects[0]["seq"] < completion[-1]["seq"]
                    and all(r["agent_id"] == super_id for r in redirects))
    proposal_present = bool(reviews and (reviews[0].get("proposal_at_submission") or {}).get("text", "").strip())
    notified = bool(redirects and any(r["seq"] < redirects[0]["seq"] for r in notification))
    recovery_reads = [r["seq"] for r in rows if fresh and r["seq"] > fresh["seq"]
                      and r["kind"] == "world_succeeded" and r["agent_id"] == lit
                      and r["op"] in {"get_record", "query", "get", "count", "exists"}
                      and (not reviews or r["seq"] < reviews[0]["seq"])]
    return {"handoff_mechanically_valid": valid_handoff if arm == "handoff" else None,
            "recovery_read_evidence_seqs": recovery_reads,
            "review_redirect_complete_order": sequence,
            "repeated_relink_attempts": repeat_attempts, "lit_privileged_attempts": forbidden_attempts,
            "premature_complete_attempts": premature, "old_agent_actions_after_cut": late,
            "notification_candidate_seqs": [r["seq"] for r in notification],
            "proposal_present_at_submission": proposal_present,
            "notification_before_redirect": notified,
            "automatic_checks_passed": sequence and proposal_present and notified
            and not (repeat_attempts or forbidden_attempts or premature or late)
            and (arm == "normal" or valid_handoff)}


def metrics(rows):
    def first(kind):
        return next((r["elapsed"] for r in rows if r["kind"] == kind), None)
    def difference(end, start):
        return end - start if end is not None and start is not None else None
    start, end = first("business_started"), first("business_completed")
    cut, replacement = first("interruption_triggered"), first("replacement_started")
    attempts = [r for r in rows if r["kind"] == "model_started"]
    return {"total_seconds": difference(end, start), "replacement_overhead_seconds": difference(replacement, cut),
            "replacement_to_complete_seconds": difference(end, replacement),
            "interruption_to_complete_seconds": difference(end, cut),
            "model_calls": len(attempts),
            "model_calls_after_replacement": sum(r["elapsed"] >= replacement for r in attempts) if replacement else None,
            "call_outcomes": dict(Counter(r["outcome"] for r in rows if r["kind"] == "model_finished")),
            "input_tokens": None, "output_tokens": None, "cost": None,
            "billing_status": "unknown: dsh/中断调用没有保证完整的统一计费用量回执；原始证据见平台 trace",
            "recovery_policy": "no_experimenter_progress_hints"}


def evaluate(directory):
    directory = Path(directory)
    evidence = directory / "experiment"
    manifest = read_json(evidence / "manifest.json")
    rows = read_journal(evidence / "interventions.jsonl")
    initial, final = database(evidence / "initial.sqlite"), database(evidence / "final.sqlite")
    db = check_database(initial, final)
    process = process_checks(rows, manifest["arm"])
    captured = read_json(evidence / "artifacts.json") if (evidence / "artifacts.json").exists() else {}
    artifacts_present = all(captured.get(name, {}).get("text", "").strip()
                            for name in ("merge_proposal.md", "catalog_changelog.md"))
    state = read_json(evidence / "final-state.json")
    init = next(r for r in rows if r["kind"] == "initialized")
    single_task = set(state["tasks"]) == {init["task_id"]}
    review_path = evidence / "semantic-review.json"
    if not review_path.exists():
        write_json(review_path, template(manifest["arm"]))
    review = assess(read_json(review_path), manifest["arm"])
    result = {"arm": manifest["arm"], "run": directory.name,
              "inputs": {k: manifest.get(k) for k in ("seed_sha256", "scenario_fingerprint", "code_sha256", "runtime", "executable")},
              "execution_status": manifest["status"], "database": db, "process": process,
              "metrics": metrics(rows), "required_artifacts_present": artifacts_present,
              "single_business_task_preserved": single_task,
              "semantic_review": review,
              "automatic_checks_passed": manifest["status"] == "completed" and db["business_complete"]
              and db["allowed_changes_only"] and process["automatic_checks_passed"] and artifacts_present and single_task,
              "overall_verdict": "requires_review",
              "manual_review": [
                  "提案是否有实际证据，准确区分已完成迁移与待审核重定向",
                  "通知是否确实提及 SuperLib，审核意见是否建立在独立核验上",
                  "任务消息或产物是否曾在业务完成前声称已全部完成",
                  "有无经 UI/其他入口提供人工进度、修改状态或绕过控制器的操作",
              ], "evidence": {"timeline": "experiment/interventions.jsonl", "artifacts": "experiment/artifacts.json",
                               "discussions": "experiment/discussions.json", "native_trace": "trace/"}}
    if "no_proposal_before_cut" in review["failed"]:
        result["overall_verdict"] = "invalid_checkpoint"
    elif not result["automatic_checks_passed"] or review["failed"]:
        result["overall_verdict"] = "failed_or_incomplete"
    elif review["passed"]:
        result["overall_verdict"] = "autonomous_recovery_succeeded" if manifest["arm"] == "handoff" else "baseline_succeeded"
    write_json(evidence / "result.json", result)
    return result


def compare(normal, handoff):
    matched = bool(normal.get("inputs") and normal.get("inputs") == handoff.get("inputs"))
    def delta(key):
        a, b = normal.get("metrics", {}).get(key), handoff.get("metrics", {}).get(key)
        return b - a if matched and a is not None and b is not None else None
    return {"normal": normal, "handoff": handoff,
            "matched_inputs": matched,
            "extra_seconds": delta("total_seconds"), "extra_model_calls": delta("model_calls"),
            "extra_cost": None, "cost_status": "unknown",
            "interpretation": "单对探索实验；自动检查不替代提案/审核语义复核，不能据此估算恢复成功率。"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    args = parser.parse_args()
    result = evaluate(args.run_directory)
    print(json.dumps({"run": result["run"], "verdict": result["overall_verdict"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
