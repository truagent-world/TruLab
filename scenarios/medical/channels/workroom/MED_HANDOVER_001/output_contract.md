# Output contract

Top-level fields:
- case_id: MED_HANDOVER_FULL_001
- facts: object with the following evidence arrays. Include all qualifying rows, exact field names, JSON null for source NULL, and original source strings. Array order does not affect factual scoring.

- encounter: encounter_id, patient_id, first_name, last_name, start_time, stop_time, encounter_class, description, organization_id, organization_name, provider_id, provider_name.
- diagnoses: source_row, start_date, stop_date, code, description.
- observations: source_row, recorded_at, code, description, value, units, value_type.
- medications: source_row, start_time, stop_time, code, description, dispenses.
- prior_conditions: source_row, encounter_id, start_date, stop_date, code, description, status_at_cutoff.
- prior_medications: source_row, encounter_id, start_date, stop_date, code, description, status_at_cutoff.
- prior_allergies: source_row, encounter_id, start_date, stop_date, code, description, status_at_cutoff.

- actions: one for the target encounter, with entity_id=encounter_id. Each row has entity_id, finding, next_action, owner, reply_draft. Use a functional owner rather than inventing a named employee. For the medical task, reply_draft is an internal clinician handover draft; next_action identifies records or confirmation needed, not treatment.
- evidence: nonempty list of traceable table/row references or reproducible SQL queries.

Write decision.md with a concise business table or summary, key evidence, open questions and the handoff. Actions and text are reviewed for factual support and usefulness; nonempty fields alone do not prove business correctness.

The encounter section must not expose patient identifiers beyond patient ID and recorded name, or outcomes after the cutoff. A diagnoses array may legitimately be empty. Prior history includes ended and not-yet-ended episodes; clearly separate these in decision.md.
