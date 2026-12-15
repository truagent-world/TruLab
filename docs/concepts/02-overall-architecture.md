# 02 Overall Architecture

TruLab's four layers connect through standard **Scenario packages**, a deterministic **Core IR**, and self-contained **Run artifacts**. Researchers can author scenarios in Quick Start, execute repeatable experiments via the CLI, and inspect results in Chat and Trace.

![TruLab Overall Architecture](../assets/platform-overall-architecture.svg)

## Four Layers

### 1. Interactive Layer (`frontend/`) & CLI

TruLab's homepage showcases interactive examples in **Exploration** and **Trace**. **Quick Start** organizes scenario authoring and execution into five fixed steps: **Scenario → Agents → World → Tasks → Run**. Core settings revolve around the three orthogonal primitives (`Agent`, `World`, `Task`), while Groups, Channels, Timed Events, and advanced permissions expand on demand.

Authors can edit configurations in forms or upload a single **Custom Code** (`.py`) file for L1 rules and an optional L2 `WorldHandler`. Uploaded files are checked statically without executing user Python. Once a Run starts, users follow conversations in **Chat**, inspect tool calls and handoffs in **Trace**, and manage results in **Run History**.

The `trulab` CLI performs validation, scenario/Case management, live execution, batching, and offline reporting independently. Web and CLI share the exact same package format and kernel.

### 2. Scenario Assets (`scenarios/`)

Each **Scenario** is a self-contained package: `scenario.json` declares semantics, `world/` provides initial data and files, `events/` stores event payloads, and `world/handler.py` optionally implements domain logic.

A **Case** lives under `scenarios/<scenario>/cases/<case>/`. Each Case carries its own complete manifest and resources and goes through the exact same validation and execution pipeline as a parent Scenario.

### 3. Platform Kernel (`trulab/`)

The loader deterministically expands each package into **Core IR** and runs static reference and cross-plane checks. The **Control Plane** schedules agents, advances tasks and events, and manages channels via Raft. Each **Agent Runtime** executes turns inside an isolated sandbox and accesses controlled resources exclusively through `WorldGateway`.

### 4. Run Artifacts (`runs/`)

Each Run writes its event trace, merged snapshot, and status summary into an isolated `runs/<run_id>/` directory. Exported `artifacts/chat.html` and `artifacts/trace.html` open standalone offline, and `usage.json` summarizes [token usage](../reference/usage.md).

## Component Contracts

| Medium | Contents | Role |
| --- | --- | --- |
| **Standard Scenario Package** | `scenario.json` + `world/` + `events/` + optional `world/handler.py` | Single exchange format shared across Web UI, CLI, and kernel |
| **Unified HTTP / CLI Entrypoints** | Local Web API and `trulab` commands | Both interfaces drive the same validation and execution pipeline |
| **Core IR** | Deterministically expanded kernel representation | Resolves shorthand declarations and checks cross-plane consistency |
| **Standalone Run Bundle** | Events, merged trace, report, usage, and HTML views | Inspectable and archivable offline without a running server |

---

[Previous · 01 Design Philosophy](01-design-philosophy.md) · [Back to Documentation Index](../README.md) · [Next · 03 Kernel Design](03-kernel-design.md)
