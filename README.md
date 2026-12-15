# TruLab

**TruLab** is a multi-agent experimentation platform — **The Environment Layer for the Agentic AI Stack**. Assign tasks to multiple agents in a controlled world, vary roles, permissions, or concurrency policies across Cases, and verify collaboration outcomes from conversation logs and execution traces.

[CLI Quickstart](docs/guide/quickstart.md) · [3-Minute Walkthrough](docs/guide/openlibrary-walkthrough.md) · [Custom Code Guide](docs/guide/custom-code.md) · [Troubleshooting](docs/guide/troubleshooting.md)

> **Documentation Index**: [docs/README.md](docs/README.md) — [Guide](docs/guide/README.md) · [Concepts](docs/concepts/README.md) · [Scenarios](docs/scenarios/README.md) · [Reference](docs/reference/README.md)

## Quick Start

### 1. Setup & Environment Check

**Prerequisites**

- **Python 3.9+**: The kernel uses the Python standard library only (zero third-party Python dependencies, including built-in `sqlite3`).
- **Additional requirements for live runs**: local Raft collaboration service, Git, an [Agent Runtime](docs/reference/agent-runtime.md) (Pi, dsh, or a custom `command` program), and local admin authorization for isolated sandbox accounts. `dsh` also requires `zstd`. The temporary admin session mode (`--session-admin`) requires Python 3.11+.

```bash
./setup.sh                            # Create .venv, install TruLab, and print a readiness report
source .venv/bin/activate             # Re-activate in new terminals
trulab --help
./setup.sh --check                    # Check environment without modifying .venv
python3 tools/check_env.py --strict   # Strict check for live runs (exits 1 if not ready)
```

You can also invoke `python3 -m trulab --help` directly from the repository root without installing the CLI entrypoint.

Start the local Raft collaboration service from the `raft-source` root directory (default instance name `trulab`, port `13051`):

```bash
pnpm install
./raftdev start trulab
./raftdev ports trulab
```

### 2. Web UI Mode (TruLab)

```bash
python3 -m trulab.web --session-admin --port 8766  # Temporary admin grant; keep terminal open (password is never saved)
python3 -m trulab.web --port 8766                  # Preview-only mode (or run ./setup.sh --web)
python3 -m trulab.web --port 8766 --allow-custom-handler  # Required when running custom scenarios with an L2 WorldHandler
```

- **TruLab Home**: <http://localhost:8766/>
- **Quick Start (5-Step Builder)**: <http://localhost:8766/quick-start.html> (`Scenario → Agents → World → Tasks → Run`)
- **In-App Web User Guide**: <http://localhost:8766/user-guide.html>

In the Web UI, you can:

- Choose **Open Library**, **Retail Operations**, **Scientific Research**, or locally saved Scenarios and Cases.
- Configure the three orthogonal primitives (`Agent`, `World`, `Task`) and expand optional panels for Groups, Database Rules, Git Branch, External Mounts, Channels, and Timed Events.
- Download, edit locally, and upload a single **Custom Code** (`.py`) file to extend a scenario with L1 rules and an optional L2 `WorldHandler` (see [Custom Code Guide](docs/guide/custom-code.md)).
- Save your draft as a standalone **Scenario** or a nested **Case**.
- Launch experiments from **Run**, follow live discussions in **Chat**, inspect handoffs and mutations in **Trace** (Metro map & Detailed timeline), and review or download artifacts in **Run History**.

See [frontend/builder/API.md](frontend/builder/API.md) for local HTTP endpoints, Custom Code parsing, and security boundaries.

### 3. CLI Mode (`trulab`)

**Scenario & Case Validation and Management**

```bash
trulab validate scenarios/openlibrary_sampled --resolved
trulab world validate-handler scenarios/openlibrary_sampled
trulab scenario list
trulab scenario save ./my-package --name my_scenario
trulab scenario case list my_scenario
trulab scenario case clone my_scenario/case_one --out ./case_work
trulab scenario case save ./case_work --as my_scenario/case_two
trulab scenario case delete my_scenario/case_two --yes
```

