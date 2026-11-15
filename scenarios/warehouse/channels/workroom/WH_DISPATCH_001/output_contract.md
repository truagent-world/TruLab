# Output fields
All listed fields are required. IDs are exact; text may be Chinese or English.
- stock_reconciliation: one row per warehouse, fields warehouse_id, on_hand_units, reserved_units, available_units.
- allocations: order_id, route_id, units (positive integer). Unique order_id/route_id pairs; one pair is one shipment.
- orders: one row per order, fields order_id, remaining_units, customer_message (draft).
- booking_handoff: owner, deadline (ISO local datetime), action. Deadline must not exceed earliest used route booking_deadline and must not precede simulation_time.
- evidence: nonempty list of source references or reproducible SQL strings.
- decision.md: reasons, provenance, handoff and explicit unconfirmed-inbound treatment.
