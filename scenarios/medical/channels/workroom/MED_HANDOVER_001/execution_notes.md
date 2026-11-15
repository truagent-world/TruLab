# Interpretation notes

- Historical synthetic record review only. Do not diagnose, prescribe, alter treatment, or state the patient is currently hospitalized.

- Confirm patient ownership for every linked row. Keep this encounter separate from other encounters. No record is not the same as a normal finding.

- Return all encounter-linked diagnoses, observations and medications in the specified evidence sections. For earlier history, include all conditions, medications and allergies starting before this encounter and on or before the cutoff, whether still active or already ended.

- Do not expose later clinical outcomes: a STOP value after the cutoff must be returned as null, with status_at_cutoff set to no_end_recorded_by_cutoff. Null STOP uses the same label. Otherwise status_at_cutoff is ended_by_cutoff. These are record status labels, not an assertion of medication adherence.

- A prior row is identified by START before encounter START. Encounter-linked rows have ENCOUNTER equal to the target and their own event start/date on or before the cutoff.

- Use source_row for evidence. Preserve original dates, clinical codes, values, units and nulls. Do not infer diagnosis from observations. Do not include unrelated identifiers such as SSN, passport, address or driving license in the report.

- This dataset is not a complete clinical system. Missing signed instructions, lab orders, attachments or bank/insurance information cannot be filled in from assumptions.

The complete database contains unrelated entities. Evidence must belong to the requested customer, case or patient. Queries and exact IDs are the basis for checking your findings.

The scenario defines a historical review, not live system state. Do not invent unavailable documents, approvals, signatures or communications.
