# 01 CLI Quickstart

This guide walks you through running a controlled multi-agent experiment from the terminal with `trulab` — cloning Cases, running A/B comparisons (or batches), and inspecting traces and token usage.

> Prefer a visual workflow? Start the local server (`python3 -m trulab.web --session-admin --port 8766`) and open the in-app [Web User Guide](http://localhost:8766/user-guide.html).

---

## 1. Check Your Environment

From the repository root, set up the virtual environment and run the readiness check:

```bash
./setup.sh
source .venv/bin/activate
python3 tools/check_env.py --mode cli --strict
```

- **Offline work** (validation, Case management, offline reports) only needs Python 3.9+ and built-in `sqlite3`.
- **Live runs** also need the local Raft service (`./raftdev start trulab`, port `13051`), an agent runtime (`pi`, `dsh`, or a custom `command`), and sandbox authorization. If anything fails, see [03 Environment & Troubleshooting](03-troubleshooting.md).

---

## 2. Pick & Validate a Scenario

List what is installed in the catalog:

```bash
trulab scenario list
```

Pick a built-in Scenario that fits the collaboration question you want to explore (details in [Scenarios](../scenarios/README.md)):

| Question You Want to Test | Scenario | What to Check Afterwards |
| --- | --- | --- |
| Do concurrent edits clobber each other? | `openlibrary_sampled` | Record revisions, redirect targets, rejected writes |
| Can duplicate tickets trigger a double refund? | `tau_retail_fulfillment` | Order states, audit log, human escalations |
| Did an independent peer actually verify the result? | `science_virtual_lab` | Author vs. verifier identity, formal reviews |
| How do two developers resolve Git merge conflicts? | `cooperbench` | Git sync/merge history, test reports |

Before making edits, validate the package and inspect its expanded Core IR:

```bash
trulab validate scenarios/openlibrary_sampled --resolved
trulab world validate-handler scenarios/openlibrary_sampled
```

---

## 3. Create Baseline & Variant Cases

A good experiment starts with a written **acceptance checklist** — keep it in your own notes, and never leak the expected answer into `config.briefing`.

Clone the Scenario into two independent **Cases** that differ by **just one variable**:

```bash
# Save a clean baseline Case
trulab scenario case clone openlibrary_sampled --out ./work_baseline
trulab scenario case save ./work_baseline --as openlibrary_sampled/baseline

# Clone the baseline to introduce one controlled change
trulab scenario case clone openlibrary_sampled/baseline --out ./work_read_before_move
```

Edit `./work_read_before_move/scenario.json` to change one thing — for instance, add *"Read the latest edition record just before moving it."* to the `LIT` (Librarian) agent's `role`. Then validate and save:

```bash
trulab validate ./work_read_before_move --resolved
trulab scenario case save ./work_read_before_move --as openlibrary_sampled/read_before_move
trulab scenario case list openlibrary_sampled
```

- Pass `--overwrite` to update an existing Case, or clean up with `trulab scenario case delete openlibrary_sampled/<case> --yes`.
- Every Case is self-contained; later edits to the parent Scenario won't silently mutate your saved Cases.
- Editing a `role` string tests a soft prompt change. For hard database locks, file rules, or Python domain guards, see [02 Custom Code & Scenario Extensions](02-custom-code.md).

---

## 4. Launch Experiments

### Non-Interactive Runs (Best for A/B Comparisons)

Run both Cases with the same limits and runtime bindings so the comparison stays fair:

```bash
trulab run OLBaseline01 --scenario openlibrary_sampled/baseline \
  --non-interactive --idle-timeout 30 --duration 600

trulab run OLReadMove01 --scenario openlibrary_sampled/read_before_move \
  --non-interactive --idle-timeout 30 --duration 600
```

Handy flags:

| Flag | What It Does |
| --- | --- |
| `--scenario <ref>` | `<scenario>` or `<scenario>/<case>` (optional when resuming an existing Run) |
| `--non-interactive` | Runs without needing an interactive TTY |
| `--idle-timeout <sec>` | Quiescence window before converging (**off by default in CLI**; `30` matches Web Quick Start) |
| `--duration <sec>` | Hard wall-clock limit in seconds |
| `--timeout <sec>` | Optional per-turn runtime timeout |
| `--agent-runtimes <json>` | Per-agent `pi` / `dsh` / `command` runtime bindings (preserved on resume) |
| `--key-from <Run>/<Agent>` | Reuse an existing local key (`dsh` agents only) |
| `--tasks-file <json>` | Append (or `"mode": "replace"`) external `tasks` and `events` |

> **Heads up**: A Run can **converge** (go quiet) while some tasks are still unfinished. Always inspect the exit reason, task completion, and final world state separately — see [How a Run Ends](../concepts/03-kernel-design.md#how-a-run-ends).

### Interactive Console (Best for Debugging)

Want to step through a Run, send manual messages, or bind local `dsh` keys with `key <agent>`?

```bash
trulab run OLBaseline --scenario openlibrary_sampled/baseline --init-only
trulab chat --run OLBaseline
```

<details>
<summary>Common interactive <code>chat</code> console commands</summary>

| Area | Commands |
| --- | --- |
| Inspect setup | `agents` · `groups` · `channels` · `who` |
| Keys & groups | `key <agent>` · `group <name>` · `join/leave <agent> <group>` |
| Messaging | `use <name-or-id>` · `send <text>` · `log` |
| Tasks | `tasks` · `task schema` · `task create "title" "instruction"` · `task transition <K-ID> <action> <agent>` |
| Scheduler | `auto on` · `auto off` · `run` · `events` · `help` · `quit` |

</details>

### Parallel Batch Runs (`trulab batch`)

To run multiple Cases or repeated trials in one shot, write a manifest (e.g. `plans/batch.json`):

```json
{
  "max_parallel": 2,
  "runs": [
    { "run_id": "OLBase_r1", "scenario": "openlibrary_sampled/baseline", "idle_timeout": 30, "duration": 600 },
    { "run_id": "OLRead_r1", "scenario": "openlibrary_sampled/read_before_move", "idle_timeout": 30, "duration": 600 }
  ]
}
```

Then run:

```bash
trulab batch plans/batch.json
```

`trulab batch` validates every entry up front (applying `--idle-timeout 60` if both `duration` and `idle_timeout` are omitted), streams child logs to `stderr`, and prints a JSON summary array to `stdout`.

---

## 5. Review Artifacts & Clean Up

Every Run saves its output under `runs/<run_id>/`. All inspection commands work offline with zero model calls:

```bash
trulab trace OLBaseline01                    # Merge native harness sessions with controller events
trulab report OLBaseline01                   # Build runs/OLBaseline01/report.md and usage.json
trulab view OLBaseline01 --port 8771         # Open the local Trace viewer
trulab runs list --scenario openlibrary_sampled/baseline
trulab runs show OLBaseline01                # Print summary and refresh HTML artifacts
```

When comparing two Cases, check four things:

1. **Chat (`artifacts/chat.html`)** — Who claimed what, and did handoffs actually land?
2. **Trace (`trulab view` or `artifacts/trace.html`)** — In **Metro map**, look for rejected calls (red minus), fresh reads (open circle), and committed writes (solid circle).
3. **Final World State (`runs/<run_id>/`)** — Check SQLite rows, controlled files, or Git history against your acceptance checklist.
4. **Token Usage (`usage.json`)** — Verify `partial` and coverage (`metered / records`) before comparing totals (see [Token Usage](../reference/usage.md)).

When you're done with a Run:

```bash
trulab delete OLBaseline01 --yes       # Delete the Run, its Raft server, and local state
trulab runs delete OLBaseline01 --yes  # Remove the Run artifact bundle and Web run state
```

---

[Guide Index](README.md) · [Next · 02 Custom Code & Scenario Extensions](02-custom-code.md) · [03 Troubleshooting](03-troubleshooting.md)
