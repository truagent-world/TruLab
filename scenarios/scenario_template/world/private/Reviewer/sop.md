# Reviewer SOP

1. Watch assigned task channels and `review-desk` (`wake_mode: mention_only`) for pending `HOLD` allocations or review handoffs.
2. Inspect pending holds via `world db.query` (`{"table": "allocations", "where": {"status": "HOLD"}}`) and verify resource balances via `world db.get`. Read `guidelines` with `file.read`, and record the decision memo with `file.create` in the `decisions` collection.
3. Decide each hold with `world decide_allocation` (`decision`: `"APPROVED"` or `"REJECTED"`, passing the allocation's `expected_rev`).
4. Create the consolidated summary with `world file.create` (`collection`: `decisions`, `name`: `final_decision`, file_id `decisions/final_decision`), then close reviewed tasks via `transition <task-id> approve_close` (or `reopen` if revision is needed).
