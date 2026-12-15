# Environment & Troubleshooting

This guide covers built-in environment diagnostics and solutions for the most common CLI and Web UI errors. Start by running the readiness checker to pinpoint missing prerequisites.

---

## 1. Run Built-In Diagnostics First

From the repository root:

```bash
./setup.sh --check                             # Inspect readiness without modifying .venv
python3 tools/check_env.py --mode cli --strict # Strict check for CLI live runs (skips Node)
python3 tools/check_env.py --mode web --strict # Strict check for Web + live runs
python3 tools/check_env.py --json              # Machine-readable JSON output
```

### Offline Operations vs. Live Run Requirements

| Workflow | Required Prerequisites | Notes |
| --- | --- | --- |
| Validation, Scenario/Case catalog management, offline reports, `tools/replay_library.py` | Python `>= 3.9`, built-in `sqlite3`, importable `trulab` | Does not need Raft, admin grant, or API keys; ignore live-run reminders |
| Live multi-agent experiments (CLI or Web) | Core prerequisites + **local Raft service** + **at least one Agent Runtime** + **sandbox authorization** | Web temporary admin session (`--session-admin`) requires Python `>= 3.11` |

---

## 2. Common Issues & Fixes

### 1. Local Admin Grant Expired or Sandbox Helper Not Ready

- **Symptom**: Quick Start's **Environment** button turns red citing the sandbox helper or local admin grant, or `check_env.py` reports that the isolation helper is missing.
- **Fix**:
  1. If you started the server with `--session-admin`, return to that terminal and press **Return (Enter)** to renew access (enter your Mac password if prompted). Once **Sandbox ready** appears, click **Environment** again in the browser.
  2. If you closed the terminal, start a fresh temporary admin session with Python 3.11+ (your password is never written to disk):
     ```bash
     python3 -m trulab.web --session-admin --port 8766
     ```
  3. If you previously used legacy `--setup` and still have `state/admin-password`, tighten its permissions if prompted:
     ```bash
     chmod 600 state/admin-password
     ```

### 2. Raft Config Missing, Service Offline, or Login Failed

- **Symptom**: `check_env.py` reports `127.0.0.1:13051` unreachable or `~/code/raft-source/.dev-env-trulab.json` missing/unparseable.
- **Fix**:
  1. If Raft relies on local containers, start your container runtime first (e.g., `colima start`).
  2. In `~/code/raft-source`, start or inspect the default `trulab` instance:
     ```bash
     cd ~/code/raft-source
     ./raftdev start trulab
     ./raftdev ports trulab
     ```
  3. Confirm Raft is listening on port **`13051`** and `.dev-env-trulab.json` exists in that folder. Run `pnpm install` first if this is a fresh setup or dependencies changed.

### 3. Agent Runtime (Pi / dsh / Custom Command) Unavailable

- **Symptom**: `check_env.py` reports neither `dsh` nor `pi` found, or agent turns fail immediately on startup.
- **Fix**:
  - **Pi**:
    1. Install the pinned package version: `npm install -g @earendil-works/pi-coding-agent@1.8.0`.
    2. Check `pi --version` and `node --version` (Node `>= 22.19` is required) in the terminal launching TruLab.
    3. Ensure isolated sandbox OS accounts can traverse and execute both `node` and `pi`.
  - **dsh**:
    1. Check `dsh --version` and `zstd --version` (`brew install zstd` on macOS; `sudo apt install zstd` on Debian/Ubuntu).
  - **Custom `command`**:
    1. Verify `--agent-runtimes` uses **absolute paths** readable and executable by sandbox accounts (see [CLI Per-Role Bindings](../reference/agent-runtime.md#cli-per-role-bindings)).
  - After installing missing tools, **restart the web server or shell** and check again.

### 4. Web Port Already in Use

- **Symptom**: `python3 -m trulab.web` fails with `Address already in use`.
- **Fix**: Bind a free port:
  ```bash
  python3 -m trulab.web --session-admin --port 8790
  # Or for preview-only mode: ./setup.sh --web 8790
  ```

### 5. Custom Scenario Returns `CUSTOM_HANDLER_DISABLED`

- **Symptom**: Starting a scenario containing a custom `world/handler.py` from Quick Start returns `CUSTOM_HANDLER_DISABLED`.
- **Fix**: The web server disables untrusted package Python by default. For a trusted scenario, either restart with `--allow-custom-handler`:
  ```bash
  python3 -m trulab.web --session-admin --port 8766 --allow-custom-handler
  ```
  or export the ZIP package and validate/run it via the CLI (see [Custom Code & Scenario Extensions](custom-code.md)).

### 6. A Scheduled Task Never Arrived or the Run Converged Early

- **Symptom**: The Run finishes quickly before expected delayed tickets or Wave 2 events ever appear.
- **Fix**:
  1. **Check arrival schedule vs. time limit**: Open Library delivers the duplicate book report at `90s`, the `2098` year investigation at `135s`, and Wave 2 at `180s`. Make sure `--duration` (or the Web time limit) leaves enough room for delivery and agent execution.
  2. **Check `blocking: true` and idle window**: Future events default to `blocking: false`, allowing early convergence during quiet gaps. Set `"blocking": true` on events that must fire before exit, or raise/omit `--idle-timeout` while debugging in the CLI (see [How a Run Ends](../concepts/03-kernel-design.md#how-a-run-ends)).

### 7. Missing Saved Run, 409 Delete Failure, or Fingerprint Mismatch on Resume

- **Cannot find a saved Run**:
  - **CLI**: Run `trulab runs list` (or `trulab runs list --scenario <ref>`). Every Run lives under `runs/<run_id>/`.
  - **Web**: Switch **Run History** to **All Runs** (newest first) and click the refresh button. Note that a parent Scenario and a child Case have distinct refs, so **Current** shows only the active ref.
- **Delete returns 409**: The Run's background worker is still active. Stop the Run before calling `trulab delete <run_id> --yes` or `trulab runs delete <run_id> --yes`.
- **Resume fails with fingerprint mismatch**: An existing Run locks its initial Scenario and `--tasks-file` fingerprint. After editing a scenario or tasks file, launch with a new `<run_id>`.

### 8. Save Returns `409` or a Duplicate-Content Warning

- **`409` Name conflict**: A Scenario or Case with that name already exists. Choose a new name, or pass `--overwrite` in the CLI (`trulab scenario save --overwrite` preserves existing `cases/`).
- **`DUPLICATE_SCENARIO_CONTENT` / `DUPLICATE_PARENT_CONTENT`**: Informational warning that effective content matches an existing Scenario or parent. Warnings never block saving — safe to ignore when saving an intentional clean baseline.

### 9. Token Usage Shows `Partial data`, Dashes, or `missing_attempts > 0`

- **Symptom**: `usage.json` sets `partial: true`, token fields are `null` (`—` in UI), or **Coverage** (`metered / records`) is below 100%.
- **Fix**:
  1. For historical `dsh` Runs where native session counts were not yet merged, run `trulab trace <run_id>` before `trulab report <run_id>`.
  2. Check whether any turns failed or timed out before emitting output (`missing_attempts`) or ended with an incomplete stream (`harness.stream_ended` with `complete != true`).
  3. For custom `command` runtimes, ensure each `usage` JSONL event emits per-request deltas, is not all-zero, and has matching `totalTokens` (see [Token Usage Specification](../reference/usage.md)).

---

[CLI Quickstart](quickstart.md) · [Custom Code & Scenario Extensions](custom-code.md) · [Agent Runtime Integration](../reference/agent-runtime.md) · [Back to Guide Index](README.md)
