# Dispatch desk, 1 January 2026

The planning clock is fixed at 13:00 business local time (UTC−03:00). There is no holiday closure. This batch concerns item IP02458. Prepare a proposal and booking handoff. Use only the warehouses and carrier options confirmed for the batch. Existing stock reservations must be protected. No transfer, new supplier, or unconfirmed inbound stock can be used. A warehouse's nominal capacity is not a dispatch constraint.

Use positive whole units. The units on a carrier option count across all customer orders sharing that option. Each distinct order/route pair counts as a shipment. Meet every customer's dispatch deadline and split limit, then minimize total freight in cents. Draft dispatch commitments only; do not imply delivery, booking or shipment has occurred. The booking handoff must be actionable between the current business time and the earliest booking deadline used.

## Desk records

Each desk keeps its batch records in its own group directory, under output/. Use the Run's authorized paths. Cite the source IDs or records you used. Deliver customer-facing drafts in English.

- front/output/requirements.json: an object with an orders list. Record order_id, customer, product_id, units, latest_dispatch, max_shipments and evidence for each originating letter. Each account holder can forward the letter or confirm its complete business contents and reference.
- backend/output/plan.json: an object with stock_reconciliation (warehouse_id, on_hand_units, reserved_units, available_units per warehouse), allocations (order_id, route_id, warehouse_id, units, dispatch_at per allocation), freight_cost_cents, booking_handoff (owner, deadline, action), inbound_treatment and evidence. Include the inventory basis, confirmed route evidence, and reason for the chosen plan.
- front/output/customer_replies.md: three individually addressed English draft replies, identifying the order, the quantity on each dispatch and its date/time, and whether the order can be fully covered.
