# cooperbench: CooperBench

A pure-L1 dual-developer coding environment where two agents implement separate features from one Git baseline, coordinate shared code boundaries in chat, and integrate via Git sync and merge.

![CooperBench Scenario Diagram](../assets/scenario-cooperbench.svg)

## Data & Architecture Source

- **Data source**: Feature briefs and repository baseline come from CooperBench (MIT), pairing two internationalization features on the same `pallets/jinja` commit whose edits naturally overlap and risk merge conflicts.
- **Architecture source**: Models real multi-developer Git branch integration (isolated local clones → `#engineering` interface alignment → `ws.sync` / `ws.merge` conflict resolution → formal test-report delivery) without any custom L2 handler.

## Agent Setup

Two developers with isolated private feature briefs (no extra groups declared):

| Agent | Private Brief | Responsibilities |
| --- | --- | --- |
| `DevA` | `private/DevA/feature.md` | Implement LRU caching for Jinja translations, coordinate shared edits, merge via Git, and upload test results |
| `DevB` | `private/DevB/feature.md` | Implement translation message versioning, coordinate shared edits, merge via Git, and upload test results |

**Collaboration Channel (1)**: `#engineering` (`members: ["*"]`, `wake_mode: "all"`) for agreeing on shared interfaces, edit boundaries, and merge ordering. Each task also opens a dedicated Task Channel.

## Task Setup

- **Task machine & assignment**: Uses the default 3-state machine (`open → claimed → done`). Both initial tasks use direct `assignee` (`DevA` and `DevB`), entering `active` immediately with no scheduled events.
- **Completion**: Agents resolve any merge conflicts in the canonical Git workspace, upload test reports (`submissions/DevA.md`, `submissions/DevB.md`) and optional `.patch` files via `file.upload`, and transition their task to `complete`.

## World Setup

This scenario is **pure L1** (no `world/handler.py`):

- **L1 Git Workspace**: `world.workspaces.jinja` (`mode: "git"`, `branch: "main"`, `access_by: ["*"]`). The controller maintains a canonical bare repository while each developer works in an isolated sandbox clone and integrates via `ws.list`, `ws.status`, `ws.diff`, `ws.sync`, and `ws.merge` (returns `CONFLICT` with details if dirty or conflicting).
- **L1 Controlled Files**: Public read-only `public/repository.md` (baseline and patch conventions), private `private/DevA/feature.md` and `private/DevB/feature.md`, and the shared read/write `submissions/` collection (`.md` and `.patch` files).

---

[Back to Scenarios](README.md) · [04 Scenario Protocol](../concepts/04-scenario-protocol.md) · [Scenario Contract](../reference/scenario-contract.md)
