# 04 Scenario Protocol

Quick Start, local files, and the CLI all speak one **Scenario package** format. When you load or validate a package, TruLab deterministically compiles it into **Core IR** and projects only authorized tools and context to each agent. Try it on the starter template:

```bash
trulab validate scenarios/scenario_template --resolved
trulab world validate-handler scenarios/scenario_template
```

## Declarative Config → Core IR

`config` inside `scenario.json` mirrors the [kernel's three primitives](03-kernel-design.md). For full types and defaults, see [Scenario Contract](../reference/scenario-contract.md).

| Area | `config` Field | Typical Use |
| --- | --- | --- |
| Agents & Groups | `agents` | Named roles, groups, and homogeneous pools (`count > 1`) |
| Controlled Files | `world.files` | Public guides, private notes, dynamic delivery collections |
| Structured Database | `world.database` | Table/row/column RBAC, constraints, optimistic locking |
| Workspaces | `world.workspaces` | `readonly`, `shared`, `isolated`, or `git` repos |
| External Mounts | `world.mounts` | Allowlisted read-only web docs or read-only MCP tools |
| Tasks & Workflow | `tasks`, `task_templates`, `task_machine` | Work items, custom state machines, transition guards |
| Events | `events` | `at`, `task`, or `world` triggers (delayed tickets, wake/suspend) |
| L2 Handler | `world.handler` | Optional `WorldHandler` for atomic transactions & invariants |

### Wiring the Two Pipes

- **Channels**: Single-agent scenarios default to zero collaboration channels. Multi-agent scenarios automatically get `#general` (`members: ["*"]`, `wake_mode: "all"`) unless one already exists, another channel covers everyone, or `default_channel: false` is set. Task Channels open automatically when a task first becomes `active`.
- **WorldGateway**: Resolves resources and permissions up front, then enforces them on every tool call. Joining a channel never elevates World permissions.
- **Static checks**: `trulab validate` blocks structural errors and surfaces non-blocking [cross-plane warnings](../reference/scenario-contract.md#cross-plane-static-consistency) (like deadlock or blind-review risks) without stopping intentional stress tests.

## Five Scenario Inputs

A package pulls together five inputs during compilation (see [Five Deterministic Expansion Rules](../reference/scenario-contract.md#five-deterministic-expansion-rules) for the exact resolution rules):

| Input | How TruLab Reads It |
| --- | --- |
| Manifest (`scenario.json`) | Declares Agents, World, Tasks, channels, task machines, and events |
| Directory conventions | `world/public/` auto-registers read-only for `*`; `world/private/<Owner>/` auto-registers for that Agent, Group, or pool |
| SQLite introspection | With `world.database.defaults`, user tables inherit read access and locking automatically (writes must still be granted explicitly) |
| Event payloads (`events/`) | Referenced via `payload_src` and read by the Control Plane only when fired — never pre-copied into agent sandboxes |
| Custom Code (`.py`) | Quick Start parses `OVERRIDES` and handler summaries via AST without running user Python; CLI checks handlers in a subprocess |

### Where Scenario Prompts Live

TruLab never injects hidden workflow advice — claiming habits, review expectations, and handoff rules are entirely yours to set (or leave blank):

| Field | Who Sees It | Good For |
| --- | --- | --- |
| `config.briefing` | Every agent (claim + channel turns) | Shared domain background, team conventions, experiment conditions |
| `config.agents[].role` | The agent itself and peers sharing a channel | Role responsibilities and claiming focus |
| `config.tasks[].instruction` | Task details and initial Task Channel post | Specific deliverables and requirements |

> Because peers in the same channel can see each other's `role`, put role-private clues in `world/private/<Agent>/` instead.

## One Package Across Web & CLI

- **Forms ↔ Custom Code**: Download `scenario_custom_code.py` from Quick Start's **Code** modal, edit locally, and re-upload. Form-backed keys hydrate right back into UI controls; extra L1 rules and handler summaries stay intact under **Defined in Code**. Saving writes merged L1 config to `scenario.json` and any L2 handler to `world/handler.py`.
- **Scenarios & Cases**: Save as a standalone **Scenario** or an independent **Case** (`scenarios/<scenario>/cases/<case>/`). Both validate with `trulab validate`, run with `trulab run --scenario <ref>` or `trulab batch`, and output standalone offline `artifacts/chat.html` and `artifacts/trace.html` under `runs/<run_id>/`.

---

[Previous · 03 Kernel Design](03-kernel-design.md) · [Concepts Index](README.md) · [Browse Scenarios](../scenarios/README.md)
