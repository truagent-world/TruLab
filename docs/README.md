# TruLab Documentation

**TruLab** is **The Environment Layer for the Agentic AI Stack**. You can vary role assignments, access boundaries, or concurrency policies within the same controlled scenario, run repeatable controlled experiments, and verify collaboration outcomes through chat logs and execution traces.

Documentation is organized into four sections: **[Guide](guide/README.md)** (how to use TruLab), **[Concepts](concepts/README.md)** (how TruLab works), **[Scenarios](scenarios/README.md)** (built-in environments and template), and **[Reference](reference/README.md)** (schemas, protocols, and metrics). For installation commands, see the [root README](../README.md).

## Recommended Reading Paths

| Audience | Suggested Path | Focus |
| --- | --- | --- |
| First-time user | [Open Library Walkthrough](guide/openlibrary-walkthrough.md) → [CLI Quickstart](guide/quickstart.md) → [Troubleshooting](guide/troubleshooting.md) | See a real concurrency conflict in 3 minutes, run your first controlled CLI experiment, and verify setup |
| Researcher | [01 Design Philosophy](concepts/01-design-philosophy.md) → [02 Overall Architecture](concepts/02-overall-architecture.md) → [03 Kernel Design](concepts/03-kernel-design.md) → [Scenarios](scenarios/README.md) | Isolate single variables and separate platform rules from agent collaboration outcomes |
| Scenario author | [01 Design Philosophy](concepts/01-design-philosophy.md) → [04 Scenario Protocol](concepts/04-scenario-protocol.md) → [Custom Code Guide](guide/custom-code.md) → [Scenario Contract](reference/scenario-contract.md) | Author Scenarios, save Cases, extend L1/L2 rules, and run static validation |
| Platform engineer | [02 Overall Architecture](concepts/02-overall-architecture.md) → [03 Kernel Design](concepts/03-kernel-design.md) → [Agent Runtimes](reference/agent-runtime.md) → [Token Usage](reference/usage.md) | Extend `WorldGateway`, integrate custom Agent Runtimes, and verify metering |

---

## Documentation Map

### 1. Guide ([`guide/`](guide/README.md))

| Document | Summary |
| --- | --- |
| [Open Library Walkthrough](guide/openlibrary-walkthrough.md) | Three-minute walkthrough (*A Book Published in 2098*) with a zero-dependency replay script ([tools/replay_library.py](../tools/replay_library.py)) |
| [CLI Quickstart](guide/quickstart.md) | End-to-end `trulab` workflow: environment checks, validation, Case cloning, interactive/non-interactive/batch runs, and artifact review |
| [Custom Code & Scenario Extensions](guide/custom-code.md) | Quick Start Custom Code workflow, L1 `OVERRIDES` merge precedence, `--allow-custom-handler` safety boundary, and CLI handler tooling |
| [Environment & Troubleshooting](guide/troubleshooting.md) | `check_env.py` diagnostics plus fixes for admin grants, Raft, Pi/dsh, convergence, Run fingerprints, and token coverage |

### 2. Concepts ([`concepts/`](concepts/README.md))

| Chapter | Document | Summary |
| --- | --- | --- |
| 01 | [Design Philosophy](concepts/01-design-philosophy.md) | Controlled experiments for simulation and decision-making; Realism, Reliability, and Scalability |
| 02 | [Overall Architecture](concepts/02-overall-architecture.md) | How the interactive layer, scenario assets, platform kernel, and run artifacts connect |
| 03 | [Kernel Design](concepts/03-kernel-design.md) | Three orthogonal primitives, two symmetric pipes, context boundaries, L1/L2 worlds, and convergence |
| 04 | [Scenario Protocol](concepts/04-scenario-protocol.md) | Five scenario inputs, deterministic Core IR compilation, and shared packages across Quick Start, Custom Code, and CLI |

### 3. Scenarios & Template ([`scenarios/`](scenarios/README.md))

