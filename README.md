# TruLab

**The Environment Layer for the Agentic AI Stack.**

Single agents can reason well and still fail when they work together — overwriting each other's edits, acting on stale records, or skipping reviews. **TruLab** gives multi-agent teams a realistic, disposable world to work in so you can change one variable at a time (roles, permissions, locking, or team structure) and verify what actually happened from chat logs, execution traces, and final world state.

## What You Can Do With TruLab

- **Run controlled multi-agent experiments**: Clone a **Scenario** into independent **Cases**, tweak a single rule or role, and compare outcomes side by side.
- **Test in realistic, isolated worlds**: Every **Run** gets its own sandboxed SQLite database, controlled files, workspaces (including Git), and optional Python domain rules (`WorldHandler`) — nothing touches production.
- **Inspect every handoff and write**: Follow live discussions in **Chat**, trace conflicts and retries in **Trace** (Metro map & Detailed timeline), and check per-agent/model/task costs in `usage.json`.
- **Work visually or from the terminal**: Use the 5-step **Quick Start** web builder or drive the exact same packages with the `trulab` CLI and batch runner.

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

### 2. Start the Web UI

```bash
# Full local run mode (temporary admin grant; password is never saved)
python3 -m trulab.web --session-admin --port 8766

# Preview-only mode (no admin grant needed)
python3 -m trulab.web --port 8766
```

Open **<http://localhost:8766/>** for the homepage, **<http://localhost:8766/quick-start.html>** for the 5-step builder (`Scenario → Agents → World → Tasks → Run`), and **<http://localhost:8766/user-guide.html>** for the in-app guide.

> Running a custom scenario with a Python `WorldHandler` in Web mode? Add `--allow-custom-handler` after reviewing the code.

### 3. Or Run From the CLI

```bash
# Validate a scenario and inspect its resolved Core IR
trulab validate scenarios/openlibrary_sampled --resolved

# Launch a controlled non-interactive run
trulab run OLSampledRun --scenario openlibrary_sampled \
  --non-interactive --idle-timeout 30 --duration 600

# Merge traces, open the local viewer, and generate offline reports
trulab trace OLSampledRun
trulab view OLSampledRun --port 8771
trulab report OLSampledRun
```

See the [CLI Quickstart](docs/guide/01-quickstart.md) for Case cloning, interactive `trulab chat`, parallel `trulab batch` runs, and cleanup. Hit a setup snag? Check [Troubleshooting](docs/guide/03-troubleshooting.md).

---

## Built-in Scenarios

TruLab ships with four realistic domain environments and one starter template:

| Scenario | Domain | What It Tests |
| --- | --- | --- |
| [`openlibrary_sampled`](docs/scenarios/openlibrary_sampled.md) | **Open Library** catalog community | Tiered RBAC, optimistic locking conflicts, and staggered Wave 2 events |
| [`tau_retail_fulfillment`](docs/scenarios/tau_retail_fulfillment.md) | **Retail Operations** support desk | Policy compliance, customer auth, 15 L2 tools, and human escalation |
| [`science_virtual_lab`](docs/scenarios/science_virtual_lab.md) | **Scientific Research** virtual lab | Team meetings, compute quotas, independent peer verification, and critique |
| [`cooperbench`](docs/scenarios/cooperbench.md) | **CooperBench** Git collaboration | Pure-L1 dual-developer coding, `#engineering` alignment, and merge conflicts |
| [`scenario_template`](docs/scenarios/scenario_template.md) | **Scenario Template** | Minimal starter covering pools, HOLD locks, review guards, and events |

---

## Documentation

| Section | Start Here | What's Inside |
| --- | --- | --- |
| **Guide** | [01 Quickstart](docs/guide/01-quickstart.md) · [02 Custom Code](docs/guide/02-custom-code.md) · [03 Troubleshooting](docs/guide/03-troubleshooting.md) | Running CLI & batch experiments, extending scenarios with Python, and fixing common setup issues |
| **Concepts** | [01 Design Philosophy](docs/concepts/01-design-philosophy.md) · [02 Architecture](docs/concepts/02-overall-architecture.md) · [03 Kernel](docs/concepts/03-kernel-design.md) · [04 Scenario Protocol](docs/concepts/04-scenario-protocol.md) | Why an environment layer matters, how the kernel isolates agents, and how packages compile to Core IR |
| **Scenarios** | [Scenarios Overview](docs/scenarios/README.md) | Deep dives and diagrams for all built-in environments and the template |
| **Reference** | [Scenario Contract](docs/reference/scenario-contract.md) · [Token Usage](docs/reference/usage.md) · [Web API](frontend/builder/API.md) | `scenario.json` v3.0 schema, `WorldHandler` SDK, token accounting, and local HTTP endpoints |

---

## To Do

TruLab is under active development. Here is what we are working on next:

- [ ] **More Scenarios & Cases**: Expand the catalog with richer multi-agent domains, team topologies, and reusable experiment Cases.
- [ ] **Replay & Breakpoints**: Build out deterministic replay and checkpoint/breakpoint mechanisms so you can pause, inspect, and branch Runs mid-flight.
- [ ] **Trace Analysis & Issue Reporting**: Streamline the Trace investigation workflow and make collaboration failures, root causes, and feedback easier to surface and share.

---

## Paper

Our paper introducing TruLab's design and experimental findings is currently in preparation — stay tuned: [TruLab Paper (coming soon)](#).
