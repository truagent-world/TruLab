# TruLab

**The Core Kernel & CLI of [TruAgent](https://github.com/truagent-world) — The Environment Layer for the Agentic AI Stack.**

Single agents can reason well and still fail when they work together — overwriting each other's edits, acting on stale records, or skipping reviews. **TruLab** is the core runtime kernel behind **TruAgent**: it gives multi-agent teams a realistic, disposable world to work in so you can change one variable at a time (roles, permissions, locking, or team structure) and verify what actually happened from chat logs, execution traces, and final world state.

> **TruAgent Ecosystem**: **TruLab** (core kernel & CLI, this repo) · [Frontend](https://github.com/truagent-world/Frontend) (Web UI & Trace Viewer) · [Scenarios](https://github.com/truagent-world/Scenarios) (runnable v3.0 scenario packages) · [Documentation](https://github.com/truagent-world/Documentation) (guides, concepts & specs)

## What You Can Do With TruLab

- **Run controlled multi-agent experiments**: Clone a **Scenario** into independent **Cases**, tweak a single rule or role, and compare outcomes side by side.
- **Test in realistic, isolated worlds**: Every **Run** gets its own sandboxed SQLite database, controlled files, workspaces (including Git), and optional Python domain rules (`WorldHandler`) — nothing touches production.
- **Inspect every handoff and write**: Export chat logs, merge native harness traces, inspect conflicts and retries in Trace, and check per-agent/model/task costs in `usage.json`.
- **Work from the CLI or pair with the Web UI**: Drive packages directly with the `trulab` CLI and batch runner, or serve [Frontend](https://github.com/truagent-world/Frontend) through `python3 -m trulab.web`.

---

## Quick Start

### 1. Install & Check Your Environment

The core kernel uses the **Python 3.9+ standard library only** (zero third-party Python dependencies). Offline validation and reporting work out of the box. Live multi-agent runs also need Git, the local Raft service (`./raftdev start trulab`, port `13051`), an agent runtime (`pi`, `dsh`, or a custom `command`), and local sandbox authorization (`--session-admin` requires Python 3.11+).

```bash
./setup.sh                            # Create .venv, install trulab, and check readiness
source .venv/bin/activate
trulab --help                         # Or run: python3 -m trulab --help
python3 tools/check_env.py --strict   # Verify live-run dependencies
```

> **Companion repos**: Place [Scenarios](https://github.com/truagent-world/Scenarios) and [Frontend](https://github.com/truagent-world/Frontend) beside `TruLab` (as sibling directories `../Scenarios` and `../Frontend`) — or configure `TRULAB_SCENARIOS_DIR` / `TRULAB_FRONTEND_DIR` (scenarios must live outside the `TruLab` repo directory).

### 2. Start the Web Backend (with Frontend)

```bash
# Full local run mode (temporary admin grant; password is never saved)
python3 -m trulab.web --session-admin --port 8766

# Preview-only mode (no admin grant needed)
python3 -m trulab.web --port 8766
```

Open **<http://localhost:8766/>** for the homepage, **<http://localhost:8766/quick-start.html>** for the 5-step builder (`Scenario → Agents → World → Tasks → Run`), and **<http://localhost:8766/user-guide.html>** for the in-app guide.

> Running a custom scenario with a Python `WorldHandler` in Web mode? Add `--allow-custom-handler` after reviewing the code.

### 3. Or Run Pure CLI Mode

```bash
# Built-in CLI help guide (like the Web UI '?' button)
trulab guide
trulab guide scenario

# Create a minimal Scenario in sibling ../Scenarios (or $TRULAB_SCENARIOS_DIR)
trulab scenario init my_lab --with-agent Editor --with-task "Verify the target record" --custom_code
trulab scenario show my_lab
trulab scenario code apply my_lab ../Scenarios/my_lab/examples/scenario_custom_code.py

# Launch a controlled non-interactive run
trulab run OLSampledRun --scenario openlibrary_sampled \
  --non-interactive --idle-timeout 30 --duration 600

# Inspect canonical Run artifacts in the terminal (or visually via Frontend)
trulab runs show OLSampledRun
trulab runs chat OLSampledRun
trulab runs trace OLSampledRun
trulab report OLSampledRun
trulab view OLSampledRun --port 8771   # optional: requires truagent-world/Frontend
```

See the [CLI Quickstart](https://github.com/truagent-world/Documentation/blob/main/guide/01-quickstart.md) for Case cloning, interactive `trulab chat`, parallel `trulab batch` runs, and cleanup. Hit a setup snag? Check [Troubleshooting](https://github.com/truagent-world/Documentation/blob/main/guide/03-troubleshooting.md).

---

## Built-in Scenarios

TruAgent ships with built-in multi-agent environments and a starter template — browse the runnable packages in [`truagent-world/Scenarios`](https://github.com/truagent-world/Scenarios) and their overviews and diagrams in [`Documentation/scenarios/`](https://github.com/truagent-world/Documentation/tree/main/scenarios).

---

## To Do

TruLab is under active development. Here is what we are working on next:

- [ ] **More Scenarios & Cases**: Expand the catalog with richer multi-agent domains, team topologies, and reusable experiment Cases.
- [ ] **Replay & Breakpoints**: Build out deterministic replay and checkpoint/breakpoint mechanisms so you can pause, inspect, and branch Runs mid-flight.
- [ ] **Trace Analysis & Issue Reporting**: Streamline the Trace investigation workflow and make collaboration failures, root causes, and feedback easier to surface and share.

---

## Documentation

| Section | Start Here | What's Inside |
| --- | --- | --- |
| **Guide** | [01 Quickstart](https://github.com/truagent-world/Documentation/blob/main/guide/01-quickstart.md) · [02 Custom Code](https://github.com/truagent-world/Documentation/blob/main/guide/02-custom-code.md) · [03 Troubleshooting](https://github.com/truagent-world/Documentation/blob/main/guide/03-troubleshooting.md) | Running CLI & batch experiments, extending scenarios with Python, and fixing common setup issues |
| **Concepts** | [01 Design Philosophy](https://github.com/truagent-world/Documentation/blob/main/concepts/01-design-philosophy.md) · [02 Architecture](https://github.com/truagent-world/Documentation/blob/main/concepts/02-overall-architecture.md) · [03 Kernel](https://github.com/truagent-world/Documentation/blob/main/concepts/03-kernel-design.md) · [04 Scenario Protocol](https://github.com/truagent-world/Documentation/blob/main/concepts/04-scenario-protocol.md) | Why an environment layer matters, how the kernel isolates agents, and how packages compile to Core IR |
| **Scenarios** | [Scenarios Overview](https://github.com/truagent-world/Documentation/blob/main/scenarios/README.md) | Deep dives and diagrams for all built-in environments and the template |
| **Reference** | [Scenario Contract](https://github.com/truagent-world/Documentation/blob/main/reference/scenario-contract.md) · [Token Usage](https://github.com/truagent-world/Documentation/blob/main/reference/usage.md) · [Web API](https://github.com/truagent-world/Frontend/blob/main/builder/API.md) | `scenario.json` v3.0 schema, `WorldHandler` SDK, token accounting, and local HTTP endpoints |

---

## Paper

Our paper introducing TruLab's design and experimental findings is currently in preparation — stay tuned: [TruLab Paper (coming soon)](#).
