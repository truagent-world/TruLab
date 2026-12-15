# 04 Scenario Protocol

Quick Start, local file editing, and the CLI share a single **Scenario package** format. The loader deterministically compiles declarations and seed resources into **Core IR**, and the runtime projects scoped interfaces to each agent based on identity, permissions, and live state. Inspect a complete example from the repository root:

```bash
trulab validate scenarios/scenario_template --resolved
trulab world validate-handler scenarios/scenario_template
```

## Declarative Model & Deterministic Compilation

`config` in `scenario.json` mirrors the [kernel's three orthogonal primitives](03-kernel-design.md). All paths in the table below are relative to `config`; see [Scenario Contract Reference](../reference/scenario-contract.md) for full syntax, types, and defaults.

| Kernel Abstraction | Declaration | Example Use |
| --- | --- | --- |
| `Agent` & `Group` | `agents` declares name, role, pool `count`, and groups (`count > 1` expands a homogeneous pool) | Specialized roles, support queues |
| Controlled Files | `world.files` declares named `items` and dynamic `collections` | Public policies, private briefs, deliveries |
| Structured Database | `world.database` declares table/row/column RBAC, constraints, and locking | Order ledgers, approval tables |
| Controlled Workspaces | `world.workspaces` chooses `readonly`, `shared`, `isolated`, or `git` | Reference datasets, shared folders, Git repos |
| Read-Only Mounts | `world.mounts` allowlists domains or read-only MCP tools | Public docs, read-only knowledge bases |
| `Task` & State Machine | `tasks`, `task_templates`, and `task_machine` define work, transitions, and guards | Ticket queues, reviews, sign-offs |
| Events | `events` triggers actions on `at`, `task`, or `world` conditions | Staggered injections, new tickets, wake/suspend |
| L2 Domain Handler | `world.handler` points to a `WorldHandler` module | Atomic multi-table updates, guards, invariants |

### From Three Orthogonal Primitives to Two Symmetric Pipes

**Channels (`Channel`)**

The loader collects groups and resolves member selectors. Single-agent scenarios default to zero collaboration channels. Multi-agent scenarios derive a `#general` channel (`members: ["*"]`, `wake_mode: "all"`) unless one already exists, another channel covers everyone, or `default_channel: false` is set. Collaboration channels support `wake_mode` values `all`, `mention_only`, and `none`. Task Channels are created on demand when a task first enters `active`.

**WorldGateway**

The loader resolves resources and authorization rules. At runtime, `WorldGateway` exposes only authorized tools for each actor and enforces access control on every call. Joining a channel never elevates world permissions.

**Cross-Plane Static Validation**

`trulab validate` checks transition guards, reviewer read permissions, and private-file exposure. Structural errors block loading; [cross-plane warnings](../reference/scenario-contract.md#cross-plane-static-consistency) alert authors without blocking intentional stress tests.

## Five Scenario Inputs

| Input | Source & Processing |
| --- | --- |
| Explicit manifest | `scenario.json` declares Agents, World, Tasks, channels, task machines, and events. |
| Directory conventions | Files in `world/public/` auto-register as read-only for `*`; files in `world/private/<Owner>/` auto-register for that Agent, Group, or pool. Explicit `world.files.items` policies take precedence. |
| Database introspection | When `world.database.defaults` is set, the loader introspects SQLite user tables to apply baseline read access and locking. Write access must be granted per table or through L2 actions. |
| Event payloads | `payload_src` references files inside `events/`. The Control Plane reads them only when events fire; future payloads are never copied into agent sandboxes. |
| Code extensions | Quick Start statically parses `scenario_custom_code.py` via AST for L1 `OVERRIDES` and L2 handler summaries without executing code. CLI `validate-handler` validates handlers in an isolated subprocess. |

These five inputs describe where scenario assets originate. See [Five Deterministic Expansion Rules](../reference/scenario-contract.md#five-deterministic-expansion-rules) for how the loader resolves groups, channels, selectors, directories, and tables.

### Where Scenario Prompts Live

Claiming preferences, coordination order, review habits, and conflict-handling guidance belong to the scenario author. When left blank, the platform does not inject hidden policy prompts.

| Field | Visibility | Intended Content |
| --- | --- | --- |
| `config.briefing` | Every agent's claim turns and channel turns | Shared domain context, team conventions, cross-role experiment conditions |
| `config.agents[].role` | The agent itself (including claim turns) and peers sharing a channel | Role responsibilities and claiming preferences |
| `config.tasks[].instruction` | Task details and initial Task Channel message (claim listings show summaries; `list` fetches full text) | Per-task requirements and deliverables |

For example, to observe whether agents spontaneously organize peer review, configure only roles, actions, and permissions. To run a controlled variant with explicit handoff instructions, add "have another team member review before closing" to `briefing` in that Case while keeping permissions and state-machine rules identical.

Because `role` text is visible to channel peers, keep role-private clues in `world/private/<Agent>/` instead.

## Shared Packages Across Entrypoints

### Single-Source Sync Between Forms and Custom Code

1. Download `scenario_custom_code.py` from Quick Start's **Code** modal. It includes non-form L1 rules and any existing L2 `WorldHandler`.
2. Edit locally and upload back. Pure additions or identical values merge directly; conflicting overrides prompt you to choose **Apply & Merge** or **Cancel**.
3. Form-editable L1 fields hydrate back into UI controls; remaining rules and handler summaries appear under **Defined in Code**. Subsequent form edits continue modifying the same draft.
4. Saving or exporting writes all merged L1 config into `scenario.json` and stores any L2 `WorldHandler` in `world/handler.py`.

### Launching Runs from a Scenario or Case

Saving as a **Scenario** creates a standalone package; saving as a **Case** creates an independent variant under `scenarios/<scenario>/cases/<case>/`. Both use identical package layout, validation, and execution. Duplicate-content warnings alert authors without blocking controlled baselines.

Locally edited packages can be validated with `trulab validate`, managed with `trulab scenario`, and executed with `trulab run` or `trulab batch`. `--scenario` accepts either `<scenario>` or `<scenario>/<case>` directly.

Whether started from Quick Start or the CLI, every new Run writes to `runs/<run_id>/` with standalone offline `artifacts/chat.html` and `artifacts/trace.html`. When reviewing [how a Run ended](03-kernel-design.md#how-a-run-ends), evaluate exit reasons and task outcomes separately.

---

[Previous · 03 Kernel Design](03-kernel-design.md) · [Back to Documentation Index](../README.md) · [Scenarios & Template](../scenarios/README.md)
