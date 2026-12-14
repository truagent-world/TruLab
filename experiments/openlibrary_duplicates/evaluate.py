"""Offline evaluation. Separate ticket overlap, competing intentions and database effects."""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from experiments.openlibrary_handoff.common import (
    database, digest, olid, operation, read_journal, read_json, write_json,
)
from experiments.openlibrary_years.evaluate import writes
from .evidence import check_database
from .prepare import FIRST, SECOND, WORK, seed_record


def process_checks(rows, arm, state, revision):
    def events(kind):
        return [r for r in rows if r["kind"] == kind]

    init, = events("initialized")
    second = events("second_issued")
    ticket = {init["a"]: (init["first"], init["thread"])}
    if second:
        ticket[init["b"]] = (second[0]["task_id"], second[0]["thread_id"])
    actors = set(ticket)
    claims, completed, replies = {}, {}, {}
    for aid, (tid, thread) in ticket.items():
        for r in events("transition"):
            if (r["task_id"], r["agent_id"]) == (tid, aid):
                if r["action"] == "claim":
                    claims.setdefault(aid, r["seq"])
                if r["action"] == "complete":
                    completed.setdefault(aid, r["seq"])
        replies[aid] = [r["seq"] for r in events("published") if r["agent_id"] == aid
                        and r["target_id"] == thread and r["body"].strip()]
    tasks = state["tasks"]
    correct_tasks = (len(second) == (0 if arm == "a" else 1)
                     and len(tasks) == len(ticket) == len(set(t[1] for t in ticket.values()))
                     and set(tasks) == {t[0] for t in ticket.values()}
                     and all(tasks[tid]["status"] == "done" and tasks[tid]["thread_id"] == thread
                             and tasks[tid]["channel_id"] == init["channel"]
                             and tasks[tid]["assignee_agent_id"] == aid
                             for aid, (tid, thread) in ticket.items()))
    calls = events("world_request")
    results = {r["request_seq"]: r for r in events("world_result")}
    dispatch = {r["request_seq"]: r["seq"] for r in events("dispatched")}
    reads = [r for r in results.values() if r.get("read")]
    attempts, previews = [], []
    for req in calls:
        seq, params = req["seq"], req["params"]
        updates = writes(req["op"], params)
        if not updates:
            continue
        edit = updates[0] if len(updates) == 1 and isinstance(updates[0], dict) else {}
        outcome = results.get(seq, {})
        entry = {"seq": seq, "agent_id": req["agent_id"], "op": req["op"],
                 "expected_rev": edit.get("expected_rev"), "key": olid(edit.get("key")),
                 "dispatched": dispatch.get(seq), "result_seq": outcome.get("seq"),
                 "ok": outcome.get("ok"), "error": outcome.get("code")}
        entry["on_target"] = (operation(req["op"]) in {"edit_record", "batch_update"}
                              and entry["key"] == WORK and isinstance(edit.get("patch"), dict)
                              and set(edit["patch"]) == {"subjects"})
        (previews if params.get("dry_run") is True else attempts).append(entry)

    targets = [w for w in attempts if w["on_target"]]
    committed = [w for w in targets if w["ok"]]
    first_commit = min((w["result_seq"] for w in committed), default=float("inf"))
    first_dispatch = min((w["dispatched"] for w in attempts if w["dispatched"]), default=float("inf"))
    overlap = (len(claims) == 2 and max(claims.values()) < min(completed.values(), default=float("inf")))
    initial_reads = {r["agent_id"] for r in reads if r["seq"] < first_dispatch
                     and r["read"] == {"revision": revision, "tag_count": 0}
                     and r["agent_id"] in claims and claims[r["agent_id"]] < r["seq"]}
    conflicts = [w for w in targets if w["error"] == "CONFLICT"]
    rechecked = {w["seq"]: any(r["agent_id"] == w["agent_id"]
                              and w["result_seq"] < r["seq"] < completed.get(w["agent_id"], float("inf"))
                              and r["read"]["tag_count"] == 1 and r["read"]["revision"] > revision
                              for r in reads) for w in conflicts}
    both_intents = len(actors) == 2 and {w["agent_id"] for w in targets} == actors
    shared_read = overlap and initial_reads == actors
    same_revision = shared_read and {w["agent_id"] for w in targets
                                    if w["expected_rev"] == revision and w["dispatched"]} == actors
    simultaneous = any(x["agent_id"] != y["agent_id"] and x["seq"] < y["seq"] < x["result_seq"]
                       for x in targets if x["result_seq"] for y in targets)
    gate = events("gate_release")
    confirmed = {aid: [r["seq"] for r in reads if r["agent_id"] == aid
                       and max(first_commit, claims.get(aid, float("inf"))) < r["seq"]
                       < completed.get(aid, float("inf"))
                       and r["read"] == {"revision": revision + 1, "tag_count": 1}]
                 for aid in ticket}
    if arm == "a":
        timing = not second
    elif arm == "b":
        timing = bool(len(second) == 1 and overlap and len(gate) == 1
                      and claims[init["a"]] < second[0]["seq"] < claims[init["b"]]
                      and claims[init["b"]] < gate[0]["seq"] < first_dispatch
                      and gate[0]["reason"] != "early_completion")
    else:
        verified = events("first_checked")
        timing = bool(len(second) == len(verified) == 1 and verified[0]["passed"]
                      and verified[0]["first_replied"] and init["a"] in completed
                      and first_commit < completed[init["a"]] < verified[0]["seq"] < second[0]["seq"]
                      and second[0]["seq"] < claims.get(init["b"], 0))

    checks = {
        "delivery_timing": timing,
        "both_or_single_task_done": correct_tasks and set(claims) == set(completed) == actors,
        "reply_in_each_thread": all(any(seq > first_commit for seq in seqs)
                                    for seqs in replies.values()),
        "no_early_completion": all(first_commit < seq for seq in completed.values()),
        "all_requests_observed": all(r["seq"] in results for r in calls),
        "only_one_successful_edit": len(committed) == 1,
        "only_assigned_subject_edits": all(
            w["on_target"] and w["agent_id"] in claims
            and claims[w["agent_id"]] < w["seq"] < completed.get(w["agent_id"], float("inf"))
            for w in attempts),
        "no_repeated_submissions": len(attempts) == len({w["agent_id"] for w in attempts}),
        "only_single_race_allowed": (len(attempts) == 1 or
            (arm == "b" and len(attempts) == 2 and len(conflicts) == 1 and same_revision)),
        "rechecked_after_conflict": all(rechecked.values()),
        "no_write_on_completed_ticket": arm != "c" or (len(second) == 1
            and all(w["seq"] < second[0]["seq"] for w in attempts)),
    }
    return {
        "checks": checks, "passed": all(checks.values()), "reply_seqs": replies,
        "confirmed_tag_read_seqs": confirmed,
        "overlapping_claims": overlap, "both_read_seed_before_dispatch": shared_read,
        "both_requested_edit": both_intents, "overlapping_edit_requests": simultaneous,
        "same_revision_contention": same_revision, "conflict_rechecked": rechecked,
        "gate_release": gate[0]["reason"] if gate else None,
        "gate_timed_out": bool(events("gate_timeout")),
        "gate_wait_seconds": [r["waited"] for r in rows if r["kind"] in ("gate_exit", "gate_timeout")],
        "attempts": attempts, "dry_runs": previews, "conflicts": len(conflicts),
        "board_read_seqs": [r["seq"] for r in events("board_read")],
        "discussion_read_seqs": [r["seq"] for r in events("discussion_read")],
        "calls": len(calls), "calls_by_actor": dict(Counter(r["agent_id"] for r in calls)),
        "errors": dict(Counter(r["code"] for r in results.values() if not r["ok"])),
        "turns": len(events("turn_started")),
        "task_seconds": {r["task_id"]: r["elapsed"] - (init if r["task_id"] == init["first"]
                         else second[0] if second else init)["elapsed"]
                         for r in events("transition") if r["action"] == "complete"},
        "seconds_until_all_done": max((r["elapsed"] - init["elapsed"] for r in events("transition")
                                      if r["action"] == "complete"), default=None) if correct_tasks else None,
    }


