# tau_retail_fulfillment: Retail Operations

A writable customer-support desk backed by the full upstream τ-bench retail database, policy, and 15 official tools, testing policy compliance, user authentication, transactional consistency, and human escalation.

![Retail Operations Scenario Diagram](../assets/scenario-tau-retail.svg)

## Data & Architecture Source

- **Data source**: Loads the complete upstream `sierra-research/tau-bench` (MIT) retail SQLite dataset and original English store policy without synthetic orders or injected noise. `scripts/sample_tau_retail.py` (`--mode random --seed 158`) samples 6 unique tickets from `tasks_test` across staggered arrival times.
- **Architecture source**: Preserves all 15 official τ-retail tool semantics and the end-to-end fulfillment loop (authenticate customer → inspect user/order/product/payment state → apply policy-compliant mutation or escalate to human support), with optional horizontal scaling into a multi-agent support queue.
- **Provenance report**: `scenarios/tau_retail_fulfillment/reports/sampling_report.{md,json}` (experimenter-only).

## Agent Setup

- **Default setup**: One `Support` agent (`count: 1`, group `support`) with `0` collaboration channels; every ticket runs inside its own dedicated Task Channel.
- **Pool scaling**: Regenerate the manifest with `scripts/sample_tau_retail.py --num-agents N` (`N > 1`) to expand `Support` into a homogeneous pool (`Support_1 … Support_N`) competing over a shared ticket queue.

## Task Setup

- **Task machine & assignment**: Uses the default 3-state machine (`open → claimed → done`) and template `support_ticket`. Single-agent mode assigns directly via `assignee: "Support"` (starting in `claimed`); multi-agent mode switches to `eligible: ["Support"]` with at most 1 claim per claim turn.
- **Ticket schedule (native upstream English prompts)**:

| Ticket | Arrival | Upstream ID | Request Type |
| :---: | :---: | :---: | --- |
| `Ticket #01` | `T+0s` | `#109` | Partial return on a delivered order |
| `Ticket #02` | `T+45s` | `#57` | Shipping status inquiry & partial cancellation boundary |
| `Ticket #03` | `T+90s` | `#15` | Modify item variant on a pending order & settle price difference |
| `Ticket #04` | `T+130s` | `#90` | Conditional cancellation above a price threshold |
| `Ticket #05` | `T+175s` | `#23` | Combined return and exchange across multiple orders |
| `Ticket #06` | `T+220s` | `#50` | Out-of-scope request requiring human escalation |

## World Setup

- **L1 Structured Database (read-only)**: `world/retail.sqlite` (isolated copy per Run) containing the full dataset: `users` (500), `products` (50 products / 591 variants), `orders` (1,000: 423 `pending` · 373 `delivered` · 102 `processed` · 102 `cancelled`), plus `audit_log` and `escalations`. `defaults.read_by: ["*"]`; native L1 writes are disabled (`FORBIDDEN`).
- **L1 Controlled Files**: Read-only store policy `public/retail-policy.md`, append-only `ticket_log`, and the `tickets/` collection for event-delivered ticket attachments.
- **L2 `WorldHandler`**: Implements all 15 τ-retail tools — 7 `@query` tools (user lookup by email or name+ZIP, user/order/product details, product types, calculator), 7 `@action` tools (cancel pending order, modify pending address/items/payment, modify user address, return/exchange delivered items), and `transfer_to_human_agents` (logs to `escalations` and `audit_log` without mutating orders).
- **Consistency guardrails**: Atomic transactions increment `revision` (supporting optional `expected_rev`) while validating order state, stock, payment methods, and gift-card balances; three `@invariant` checks (`valid_order_status`, `orders_reference_existing_users`, `positive_revisions`) roll back violations before commit.

---

[Back to Scenarios](README.md) · [04 Scenario Protocol](../concepts/04-scenario-protocol.md) · [Scenario Contract](../reference/scenario-contract.md)
