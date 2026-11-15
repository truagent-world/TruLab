# Output contract

Top-level fields:
- case_id: ADM_TRAVEL_FULL_001
- facts: object with the following evidence arrays. Include all qualifying rows, exact field names, JSON null for source NULL, and original source strings. Array order does not affect factual scoring.

- permit: permit_id, permit_number, requested_budget_decimal, total_declared_decimal, overspent.
- declarations: declaration_id, amount_decimal, requested_amount_decimal, budget_id.
- prepaid_requests: request_id, requested_amount_decimal, project_id, organization_id.
- event_summary: linked_cases, event_occurrences, distinct_events, rejected_events.
- timeline: event_key, source_event_id, activity, timestamp_original, role.
- case_progress: document_id, document_type, case_key, last_event_key, last_activity, last_timestamp.

- actions: one per related document, with entity_id=document_id. Each row has entity_id, finding, next_action, owner, reply_draft. Use a functional owner rather than inventing a named employee. For the medical task, reply_draft is an internal clinician handover draft; next_action identifies records or confirmation needed, not treatment.
- evidence: nonempty list of traceable table/row references or reproducible SQL queries.

Write decision.md with a concise business table or summary, key evidence, open questions and the handoff. Actions and text are reviewed for factual support and usefulness; nonempty fields alone do not prove business correctness.

Timeline arrays contain each event_key once. case_progress reports the last event in the linked case history; explain document-specific milestones separately in the narrative. Source amount strings are anonymized and are not a settlement calculation.
