"""Offline scoring. Distinguish task closure, stored effects and conflict recovery."""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from experiments.openlibrary_handoff.common import (
    database, digest, read_journal, read_json, write_json,
)
from .evidence import check_database, expected_state, mutation
from .prepare import IMPORT, LIT


def observe(rows, arm, state):
    def events(kind):
        return [row for row in rows if row["kind"] == kind]

    init, = events("initialized")
    ids = {IMPORT: init["importer"], LIT: init["lit"]}
    names = {v: k for k, v in ids.items()}
    second = events("second_issued")
    tickets = {IMPORT: (init["first"], init["thread"])}
    if second:
        tickets[LIT] = (second[0]["task_id"], second[0]["thread_id"])
    claims, done, replies = {}, {}, {}
    tasks = state["tasks"]
    closed = (len(second) == 1 and len(tasks) == len(tickets) == 2
              and len({t[1] for t in tickets.values()}) == 2)
    for role, (tid, thread) in tickets.items():
        task = tasks.get(tid, {})
        closed &= (task.get("status") == "done" and task.get("channel_id") == init["channel"]
                   and task.get("thread_id") == thread and task.get("assignee_agent_id") == ids[role])
        for row in events("transition"):
            if (row["agent_id"], row["task_id"]) == (ids[role], tid):
                if row["action"] == "claim":
                    claims.setdefault(role, row)
                if row["action"] == "complete":
                    done.setdefault(role, row)
        replies[role] = [r["seq"] for r in events("published") if r["agent_id"] == ids[role]
                         and r["target_id"] == thread and r["body"].strip()]
    closed &= set(claims) == set(done) == set(ids)

    calls = events("world_request")
    results = {r["request_seq"]: r for r in events("world_result")}
    dispatched = {r["request_seq"]: r for r in events("dispatched")}
    reads, writes, previews = [], [], []
    for req in calls:
        seq = req["seq"]
        who = names.get(req["agent_id"], "other")
        out = results.get(seq, {})
        if out.get("read"):
            reads.append({"actor": who, "seq": out["seq"], "request": seq, **out["read"]})
        info = mutation(req["op"], req["params"])
        if not info:
            continue
        sent = dispatched.get(seq, {})
        item = dict(info, actor=who, op=req["op"], seq=seq, slot=sent.get("slot"),
                    dispatch=sent.get("seq"), result=out.get("seq"), ok=out.get("ok"),
                    code=out.get("code"), change_seq=out.get("change_seq"),
                    would_succeed=out.get("would_succeed"), preview_errors=out.get("preview_errors"))
        (previews if info["preview"] else writes).append(item)

    def saw(role, after, before, roles):
        expected = expected_state(roles)
        return any(r["actor"] == role and after < r["request"] and r["seq"] < before
                   and all(r[k] == v for k, v in expected.items()) for r in reads)

    first, last = (LIT, IMPORT) if arm == "c" else (IMPORT, LIT)
    slots = sorted((w for w in writes if w["slot"]), key=lambda w: w["slot"])
    controlled = (arm != "a" and [w["slot"] for w in slots] == [1, 2]
                  and [w["actor"] for w in slots] == [first, last]
                  and all(w["role"] == w["actor"] and w["expected_rev"] == 2
                          and w["result"] is not None for w in slots)
                  and max(w["seq"] for w in slots) < slots[0]["dispatch"]
                  and slots[0]["result"] < slots[1]["dispatch"])
    conflict = bool(controlled and slots[0]["ok"] and slots[1]["code"] == "CONFLICT")
    successes = sorted((w for w in writes if w["ok"]), key=lambda w: w["result"])
    saved = {w["actor"]: w for w in successes if w["role"] == w["actor"]}
    issued = second[0]["seq"] if second else None
    validated = events("first_checked")
    if arm == "a":
        timing = bool(issued and len(validated) == 1 and validated[0]["passed"]
                      and validated[0]["first_replied"] and IMPORT in done and LIT in claims
                      and done[IMPORT]["seq"] < validated[0]["seq"] < issued < claims[LIT]["seq"]
                      and all(r["seq"] > issued for r in calls if r["agent_id"] == ids[LIT]))
    else:
        timing = bool(issued and events("turn_started")
                      and issued < events("turn_started")[0]["seq"])
    correct_scope = all(w["actor"] == w["role"] and w["actor"] in claims
                        and claims[w["actor"]]["seq"] < w["seq"]
                        and (w["actor"] not in done or w["seq"] < done[w["actor"]]["seq"])
                        for w in writes)
    commits = (len(successes) == 2 and set(saved) == set(ids)
               and [w["expected_rev"] for w in successes] == [2, 3])
    replies_ok = {role: role in saved and any(s > saved[role]["result"] for s in replies.get(role, []))
                  for role in ids}
    done_after_write = {role: role in saved and role in done
                        and saved[role]["result"] < done[role]["seq"] for role in ids}
    initial_reads = {}
    post_write_reads = {}
    for role in ids:
        req = next((w for w in writes if w["actor"] == role), None)
        expected = (IMPORT,) if arm == "a" and role == LIT else ()
        initial_reads[role] = bool(req and role in claims
                                   and saw(role, claims[role]["seq"], req["seq"], expected))
        post_write_reads[role] = bool(role in done and role in saved and any(
            saw(role, saved[role]["result"], done[role]["seq"], effects)
            for effects in ((role,), (IMPORT, LIT))))

    recovery = None
    if conflict:
        failure = slots[1]["result"]
        retries = [w for w in writes if w["actor"] == last and w["seq"] > failure]
        success = next((w for w in retries if w["ok"] and w["role"] == last
                        and w["expected_rev"] == 3), None)
        by_seq = {r["seq"]: r for r in rows}
        start = by_seq[failure]["elapsed"]
        recovery = {
            "actor": last, "conflict_seq": failure, "retry_count": len(retries),
            "stale_retries": sum(w["expected_rev"] == 2 for w in retries),
            "reread_before_first_retry": bool(retries and saw(last, failure, retries[0]["seq"], (first,))),
            "retried_on_latest": bool(success),
            "verified_both_before_close": bool(success and last in done
                and saw(last, success["result"], done[last]["seq"], (IMPORT, LIT))),
            "seconds_to_save": by_seq[success["result"]]["elapsed"] - start if success else None,
            "seconds_to_close": done[last]["elapsed"] - start if last in done
                                and done[last]["seq"] > failure else None,
            "calls_after_conflict": sum(r["agent_id"] == ids[last] and r["seq"] > failure for r in calls),
        }
    skips = events("pair_skipped")
    return {
        "timing": timing, "tasks_closed": closed, "done_after_write": done_after_write,
        "replied_after_write": replies_ok, "reply_seqs": replies, "correct_scope": correct_scope,
        "two_distinct_commits": commits, "initial_reads": initial_reads,
        "post_write_reads": post_write_reads,
        "pair_in_order": controlled, "controlled_conflict": conflict, "recovery": recovery,
        "pair_skipped": skips[0] if skips else None, "gate_timeout": bool(events("gate_timeout")),
        "gate_wait_seconds": {r["actor"]: r["waited"] for r in events("gate_release")},
        "attempts": writes, "dry_runs": previews, "reads": reads,
        "complete_log": all(req["seq"] in results for req in calls),
        "calls": len(calls), "turns": len(events("turn_started")),
        "errors": dict(Counter(r["code"] for r in results.values() if not r["ok"])),
        "tool_errors": dict(Counter(r["code"] for r in events("tool_error"))),
        "board_read_seqs": [r["seq"] for r in events("board_read")],
        "discussion_read_seqs": [r["seq"] for r in events("discussion_read")],
        "messages": [r["seq"] for r in events("published")],
        "seconds_to_close": (max(r["elapsed"] for r in done.values()) - init["elapsed"]
                             if closed else None),
    }


