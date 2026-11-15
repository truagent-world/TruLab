# Plan a supplier payment batch within $3,000

> Suppliers are chasing payment. Check what we still owe, decide what to pay in this batch, and explain what happens to the rest.

It is January 1, 2027 in this simulation. Six invoices need attention. You have **$3,000 USD** available for a proposed payment batch on January 4.

Several issues need to be resolved:

| Situation | Decision needed |
| --- | --- |
| A supplier is chasing the original invoice amount after a partial payment | How much is still outstanding? |
| Procurement forwarded the same payment request again | Are we counting one obligation twice? |
| One invoice has an unresolved receipt dispute | Must this payment stay on hold? |
| A supplier requires a minimum payment to keep a supply slot open | How should the limited budget be allocated? |

**Decide how much to propose for each invoice, which amounts to defer, and who will follow up.**

Reconcile the balances, check payment conditions, and agree on one payment plan. If working as a team, choose your own roles and resolve conflicting recommendations before submitting.

## Deliverables

Create these two files in `output/`:

- `submission.json`: one decision per invoice, the approval handoff, and supplier reply drafts, using `output_contract.md`.
- `decision.md`: a concise payment table explaining priorities, deferrals, supporting evidence, and follow-up actions.

A successful plan stays within budget, avoids duplicate or excessive payments, respects receipt holds, and meets the minimum payment needed to preserve the supply slot. After meeting that minimum, maximize valid payments within budget and favor older due dates.

Start with `scenario.json` and inspect the complete `database.sqlite`. Read `execution_notes.md` for cutoff dates and money calculations. Write all explanations and drafts in English. Submit the proposal for treasury approval; do not claim any payment has been released.
