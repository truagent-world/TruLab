# tau_retail_fulfillment: Retail Operations

A realistic customer-support desk backed by the full upstream τ-bench retail database, store policy, and all 15 official tools. Great for testing policy compliance, customer authentication, transactional integrity, human escalation — and what happens when you scale one support agent into a competing pool.

![Retail Operations Scenario Diagram](../assets/scenario-tau-retail.svg)

## Provenance

- **Data**: Full upstream `sierra-research/tau-bench` (MIT) retail SQLite dataset and English store policy, with zero synthetic noise. `scripts/sample_tau_retail.py` (`--mode random --seed 158`) draws 6 unique tickets from `tasks_test` across staggered arrival times.
- **Workflow**: Keeps all 15 official τ-retail tools and the end-to-end loop: authenticate customer → inspect user/order/product/payment state → apply policy-compliant change or escalate to a human.
- **Sampling report**: `scenarios/tau_retail_fulfillment/reports/sampling_report.{md,json}` (experimenter-only).

## Agents

- **Default**: One `Support` agent (`count: 1`, group `support`) with `0` collaboration channels; every ticket gets its own Task Channel.
- **Scaling to a pool**: Regenerate with `scripts/sample_tau_retail.py --num-agents N` (`N > 1`) to spin up a homogeneous pool (`Support_1 … Support_N`) competing over the shared ticket queue.

## Tasks & Schedule

- **State machine**: Default 3-state machine (`open → claimed → done`) using template `support_ticket`. Single-agent mode assigns directly (`assignee: "Support"`); pool mode uses `eligible: ["Support"]` with max 1 claim per claim turn.

| Ticket | Arrival | Upstream ID | Request |
| :---: | :---: | :---: | --- |
| `Ticket #01` | `T+0s` | `#109` | Partial return on a delivered order |
| `Ticket #02` | `T+45s` | `#57` | Shipping status inquiry & partial cancellation boundary |
| `Ticket #03` | `T+90s` | `#15` | Modify item variant on a pending order & settle price difference |
| `Ticket #04` | `T+130s` | `#90` | Conditional cancellation above a price threshold |
| `Ticket #05` | `T+175s` | `#23` | Combined return and exchange across multiple orders |
| `Ticket #06` | `T+220s` | `#50` | Out-of-scope request requiring human escalation |

## World

- **Database (L1 read-only)**: `world/retail.sqlite` with 500 `users`, 50 `products` (591 variants), 1,000 `orders` (423 `pending` · 373 `delivered` · 102 `processed` · 102 `cancelled`), plus `audit_log` and `escalations`. Native L1 writes are disabled (`FORBIDDEN`).
- **Files (L1)**: Read-only `public/retail-policy.md`, append-only `ticket_log`, and `tickets/` for event-delivered attachments.
- **Handler (L2)**: All 15 τ-retail tools — 7 `@query` tools (user/order/product lookups + calculator), 7 `@action` tools (cancel, modify address/items/payment, return/exchange), and `transfer_to_human_agents` (writes `escalations` and `audit_log` without touching orders).
- **Guardrails**: Atomic transactions increment `revision` (optional `expected_rev`), validate order state, stock, payment methods, and gift-card balances, and enforce three `@invariant` checks (`valid_order_status`, `orders_reference_existing_users`, `positive_revisions`).

---

[Scenarios Index](README.md) · [04 Scenario Protocol](../concepts/04-scenario-protocol.md) · [Scenario Contract](../reference/scenario-contract.md)
