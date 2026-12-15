# Virtual Lab Guidelines

This lab conducts offline computational research on real DKPES chemical screening data. The read-only dataset is mounted at `workspaces_ro/dkpes/`. Reproducible scripts, charts, and `dkpes_test_pred.csv` are submitted from the private sandbox to the `submissions` file collection via `world file.upload`; peers retrieve them with `world file.list` / `world file.read` / `world file.download`. Controlled collaboration records use the two-layer world:

## L1 tables

- `db.query` reads studies and compute pools, e.g. `{"table": "studies", "order_by": [{"column": "id", "dir": "asc"}]}` and `{"table": "compute_pools"}`.
- `db.get` reads a single compute pool, e.g. `{"table": "compute_pools", "key": {"id": "MODEL_COMPUTE"}}`. Record `rev` before writing.

## L1 files

- `file.read` `{"file_id": "lab_guidelines"}` reads these guidelines.
- `file.create` creates a research report in the `study_reports` collection (`file_id` such as `reports/<name>`).
- `file.create` creates a written review in the `review_notes` collection (`file_id` such as `reviews/<name>`), authored by Critic / PI.
- `file.append` can append lab notes to `lab_changelog`, and Critic / PI may also append review comments to research reports. The server stamps the actor when `auto_stamp_actor` is enabled.
- Read private notes via `file.read` at `private/<Agent>/...`.

## L2 domain actions

1. `propose_hypothesis` registers a hypothesis, `approve_hypothesis` is approved by PI, and `update_hypothesis_status` records SUPPORTED / REFUTED / REVISED.
2. Before an experiment, `reserve_compute` reserves slots from `CPU_ANALYTICS` (6 slots) or `MODEL_COMPUTE` (4 slots); after completion, the reservation owner or PI calls `release_compute`.
3. After a local script finishes in the sandbox cwd, submit it to `submissions` with `world file.upload`, then `log_experiment` registers the file_id and metrics; a non-author peer calls `file.download` and then `verify_experiment`.
4. Critic calls `submit_review` (`APPROVED` / `REVISION_REQUESTED` / `ESCALATE_MEETING`). When approved and pointing to an existing research report, that report is registered as the review subject.

Slot conservation, independent verification (`verified_by != author`), and status enumerations are checked by the handler's `@invariant` guards before every write transaction commits.
