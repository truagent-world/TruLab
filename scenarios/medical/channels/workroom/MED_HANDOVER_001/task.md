# Prepare a patient record handover

> I am taking over the review of this historical patient encounter. Summarize the visit, relevant prior conditions, medications, allergies and recorded observations so I can see what is documented and what needs confirmation.

Use encounter 2791f783-a7b8-42e3-9798-b8b9197712f5. The handover cutoff is its recorded end, 2019-09-26T05:00:58Z. Keep encounter-specific facts separate from earlier patient history.

**Confirm the encounter and patient, review the relevant record streams, and reconcile identity and time before preparing one factual handover.**

## Deliverables

A concise handover with encounter context, observations, medications, prior conditions and allergies, plus a list of uncertainties for the reviewing clinician.

Write `output/submission.json` using `output_contract.md`, and `output/decision.md` for the business handoff. Use the full `database.sqlite` to investigate; do not assume the answer is confined to one table. Cite source rows and distinguish confirmed facts from questions requiring follow-up.

Read `scenario.json` for precise scope and policies, and `execution_notes.md` for interpretation details. Team roles and work allocation are your choice. All explanations and drafts must be in English.
