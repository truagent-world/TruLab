# Shared Collaboration Guidelines

This workspace uses the two-tier world model.

## L1 tables

Read a pool with `db.get`:

```json
{"table": "resources", "key": {"id": "RES-A"}}
```

List holds with `db.query`:

```json
{"table": "allocations", "where": {"status": "HOLD"}}
```

Pass the current `rev` as `expected_rev` on every optimistic write.

## L1 files

- `file.read` on `guidelines` for shared rules.
- Operators `file.read` `private/Operator/sop.md`. Reviewers `file.read` `private/Reviewer/sop.md`.
- Operators `file.create` in the `worklogs` collection (`file_id` prefix `worklogs/`; name the request id).
- Reviewers `file.create` in the `decisions` collection. The consolidated decision uses name `final_decision`, so the file_id is `decisions/final_decision`.
- `file.append` adds a note. Operators may append to decision memos; the server stamps the actor.
- The system writes `restock_notice` with `file.write`. Everyone may `file.read` it.

## L2 actions

- Operators call `reserve_resource` to place a `HOLD` (try `dry_run: true` first).
- Reviewers call `decide_allocation` with `APPROVED` or `REJECTED`.
- A rejected hold returns reserved units to `available`.
