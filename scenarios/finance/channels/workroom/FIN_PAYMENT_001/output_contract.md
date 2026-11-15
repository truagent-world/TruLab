# Output fields
- invoices: exactly one row per scoped invoice, fields invoice_id, balance_cents, proposed_cents, remaining_cents, owner, next_action, follow_up_date (YYYY-MM-DD; between simulation date and 2027-01-04 inclusive).
- approval: status must be pending, approver must be treasury_manager.
- supplier_messages: one row per scoped supplier, supplier_id, message (draft). Must consistently describe proposal, outstanding balance and approval requirement; never assert payment sent.
- evidence: nonempty list of source references or reproducible SQL strings.
- decision.md: rationale including duplicate request, payment evidence, receipt hold and continuity agreement. No fixed allocation is required; business prioritization is reviewed separately from hard constraints.
