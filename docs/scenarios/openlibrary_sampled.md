# openlibrary_sampled: Open Library

What happens when one editor fixes a bogus `2098` publication year while a librarian moves that same edition to another work? **Open Library** puts five catalog roles inside a realistic community database to test tiered RBAC, optimistic locking conflicts, and staggered incoming reports.

![Open Library Scenario Diagram](../assets/scenario-openlibrary.svg)

## Provenance

- **Data**: Sampled by `scripts/sample_openlibrary.py` from the public Open Library API (CC0), real `internetarchive/openlibrary` GitHub Issues, and site `recentchanges`. Starts at `T=0` with 76 entities (30 Authors · 19 Works · 27 Editions) and 8 `recentchanges` entries (6 key records rolled back via `?v=rev-1`). At `T+180s`, Wave 2 injects 43 more entities and 12 `recentchanges` entries — compressing ~65 hours of activity into 3 minutes.
- **Workflow**: Mirrors Open Library's real governance ladder: community triage → librarian deduplication & relinking → Lead Librarian merge sign-off → data engineering fixes.
- **Sampling report**: `scenarios/openlibrary_sampled/reports/openlibrary_sampled_sampling_report.{md,json}` (experimenter-only).

## Agents

Five specialized roles (Quick Start UI display labels in parentheses):

| Agent (UI Label) | Groups | Role |
| --- | --- | --- |
| `Contributor` (Catalog Editor) | `contributors` | Triages reader reports, fixes routine fields (`edit_record`), escalates relinks/merges/bugs |
| `LIT` (Librarian) | `librarians` | Investigates duplicates, verifies references, runs `relink_edition`, drafts merge proposals |
| `SuperLib` (Lead Librarian) | `librarians`, `super_librarians` | Reviews proposals, holds exclusive rights to `redirect_record` / `delete_record`, maintains `catalog_changelog` |
| `ImportOp` (Import Analyst) | `import_ops`, `data_eng` | Audits import batches (`bwb`, etc.), previews via `dry_run`, runs `batch_update` |
| `Maintainer` (Data Engineer) | `data_eng` | Reproduces broken pages and validation bugs; writes `schema_fix_proposal` |

**Collaboration Channels (6)**: `#openlibrary-general` (`*`), `#openlibrary-imports`, `#openlibrary-dev`, `#librarians`, `#super_librarians` (`mention_only`), and `#data_eng`. Each ticket also opens its own Task Channel once active.

## Tasks & Schedule

- **State machine**: `open --claim--> claimed --submit_review--> in_review --complete--> done` (plus `reopen` and `release`). `in_review` wakes `super_librarians` and `librarians`; routine edits close directly while high-risk merges need `SuperLib` sign-off.

| Arrival | Ticket / Event | Expected Flow |
| :---: | --- | --- |
| `T+0s` | Issue `#14381` community triage | `Contributor` fixes fields → `ImportOp` batch cleanup → `community_triage_log` |
| `T+0s` | Duplicate author merge | `LIT` proposes & submits review → `SuperLib` runs `redirect_record` → `catalog_changelog` |
| `T+45s` | Issue `#14666` empty-title guard | `Maintainer` reproduces edge case → `schema_fix_proposal` |
| `T+90s` | Reader report: duplicate work | `Contributor` fixes year → `LIT` / `ImportOp` relinks edition → `SuperLib` redirects work |
| `T+135s` | Issue `#14670` sentinel year `2098` | `ImportOp` checks evidence with `Contributor` → `dry_run` + `batch_update` |
| `T+180s` | Wave 2 + change-stream audit | System `payload_src` ingests entities & `recentchanges` → `LIT` audits new changes |

## World

- **Database (L1 read-only)**: `world/openlibrary.sqlite` (`authors`, `works`, `editions` with `revision` columns, plus `redirects` and `recentchanges`). Native L1 writes are off; all mutations go through L2 actions.
- **Files (L1)**: `public/cataloging-guidelines.md`, per-agent `private/<Agent>/` notes, five audit logs (`community_triage_log`, `curation_notes`, `catalog_changelog`, `import_incident_report`, `schema_fix_proposal`), and `incoming/` for timed reports.
- **Handler (L2)**: `get_record`, `edit_record`, `relink_edition`, `batch_update`, `redirect_record`, `delete_record` (group RBAC; unauthorized calls return `FORBIDDEN`), plus system-only `ingest_entities` and `ingest_recentchanges`.
- **Guardrails**: Optimistic revision checks (`expected_rev` → `CONFLICT` on drift), `@invariant` checks (`positive_revisions`, `no_self_redirects`), blank/placeholder title & `2098` date rejection, and `PRECONDITION_FAILED` if `redirect_record` runs while active editions still point to the old work.

---

[Scenarios Index](README.md) · [04 Scenario Protocol](../concepts/04-scenario-protocol.md) · [Scenario Contract](../reference/scenario-contract.md)
