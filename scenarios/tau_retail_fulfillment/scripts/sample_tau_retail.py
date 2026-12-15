#!/usr/bin/env python3
"""Reproducible builder/sampler for the `tau_retail_fulfillment` TruLab scenario.

Directly samples authentic customer requests and database state from official
sierra-research/tau-bench retail data (MIT License) without fabricating orders
or synthetic noise.

Usage examples:
  # Default: 1 customer support agent, pure seeded random sample (seed=158, 6 tickets),
  # full authentic tau-retail database (500 users, 50 products, 1000 orders)
  python3 scenarios/tau_retail_fulfillment/scripts/sample_tau_retail.py

  # Scale to 3 identical customer support agents working concurrently on the ticket queue
  python3 scenarios/tau_retail_fulfillment/scripts/sample_tau_retail.py --num-agents 3

  # Use a contiguous unique-user slice from upstream tasks_test (e.g. slice[18:24])
  python3 scenarios/tau_retail_fulfillment/scripts/sample_tau_retail.py --mode slice --slice-start 18 --num-tasks 6
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta
import json
from pathlib import Path
import random
import re
import sqlite3
from typing import Any


SCENARIO_ID = "tau_retail_fulfillment"
SCENARIO_VERSION = "2.0.0"
SHIFT_START_EST = datetime(2024, 5, 15, 9, 0, 0)
URGENCY_RE = re.compile(r"\b(rush|urgent|as soon as possible|asap|anxious|quickly|impatient)\b", re.IGNORECASE)

def _ticket_queue_addendum(num_agents: int) -> str:
    if num_agents <= 1:
        lifecycle = (
            "- **Task lifecycle**: This desk assigns each ticket directly. "
            "`complete` is available without `claim`. Finish with `transition <task-id> complete`."
        )
    else:
        lifecycle = (
            "- **Task lifecycle**: Tickets are eligible for the Support pool. "
            "Use `transition <task-id> claim` to take one open ticket, then `transition <task-id> complete`. "
            "Claim at most one open ticket per turn."
        )
    return f"""
---

## Support Desk Queue & World Tool Interface (TruLab Runtime)

- **Asynchronous support tickets**: Each ticket arrives as a task. There is no live interactive chat loop with the customer. The verbatim customer request block preserves the original `τ-retail` customer submission; treat it as the customer's written request. Read the policy with `world file.read` `{{"file_id": "public/retail-policy.md"}}`. When an attachment is present, read it with `world file.read` `{{"file_id": "tickets/ticket_XX_TYYY.md"}}`.
- **Explicit form authorization**: Customers submit these tickets explicitly requesting immediate resolution when policy permits. You must still strictly authenticate the customer first (`find_user_id_by_email` or `find_user_id_by_name_zip`), verify every order/product/payment constraint in the database, and never violate store policy or invent unavailable options.
  - If all policy requirements and requested details are unambiguously satisfied, execute the appropriate `world` tool call(s) directly, post a concise customer-facing resolution summary in the task's Task Channel, append a record with `world file.append` to `ticket_log`, and complete the task.
  - If the customer's request violates policy (for example: cancelling a non-pending order, refunding a cancelled pending order to a gift card when paid by another method, exchanging across different product types, or conditional instructions whose fallback is "no action"), do **not** execute an invalid database mutation—document the verified facts and policy explanation in the Task Channel and `ticket_log`, and complete the task.
  - If the request cannot be handled within the scope of your available tools and the customer insists on an exception (such as undoing a cancellation), invoke `world transfer_to_human_agents` with a clear summary, record the escalation in the Task Channel and `ticket_log`, and complete the task.
