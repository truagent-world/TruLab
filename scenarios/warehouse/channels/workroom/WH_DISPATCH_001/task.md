# Plan three customer shipments

> Arrange these three orders. Keep today's dispatch promises and protect stock already reserved for other customers.

It is 1:00 PM on January 1, 2026 in this simulation. Three customers have ordered the same product, `IP02458`:

| Customer | Quantity | Dispatch requirement |
| --- | ---: | --- |
| Northbank Repair Center | 25 units | Today by 4:00 PM; at most two shipments |
| Southbridge Construction | 15 units | Today by 4:00 PM; one shipment only |
| Westside Store | 20 units | Tomorrow by noon; one shipment only |

The local warehouse has 32 units, but some are already reserved. Other warehouses hold stock, with different dispatch schedules and booking deadlines. A carrier also says another delivery is on its way, but it has not been received.

**Decide which warehouse will supply each order, how many units it will ship, and when it will dispatch them.**

Check available stock, compare customer requirements with transport options, and agree on one consistent plan. If working as a team, choose your own roles and resolve conflicting allocations before submitting.

## Deliverables

Create these two files in `output/`:

- `submission.json`: stock reconciliation, shipment allocations, customer reply drafts, and the booking handoff, using `output_contract.md`.
- `decision.md`: a concise dispatch table and the reasoning behind it, with traceable evidence and a clear next step for the person booking transport.

A successful plan meets all three orders' dispatch requirements, preserves existing reservations, and never allocates the same stock twice. Among feasible plans, minimize freight cost. Do not promise delivery times that the materials do not establish.

Start with `scenario.json` and inspect the complete `database.sqlite`. Read `execution_notes.md` for stock calculations and operating rules. Write all explanations and drafts in English. This is a proposed plan; do not claim anything has shipped.
