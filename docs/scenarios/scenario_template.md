# scenario_template: Scenario Template

The official starting template for authoring new scenarios. Models a compact "resource HOLD → independent review ruling" workflow demonstrating L1 databases/files, an L2 `WorldHandler`, guarded task transitions, and `at`/`world` events.

![Scenario Template Diagram](../assets/scenario-template.svg)

## Data & Architecture Source

- **Data & architecture source**: An original synthetic reference package combining four core TruLab patterns: a homogeneous agent pool, optimistic-locked tables, cross-role review gating, and event-driven state updates.
- **Included minimal examples**: `examples/minimal_db_scenario.json` pairs with `world/seed.sql` to demonstrate the thinnest pure-L1 two-file setup (no `handler.py`), and `examples/tasks_overlay.json` demonstrates appending external tasks via `--tasks-file`.

## Agent Setup

Two agent declarations (expanding to 3 runtime actors):

| Agent | Pool Count | Groups | Responsibilities |
| --- | :---: | --- | --- |
| `Operator` | `count: 2` (`Operator_1`, `Operator_2`) | `operators` (plus implicit pool group `Operator`) | Claims allocation tasks, reads SOPs, calls `reserve_resource` to place a HOLD, writes to `worklogs/`, and submits for review |
| `Reviewer` | `1` | `reviewers` | Inspects HOLD rows via `db.query`, calls `decide_allocation`, writes rulings to `decisions/`, and runs `approve_close` |

**Collaboration Channels (3)**: `#workspace` (`*`, `all`), `#review-desk` (`reviewers`, `mention_only`), and `#alerts` (`Reviewer`, `all`). Each task opens a dedicated Task Channel when entering `active`.

## Task Setup

- **Guarded 4-state machine**: `open --claim--> claimed --submit_review--> in_review --approve_close--> done` (with `reopen` and `release`).
  - `in_review` sets `wake: ["reviewers"]` to wake `Reviewer` automatically.
  - `approve_close` is restricted to `Reviewer` and gated by the L2 guard `has_decided_allocation`.
- **Event rules (`world` and `at` triggers)**:

| Event | Trigger | Control Plane Action |
| --- | --- | --- |
| `ev_hold_REQ-1/2/3` | `world`: `db.exists` detects a `HOLD` row for the request | Sends `task_update` to the task channel prompting review |
| `ev_timed_restock` | `at`: `T+60s` | Calls `system_restock` (+5 units for `RES-A`), updates `restock_notice`, and creates `REQ-3` |
| `ev_handoff_detected` | `world`: `file.exists` detects `decisions/final_decision` | Notifies active requests to run `approve_close` |

## World Setup

- **L1 Structured Database (read-only)**: Initialized from `world/seed.sql` with `resources` (available/held counts, `rev`), `allocations` (`HOLD` / `APPROVED` / `REJECTED`, `rev`), and `audit_log`; the first two tables enforce optimistic locking.
- **L1 Controlled Files**: Named items `guidelines` (Reviewer-writable) and `restock_notice` (system-written), pool-shared private `private/Operator/sop.md`, plus dynamic collections `worklogs/` and `decisions/`.
- **L2 `WorldHandler`**: `world/handler.py` exposes `reserve_resource`, `decide_allocation`, and system action `system_restock`; enforces non-negative stock and valid allocation statuses via `@invariant`, and provides `has_pending_holds` and `has_decided_allocation` `@guard` predicates.

---

[Back to Scenarios](README.md) · [Custom Code & Scenario Extensions](../guide/custom-code.md) · [04 Scenario Protocol](../concepts/04-scenario-protocol.md) · [Scenario Contract](../reference/scenario-contract.md)