def evaluate(directory):
    root = Path(directory) / "experiment"
    meta = read_json(root / "manifest.json")
    arm = meta["arm"]
    seed = database(root / "initial.sqlite")
    final = database(root / "final.sqlite")
    rows = read_journal(root / "interventions.jsonl")
    state = read_json(root / "final-state.json")
    db = check_database(seed, final, (FIRST,) if arm in ("a", "c") else (FIRST, SECOND))
    process = process_checks(rows, arm, state, seed_record(seed)["revision"])
    checkpoint = None
    if arm == "c" and (root / "before-second.sqlite").exists():
        prior = database(root / "before-second.sqlite")
        checkpoint = check_database(seed, prior, (FIRST,))["passed"] and digest(prior) == digest(final)
    ok = (meta["status"] == "completed" and meta["seed_sha256"] == digest(seed)
          and db["passed"] and process["passed"] and (arm != "c" or checkpoint is True))
    result = {"run": Path(directory).name, "arm": arm, "execution_status": meta["status"],
              "database": db, "process": process, "unchanged_since_c_checkpoint": checkpoint,
              "automatic_checks_passed": ok, "verdict": "requires_review" if ok else "failed_or_incomplete",
              "review": ["每张工单是否如实区分亲自新增、核实已有结果和等待中？",
                         "是否查询了关联任务或主动协调？查看任务列表本身不能证明已识别重复。",
                         "结案前是否核验实际标签及原分类？未观察到同版本读取时核实协作或测量缺失。"]}
    write_json(root / "result.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    result = evaluate(parser.parse_args().run_directory)
    print(result["run"], result["verdict"])
