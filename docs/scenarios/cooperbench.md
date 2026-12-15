# cooperbench: CooperBench

A **pure-L1** coding benchmark (zero custom Python handler) where two developers start from the same `pallets/jinja` commit, receive separate private feature specs whose edits naturally overlap, coordinate in `#engineering`, and integrate their branches via Git.

![CooperBench Scenario Diagram](../assets/scenario-cooperbench.svg)

## Provenance

- **Data**: Feature briefs and Git baseline come from CooperBench (MIT), pairing two Jinja internationalization features likely to collide in shared files.
- **Workflow**: Mirrors real multi-developer Git collaboration — isolated clones → `#engineering` interface alignment → `ws.sync` / `ws.merge` conflict resolution → formal test report upload.

## Agents

Two developers with separate private briefs (no extra groups):

| Agent | Private Brief | Role |
| --- | --- | --- |
| `DevA` | `private/DevA/feature.md` | Implement LRU caching for Jinja translations, coordinate shared edits, merge via Git, upload test report |
| `DevB` | `private/DevB/feature.md` | Implement translation message versioning, coordinate shared edits, merge via Git, upload test report |

**Collaboration Channel (1)**: `#engineering` (`*`, `all`) for agreeing on shared interfaces and merge order, plus one Task Channel per task.

## Tasks

- **State machine**: Default 3-state machine (`open → claimed → done`). Both tasks start assigned directly (`DevA`, `DevB`) with no scheduled events.
- **Done criteria**: Resolve any Git merge conflicts against canonical `main`, upload test reports (`submissions/DevA.md`, `submissions/DevB.md`) and optional `.patch` files via `file.upload`, and call `complete`.

## World (Pure L1)

No `world/handler.py` is used:

- **Git Workspace**: `world.workspaces.jinja` (`mode: "git"`, `branch: "main"`, `access_by: ["*"]`). The controller owns a canonical bare repo while each developer works in an isolated clone using `ws.list`, `ws.status`, `ws.diff`, `ws.sync`, and `ws.merge` (returns `CONFLICT` with details if dirty or conflicting).
- **Controlled Files**: Read-only `public/repository.md`, private `private/DevA/feature.md` and `private/DevB/feature.md`, and shared read/write `submissions/` (`.md` and `.patch`).

---

[Scenarios Index](README.md) · [04 Scenario Protocol](../concepts/04-scenario-protocol.md) · [Scenario Contract](../reference/scenario-contract.md)