| Document | Summary |
| --- | --- |
| [Scenarios Overview](scenarios/README.md) | Comparison of all four built-in scenarios and template, common CLI commands, and real-world sampling paradigms |
| [scenario_template](scenarios/scenario_template.md) | Two-tier reference template (resource HOLDs, approval guards, and timed/world events) |
| [openlibrary_sampled](scenarios/openlibrary_sampled.md) | Open Library catalog community (tiered RBAC, optimistic locking, and Wave 2 JSONL injection) |
| [tau_retail_fulfillment](scenarios/tau_retail_fulfillment.md) | Retail Operations desk (authentic τ-retail database, policy compliance, 15 L2 tools, and human escalation) |
| [science_virtual_lab](scenarios/science_virtual_lab.md) | Scientific Research virtual lab (DKPES dataset, team meetings, compute pools, and independent peer review) |
| [cooperbench](scenarios/cooperbench.md) | CooperBench Git collaboration (dual-feature Jinja development, `#engineering` alignment, and merge conflicts) |

### 4. Reference ([`reference/`](reference/README.md))

| Document | Summary |
| --- | --- |
| [Scenario Contract Reference](reference/scenario-contract.md) | `schema_version: "3.0"` layout, five deterministic expansion rules, full config syntax, L2 `WorldHandler` SDK, and validation |
| [Agent Runtime Integration](reference/agent-runtime.md) | `dsh`, `pi`, and `command` runtimes, Web & CLI per-role bindings, and the `trulab-runtime-v1` JSONL protocol |
| [Token Usage Specification](reference/usage.md) | `runs/<run_id>/usage.json` schema, coverage and `partial` rules, deduplication, and `command` reporting contract |
| [Web Backend API](../frontend/builder/API.md) | Local HTTP endpoints, Custom Code parsing, and security boundaries (maintained alongside builder code) |
| [Trace Event Contract v1](../frontend/viewer/docs/EVENTS.md) | Canonical trace event schema and Trace viewer inputs (maintained alongside viewer code) |

---

## Glossary

| Term | Meaning in TruLab |
| --- | --- |
| TruLab / `trulab` | Documentation and UI use the product name **TruLab**. Both the CLI command and Python package are named `trulab`. |
| **Scenario** | A reusable, self-contained package declaring roles, world resources, tasks, events, and seed data. |
| **Case** | An independent variant saved under a parent scenario's `cases/<case>/` directory, addressed as `<scenario>/<case>`. Interactive homepage demos in Exploration are called *examples*. |
| **Run** | A single execution launched from a Scenario or Case. Resuming reuses the existing Run; starting a new Run creates an isolated `runs/<run_id>/` directory. |
| **Three orthogonal primitives** | `Agent` (named execution actor), `World` (controlled environment), and `Task` (independent work unit). `Group` is an optional membership label on agents. |
| **Two symmetric pipes** | `WorldGateway` mediates Agent ↔ World access; `Channel` carries task discussions and cross-task collaboration. |
| **Task Channel / Collaboration Channel** | A **Task Channel** is created on demand when a task first enters `active`. A **Collaboration Channel** is declared, auto-derived (`general`), or opened ad hoc under policy. |
| **Core IR** | The canonical intermediate representation produced by deterministic expansion; inspect via `trulab validate <package> --resolved`. |
| **World resources** | Controlled Files (`world.files`), Structured Database (`world.database`), Controlled Workspaces (`world.workspaces`), and Read-Only External Mounts (`world.mounts`). |
| **L1 / L2** | **L1** covers declarative rules in `scenario.json`. **L2** is an optional Python `WorldHandler` in `world/handler.py`. Quick Start edits both via **Custom Code**. |
| **Agent Runtime (Harness)** | The executable that runs each agent turn and owns its session/memory. Quick Start exposes **Pi** and **dsh**; CLI also supports custom `command` programs. |
| **Converged** | Exit reason when a Run satisfies the scheduler's quiescence window. Task completion (`Completed` / `Incomplete`) and business correctness are verified separately. |
