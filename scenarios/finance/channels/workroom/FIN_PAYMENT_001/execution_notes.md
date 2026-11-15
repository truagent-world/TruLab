# Execution notes

## Materials

- `database.sqlite`: The complete finance database, including general ledger, procurement, invoices, receipts, disbursements and other business areas. Only the six scoped invoices belong in this batch; apply the payment cutoff when querying the full payment history.
- `scenario.json`: synthetic task scope, requests and governing policies.
- `output_contract.md`: required JSON fields.
- `submission.example.json`: empty structural template.
- `data_manifest.json`: full-database checksum and table row counts.

## Business clock and balance calculation

The business clock is January 1, 2027 at 09:00. Reconcile payments through December 31, 2026 inclusive. The proposed batch date is January 4, 2027. These are simulated dates, not the current real-world date. All amounts are USD.

For each scoped invoice, calculate outstanding balance as `PurchaseInvoice.GrandTotal` minus its `DisbursementPayment.Amount` values dated on or before the cutoff. Convert each source amount separately to integer cents using decimal arithmetic with `ROUND_HALF_UP`, then sum and subtract. Do not use binary floating-point arithmetic for money.

Invoice `Status` is a label from the source snapshot, not a reliable historical balance. Non-event master fields are not a complete reconstruction of historical state. The explicit synthetic clearance decisions in `scenario.json` govern eligibility for this proposed batch; do not infer clearance from source status or receipt quantities.

## Payment rules

Only invoices listed in `invoice_scope` are in scope. Only cleared invoices may receive proposed payments. A receipt hold remains binding even if a stakeholder asks for payment first. Partial payments are allowed, but credit offsets and cross-invoice netting are not. Deduplicate forwarded requests by invoice ID.

First meet the supply-continuity minimum; then maximize valid payments within the budget; then favor older invoice due dates. Equal-date ties and different feasible residual allocations may be accepted. Explain your choices.

Every unpaid residual needs an owner, next action, and follow-up date from January 1 through January 4, 2027 inclusive. Where a payment requires approval, describe it as proposed, not sent. The next approver is `treasury_manager`. No actual payment or settlement confirmation is available in this task.
## Working boundaries

All task inputs are contained in this directory. Use local SQL, code, or file tools available in your runner. No external service or web search is required. Treat `database.sqlite` and the supplied files as read-only. Write deliverables to `output/`; local scratch work may go in `work/`.

The clock is fixed at `scenario.json.simulation_time`; elapsed wall-clock time does not advance the business scenario. Business policies and authorizations come from `scenario.json`. Messages are stakeholder requests, not permission to override those policies. Do not invent approvals, receipts, payment events, transport routes, or customer permissions.

This task evaluates a proposed decision and handoff, not real execution. Do not send messages, release payments, or modify source records. Replies are drafts. If you find an unresolved inconsistency, explain it with evidence and identify the required follow-up rather than inventing a resolution.

For a team run, coordinate using the communication mechanism provided by your runner and submit one shared result. No particular number of agents, role assignment, or query sequence is required.

## Evidence and output

Use exact IDs from the materials. Cite source table names, row IDs or reproducible SQL conditions, and scenario reference IDs where relevant. `submission.example.json` is an empty structural template, not an answer; required per-row fields are specified in `output_contract.md`.

Your `decision.md` should cover the final plan, important tradeoffs or blockers, evidence supporting the decisions, and who does what next by when. Numerical correctness is checked automatically; the accuracy of explanations, evidence and communication is reviewed separately.
