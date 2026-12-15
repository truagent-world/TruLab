# CLI Quickstart: Running Your First Controlled Experiment

This guide walks through designing, executing, and reviewing a multi-agent controlled experiment with the **`trulab` CLI**. The CLI workflow is ideal for version-controlled Cases, per-role runtime bindings, and repeatable batch runs.

> **Prefer the visual editor?** Start the local web server and open the built-in [Web User Guide](http://localhost:8766/user-guide.html). Have only 5 minutes? Start with the [Open Library Walkthrough](openlibrary-walkthrough.md).

---

## Step 1: Check Your Environment

From the repository root, install and activate the virtual environment, then run the strict CLI readiness check (exits with status `1` if any live-run prerequisite is missing):

```bash
./setup.sh
source .venv/bin/activate
python3 tools/check_env.py --mode cli --strict
```

- **Offline tasks** (scenario validation, Case management, offline reports, and `tools/replay_library.py`) require only Python 3.9+ and built-in `sqlite3`.
- **Live runs** additionally require the local Raft collaboration service (`./raftdev start trulab`, port `13051`), at least one [Agent Runtime](../reference/agent-runtime.md) (`pi`, `dsh`, or a custom `command`), and sandbox authorization. See [Environment & Troubleshooting](troubleshooting.md) for any failed check.

---

## Step 2: Inspect & Validate Scenarios

List all available Scenarios and saved Cases:

```bash
trulab scenario list
```

Pick a built-in Scenario that matches the collaboration question you want to test (full details in [Scenarios](../scenarios/README.md)):

| Collaboration Question | Scenario Ref | Primary Evidence to Check |
| --- | --- | --- |
| Do concurrent edits overwrite each other? | `openlibrary_sampled` ([docs](../scenarios/openlibrary_sampled.md)) | Record revisions, redirect targets, unauthorized writes |
| Can duplicate complaints trigger a second refund? | `tau_retail_fulfillment` ([docs](../scenarios/tau_retail_fulfillment.md)) | Order state, audit log, human escalations |
| Was the deliverable verified by an independent peer? | `science_virtual_lab` ([docs](../scenarios/science_virtual_lab.md)) | Author vs. verifier identity, formal review, submissions |
| How do two developers resolve Git merge conflicts? | `cooperbench` ([docs](../scenarios/cooperbench.md)) | Git sync/merge history, test reports, patches |

Before editing or running, inspect the deterministically expanded Core IR and validate any L2 domain handler (`world/handler.py`):

```bash
trulab validate scenarios/openlibrary_sampled --resolved
trulab world validate-handler scenarios/openlibrary_sampled
```

> **Quick terms**: A **Scenario** is a reusable base package; a **Case** is an independent variant stored under `scenarios/<scenario>/cases/<case>/` (referenced as `<scenario>/<case>`); a **Run** is one execution stored under `runs/<run_id>/`.

---

## Step 3: Derive Baseline & Variant Cases

Before changing any setting, write down your **acceptance checklist**. For `openlibrary_sampled`, a correct outcome must satisfy three conditions simultaneously:

1. Following the old work URL reaches the canonical work page (`OL20652399W`).
2. Edition `OL40459144M` has its publication year corrected to `2020`, and that edit survives the move.
3. The second `2098` record (`OL39279258M`), which lacks reliable evidence, stays unchanged and flagged for human verification.

> Keep acceptance criteria on your reviewer checklist — never leak the expected answer into `config.briefing`.

Use `trulab scenario case` to create two Cases that differ by **a single variable**:

```bash
# 1. Clone the parent scenario and save a clean baseline Case
trulab scenario case clone openlibrary_sampled --out ./work_baseline
trulab scenario case save ./work_baseline --as openlibrary_sampled/baseline

# 2. Clone the baseline to introduce one controlled change
trulab scenario case clone openlibrary_sampled/baseline --out ./work_read_before_move
```

Edit `./work_read_before_move/scenario.json` to change just one condition — for example, append *"Read the latest edition record just before moving it."* to the `LIT` (Librarian) agent's `role`. Validate and save:

```bash
trulab validate ./work_read_before_move --resolved
trulab scenario case save ./work_read_before_move --as openlibrary_sampled/read_before_move
trulab scenario case list openlibrary_sampled
```

- Pass `--overwrite` to update an existing Case name; delete unneeded Cases with `trulab scenario case delete openlibrary_sampled/<case> --yes`.
- Each Case is a self-contained copy; later edits to the parent Scenario do not propagate automatically.
- Updating a `role` string tests a soft prompt instruction. To enforce hard database locks, file policies, or L2 domain guards, see [Custom Code & Scenario Extensions](custom-code.md).

---

## Step 4: Run Experiments

The CLI supports interactive debugging, non-interactive convergence runs, and parallel batching.

### 1. Interactive Initialization & Console

Useful for first-time exploration, manual messages, or binding local `dsh` keys with `key <agent>`:

```bash
trulab run OLBaseline --scenario openlibrary_sampled/baseline --init-only
trulab chat --run OLBaseline
```

Common interactive `chat` console commands:

| Purpose | Commands |
| --- | --- |
| Inspect organization | `agents` · `groups` · `channels` · `who` |
| Bind keys & manage membership | `key <agent>` · `group <name>` · `join/leave <agent> <group>` |
| Channels & messaging | `use <name-or-id>` · `send <text>` · `log` |
| Tasks & transitions | `tasks` · `task schema` · `task create "title" "instruction"` · `task transition <K-ID> <action> <agent>` |
| Scheduler & exit | `auto on` · `auto off` · `run` · `events` · `help` · `quit` |

### 2. Non-Interactive Controlled Runs (Recommended)

For fair A/B comparisons, run both Cases non-interactively with identical time limits, quiescence windows, and runtime bindings (see [CLI Per-Role Bindings](../reference/agent-runtime.md#cli-per-role-bindings)):

```bash
# Baseline Case
trulab run OLBaseline01 --scenario openlibrary_sampled/baseline \
  --non-interactive --idle-timeout 30 --duration 600 \
  --agent-runtimes ./runtimes.json

# Variant Case (identical runtime, schedule, and limits)
trulab run OLReadMove01 --scenario openlibrary_sampled/read_before_move \
  --non-interactive --idle-timeout 30 --duration 600 \
  --agent-runtimes ./runtimes.json
```

Key flags:

| Flag | Description |
| --- | --- |
| `--scenario <ref>` | `<scenario>` or `<scenario>/<case>` (optional when resuming an existing Run ID) |
| `--non-interactive` | Run the watch/poll loop without requiring a TTY |
| `--idle-timeout <sec>` | Quiescence window in seconds (**disabled by default in CLI**; `30` matches Quick Start) |
| `--duration <sec>` | Hard wall-clock time limit in seconds |
| `--timeout <sec>` | Per-turn harness timeout in seconds (omit for no per-turn limit) |
| `--agent-runtimes <json>` | Per-agent `dsh` / `pi` / `command` runtime binding file (preserved on resume) |
| `--key-from <Run>/<Agent>` | Reuse a local key from an existing Run (`dsh` agents only) |
| `--tasks-file <json>` | Append (or `"mode": "replace"`) external `tasks` and `events` JSON |

> **Convergence vs. completion**: A Run converges naturally once the quiescence window elapses with no active agents, ready work, pending retries, or `blocking: true` events. Always check exit reason, task completion (`Completed` / `Incomplete`), and world state separately (see [How a Run Ends](../concepts/03-kernel-design.md#how-a-run-ends)).

### 3. Parallel Batch Runs (`trulab batch`)

To run multiple Cases or repeated trials at once, define a batch manifest (e.g., `plans/batch.json`):

```json
{
  "max_parallel": 2,
  "runs": [
    {
      "run_id": "OLBase_r1",
      "scenario": "openlibrary_sampled/baseline",
      "idle_timeout": 30,
      "duration": 600
    },
    {
      "run_id": "OLRead_r1",
      "scenario": "openlibrary_sampled/read_before_move",
      "idle_timeout": 30,
      "duration": 600
    }
  ]
}
```

Launch the batch:

```bash
trulab batch plans/batch.json
```

- Each item supports `run_id`, `scenario`, and optional `tasks_file` (resolved relative to the manifest directory), `duration`, `idle_timeout`, and `key_from`. If both `duration` and `idle_timeout` are omitted, `--idle-timeout 60` is applied automatically.
- `trulab batch` validates all entries and fingerprints before starting any subprocess. Child logs stream to `stderr`; `stdout` emits a single machine-readable JSON array containing each Run's status, path, and `usage` snapshot.

---

## Step 5: Export Traces, Review Artifacts & Clean Up

Every Run writes its artifacts under `runs/<run_id>/`. All post-run inspection commands run offline without calling any model:

```bash
trulab trace OLBaseline01                    # Merge native harness sessions with controller events
trulab report OLBaseline01                   # Generate runs/OLBaseline01/report.md and usage.json
trulab view OLBaseline01 --port 8771         # Open local Trace viewer (Metro map & Detailed timeline)
trulab runs list --scenario openlibrary_sampled/baseline
trulab runs show OLBaseline01                # Print summary, refresh HTML views, and list artifacts
```

Verify controlled experiments across four dimensions:

1. **Chat (`artifacts/chat.html`)**: Check task ownership and handoff messages across Task and Collaboration Channels.
2. **Trace (`trulab view` or `artifacts/trace.html`)**: In **Metro map**, inspect rejected calls (red minus), fresh reads (open circle), and committed writes (solid circle) to compare conflicts and retries.
3. **Final World State (`runs/<run_id>/`)**: Check the final SQLite records, controlled files, or Git workspace against every item on your acceptance checklist.
4. **Token Usage (`runs/<run_id>/usage.json`)**: Verify `partial` and coverage (`metered / records`) first, then compare totals by `by_agent`, `by_model`, and `by_task` (see [Token Usage Specification](../reference/usage.md)).

Clean up old Runs:

```bash
trulab delete OLBaseline01 --yes       # Permanently delete Run, its Raft server, and local data
trulab runs delete OLBaseline01 --yes  # Delete the Run artifact bundle and Web run state
```

---

## Appendix: One-Page Experiment Log Template

| Field | What to Record |
| --- | --- |
| **Question** | Who might get what wrong, and under what conditions? |
| **Setup** | Parent Scenario, Case refs, single changed variable, constants held fixed |
| **Execution** | Run IDs, Agent Runtime & model bindings, duration/idle limits, whether timed events fired |
| **Acceptance** | Pass / Fail / Insufficient evidence per criterion, with trace or file citations |
| **Token Usage** | `total_tokens`, `partial`, `metered / records`, key agent/task breakdowns |
| **Postmortem** | First unexpected action, conflict/retry counts, recovery behavior, final impact |
| **Next Iteration** | Single next variable to test, and what result would refute the current hypothesis |

---

## Next Steps

- Need non-form L1 rules or an L2 `WorldHandler`? Read [Custom Code & Scenario Extensions](custom-code.md).
- Hit a Raft, runtime, sandbox, or convergence issue? Check [Environment & Troubleshooting](troubleshooting.md).
- Want a guided narrative of concurrent catalog edits? Read [Open Library Walkthrough](openlibrary-walkthrough.md).
- Need full schema syntax or custom runtime contracts? Browse [Reference](../reference/README.md).