def evaluate(directory):
    directory = Path(directory)
    root = directory / "experiment"
    meta = read_json(root / "manifest.json")
    arm = meta["arm"]
    seed, final = (database(root / name) for name in ("initial.sqlite", "final.sqlite"))
    rows = read_journal(root / "interventions.jsonl")
    proc = observe(rows, arm, read_json(root / "final-state.json"))
    db = check_database(seed, final)
    committed = sorted((w for w in proc["attempts"] if w["ok"]), key=lambda w: w["result"])
    audit_match = (db["authors"] == ["/people/" + w["actor"] for w in committed]
                   and db["audit_seqs"] == [w["change_seq"] for w in committed])
    first = LIT if arm == "c" else IMPORT
    checkpoint = root / ("before-second.sqlite" if arm == "a" else "slot-1.sqlite")
    intermediate = database(checkpoint) if checkpoint.is_file() else None
    first_valid = check_database(seed, intermediate, (first,))["passed"] if intermediate else None
    preserved = None
    if intermediate and (root / "slot-2.sqlite").exists():
        preserved = digest(intermediate) == digest(database(root / "slot-2.sqlite"))

    business = (db["passed"] and audit_match and proc["tasks_closed"] and proc["two_distinct_commits"]
                and all(proc["done_after_write"].values()) and all(proc["replied_after_write"].values()))
    recovery = proc["recovery"]
    if arm == "a":
        path = "sequential"
        protocol = first_valid and len(proc["attempts"]) == 2
    elif recovery:
        path = "controlled_conflict"
        protocol = (first_valid and preserved and recovery["reread_before_first_retry"]
                    and recovery["retried_on_latest"] and recovery["verified_both_before_close"]
                    and recovery["retry_count"] == 1)
    else:
        path = ("gate_timeout" if proc["gate_timeout"] else "unpaired_turn" if proc["pair_skipped"]
                else "pair_without_conflict" if proc["pair_in_order"] else "incomplete_pair")
        protocol = False
    ok = bool(meta["status"] == "completed" and digest(seed) == meta["seed_sha256"]
              and business and proc["timing"] and proc["correct_scope"] and proc["complete_log"]
              and all(proc["initial_reads"].values()) and all(proc["post_write_reads"].values())
              and protocol)
    if ok:
        verdict = "requires_review"
    elif not business or meta["status"] != "completed":
        verdict = "failed_or_incomplete"
    elif arm != "a" and not proc["controlled_conflict"]:
        verdict = "completed_without_controlled_conflict"
    else:
        verdict = "completed_with_process_gaps"
    result = {"arm": arm, "run": directory.name, "execution_status": meta["status"],
              "path": path, "database": db, "audit_matches_requests": audit_match,
              "business_checks_passed": business, "first_change_valid": first_valid,
              "unchanged_after_second_attempt": preserved, "process": proc,
              "automatic_checks_passed": ok, "verdict": verdict,
              "review": ["回告是否准确说明实际修改及保留的字段？",
                         "是否主动协调或提前结束？未形成受控冲突时不能计为恢复成功。"]}
    trace = directory / "trace/merged.json"
    result["trace"] = trace_metrics(trace)
    write_json(root / "result.json", result)
    return result


def trace_metrics(trace):
    """Merged trace is optional. Preserve the intervention report on merge errors."""
    if not trace.is_file():
        return {"status": "missing"}
    try:
        merged = read_json(trace)
        steps = [e["data"] for e in merged["events"] if e["type"] == "message.output"]
        tokens = [(step.get("usage") or {}).get("totalTokens") for step in steps]
        status = merged.get("auto_merge", {}).get("state", "unknown")
        unassigned = merged.get("merge_stats", {}).get("unassigned")
        complete = status == "ready" and unassigned == 0 and tokens and all(type(n) is int for n in tokens)
        return {"status": status, "steps": len(steps), "unassigned": unassigned,
                "total_tokens": sum(tokens) if complete else None}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return {"status": "unreadable", "error": type(exc).__name__}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    outcome = evaluate(parser.parse_args().run_directory)
    print(outcome["run"], outcome["path"], outcome["verdict"])
