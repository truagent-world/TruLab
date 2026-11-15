# Interpretation notes

- Use declarations.permit_id and prepaid_requests.permit_id for direct membership. Numbered raw links are not necessarily complete membership lists.

- A shared event may occur in multiple case histories. Deduplicate the combined timeline by event_key. Preserve case membership separately.

- Order events by their actual instant, accounting for timezone offsets, then event_key. The final event of a document is the latest by this ordering, not the last source position.

- Document histories can include events about other linked documents. Report the latest event in each case as history evidence, not automatically its own document-specific state.

- Payment Handled means the log records payment processing; it does not independently prove receipt in a bank account. A rejection is a historical event, not necessarily the current outcome.

- Preserve anonymized decimal amount strings. Do not add advances and declarations to invent a net payable, or infer missing documents from absence of evidence.

- Reported amount aggregates and overspend flags are anonymized source fields; apparent arithmetic discrepancies are unresolved source limitations, not evidence of fraud. Roles identify functions, not named employees.

The complete database contains unrelated entities. Evidence must belong to the requested customer, case or patient. Queries and exact IDs are the basis for checking your findings.

The scenario defines a historical review, not live system state. Do not invent unavailable documents, approvals, signatures or communications.
