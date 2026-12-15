# 03 Environment & Troubleshooting

Hit a snag setting up TruLab or running an experiment? Start with the built-in readiness checker — it usually points straight to the missing piece.

---

## 1. Run Diagnostics First

From the repository root:

```bash
./setup.sh --check                             # Inspect readiness without touching .venv
python3 tools/check_env.py --mode cli --strict # Strict check for CLI live runs
python3 tools/check_env.py --mode web --strict # Strict check for Web + live runs
python3 tools/check_env.py --json              # Machine-readable JSON output
```

| Workflow | What You Need | Notes |
| --- | --- | --- |
| Offline validation, Case management, offline reports | Python `>= 3.9`, built-in `sqlite3`, importable `trulab` | No Raft, admin grant, or API keys needed |
| Live multi-agent runs (CLI or Web) | Above + **local Raft** + **an Agent Runtime** + **sandbox auth** | `--session-admin` requires Python `>= 3.11` |

---

## 2. Common Issues & Quick Fixes

### 1. Admin Grant Expired or Sandbox Helper Not Ready

- **Symptom**: Quick Start's **Environment** indicator turns red, or `check_env.py` reports the isolation helper is missing.
- **Fix**:
  1. If `trulab.web --session-admin` is still open, switch to that terminal and press **Enter** to renew the grant (re-enter your password if asked), then re-click **Environment**.
  2. If that terminal was closed, start a new session with Python 3.11+ (passwords are never saved to disk):
     ```bash
     python3 -m trulab.web --session-admin --port 8766
     ```
  3. Still have a legacy `state/admin-password` file? Lock down its permissions: `chmod 600 state/admin-password`.

### 2. Raft Offline or Config Missing

- **Symptom**: `127.0.0.1:13051` is unreachable, or `~/code/raft-source/.dev-env-trulab.json` is missing/unreadable.
- **Fix**:
  1. Start your local container runtime first if Raft uses one (for example, `colima start`).
  2. Start the default `trulab` instance from `~/code/raft-source` (run `pnpm install` first on a fresh checkout):
     ```bash
     cd ~/code/raft-source
     ./raftdev start trulab
     ./raftdev ports trulab
     ```
  3. Confirm Raft is listening on port **`13051`** and `.dev-env-trulab.json` was generated.

### 3. Agent Runtime (`pi` / `dsh` / `command`) Not Found

- **Symptom**: `check_env.py` finds neither `pi` nor `dsh`, or turns fail immediately on startup.
- **Fix**:
  - **Pi**: Install the pinned version (`npm install -g @earendil-works/pi-coding-agent@1.8.0`), verify Node `>= 22.19` and `pi --version`, and make sure sandbox OS accounts can execute both binaries.
  - **dsh**: Verify `dsh --version` and `zstd --version` (`brew install zstd` on macOS; `sudo apt install zstd` on Debian/Ubuntu).
  - **Custom `command`**: Use **absolute paths** inside your `--agent-runtimes` JSON that sandbox accounts can read and execute.
  - Restart the web server or shell after installing new tools.

### 4. Web Port Already in Use

- **Symptom**: `python3 -m trulab.web` exits with `Address already in use`.
- **Fix**: Pick another port:
  ```bash
  python3 -m trulab.web --session-admin --port 8790
  # Or preview-only: ./setup.sh --web 8790
  ```

### 5. `CUSTOM_HANDLER_DISABLED` in Web Mode

- **Symptom**: Launching a custom scenario with `world/handler.py` fails in Quick Start.
- **Fix**: Custom package Python is off by default in Web mode. Once you trust the code, restart with `--allow-custom-handler` or export the ZIP and run it via the CLI (see [02 Custom Code & Scenario Extensions](02-custom-code.md)).

### 6. Scheduled Tasks Never Arrived or Run Converged Too Early

- **Symptom**: The Run ends quickly before delayed tickets or Wave 2 events fire.
- **Fix**:
  1. **Check your time limit**: In `openlibrary_sampled`, delayed events arrive at `90s`, `135s`, and `180s`. Make sure `--duration` leaves room for both arrival and execution.
  2. **Check `blocking` and `--idle-timeout`**: Events default to `blocking: false`, so an idle gap can trigger early convergence. Set `"blocking": true` on events that must fire, or raise/omit `--idle-timeout` while debugging (see [How a Run Ends](../concepts/03-kernel-design.md#how-a-run-ends)).

### 7. Missing Saved Run, `409` Delete Error, or Resume Fingerprint Mismatch

- **Can't find a Run**: In the CLI, run `trulab runs list` (artifacts live under `runs/<run_id>/`). In Quick Start, switch **Run History** from **Current** to **All Runs** — parent Scenarios and child Cases have separate refs.
- **Delete returns `409`**: The worker is still running. Stop it first before deleting.
- **Fingerprint mismatch on resume**: Existing Runs lock their initial Scenario and `--tasks-file` fingerprint. After editing either, launch under a new `<run_id>`.

### 8. Save Returns `409` or Duplicate-Content Warning

- **`409` conflict**: That Scenario or Case name already exists. Pick a new name, or pass `--overwrite` in the CLI.
- **`DUPLICATE_SCENARIO_CONTENT` / `DUPLICATE_PARENT_CONTENT`**: Informational only — it won't block saving and is safe to ignore for intentional clean baselines.

### 9. Token Usage Shows `Partial data`, `—`, or `missing_attempts > 0`

- **Symptom**: `usage.json` reports `partial: true`, token counts are `null` (`—` in the UI), or coverage (`metered / records`) is under 100%.
- **Fix**:
  1. For older `dsh` Runs, run `trulab trace <run_id>` before `trulab report <run_id>` so native session logs are merged first.
  2. Check for failed/timed-out turns (`missing_attempts`) or incomplete streams (`harness.stream_ended` with `complete != true`).
  3. For custom `command` runtimes, emit per-request deltas (never all-zero placeholders) with a matching `totalTokens` sum — see [Token Usage](../reference/usage.md).

---

[Previous · 02 Custom Code & Scenario Extensions](02-custom-code.md) · [Guide Index](README.md) · [Documentation Index](../README.md)
