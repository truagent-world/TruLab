# 03 Kernel Design

The TruLab kernel enforces scenario-declared rules, schedules agents, and records every interaction with the world. This chapter covers the kernel's semantic model, context boundaries, two-tier world extensions, and convergence rules.

## Core Abstractions & Semantic Model

The kernel models who does what in which environment using **three orthogonal primitives**, linked by **two symmetric pipes**. Scenario authors can independently vary roles, world resources, and task designs.

![Kernel Abstractions and Semantic Model](../assets/kernel-objects-and-context.svg)

| Primitive | Meaning |
| --- | --- |
| `Agent` | A named execution actor running inside an isolated sandbox. `Group` is an optional membership label for reusing permissions and selectors. |
| `World` | A controlled environment hosting files, databases, workspaces, read-only external mounts, and an optional domain handler. |
| `Task` | An independent work unit. Scenario-defined states map onto three kernel phases: `unassigned`, `active`, and `terminal`. |

- **`WorldGateway`** connects `Agent` to `World`. It exposes only authorized tools for each actor and group, enforces access control and concurrency checks on every call, and records outcomes.
- **`Channel`** carries task discussion and cross-task collaboration. A dedicated **Task Channel** is created when a task first enters `active`; **Collaboration Channels** can be declared, auto-derived, or opened ad hoc under policy.

### Permissions & Visibility Boundaries

The **Control Plane** owns task state, channel membership, events, and scheduling. Channel membership determines who sees a conversation, while world resource access is declared separately. A reviewer joining a Task Channel can read the discussion, yet still needs explicit read permission to access a delivery file.

For the Control Plane / Execution Plane split and 6-layer acyclic package layout, see the [Kernel Architecture Diagram](../assets/platform-kernel-architecture.svg).

## Context & Turns

The kernel maintains a separate consumption cursor and runtime session per **`(Agent, Channel)`** pair. Every turn regenerates current environment facts and interface instructions. New sessions include budgeted channel history; follow-up turns attach only new messages. When history omits older messages or truncates content, the prompt header explicitly reports what was included. Claim turns run in a dedicated session.

### What the Platform Provides to Agents

The platform generates two categories of prompt sections. Scenario author text is separated under scenario-provided blocks, while channel messages retain sender names and sequence numbers.

| Source | Contents | Implementation |
| --- | --- | --- |
| Environment facts | Actor identity, channel members, wake reason, bound task, visible resources, mounted paths, and unpublished drafts | [Turn assembly](../../trulab/engine/prompt.py) reads per-actor snapshots; world providers render scoped summaries via `prompt_summary(actor)`. |
| Interface protocol | Commands, parameters, response formats, retry semantics, and final-text publishing rules for the current turn | [Agent interface spec](../../trulab/protocol/agent_interface.py) maintains canonical signatures, verified against the CLI by [prompt tests](../../tests/test_prompts.py). |

Available task transitions are derived from the scenario's `task_machine`. Prompt assembly checks only the current state and actor role; guarded transitions note that runtime verification still applies, and prompt assembly never invokes world guard predicates. Actual authorization and state checks occur when tools execute.

Claim turns expose only `list`, `task-schema`, and transitions marked `is_claim=true`; final text is never posted to a channel. In writable channels, if the agent did not call `send` during the turn, plain final text is posted to the current channel. `NO_REPLY` suppresses posting, and the last `raft-send` fenced block can specify the exact message body. Sending a message never transitions task state by itself.

Once a task reaches a `terminal` state, its Task Channel is archived as read-only. Members can still call `read` to review messages or `send` follow-ups to other writable channels. Even if archiving occurs mid-turn, final text and `raft-send` blocks are never posted back to an archived channel.

Scenario authors control business framing, responsibilities, and delivery standards via [scenario prompt fields](04-scenario-protocol.md#where-scenario-prompts-live).

## Controlled World & Two-Tier Extensions

![WorldGateway and Two-Tier World Extensions](../assets/world-gateway-and-semantics.svg)

### Four World Resources

| Resource | Interface & Boundary |
| --- | --- |
| Controlled Files (`world.files`) | `file.*` manages public guidelines, private notes, and dynamic delivery collections in a unified text/binary namespace. Locking defaults to `none`; reads and writes still require authorization. |
| Structured Database (`world.database`) | `db.*` enforces table, row, and column permissions plus field constraints. `none` allows last-writer-wins overwrites; `optimistic` requires matching revisions on update/delete. |
| Controlled Workspaces (`world.workspaces`) | Supports `readonly`, `shared` (per-turn filesystem diff auditing), `isolated` (per-agent copy), and `git` (branch & merge via `ws.*`). Formal cross-agent deliveries use `file.upload`. |
| Read-Only External Mounts (`world.mounts`) | Scoped read-only Web documentation and MCP tool servers restricted by domain or tool allowlists. |

### L1 Declarative Rules & L2 Domain Handler

**L1** declares resources, RBAC, and concurrency policies in `scenario.json`. When a scenario needs multi-table atomic transactions or domain constraints, an optional **L2 domain handler** (`WorldHandler` in `world/handler.py`) encapsulates domain behavior with `@action`, `@query`, `@guard`, and `@invariant`, accessing `self.tx`, `self.files`, and read-only `self.workspaces`.

The world layer depends only on actor identity and world state. The Control Plane queries `WorldGateway` for task transition guards and event triggers, while domain handlers stay completely agnostic to channels, tasks, and scheduling.

## How a Run Ends

Quick Start and the CLI share the same [convergence loop](../../trulab/engine/repl.py). Quick Start uses a 30-second quiescence window; the CLI enables identical behavior with `--idle-timeout 30` (omitting `--idle-timeout` disables automatic idle exit).

After completing a polling pass, a Run **converges** naturally if the entire quiescence window elapses with no active agents, schedulable work, pending retries, pending task receipts, or blocking events. Future events default to `blocking: false`; set `blocking: true` explicitly when convergence must wait for a scheduled or conditional event.

Archived channels participate in convergence only through unread messages. After other work completes, the scheduler dispatches catch-up read turns to enabled, runtime-ready channel members without requiring mentions (self-sent, system, and empty messages do not trigger catch-up). Successful catch-up turns or `read` calls acknowledge only messages actually observed; failures retry, while stale drafts do not block convergence.

A Run may converge even when selected tasks remain unfinished. Both Quick Start's **Run History** and the [CLI review workflow](../guide/quickstart.md#step-4-run-experiments) separate exit reasons (`Converged`, `Time limit reached`, `Stopped`) from task outcomes (`Completed`, `Incomplete`).

---

[Previous · 02 Overall Architecture](02-overall-architecture.md) · [Back to Documentation Index](../README.md) · [Next · 04 Scenario Protocol](04-scenario-protocol.md)