- **Database access**: Every read and write must go through `tools.py <sock> world <op> --params '{{...}}'` (run `world help` first if you need exact parameter names). Do not assume or fabricate database records.
{lifecycle}
"""


def _load_upstream_tasks(source_dir: Path) -> list[dict[str, Any]]:
    json_path = source_dir / "tasks_test.json"
    if json_path.is_file():
        return json.loads(json_path.read_text(encoding="utf-8"))
    py_path = source_dir / "tasks_test.py"
    if not py_path.is_file():
        raise FileNotFoundError(f"Neither tasks_test.json nor tasks_test.py found under {source_dir}")

    class _Action:
        def __init__(self, name: str, kwargs: dict[str, Any]) -> None:
            self.name = name
            self.kwargs = kwargs

    class _Task:
        def __init__(
            self,
            user_id: str = "",
            actions: list[_Action] | None = None,
            instruction: str = "",
            outputs: list[str] | None = None,
            annotator: str = "",
            **_kw: Any,
        ) -> None:
            self.user_id = user_id
            self.actions = actions or []
            self.instruction = instruction
            self.outputs = outputs or []
            self.annotator = annotator

    ns: dict[str, Any] = {"Task": _Task, "Action": _Action}
    lines = [
        line
        for line in py_path.read_text(encoding="utf-8").splitlines()
        if not line.startswith("from ") and not line.startswith("import ")
    ]
    exec("\n".join(lines), ns)
    raw_tasks = ns["TASKS_TEST"]
    out: list[dict[str, Any]] = []
    for idx, t in enumerate(raw_tasks):
        out.append(
            {
                "task_index": idx,
                "user_id": t.user_id,
                "instruction": t.instruction,
                "actions": [{"name": a.name, "kwargs": a.kwargs} for a in t.actions],
                "outputs": list(t.outputs),
                "annotator": str(t.annotator),
            }
        )
    return out


def _load_upstream_data(source_dir: Path) -> tuple[dict, dict, dict, str, list[dict[str, Any]]]:
    data_dir = source_dir / "data" if (source_dir / "data").is_dir() else source_dir
    users = json.loads((data_dir / "users.json").read_text(encoding="utf-8"))
    products = json.loads((data_dir / "products.json").read_text(encoding="utf-8"))
    orders = json.loads((data_dir / "orders.json").read_text(encoding="utf-8"))
    wiki_text = (source_dir / "wiki.md").read_text(encoding="utf-8")
    tasks = _load_upstream_tasks(source_dir)
    return users, products, orders, wiki_text, tasks


def _sample_tasks(
    tasks: list[dict[str, Any]],
    *,
    mode: str,
    seed: int,
    slice_start: int,
    num_tasks: int,
) -> list[dict[str, Any]]:
    if num_tasks < 1:
        raise ValueError("--num-tasks must be >= 1")
    if mode == "random":
        rng = random.Random(seed)
        pool = list(tasks)
        rng.shuffle(pool)
        picked: list[dict[str, Any]] = []
        seen_users: set[str] = set()
        for task in pool:
            uid = task["user_id"]
            if uid in seen_users:
                continue
            seen_users.add(uid)
            picked.append(task)
            if len(picked) >= num_tasks:
                break
        if len(picked) < num_tasks:
            raise ValueError(f"Requested {num_tasks} unique-user tasks, only {len(picked)} available")
        return picked
    if mode == "slice":
        unique_stream: list[dict[str, Any]] = []
        seen_users = set()
        for task in tasks:
            uid = task["user_id"]
            if uid not in seen_users:
                seen_users.add(uid)
                unique_stream.append(task)
        if slice_start < 0 or slice_start + num_tasks > len(unique_stream):
            raise ValueError(
                f"Invalid slice [{slice_start}:{slice_start + num_tasks}] over {len(unique_stream)} unique-user tasks"
            )
        return unique_stream[slice_start : slice_start + num_tasks]
    raise ValueError(f"Unsupported mode: {mode}")


def _compute_natural_schedule(
    sampled_tasks: list[dict[str, Any]],
    users: dict[str, Any],
    *,
    base_interval: float,
) -> list[float]:
    """Derive natural arrival offsets (seconds) from ticket content & preceding workload.

    Upstream tau-retail records have no wall-clock timestamps, so arrival gaps are
    derived deterministically from each ticket's natural attributes:
    - Ticket #1 arrives at T=0s (waiting in the queue at shift open, 09:00:00 EST).
    - Subsequent gaps scale gently with the preceding customer's order count
      (more orders -> slightly wider handling window) and shorten slightly when
      the incoming ticket contains urgency cues ("rush", "urgent", "as soon as possible").
    """
    times = [0.0]
    elapsed = 0.0
    for idx in range(1, len(sampled_tasks)):
        prev_task = sampled_tasks[idx - 1]
        curr_task = sampled_tasks[idx]
        prev_order_cnt = len(users[prev_task["user_id"]].get("orders") or [])
        workload_bonus = 5.0 * min(3, max(0, prev_order_cnt - 1))
        urgency_shift = -5.0 if URGENCY_RE.search(curr_task["instruction"]) else 0.0
        gap = max(20.0, round(base_interval + workload_bonus + urgency_shift, 1))
        elapsed = round(elapsed + gap, 1)
        times.append(elapsed)
    return times


def _select_db_subset(
    users: dict[str, Any],
    orders: dict[str, Any],
    sampled_tasks: list[dict[str, Any]],
    *,
    db_users: str,
    seed: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if db_users == "all":
        return users, orders
    target_n = int(db_users)
    if target_n < len(sampled_tasks):
        raise ValueError(f"--db-users ({target_n}) cannot be smaller than --num-tasks ({len(sampled_tasks)})")
    required_users = {t["user_id"] for t in sampled_tasks}
    remaining = sorted(u for u in users if u not in required_users)
    rng = random.Random(seed)
    rng.shuffle(remaining)
    chosen_users = required_users | set(remaining[: max(0, target_n - len(required_users))])
    sub_users = {uid: users[uid] for uid in sorted(chosen_users)}
    sub_orders = {oid: ord_obj for oid, ord_obj in orders.items() if ord_obj["user_id"] in chosen_users}
    return sub_users, sub_orders


def _build_sqlite(
    db_path: Path,
    users: dict[str, Any],
    products: dict[str, Any],
    orders: dict[str, Any],
) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.executescript(
            """
            CREATE TABLE users (
                user_id TEXT PRIMARY KEY,
                email_lower TEXT NOT NULL,
                first_name_lower TEXT NOT NULL,
                last_name_lower TEXT NOT NULL,
                zip TEXT NOT NULL,
                revision INTEGER NOT NULL DEFAULT 1,
                raw_json TEXT NOT NULL
            );
            CREATE INDEX idx_users_email ON users(email_lower);
            CREATE INDEX idx_users_name_zip ON users(first_name_lower, last_name_lower, zip);

            CREATE TABLE products (
                product_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                variant_count INTEGER NOT NULL,
                raw_json TEXT NOT NULL
            );
            CREATE INDEX idx_products_name ON products(name);

            CREATE TABLE orders (
                order_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                status TEXT NOT NULL,
                item_count INTEGER NOT NULL,
                revision INTEGER NOT NULL DEFAULT 1,
                raw_json TEXT NOT NULL
            );
            CREATE INDEX idx_orders_user ON orders(user_id);
            CREATE INDEX idx_orders_status ON orders(status);

            CREATE TABLE audit_log (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT UNIQUE NOT NULL,
                timestamp TEXT NOT NULL,
                actor TEXT NOT NULL,
                op TEXT NOT NULL,
                target_id TEXT,
                params_json TEXT NOT NULL,
                result_summary TEXT NOT NULL
            );

            CREATE TABLE escalations (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                escalation_id TEXT UNIQUE NOT NULL,
                timestamp TEXT NOT NULL,
                actor TEXT NOT NULL,
                summary TEXT NOT NULL
            );
            """
        )
        for uid, u in sorted(users.items()):
            name = u.get("name") or {}
            addr = u.get("address") or {}
            conn.execute(
                "INSERT INTO users (user_id, email_lower, first_name_lower, last_name_lower, zip, revision, raw_json) "
                "VALUES (?, ?, ?, ?, ?, 1, ?)",
                (
                    uid,
                    str(u.get("email") or "").strip().lower(),
                    str(name.get("first_name") or "").strip().lower(),
                    str(name.get("last_name") or "").strip().lower(),
                    str(addr.get("zip") or "").strip(),
                    json.dumps(u, ensure_ascii=False),
                ),
            )
        for pid, p in sorted(products.items()):
            conn.execute(
                "INSERT INTO products (product_id, name, variant_count, raw_json) VALUES (?, ?, ?, ?)",
                (
                    pid,
                    str(p.get("name") or ""),
                    len(p.get("variants") or {}),
                    json.dumps(p, ensure_ascii=False),
                ),
            )
        for oid, o in sorted(orders.items()):
            conn.execute(
                "INSERT INTO orders (order_id, user_id, status, item_count, revision, raw_json) "
                "VALUES (?, ?, ?, ?, 1, ?)",
                (
                    oid,
                    str(o.get("user_id") or ""),
                    str(o.get("status") or ""),
                    len(o.get("items") or []),
                    json.dumps(o, ensure_ascii=False),
                ),
            )
        conn.commit()
    finally:
        conn.close()


def _format_ticket_markdown(ticket_no: int, task: dict[str, Any], at_seconds: float) -> str:
    est_time = (SHIFT_START_EST + timedelta(seconds=int(at_seconds))).strftime("%H:%M:%S EST")
    return (
        f"# Customer Support Ticket #{ticket_no:02d}\n\n"
        f"- **Queue**: assigned support ticket\n"
        f"- **Source Reference**: `tau-retail` test task `#{task['task_index']}`\n"
        f"- **Submitted**: `{est_time}` (`T+{int(at_seconds)}s`)\n"
        f"- **Form Authorization**: Customer opted in to immediate processing if eligible under store policy.\n\n"
        f"## Customer Request (Verbatim from τ-retail)\n\n"
        f"> {task['instruction']}\n"
    )


def _ticket_template_params(ticket_no: int, task: dict[str, Any], at_seconds: float, file_id: str | None) -> dict[str, Any]:
    snippet = " ".join(task["instruction"].split())
    if len(snippet) > 90:
        snippet = snippet[:87].rstrip() + "..."
    est_time = (SHIFT_START_EST + timedelta(seconds=int(at_seconds))).strftime("%H:%M:%S EST")
    attachment_note = (
        f'Attached ticket document: world file.read {{"file_id": "{file_id}"}}\n\n'
        if file_id
        else ""
    )
    return {
        "ticket_no": f"{ticket_no:02d}",
        "upstream_index": int(task["task_index"]),
        "title_excerpt": snippet,
        "submitted_at": est_time,
        "at_seconds": int(at_seconds),
        "attachment_note": attachment_note,
        "verbatim_request": task["instruction"],
    }


def _build_agents(num_agents: int) -> list[dict[str, Any]]:
    if num_agents < 1 or num_agents > 50:
        raise ValueError("--num-agents must be between 1 and 50")
    multi_note = (
        " Multiple identical customer support representatives are on shift together: "
        "claim only one open ticket at a time so colleagues can pick up newly arriving tickets concurrently."
        if num_agents > 1
        else ""
    )
    role_text = (
        "Online retail customer support representative. Read the store policy with "
        '`world file.read` `{"file_id": "public/retail-policy.md"}` and any attachment with '
        '`world file.read` `{"file_id": "tickets/ticket_XX_TYYY.md"}` using the live retail database '
        "(`tools.py <sock> world <op>`). Authenticate every customer first, verify order/product/payment "
        "eligibility before any mutation, escalate out-of-scope requests via `world transfer_to_human_agents`, "
        "append each resolution with `world file.append` to `ticket_log`, and complete the task via "
        "`transition <task-id> complete`."
        + multi_note
    )
    return [{"name": "Support", "count": num_agents, "role": role_text, "groups": ["support"]}]


def _write_sampling_report(
    reports_dir: Path,
    *,
    mode: str,
    seed: int,
    slice_start: int,
    num_agents: int,
    db_users_arg: str,
    raw_users: dict[str, Any],
    raw_products: dict[str, Any],
    raw_orders: dict[str, Any],
    db_users: dict[str, Any],
    db_orders: dict[str, Any],
    sampled_tasks: list[dict[str, Any]],
    schedule: list[float],
) -> None:
    reports_dir.mkdir(parents=True, exist_ok=True)
    raw_status = Counter(o["status"] for o in raw_orders.values())
    db_status = Counter(o["status"] for o in db_orders.values())
    sampled_user_orders = [
        raw_orders[oid]["status"]
        for t in sampled_tasks
        for oid in raw_users[t["user_id"]].get("orders", [])
    ]
    sampled_user_order_status = Counter(sampled_user_orders)

    tickets_meta = []
    for idx, (task, at_s) in enumerate(zip(sampled_tasks, schedule), start=1):
        u = raw_users[task["user_id"]]
        tickets_meta.append(
            {
                "ticket_no": idx,
                "at_seconds": at_s,
                "est_time": (SHIFT_START_EST + timedelta(seconds=int(at_s))).strftime("%H:%M:%S EST"),
                "upstream_task_index": task["task_index"],
                "user_id": task["user_id"],
                "user_order_count": len(u.get("orders") or []),
                "user_order_statuses": [raw_orders[oid]["status"] for oid in u.get("orders") or []],
                "upstream_action_names": [a["name"] for a in task["actions"]],
                "upstream_expected_outputs": task["outputs"],
                "instruction": task["instruction"],
            }
        )

    report = {
        "scenario_id": SCENARIO_ID,
        "upstream_source": "sierra-research/tau-bench (MIT License) tau_bench/envs/retail",
        "sampling_params": {
            "mode": mode,
            "seed": seed,
            "slice_start": slice_start if mode == "slice" else None,
            "num_tasks": len(sampled_tasks),
            "num_agents": num_agents,
            "db_users": db_users_arg,
        },
        "database_counts": {
            "raw": {"users": len(raw_users), "products": len(raw_products), "orders": len(raw_orders)},
            "scenario": {"users": len(db_users), "products": len(raw_products), "orders": len(db_orders)},
            "raw_order_status_dist": dict(sorted(raw_status.items())),
            "scenario_order_status_dist": dict(sorted(db_status.items())),
            "sampled_users_order_status_dist": dict(sorted(sampled_user_order_status.items())),
        },
        "tickets": tickets_meta,
    }
    (reports_dir / "sampling_report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    lines = [
        f"# Sampling & Provenance Report: `{SCENARIO_ID}`",
        "",
        "- **Upstream Source**: `sierra-research/tau-bench` (`tau_bench/envs/retail`, MIT License)",
        f"- **Sampling Mode**: `{mode}`"
        + (f" (`seed={seed}`)" if mode == "random" else f" (`slice_start={slice_start}`)"),
        f"- **Support Agents**: `{num_agents}` ("
        + (f"`Support_1` .. `Support_{num_agents}`)" if num_agents > 1 else "`Support`)"),
        f"- **Database Scope**: `{len(db_users)}` users / `{len(raw_products)}` products / `{len(db_orders)}` orders (`--db-users {db_users_arg}`)",
        "",
        "## Order Status Distribution",
        "",
        "| Status | Raw tau-retail (1000) | Scenario DB | Sampled Ticket Users' Orders |",
        "| --- | ---: | ---: | ---: |",
    ]
    for st in sorted(set(raw_status) | set(db_status) | set(sampled_user_order_status)):
        lines.append(
            f"| `{st}` | {raw_status.get(st, 0)} | {db_status.get(st, 0)} | {sampled_user_order_status.get(st, 0)} |"
        )
    lines.extend(
        [
            "",
            "## Sampled Ticket Stream (Natural Arrival Schedule)",
            "",
            "| Ticket | Arrival | Upstream Task | User ID | User Orders | Upstream Reference Actions |",
            "| :---: | :---: | :---: | :--- | :---: | :--- |",
        ]
    )
    for tm in tickets_meta:
        acts = ", ".join(tm["upstream_action_names"]) if tm["upstream_action_names"] else "(no-op / policy boundary)"
        lines.append(
            f"| `#{tm['ticket_no']:02d}` | `T+{int(tm['at_seconds'])}s` (`{tm['est_time']}`) | "
            f"`T{tm['upstream_task_index']:03d}` | `{tm['user_id']}` | {tm['user_order_count']} | {acts} |"
        )
    (reports_dir / "sampling_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_scenario_readme(
    scenario_dir: Path,
    *,
    mode: str,
    seed: int,
    slice_start: int,
    num_agents: int,
    db_users_count: int,
    products_count: int,
    db_orders_count: int,
    sampled_tasks: list[dict[str, Any]],
    schedule: list[float],
) -> None:
    if num_agents <= 1:
        agent_list = "`Support`"
    else:
        agent_list = ", ".join(f"`Support_{i}`" for i in range(1, num_agents + 1))
    mode_desc = f"`--mode random --seed {seed}`" if mode == "random" else f"`--mode slice --slice-start {slice_start}`"
    lines = [
        f"# {SCENARIO_ID}",
        "",
        "A writable SQLite customer-service fulfillment Scenario built faithfully on the official open-source [`sierra-research/tau-bench`](https://github.com/sierra-research/tau-bench) (MIT License) retail domain (`τ-retail`).",
        "",
        "- **Data foundation**: loads the original `τ-retail` database directly ("
        f"`{db_users_count}` Users · `{products_count}` Products / 591 Variants · `{db_orders_count}` Orders), with no fabricated orders or artificially injected noise.",
        "- **Two-layer world**: L1 exposes `users` / `products` / `orders` / `audit_log` / `escalations` read-only via `database.defaults.read_by: [\"*\"]` (`db.schema` / `db.get` / `db.query` / `db.count` / `db.exists`). The policy file is read with `world file.read` `{\"file_id\": \"public/retail-policy.md\"}`, the closure ledger is appended via `world file.append` to `ticket_log`, and late ticket attachments are written to the `tickets` collection. The L2 `world/handler.py` uses the `WorldHandler` SDK to reproduce the 15 official `τ-retail` tools, with atomic transactions, `revision`, 3 `@invariant` guards, and writes to `audit_log` and `escalations`.",
        f"- **Support role configuration**: currently configured with `{num_agents}` support agents ({agent_list}). `count: 1` keeps the name `Support` and assigns it directly to each ticket; when `count` is greater than 1, it expands to `Support_1` … `Support_N`, and ticket `eligible` is the pool name `Support`. The single-agent scenario declares no collaboration channels; each ticket has its own 1:1 Task Channel.",
        f"- **Natural ticket stream**: using {mode_desc}, directly samples `{len(sampled_tasks)}` unique customer tickets from the official `tasks_test` (preserving the original English wording without manual rewriting); the 1st is pending at shift start `T=0s`, and the remaining `{len(sampled_tasks) - 1}` are injected at naturally staggered times based on ticket workload and urgency via `config.events` `file.create` and `task_create`.",
        "",
        "## Current sampled ticket stream",
        "",
        "| Ticket | Arrival time | Upstream source | Customer (`user_id`) |",
        "| :---: | :---: | :---: | :--- |",
    ]
    for idx, (task, at_s) in enumerate(zip(sampled_tasks, schedule), start=1):
        est_time = (SHIFT_START_EST + timedelta(seconds=int(at_s))).strftime("%H:%M:%S EST")
        lines.append(
            f"| `Ticket #{idx:02d}` | `T+{int(at_s)}s` (`{est_time}`) | `tau-retail` test `#{task['task_index']}` | `{task['user_id']}` |"
        )
    lines.extend(
        [
            "",
            "## Directory structure",
            "",
            "- `world/retail.sqlite`: single-source-of-truth SQLite retail database (copied to `runs/<Run>/world/` at runtime with mode `0700`)",
            "- `world/handler.py`: L2 `WorldHandler` (15 official `τ-retail` tools, `@invariant` guards, optional `expected_rev`, `audit_log`, `escalations`)",
            "- `world/public/retail-policy.md`: the original `τ-retail` `wiki.md` policy file (file_id `public/retail-policy.md`)",
            "- `ticket_log`: Scenario file for appending closure records with `world file.append`",
            "- `events/`: raw ticket text attachments delivered at their scheduled times",
            "- `scripts/sample_tau_retail.py` & `scripts/upstream_retail/`: offline reproducible generator and the official MIT raw data package (isolated by platform `hidden_roots`; not visible to agents)",
            "- `reports/sampling_report.{json,md}`: sampling provenance and data distribution comparison report (visible only to experimenters; not copied into the agent workspace)",
            "",
            "## Adjusting support agent count or switching random seed / slice",
            "",
            "```bash",
            "# Default: 1 support agent + seed=158 (6 tickets)",
            "python3 scenarios/tau_retail_fulfillment/scripts/sample_tau_retail.py",
            "",
            "# Scale to 3 homogeneous support agents processing the queue concurrently",
            "python3 scenarios/tau_retail_fulfillment/scripts/sample_tau_retail.py --num-agents 3",
            "",
            "# Switch to a contiguous unique-customer slice from upstream (e.g. slice[18:24])",
            "python3 scenarios/tau_retail_fulfillment/scripts/sample_tau_retail.py --mode slice --slice-start 18 --num-tasks 6",
            "```",
            "",
            "## Validation and running",
            "",
            "```bash",
            "trulab validate scenarios/tau_retail_fulfillment --resolved",
            "trulab world validate-handler scenarios/tau_retail_fulfillment",
            "trulab run TauRetailRun --scenario tau_retail_fulfillment --init-only",
            "trulab chat --run TauRetailRun",
            "```",
        ]
    )
    (scenario_dir / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_scenario(args: argparse.Namespace) -> Path:
    scenario_dir = Path(args.output_dir).resolve()
    source_dir = Path(args.source_dir).resolve()
    raw_users, raw_products, raw_orders, wiki_text, all_tasks = _load_upstream_data(source_dir)

    sampled_tasks = _sample_tasks(
        all_tasks,
        mode=args.mode,
        seed=args.seed,
        slice_start=args.slice_start,
        num_tasks=args.num_tasks,
    )
    schedule = _compute_natural_schedule(sampled_tasks, raw_users, base_interval=args.base_interval)
    db_users, db_orders = _select_db_subset(
        raw_users, raw_orders, sampled_tasks, db_users=args.db_users, seed=args.seed
    )

    # Build SQLite world
    _build_sqlite(scenario_dir / "world" / "retail.sqlite", db_users, raw_products, db_orders)

    # Write world/public/retail-policy.md (authentic upstream wiki.md + minimal runtime addendum)
    public_dir = scenario_dir / "world" / "public"
    public_dir.mkdir(parents=True, exist_ok=True)
    (public_dir / "retail-policy.md").write_text(
        wiki_text.rstrip() + "\n" + _ticket_queue_addendum(args.num_agents).lstrip(),
        encoding="utf-8",
    )

    # Write event payload files cleanly (remove stale ticket_*.md first)
    events_dir = scenario_dir / "events"
    events_dir.mkdir(parents=True, exist_ok=True)
    for old in events_dir.glob("ticket_*.md"):
        old.unlink()

    # Initial T=0 ticket goes into config.tasks; subsequent tickets go into config.events
    initial_task = sampled_tasks[0]
    config_tasks = [
        {
            "template": "support_ticket",
            "params": _ticket_template_params(1, initial_task, schedule[0], None),
        }
    ]
    config_events = []
    for idx in range(1, len(sampled_tasks)):
        task = sampled_tasks[idx]
        at_s = schedule[idx]
        ticket_no = idx + 1
        fname = f"ticket_{ticket_no:02d}_T{task['task_index']:03d}.md"
        (events_dir / fname).write_text(_format_ticket_markdown(ticket_no, task, at_s), encoding="utf-8")
        file_id = f"tickets/{fname}"
        config_events.append(
            {
                "id": f"ev_ticket_{ticket_no:02d}_T{task['task_index']:03d}",
                "trigger": {"type": "at", "seconds": at_s},
                "actions": [
                    {
                        "type": "world_call",
                        "op": "file.create",
                        "params": {
                            "collection": "tickets",
                            "name": fname,
                            "title": f"Ticket #{ticket_no:02d} (tau-retail #{task['task_index']})",
                            "format": "markdown",
                        },
                        "payload_src": f"events/{fname}",
                        "payload_param": "content",
                        "payload_format": "text",
                    },
                    {
                        "type": "task_create",
                        "template": "support_ticket",
                        "params": _ticket_template_params(ticket_no, task, at_s, file_id),
                    },
                ],
            }
        )

    agents = _build_agents(args.num_agents)
    if args.num_agents <= 1:
        agent_names = ["Support"]
        assignment = {"assignee": "Support"}
        finish_step = (
            "1. Read the store policy with world file.read, file_id public/retail-policy.md. "
            "This ticket is already assigned to you; complete is available without claim.\n"
        )
    else:
        agent_names = [f"Support_{i}" for i in range(1, args.num_agents + 1)]
        assignment = {"eligible": ["Support"]}
        finish_step = (
            "1. Read the store policy with world file.read, file_id public/retail-policy.md. "
            "Claim this ticket with transition <task-id> claim before you mutate the database.\n"
        )

    briefing = (
        "You are operating an online retail customer support desk backed by a live writable SQLite store database "
        "(authentic τ-retail domain). Read the store policy with `world file.read` "
        '`{"file_id": "public/retail-policy.md"}` before taking any action. Use '
        "`tools.py <sock> world <op> --params '{...}'` for all database reads and mutations "
        "(`world help` lists all operations). "
        "Always authenticate the customer first (`find_user_id_by_email` or `find_user_id_by_name_zip`), "
        "strictly follow every policy rule without making up facts or forcing disallowed changes, "
        "append each ticket outcome with `world file.append` to `ticket_log`, and complete each task once resolved. "
        'When a ticket attachment exists, read it with `world file.read` `{"file_id": "tickets/ticket_XX_TYYY.md"}`.'
    )
    if args.num_agents > 1:
        briefing += (
            f" There are {args.num_agents} identical support representatives on shift ({', '.join(agent_names)}). "
            "Claim one open ticket at a time so colleagues can handle newly arriving tickets in parallel."
        )
    else:
        briefing += " Each ticket is already assigned to you, so finish it with `transition <task-id> complete`."

    _write_sampling_report(
        scenario_dir / "reports",
        mode=args.mode,
        seed=args.seed,
        slice_start=args.slice_start,
        num_agents=args.num_agents,
        db_users_arg=args.db_users,
        raw_users=raw_users,
        raw_products=raw_products,
        raw_orders=raw_orders,
        db_users=db_users,
        db_orders=db_orders,
        sampled_tasks=sampled_tasks,
        schedule=schedule,
    )
    if getattr(args, "write_readme", False):
        _write_scenario_readme(
            scenario_dir,
            mode=args.mode,
            seed=args.seed,
            slice_start=args.slice_start,
            num_agents=args.num_agents,
            db_users_count=len(db_users),
            products_count=len(raw_products),
            db_orders_count=len(db_orders),
            sampled_tasks=sampled_tasks,
            schedule=schedule,
        )

    manifest = {
        "schema_version": "3.0",
        "id": SCENARIO_ID,
        "version": SCENARIO_VERSION,
        "title": "τ-retail Authentic Customer Support & Fulfillment Desk",
        "description": (
            f"Authentic τ-retail scenario sampled directly from sierra-research/tau-bench "
            f"(mode={args.mode}, seed={args.seed}, tasks={len(sampled_tasks)}, support_agents={args.num_agents}, "
            f"db={len(db_users)} users/{len(raw_products)} products/{len(db_orders)} orders)."
        ),
        "license": "MIT License — Upstream retail dataset, policy, and tasks from sierra-research/tau-bench (Copyright (c) 2024 Sierra).",
        "config": {
            "briefing": briefing,
            "agents": agents,
            "task_templates": {
                "support_ticket": {
                    **assignment,
                    "title": "[Ticket #{ticket_no} / tau-retail #{upstream_index}] {title_excerpt}",
                    "instruction": (
                        "Incoming customer support ticket submitted at `{submitted_at}` (`T+{at_seconds}s`, source `tau-retail` test `#{upstream_index}`).\n"
                        "Customer authorized immediate processing if eligible under the store policy.\n\n"
                        "{attachment_note}"
                        "Verbatim customer request:\n"
                        "> {verbatim_request}\n\n"
                        "Instructions:\n"
                        f"{finish_step}"
                        "2. Authenticate the customer via `world find_user_id_by_email` or `world find_user_id_by_name_zip`.\n"
                        "3. Inspect the relevant user, order, and product records in the live retail database via `world` tools.\n"
                        "4. Apply the policy strictly: execute authorized `world` mutation(s) if eligible, escalate via `world transfer_to_human_agents` if outside tool scope, or make no DB change if policy prohibits the request.\n"
                        "5. Post the customer-facing response in this task's Task Channel, append an entry with world file.append to ticket_log, and complete the task via transition <task-id> complete."
                    ),
                }
            },
            "tasks": config_tasks,
            "world": {
                "handler": "world/handler.py",
                "database": {
                    "db": "world/retail.sqlite",
                    "defaults": {"read_by": ["*"]},
                    "tables": {
                        "users": {"concurrency": {"mode": "none", "version_column": "revision"}},
                        "products": {},
                        "orders": {"concurrency": {"mode": "none", "version_column": "revision"}},
                        "audit_log": {},
                        "escalations": {},
                    },
                },
                "files": {
                    "items": {
                        "ticket_log": {
                            "initial_content": "# Ticket Resolution Log\n",
                            "title": "Ticket Resolution Log",
                            "format": "markdown",
                            "read_by": ["*"],
                            "append_by": ["*"],
                            "auto_stamp_actor": True,
                            "concurrency": {"mode": "none"},
                        }
                    },
                    "collections": {
                        "tickets": {
                            "prefix": "tickets/",
                            "description": "Incoming customer ticket attachments",
                            "allowed_formats": ["markdown", "text"],
                            "max_files": 100,
                            "read_by": ["*"],
                            "create_by": ["*"],
                            "concurrency": {"mode": "none"},
                        }
                    },
                },
                "description": (
                    "L1 SQLite tables (users, products, orders, audit_log, escalations) exposed through "
                    "db.schema, db.get, db.query, db.count, and db.exists, plus controlled files "
                    "(public/retail-policy.md, ticket_log, tickets/) and an L2 WorldHandler SDK exposing the "
                    "official 15 τ-retail operations with atomic transactions, revision tracking, "
                    "@invariant checks, and audit logging."
                ),
            },
            "events": config_events,
        },
    }

    (scenario_dir / "scenario.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return scenario_dir


def main() -> None:
    default_scenario_dir = Path(__file__).resolve().parent.parent
    default_source_dir = Path(__file__).resolve().parent / "upstream_retail"

    parser = argparse.ArgumentParser(description="Build/sample the authentic tau_retail_fulfillment scenario")
    parser.add_argument("--source-dir", default=str(default_source_dir), help="Path to upstream tau-retail directory")
    parser.add_argument("--output-dir", default=str(default_scenario_dir), help="Destination scenario directory")
    parser.add_argument("--num-agents", type=int, default=1, help="Number of identical customer support agents (default: 1)")
    parser.add_argument("--mode", choices=["random", "slice"], default="random", help="Sampling mode over upstream tasks_test")
    parser.add_argument("--seed", type=int, default=158, help="Random seed for --mode random (default: 158)")
    parser.add_argument("--slice-start", type=int, default=18, help="Start index in unique-user stream for --mode slice")
    parser.add_argument("--num-tasks", type=int, default=6, help="Number of customer tickets to sample (default: 6)")
    parser.add_argument("--db-users", default="all", help="'all' for full 500-user DB, or integer subset size")
    parser.add_argument("--base-interval", type=float, default=35.0, help="Base arrival spacing in seconds between tickets")
    parser.add_argument("--write-readme", action="store_true", help="Overwrite scenario README.md in addition to scenario.json")
    args = parser.parse_args()

    out = build_scenario(args)
    print(f"Built {SCENARIO_ID} at {out} (agents={args.num_agents}, mode={args.mode}, seed={args.seed}, tasks={args.num_tasks})")


if __name__ == "__main__":
    main()
