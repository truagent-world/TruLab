# scenario_template: Scenario Template

The cleanest starting point for building your own Scenario. It packs four common TruLab patterns into one small, readable package: a homogeneous agent pool, optimistic-locked database tables, a guarded review step, and timed/world events.

![Scenario Template Diagram](../assets/scenario-template.svg)

## What's Included

- **Reference package**: Synthetic "resource HOLD → independent review ruling" workflow using both L1 rules and an L2 `WorldHandler`.
- **Bonus minimal examples**: `examples/minimal_db_scenario.json` + `world/seed.sql` shows the smallest possible pure-L1 setup (no `handler.py`), and `examples/tasks_overlay.json` shows injecting extra tasks via `--tasks-file`.

## Agents

Two declarations expanding into 3 runtime actors:

| Agent | Pool | Groups | Role |
| --- | :---: | --- | --- |
| `Operator` | `count: 2` (`Operator_1`, `Operator_2`) | `operators` (plus implicit `Operator`) | Claims allocation tasks, reads SOPs, calls `reserve_resource`, logs to `worklogs/`, submits for review |
| `Reviewer` | `1` | `reviewers` | Inspects HOLD rows (`db.query`), calls `decide_allocation`, writes rulings to `decisions/`, runs `approve_close` |

**Collaboration Channels (3)**: `#workspace` (`*`, `all`), `#review-desk` (`reviewers`, `mention_only`), and `#alerts` (`Reviewer`, `all`), plus one Task Channel per active task.

## Tasks & Events

- **Guarded 4-state machine**: `open --claim--> claimed --submit_review--> in_review --approve_close--> done` (plus `reopen` and `release`). `in_review` wakes `reviewers`; `approve_close` is limited to `Reviewer` and gated by L2 guard `has_decided_allocation`.

| Event | Trigger | Action |
| --- | --- | --- |
| `ev_hold_REQ-1/2/3` | `world`: `db.exists` sees a `HOLD` row | Posts `task_update` prompting review |
| `ev_timed_restock` | `at`: `T+60s` | Calls `system_restock` (+5 `RES-A`), updates `restock_notice`, creates `REQ-3` |
| `ev_handoff_detected` | `world`: `file.exists` sees `decisions/final_decision` | Prompts active requests to run `approve_close` |

## World

- **Database (L1 read-only)**: Seeded from `world/seed.sql` with `resources`, `allocations` (`HOLD` / `APPROVED` / `REJECTED`), and `audit_log`; the first two tables enforce optimistic locking (`rev`).
- **Files (L1)**: Named `guidelines` (Reviewer-writable) and `restock_notice` (system-written), pool-private `private/Operator/sop.md`, plus dynamic `worklogs/` and `decisions/`.
- **Handler (L2)**: `world/handler.py` defines `reserve_resource`, `decide_allocation`, and system-only `system_restock`; enforces stock and status `@invariant`s and exposes `has_pending_holds` and `has_decided_allocation` `@guard`s.

---

[Scenarios Index](README.md) · [02 Custom Code](../guide/02-custom-code.md) · [04 Scenario Protocol](../concepts/04-scenario-protocol.md) · [Scenario Contract](../reference/scenario-contract.md)
