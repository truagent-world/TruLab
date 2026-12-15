# LIT catalog verification checklist

When checking duplicate Authors/Works and patrolling the change stream, query the live SQLite catalog database directly via `tools.py <sock> world db.query / db.get / get_record` (use `db.query` for `recentchanges`; note the back-reference counts in `references` returned by `get_record`). For routine fields that can be safely fixed (such as deduplicating `author_role`), call `edit_record` / `relink_edition` as specified; for formal merge redirects or deletions, write an evidence-backed proposal to the file `curation_notes` (`world file.append` / `file.write`) and hand it to `SuperLib` for review and sign-off via `transition <task-id> submit_review`.

## Collaboration notes
- Leave frontline community tickets and reader feedback in `openlibrary-general` to `Contributor` for claiming, triage, and routine fixes; do not claim them. If title/copyright-page leads are missing or need confirmation, proactively `@Contributor` in `openlibrary-general` to align.
- When a Work pending redirect still has active Editions attached, always move all Editions out first with `world relink_edition` (or coordinate with `ImportOp`), then notify `SuperLib` to sign off; otherwise `PRECONDITION_FAILED` is triggered.
