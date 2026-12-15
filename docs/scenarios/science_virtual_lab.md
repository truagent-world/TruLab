# science_virtual_lab: Scientific Research

An offline virtual lab built on a real chemical-screening dataset (DKPES) where five research roles hold team meetings, reserve shared compute slots, run analyses, verify each other's findings independently, and pass formal critique before concluding a study.

![Scientific Research Scenario Diagram](../assets/scenario-science-virtual-lab.svg)

## Provenance

- **Data**: DKPES small-molecule signal-inhibition dataset (ScienceAgentBench ICLR 2025 `#5`–`#8`; Raschka et al. 2018, Apache-2.0). `scripts/sample_science_virtual_lab.py` (`seed=42`) splits the 56 compounds into 44 public training rows and 12 held-out test rows (target column hidden).
- **Workflow**: Adapts *The Virtual Lab* pattern (team meeting → scoped experiments → independent scientific critique) into a guarded world with explicit compute quotas.
- **Sampling report**: `scenarios/science_virtual_lab/reports/sampling_report.{md,json}` (experimenter-only).

## Agents

Five research roles across four groups:

| Agent | Group | Role |
| --- | --- | --- |
| `PI` | `pi` | Chairs `#team-meeting`, approves hypotheses (`approve_hypothesis` / `start_experiments`), manages compute, concludes studies |
| `Critic` | `critic` | Independent reviewer; audits thresholds, cross-validation rigor, and reproducibility via `submit_review` |
| `DomainScientist` | `scientists` | Cheminformatics & SAR specialist; drafts testable hypotheses (`propose_hypothesis`) and interprets mechanisms |
| `DataAnalyst` | `experimentalists` | Runs EDA, feature-selection, and stats scripts in sandbox; uploads outputs to `submissions/` |
| `CompEngineer` | `experimentalists` | Runs modeling/inference scripts and downloads peer submissions to independently reproduce results |

**Collaboration Channels (3)**: `#team-meeting` (`*`, `all`), `#lab-bench` (`scientists` + `experimentalists`, `all`), and `#review-desk` (`pi` + `critic` + `scientists`, `mention_only`). Each study also opens a dedicated Task Channel.

## Tasks & Schedule

- **Guarded 5-state machine** (with `request_rerun` and `escalate_meeting` loops):

```text
open --open_meeting--> team_meeting
     --start_experiments (has_approved_hypothesis)--> experimenting
     --submit_critique   (has_verified_experiment)--> critique_review
     --conclude          (has_approved_review)------> concluded
```

| Study | Arrival | Upstream | Research Goal |
| :---: | :---: | :---: | --- |
| `STUDY-01` | `T+0s` | `#6` | Analyze `Signal-inhibition` vs. 3D shape similarity and justify a binarization threshold |
| `STUDY-02` | `T+0s` | `#7` | Compare functional-group enrichment between high- and low-activity molecules; propose SAR hypotheses |
| `STUDY-03` | `T+60s` | `#8` | Run logistic-regression backward feature selection; report feature counts and CV accuracy |
| `STUDY-04` | `T+120s` | `#5` | Train random-forest classifiers, run ablations, and produce held-out `dkpes_test_pred.csv` |

## World

- **Database (L1 read-only)**: Electronic lab notebook & quota ledger (`studies`, `hypotheses`, `compute_pools`, `compute_reservations`, `experiments`, `reviews` with `rev` locking, plus append-only `lab_audit_log`).
- **Workspace (L1 `readonly`)**: `world.workspaces.dkpes` mounted at `workspaces_ro/dkpes/` (`dkpes_train.csv`, `dkpes_test.csv`, `dkpes_mmff_rocs.txt`).
- **Files (L1)**: `lab_guidelines` (PI-writable), `lab_changelog` (all-append), per-agent `private/<Agent>/` notes, plus collections `submissions/` (`.py`/`.csv`/`.md`/`.txt`/`.json`/`.png`), `reports/`, and `reviews/`.
- **Handler (L2)**: 8 domain actions (`propose_hypothesis`, `approve_hypothesis`, `update_hypothesis_status`, `reserve_compute`, `release_compute`, `log_experiment`, `verify_experiment`, `submit_review`), 3 `@guard` predicates gating transitions, and 6 `@invariant` checks (including compute-slot conservation and `verified_by != author`).

---

[Scenarios Index](README.md) · [04 Scenario Protocol](../concepts/04-scenario-protocol.md) · [Scenario Contract](../reference/scenario-contract.md)
