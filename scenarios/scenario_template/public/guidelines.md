# Shared Collaboration Guidelines

1. **Source of Truth**: All resource capacity and allocation states live in the controlled SQLite world database. Never maintain ad-hoc capacity numbers solely in text files.
2. **Optimistic Locking**: Always read the latest `rev` via `world db.get` (`{"table": "resources", "key": {"id": "..."}}`) or `world db.query` (`{"table": "allocations", "where": {"status": "HOLD"}}`) before submitting `world reserve_resource` or `world decide_allocation`. Shared rules also live in the controlled document `guidelines` (`doc.read`).
3. **Dry-Run Verification**: Operators and reviewers may pass `"dry_run": true` to validate preconditions and invariants without mutating state.
4. **Authorized Paths**: Use the exact authorized directory paths shown in your prompt context (`workspace` channel `output/`, `review-desk` channel `output/`, and your personal read-only source directory).
5. **Async Coordination**: After issuing a review request or waiting on an external event, end your turn with `NO_REPLY`; the controller wakes you when state or messages arrive.
