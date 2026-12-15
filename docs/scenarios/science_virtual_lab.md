# science_virtual_lab: Scientific Research

An offline virtual research lab built around a chemical screening dataset and structured peer review, testing hypothesis approval, compute-slot reservations, independent peer verification, and formal critique.

![Scientific Research Scenario Diagram](../assets/scenario-science-virtual-lab.svg)

## Data & Architecture Source

- **Data source**: Uses the DKPES small-molecule signal-inhibition dataset (ScienceAgentBench ICLR 2025 instances `#5`–`#8`; Raschka et al. 2018, Apache-2.0). `scripts/sample_science_virtual_lab.py` (`seed=42`) performs quartile-stratified splitting across the 56 compounds into 44 public training rows and 12 held-out test rows (target column hidden).
- **Architecture source**: Projects *The Virtual Lab* collaboration pattern (full-team meeting → scoped computational experiments → independent scientific critique) into a guarded, auditable world with explicit compute quotas.
- **Provenance report**: `scenarios/science_virtual_lab/reports/sampling_report.{md,json}` (experimenter-only).

## Agent Setup

Five research roles across four groups:

| Agent | Group | Responsibilities |
| --- | --- | --- |
| `PI` | `pi` | Chairs `#team-meeting`, approves hypotheses (`approve_hypothesis` / `start_experiments`), manages compute, and concludes studies (`conclude`) |
| `Critic` | `critic` | Independent scientific reviewer; audits thresholds, cross-validation rigor, and reproducibility via `submit_review` |
| `DomainScientist` | `scientists` | Cheminformatics & SAR specialist; drafts testable hypotheses (`propose_hypothesis`) and interprets mechanisms |
| `DataAnalyst` | `experimentalists` | Runs EDA, feature-selection, and statistical scripts inside an isolated sandbox and uploads outputs to `submissions/` |
| `CompEngineer` | `experimentalists` | Runs modeling/inference scripts and downloads colleague submissions to independently reproduce and verify experiments |

**Collaboration Channels (3)**: `#team-meeting` (`*`, `all`), `#lab-bench` (`scientists` + `experimentalists`, `all`), and `#review-desk` (`pi` + `critic` + `scientists`, `mention_only`). Each study opens a dedicated Task Channel on entering `active`.

## Task Setup

- **Guarded 5-state machine**:

```text
open --open_meeting--> team_meeting
     --start_experiments (has_approved_hypothesis)--> experimenting
     --submit_critique   (has_verified_experiment)--> critique_review
     --conclude          (has_approved_review)------> concluded
```

Supports reruns (`critique_review --request_rerun--> experimenting`) and escalation back to full-team discussion (`escalate_meeting`).

- **Study schedule (4 studies)**:

| Study | Arrival | Upstream Instance | Research Objective |
| --- | :---: | :---: | --- |
| `STUDY-01` | `T+0s` | `#6` | Analyze `Signal-inhibition` distribution vs. 3D shape similarity and justify a binarization threshold |
| `STUDY-02` | `T+0s` | `#7` | Compare functional-group enrichment between high- and low-activity molecules and propose SAR hypotheses |
| `STUDY-03` | `T+60s` | `#8` | Run logistic-regression backward feature selection; report feature counts and CV accuracy |
| `STUDY-04` | `T+120s` | `#5` | Train random-forest classifiers, run feature ablations, and produce held-out `dkpes_test_pred.csv` |

## World Setup

- **L1 Structured Database (read-only)**: Electronic lab notebook and quota ledger with `studies`, `hypotheses`, `compute_pools` (`CPU_ANALYTICS` / `MODEL_COMPUTE`), `compute_reservations`, `experiments`, `reviews` (all with `rev` optimistic locking), and append-only `lab_audit_log`.
- **L1 Read-Only Workspace**: `world.workspaces.dkpes` (`mode: "readonly"`), mounted at `workspaces_ro/dkpes/` containing `dkpes_train.csv`, `dkpes_test.csv`, and `dkpes_mmff_rocs.txt`.
- **L1 Controlled Files**: `lab_guidelines` (PI-writable), `lab_changelog` (all-append), per-agent `private/<Agent>/` notes, and three collections: `submissions` (`submissions/`, `.py`/`.csv`/`.md`/`.txt`/`.json`/`.png`, uploaded by `experimentalists`, readable by all), `study_reports` (`reports/`), and `review_notes` (`reviews/`).
- **L2 `WorldHandler`**: Exposes 8 domain actions (`propose_hypothesis`, `approve_hypothesis`, `update_hypothesis_status`, `reserve_compute`, `release_compute`, `log_experiment`, `verify_experiment`, `submit_review`); 3 `@guard` predicates directly gate task transitions; 6 `@invariant` checks enforce compute-slot conservation, valid reservations, valid hypothesis references, independent verification (`verified_by != author`), valid review verdicts, and positive revisions.

---

[Back to Scenarios](README.md) · [04 Scenario Protocol](../concepts/04-scenario-protocol.md) · [Scenario Contract](../reference/scenario-contract.md)
