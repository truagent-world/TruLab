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

## L1 documents

- `doc.read` on `guidelines` for shared rules.
- `doc.create` in the `decisions` collection for review memos (`doc_id` prefix `decisions/`).
- `doc.append` adds a note. Operators may append; the server stamps the actor.

## L2 actions

- Operators call `reserve_resource` to place a `HOLD` (try `dry_run: true` first).
- Reviewers call `decide_allocation` with `APPROVED` or `REJECTED`.
- A rejected hold returns reserved units to `available`.
