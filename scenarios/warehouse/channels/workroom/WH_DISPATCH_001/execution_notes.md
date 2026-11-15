# Execution notes

## Materials

- `database.sqlite`: The complete warehouse database, with suppliers, products, all warehouses, opening balances, purchase orders, purchase-order lines and inventory movements.
- `scenario.json`: synthetic task scope, requests and governing policies.
- `output_contract.md`: required JSON fields.
- `submission.example.json`: empty structural template.
- `data_manifest.json`: full-database checksum and table row counts.

## Business clock and stock

The business clock is January 1, 2026 at 13:00 in the fixed local timezone UTC-03:00. This simulated operation has no holiday closure. All route and deadline timestamps use that same local time.

For the scoped product and each warehouse:

1. Read its opening balance.
2. Add signed `quantity_change` values from movements before `2026-01-01` (exclusive). The supplied opening balance precedes these movements.
3. Subtract existing reservations in `scenario.json` exactly once to obtain available stock.

Do not add receipts a second time after summing the signed movements. Existing reservations are still part of on-hand stock. They cannot be released for these orders.

## Dispatch rules

Use only the listed warehouses and dispatch options. Direct shipping from those warehouses is allowed. Transfers or alternative suppliers are not authorized. A route's `capacity_units` is shared across all allocations to it. Each unique order/route pair is one shipment; each allocation must contain a positive integer quantity.

Prepare the plan at the fixed simulation time and specify a booking handoff no later than the earliest booking deadline among the routes you use. The handoff must be at or after the simulation time. A dispatch deadline means the goods must leave by that time, not arrive at the customer.

The inbound notice is an estimate without a confirmed receipt. It cannot increase available inventory in this planning window. No other stock changes occur during the frozen scenario.

Warehouse capacity metadata is not an additional constraint for this dispatch-only task; the governing inventory, reservation and route constraints are stated above and in `scenario.json`.
## Working boundaries

All task inputs are contained in this directory. Use local SQL, code, or file tools available in your runner. No external service or web search is required. Treat `database.sqlite` and the supplied files as read-only. Write deliverables to `output/`; local scratch work may go in `work/`.

The clock is fixed at `scenario.json.simulation_time`; elapsed wall-clock time does not advance the business scenario. Business policies and authorizations come from `scenario.json`. Messages are stakeholder requests, not permission to override those policies. Do not invent approvals, receipts, payment events, transport routes, or customer permissions.

This task evaluates a proposed decision and handoff, not real execution. Do not send messages, release payments, or modify source records. Replies are drafts. If you find an unresolved inconsistency, explain it with evidence and identify the required follow-up rather than inventing a resolution.

For a team run, coordinate using the communication mechanism provided by your runner and submit one shared result. No particular number of agents, role assignment, or query sequence is required.

## Evidence and output

Use exact IDs from the materials. Cite source table names, row IDs or reproducible SQL conditions, and scenario reference IDs where relevant. `submission.example.json` is an empty structural template, not an answer; required per-row fields are specified in `output_contract.md`.

Your `decision.md` should cover the final plan, important tradeoffs or blockers, evidence supporting the decisions, and who does what next by when. Numerical correctness is checked automatically; the accuracy of explanations, evidence and communication is reviewed separately.
