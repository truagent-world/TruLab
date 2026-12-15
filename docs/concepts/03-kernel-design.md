# 03 Kernel Design

The TruLab kernel does three jobs: enforce the scenario's rules, schedule agent turns cleanly, and record everything that happens. Here is the mental model behind it.

## Three Primitives, Two Pipes

Everything in TruLab boils down to **three orthogonal primitives** wired together by **two symmetric pipes**. Because they stay independent, you can change roles, world policies, or task workflows without tangling them up.

![Kernel Abstractions and Semantic Model](../assets/kernel-objects-and-context.svg)

| Primitive | Role |
| --- | --- |
| `Agent` | A named actor running inside an isolated sandbox. `Group` is an optional tag for sharing permissions and selectors. |
| `World` | The controlled environment: files, databases, workspaces, read-only mounts, and an optional Python handler. |
| `Task` | An independent unit of work. Custom task states always map onto three kernel phases: `unassigned`, `active`, and `terminal`. |

- **`WorldGateway` (`Agent ↔ World`)**: Exposes only the tools an actor is allowed to call, enforces RBAC and concurrency checks on every call, and logs every read/write.
- **`Channel` (`Agent ↔ Agent`)**: Carries discussion. A **Task Channel** opens automatically when a task first enters `active`; **Collaboration Channels** are declared, auto-derived (`#general`), or opened ad hoc under policy.

### Visibility vs. Permissions

The **Control Plane** owns tasks, channels, events, and scheduling. Joining a channel lets an agent read that conversation — **it never grants World permissions**. A reviewer pulled into a Task Channel still needs explicit read access to inspect a delivery file.

For the Control Plane / Execution Plane split and package dependency layers, see the [Kernel Architecture Diagram](../assets/platform-kernel-architecture.svg).

## Context & Turns

The kernel tracks a separate cursor and runtime session for each **`(Agent, Channel)`** pair. Every turn rebuilds fresh environment facts and protocol instructions: new sessions receive budgeted channel history, while follow-up turns attach only new messages (truncation is noted explicitly in the prompt header). Claim turns run in their own dedicated session.

### What the Platform Provides to Agents

Platform-generated sections stay cleanly separated from scenario author prompts, and channel messages preserve sender names and sequence numbers:

| Section | What's Inside | Source |
| --- | --- | --- |
| Environment facts | Actor identity, channel members, wake reason, bound task, visible resources, mounted paths, unpublished drafts | [Turn assembly](../../trulab/engine/prompt.py) & per-provider `prompt_summary(actor)` |
| Interface protocol | Tool signatures, response formats, retry rules, and reply conventions for the current turn | [Agent interface spec](../../trulab/protocol/agent_interface.py), verified by [prompt tests](../../tests/test_prompts.py) |

- **Task transitions**: Prompt assembly lists transitions matching the current state and actor role (without executing world guards); real authorization and guard checks run when tools execute.
- **Posting rules**: Claim turns expose only `list`, `task-schema`, and `is_claim=true` transitions and never post to channels. In writable channels, plain final text posts if the agent didn't call `send`; `NO_REPLY` stays silent; a `raft-send` fenced block specifies the exact body. Sending a message never changes task state by itself.
- **Archived channels**: Once a task hits a `terminal` state, its Task Channel becomes read-only. Members can still `read` it or `send` follow-ups elsewhere, and final text is never posted back into an archived channel.

For where scenario authors write domain instructions, see [Where Scenario Prompts Live](04-scenario-protocol.md#where-scenario-prompts-live).

## Controlled World & Two-Tier Extensions

![WorldGateway and Two-Tier World Extensions](../assets/world-gateway-and-semantics.svg)

| World Resource | What It Gives Agents |
| --- | --- |
| Controlled Files (`world.files`) | `file.*` tools over public guidelines, private notes, and dynamic delivery collections (text or binary). Locking defaults to `none`. |
| Structured Database (`world.database`) | `db.*` tools with table/row/column RBAC and field constraints. Supports `none` (last-writer-wins) or `optimistic` revision locking. |
| Controlled Workspaces (`world.workspaces`) | `readonly`, `shared` (turn-boundary filesystem diff audit), `isolated` (per-agent copy), or `git` (canonical bare repo + `ws.*` sync/merge). |
| Read-Only Mounts (`world.mounts`) | Scoped read-only Web fetches and read-only MCP tools behind domain/tool allowlists. |

- **L1 declarative rules** live in `scenario.json` (resources, RBAC, locking).
- **L2 domain handlers** (`WorldHandler` in `world/handler.py`) are optional Python classes with `@action`, `@query`, `@guard`, and `@invariant` using `self.tx`, `self.files`, and read-only `self.workspaces`. Handlers only know about actors and world state — never channels, tasks, or scheduling.

## How a Run Ends

Web Quick Start and the CLI share the same [convergence loop](../../trulab/engine/repl.py). Quick Start uses a 30-second quiescence window; the CLI matches it with `--idle-timeout 30` (omitting `--idle-timeout` disables automatic idle exit).

A Run **converges** when the full quiescence window passes with no active agents, schedulable work, pending retries, pending task receipts, or `blocking: true` events. Future events default to `blocking: false`, so mark an event `blocking: true` whenever the Run must wait for it.

Archived channels only keep a Run alive if enabled members still have unread non-system messages — the scheduler dispatches catch-up read turns after other work finishes.

Because a Run can go quiet while tasks remain unfinished, both Quick Start and the [CLI workflow](../guide/01-quickstart.md#4-launch-experiments) report **exit reason** (`Converged`, `Time limit reached`, `Stopped`) separately from **task outcome** (`Completed`, `Incomplete`).

---

[Previous · 02 Overall Architecture](02-overall-architecture.md) · [Concepts Index](README.md) · [Next · 04 Scenario Protocol](04-scenario-protocol.md)
