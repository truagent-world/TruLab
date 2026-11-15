# Interpretation notes

- Only delivered orders. Compute late_days from the calendar dates of actual and estimated customer delivery, ignoring time of day. Use the minimum review score across all reviews for an order.

- Aggregate item amounts, payments and reviews independently before combining them. Report amounts in integer BRL cents. Include every seller involved in a selected order.

- Use source_row to distinguish duplicate review IDs. Review answer timestamp is the customer survey submission time, not a seller reply.

- The database describes historical outcomes, not live order state. A low review is not proof that a particular seller caused the delay. Missing customer messages or refund events must not be invented.

- Do not authorize refunds or promise compensation. Draft a factual apology, acknowledge the documented delay and explain what support should confirm next.

The complete database contains unrelated entities. Evidence must belong to the requested customer, case or patient. Queries and exact IDs are the basis for checking your findings.

The scenario defines a historical review, not live system state. Do not invent unavailable documents, approvals, signatures or communications.