**Launching, Resuming, and Batching Runs**

```bash
trulab run TauRetailRun --scenario tau_retail_fulfillment --init-only
trulab chat --run TauRetailRun
trulab run OLSampledRun --scenario openlibrary_sampled \
  --non-interactive --idle-timeout 60 --duration 3600
trulab batch plans/batch.json
trulab delete TauRetailRun --yes
```

**Traces, Reports, Usage, and Artifacts**

Both the Run page and `runs/<run_id>/usage.json` break down token usage by Agent, provider/model, and task (uncached input, cache reads, cache writes, and output). See [Token Usage Specification](docs/reference/usage.md).

```bash
trulab trace OLSampledRun          # Merge native harness traces with controller events
trulab view OLSampledRun --port 8771
trulab report OLSampledRun         # Generate offline report.md and usage.json
trulab runs list --scenario openlibrary_sampled
trulab runs show OLSampledRun
trulab runs delete OLSampledRun --yes
```

<details>
<summary>Common interactive <code>chat</code> console commands</summary>

| Category | Commands |
| --- | --- |
| Inspect organization | `channels` · `groups` · `agents` · `who` |
| Manage members & keys | `group <name>` · `agent <name> dsh` · `key <agent>` · `join/leave <agent> <group>` |
| Channels & messaging | `create <channel> [group...]` · `use <name-or-id>` · `send <text>` · `log` |
| Tasks & transitions | `tasks` · `task create "title" "instruction"` · `task schema` · `task transition <K-ID> <action> <agent>` |
| Scheduler & exit | `auto on` · `auto off` · `run` · `events` · `env` · `help` · `quit` |

</details>

## Common Issues

| Symptom | Fix |
| --- | --- |
| Port already in use | Pick another port: `python3 -m trulab.web --port 8790` or `./setup.sh --web 8790`. |
| Custom scenario returns `CUSTOM_HANDLER_DISABLED` | Restart the web server with `--allow-custom-handler` (off by default to avoid running arbitrary package code). |
| `check_env.py --strict` exits with code 1 | Resolve missing Raft, Agent Runtime, or sandbox items; offline preview and validation do not require live dependencies. |
| Cannot locate run artifacts | Every Run writes to `runs/<run_id>/`, including standalone `artifacts/chat.html` and `artifacts/trace.html`. |

For sandbox grant renewal, Raft ports/config, Pi/dsh checks, scheduled task timing, and token coverage issues, see the [Troubleshooting Guide](docs/guide/troubleshooting.md).

## Further Reading

| Section | Entrypoints | Focus |
| --- | --- | --- |
| **Guide** | [CLI Quickstart](docs/guide/quickstart.md) · [Walkthrough](docs/guide/openlibrary-walkthrough.md) · [Custom Code](docs/guide/custom-code.md) · [Troubleshooting](docs/guide/troubleshooting.md) | CLI controlled experiments & batching, 3-minute zero-dependency replay, L1/L2 extension workflow, and diagnostics |
| **Concepts** | [01 Philosophy](docs/concepts/01-design-philosophy.md) · [02 Architecture](docs/concepts/02-overall-architecture.md) · [03 Kernel](docs/concepts/03-kernel-design.md) · [04 Scenario Protocol](docs/concepts/04-scenario-protocol.md) | Environment-layer philosophy, 4-layer architecture, three orthogonal primitives, L1/L2 worlds, and Core IR compilation |
| **Scenarios** | [Scenarios & Template](docs/scenarios/README.md) | Four built-in domain scenarios (catalog, retail, research, Git collaboration) and one reference template |
| **Reference** | [Scenario Contract](docs/reference/scenario-contract.md) · [Agent Runtimes](docs/reference/agent-runtime.md) · [Token Usage](docs/reference/usage.md) · [Web API](frontend/builder/API.md) | `scenario.json` schema v3.0, runtime bindings & custom JSONL protocol, token accounting, and HTTP API |
