# Output contract

Top-level fields:
- case_id: EC_SUPPORT_FULL_001
- facts: object with the following evidence arrays. Include all qualifying rows, exact field names, JSON null for source NULL, and original source strings. Array order does not affect factual scoring.

- orders: order_id, customer_unique_id, late_days, item_lines, seller_count, goods_cents, freight_cents, paid_cents, min_review_score, review_rows.
- sellers: order_id, seller_id, seller_city, seller_state.

- actions: one per selected order, with entity_id=order_id. Each row has entity_id, finding, next_action, owner, reply_draft. Use a functional owner rather than inventing a named employee. For the medical task, reply_draft is an internal clinician handover draft; next_action identifies records or confirmation needed, not treatment.
- evidence: nonempty list of traceable table/row references or reproducible SQL queries.

Write decision.md with a concise business table or summary, key evidence, open questions and the handoff. Actions and text are reviewed for factual support and usefulness; nonempty fields alone do not prove business correctness.
