# 02 Overall Architecture

TruLab is built in four layers glued together by a single **Scenario package** format, a deterministic **Core IR**, and self-contained **Run artifacts**. Whether you click through Quick Start or script everything in the CLI, you are driving the exact same kernel.

![TruLab Overall Architecture](../assets/platform-overall-architecture.svg)

## The Four Layers

### 1. Interactive Layer (`frontend/`) & CLI

- **Web UI**: The homepage showcases interactive demos in **Exploration** and **Trace**. **Quick Start** guides you through five steps (**Scenario → Agents → World → Tasks → Run**) centered on the three core primitives, while optional panels (Groups, Channels, Timed Events, Database Rules) stay tucked away until you need them. You can also upload a single **Custom Code** (`.py`) file — parsed statically without executing user Python. Once a Run starts, follow live discussions in **Chat**, inspect tool calls in **Trace**, and browse past runs in **Run History**.
- **`trulab` CLI**: Handles validation, Scenario/Case management, live runs, parallel batches, and offline reports directly from the terminal.

### 2. Scenario Assets (`scenarios/`)

Each **Scenario** is a self-contained folder: `scenario.json` declares the rules, `world/` holds seed databases, files, and workspaces, `events/` stores timed/conditional payloads, and `world/handler.py` adds optional L2 Python logic.

Saved **Cases** live under `scenarios/<scenario>/cases/<case>/`. Each Case is a complete, independent copy that goes through the exact same validation and execution pipeline as its parent.

### 3. Platform Kernel (`trulab/`)

The loader compiles each package into **Core IR** and runs static consistency checks. At runtime, the **Control Plane** schedules agents, advances tasks and events, and coordinates channels over Raft. Each agent runs inside an isolated OS sandbox and touches controlled resources exclusively through `WorldGateway`.

### 4. Run Artifacts (`runs/`)

Every Run writes its logs, merged trace, world snapshot, and summary into `runs/<run_id>/`. Exported `artifacts/chat.html` and `artifacts/trace.html` open standalone offline, and `usage.json` tracks [token usage](../reference/usage.md).

## Shared Contracts Across Layers

| Contract | What It Carries | Why It Matters |
| --- | --- | --- |
| **Scenario Package** | `scenario.json` + `world/` + `events/` + optional `world/handler.py` | One portable format shared by Web UI, CLI, and kernel |
| **Unified Entrypoints** | Local HTTP API & `trulab` CLI | Zero drift between visual authoring and scripted experiments |
| **Core IR** | Deterministically expanded kernel config | Resolves shorthands and catches cross-plane issues before running |
| **Run Bundle** | Events, merged trace, report, `usage.json`, standalone HTML | Easy to archive, share, and inspect offline with no server running |

---

[Previous · 01 Design Philosophy](01-design-philosophy.md) · [Concepts Index](README.md) · [Next · 03 Kernel Design](03-kernel-design.md)
