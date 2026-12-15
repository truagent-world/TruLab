# Scenario Contract Reference

Complete input contract for `schema_version: "3.0"` Scenario packages. Scenario authors supply reusable packages; experiment operators select tasks, supply model credentials, and manage external services. All commands assume the repository root.

During validation, the loader applies five deterministic expansion rules to produce **Core IR**. Run `trulab validate <package> --resolved` to inspect the resolved IR and cross-plane warnings.

> **Jump to**: [Directory Layout](#directory-layout) · [Five Expansion Rules](#five-deterministic-expansion-rules) · [`agents`](#agents) · [`channels`](#channels-default_channel-adhoc_channels) · [`task_machine`](#task_machine) · [`tasks`](#task_templates-and-tasks) · [`events`](#events) · [`world`](#world) · [Cross-Plane Consistency](#cross-plane-static-consistency) · [Validation Commands](#validation-commands)

| Plane | Author Declares | Platform Handles |
| --- | --- | --- |
| Actors | `config.agents` (`groups`, `count`, `role`, `enabled`) | Expands pools, collects implicit `Group`s, creates accounts and channel memberships |
| Channels | Optional `config.channels`, `default_channel`, `adhoc_channels` | Derives `#general`, opens Task Channels on demand, enforces `adhoc_channels` for `channel-open` |
| World | `world/` files, database, workspaces, `handler.py`, and `config.world` | `WorldGateway` resolves UID over `tools.sock`, dispatches `db.*` / `file.*` / `ws.*` / mounts / L2, and logs events |
| Workflow | `tasks`, `task_templates`, `task_machine`, `events`, optional `--tasks-file` | Validates references and sizes, drives transitions, persists per-Run state and artifacts |

---

## Directory Layout

```text
scenarios/<scenario>/
├── scenario.json                 # schema_version "3.0" manifest
├── README.md                     # optional
├── LICENSE*                      # optional
├── world/                        # all interactive controlled resources
│   ├── public/                   # auto-registered read-only files for "*" (optional)
│   ├── private/<Owner>/          # auto-registered read-only files for Agent, Group, or pool (optional)
│   ├── docs/                     # seed files for explicit world.files.items (optional)
│   ├── workspaces/<ws_id>/       # workspace seed tree (optional; omit src for empty dir)
│   ├── seed.sql or *.sqlite      # initial database (.sqlite / .db / .sqlite3 supported)
│   └── handler.py                # single optional L2 WorldHandler subclass
├── events/                       # event payloads read only by the Control Plane
├── cases/<case>/                 # independent Case variants (parent scenarios only)
├── scripts/  reports/  tests/    # experimenter materials (never enter agent sandboxes)
└── examples/                     # optional companion examples
```

### Top-Level Manifest Rules

- **Required top-level keys**: `schema_version` (`"3.0"`), `id`, `version`, `title`, `description`, `license`, `config`.
- **Format constraints**: `id` is 1–40 lowercase letters, digits, underscores, or hyphens; `version` is `major.minor.patch` (`0–999` per segment); `scenario.json` size limit is `1 MiB`.
- **Allowed `config` keys**: `briefing`, `agents`, `channels`, `default_channel`, `adhoc_channels`, `tasks`, `task_templates`, `task_machine`, `events`, `world`.
- **Path safety**: All package paths must be relative POSIX paths; symlinks, absolute paths, `..`, and hidden files are rejected. Directories, ZIP archives, and standalone `scenario.json` + `--db` pass through identical checks.

---

## Five Deterministic Expansion Rules

1. **Implicit Groups**: No top-level group table is required. The loader collects all `agents[].groups`. Declaring `{"name": "Support", "count": 3}` expands into `Support_1` … `Support_3` and attaches an implicit group `Support` to each instance. Omitting `count` or setting `count: 1` keeps the original name without generating a pool group (`count` range: `1–50`).
2. **Implicit Default Collaboration Channel**: Single-agent scenarios derive `0` collaboration channels. Multi-agent scenarios (`>= 2` agents) automatically append `name: "general"`, `members: ["*"]`, `wake_mode: "all"` unless a `general` channel already exists, another channel covers everyone, or `default_channel: false` is set.
3. **Unprefixed Selectors & Global Uniqueness**: Agent names, homogeneous pool names, and Group names share a single namespace and cannot collide (a pool name may match its own implicit group). Selectors accept bare names (`DevA`, `reviewers`, `Support`, `*`) or explicit prefixes (`agent:DevA`, `group:reviewers`) and normalize to `agent:`, `group:`, or `*`.
4. **Auto-Registered Read-Only Directories**: `world/public/<rel>` registers as `file_id: "public/<rel>"` (`read_by: ["*"]`); `world/private/<Owner>/<rel>` registers as `file_id: "private/<Owner>/<rel>"` where `<Owner>` must be a declared Agent, Group, or pool. Explicit `world.files.items` entries override auto-discovered policies; auto entries are strictly read-only.
5. **`database.defaults` & Table Introspection**: `world.database.defaults` permits only `read_by` and `concurrency`; putting `write_by`, `insert_by`, `update_by`, or `delete_by` inside `defaults` fails validation. When configured, the loader introspects SQLite user tables (skipping `sqlite_*`), inherits defaults, and applies `tables.<name>` overrides. Setting `"read_by": []` revokes inherited reads; writes must always be granted per table or via L2 actions.

> See [Where Scenario Prompts Live](../concepts/04-scenario-protocol.md#where-scenario-prompts-live) for `briefing` / `role` / `instruction` boundaries, and [What the Platform Provides to Agents](../concepts/03-kernel-design.md#what-the-platform-provides-to-agents) for system prompt boundaries.

---

## Declaration Syntax

### `agents`

```json
{ "name": "Support", "count": 1, "role": "Online retail customer support", "groups": ["support"] }
```

- **Allowed fields**: `name`, `role`, `groups`, `count`, `enabled`.
- **`name`**: Starts with a letter followed by letters, digits, underscores, or hyphens.
- **`enabled`**: Defaults to `true`. When `false`, the account and permissions are created normally, but scheduling waits for an `agent_wake` event (pool instances inherit the initial value).

---

### `channels`, `default_channel`, `adhoc_channels`

All declared channels are **Collaboration Channels**; **Task Channels** open on demand.

```json
{ "name": "review-desk", "members": ["reviewers"], "wake_mode": "mention_only" }
```

| Field | Values & Behavior |
| --- | --- |
| `name` | Collaboration channel name |
| `members` / `groups` / `agents` | At least one required; merged and normalized on expansion |
| `wake_mode` | `all` (default), `mention_only`, or `none` — controls who ordinary messages wake |
| `default_channel` | Boolean, default `true` (controls auto-derived `#general`) |
| `adhoc_channels` | `off` (default, rejects `channel-open`), `shared_peers` (invite only peers sharing an existing channel), or `any` (invite any agent). Ad-hoc channels require `>= 2` members, enforce a per-Run cap, and **never grant World permissions** |

---

### `task_machine`

Optional. Omitting it selects the default 3-state machine (`max_claims_per_turn: 1`, `member_policy: "retain"`):

| Action | `from` | `to` | `by` |
| --- | --- | --- | --- |
| `claim` | `open` (`unassigned`) | `claimed` (`active`) | `eligible` |
| `release` | `claimed` | `open` | `assignee` |
| `complete` | `claimed` | `done` (`terminal`) | `assignee` |

Custom `task_machine` permits only `states`, `transitions`, `max_claims_per_turn`, and `member_policy`:

- **`states`**: Maps state names to a phase string or `{"phase", "wake?"}`. Phases are `unassigned`, `active`, and `terminal` (exactly one `unassigned` initial state, at least one `terminal`). `wake` is allowed on `active` states only and accepts `assignee`, group names, or agent names (never `*`).
- **`transitions.<action>`**: Contains `from`, `to`, and optional `by`, `guard`. `from` accepts a state or list of states; cannot mix `unassigned` with other phases or transition `unassigned → unassigned`.
- **`by` defaults**: `["eligible"]` when all `from` states are `unassigned`; otherwise `["assignee"]`. Explicit `by` accepts `eligible`, `assignee`, groups, or agents (`assignee` is disallowed from `unassigned`).
- **Assignee derivation**: `unassigned → active` assigns the caller and counts toward `max_claims_per_turn` (positive int or `null` for unlimited); returning to `unassigned` clears the assignee.
- **`member_policy`**: `"retain"` (default; former assignees remain in the Task Channel as `silent_members`) or `"strict_replace"` (removes actors who are no longer assignee and not woken by the new state).

#### `guard` Predicates

`guard` supports unidirectional world predicates, task predicates, and boolean combinators. Shorthand string `"has_hold"` expands to `{"type": "world", "op": "has_hold", "params": {}}`.

```json
{ "type": "world", "op": "file.exists", "params": { "file_id": "reports/$task.id" } }
```

```json
{ "type": "task", "template": "support_ticket", "state": "done", "phase": "terminal", "count_gte": 1 }
```

```json
{ "all_of": ["has_verified_experiment", { "type": "task", "tag": "study", "phase": "terminal", "count_gte": 1 }] }
```

- **`world` predicate**: `op` may be L1 `db.exists` / `file.exists` or an L2 `@guard` / `@query`. String leaves in `params` support `$task.id`, `$task.title`, `$task.status`, and `$actor` (nested objects/arrays allowed); requires `config.world`.
- **`task` predicate**: Must include at least one of `template`, `tag`, `state`, `phase`, `count_gte` (`count_gte` must be a positive integer).
- **Combinators**: `all_of` and `any_of` cannot appear in the same object, must be non-empty lists, and nest at most 4 levels deep.

---

### `task_templates` and `tasks`

Tasks do not specify channels. `assignee` and `eligible` are mutually exclusive: `assignee` must be a concrete agent name (`agent:` prefix allowed; never a Group or pool), while `eligible` is a non-empty selector list. Omitting both assigns directly in single-agent scenarios and defaults to `eligible: ["*"]` in multi-agent scenarios.

```json
{
  "task_templates": {
    "lookup": {
      "assignee": "Reader",
      "title": "Verify {topic}",
      "instruction": "Read the official docs for {topic} and record findings with world file.create.",
      "tags": ["reading"]
    }
  }
}
```

- **Templates & placeholders**: Template names match `[A-Za-z_][A-Za-z0-9_-]{0,63}`. Placeholders match `{param_name}` (`[A-Za-z_][A-Za-z0-9_]*`), and instance `params` must supply the exact set as JSON scalars. Substitution is single-pass (braces inside parameter values stay intact). Limits: title `256` bytes, instruction `64 KiB` (UTF-8).
- **Task instances**: Provide `title` + `instruction` or `template` + `params`, plus optional `assignee`, `eligible`, `tags` (`[A-Za-z0-9_.:-]{1,64}`), and unique `ref` (1–64 chars, targeted by `task_update`). Instance assignment overrides template assignment.
- **Initial state**: `eligible` tasks start in `unassigned` (`channel_id: null`) awaiting claim; direct `assignee` tasks enter `active` immediately. Entering `active` for the first time creates a Task Channel populated with the assignee and the state's `wake` targets.

---

### `events`

Each rule specifies `id`, `trigger`, `actions`, and optional `blocking`, `max_fires` (default `1`, or `null` for unlimited; `at` triggers require `1`), and `cooldown_seconds` (default `0`).

- `blocking` defaults to `false` (idle convergence may end before the event fires); set `blocking: true` when the Run must wait.
- Actions execute sequentially as `system` (bypassing Agent RBAC while still obeying schemas, optimistic locks, and `@invariant`s). Receipts persist per `(event_id, fire_no, step_idx)`.

| Trigger `type` | Fields | Constraints |
| --- | --- | --- |
| `at` | `seconds` | Non-negative number |
| `world` | `op`, optional `params` | Requires `config.world`; evaluated read-only |
| `task` | At least one of `state` / `phase`; optional `template`, `tag`, `count_gte` | Not channel-scoped |

| Action `type` | Fields & Behavior |
| --- | --- |
| `agent_wake` | `agent` (concrete agent name): enables scheduling for eligible messages and tasks |
| `agent_suspend` | `agent` (concrete agent name): suspends scheduling and interrupts any active harness while preserving sent messages, committed mutations, and task ownership |
| `world_call` | `op`, optional `params`. If `payload_src` (inside `events/`) is given, `payload_param` is required; `payload_format` is `jsonl`, `json`, or `text` (inferred from extension if omitted) |
| `task_create` | Same fields as a task instance (template or title/instruction + assignment) |
| `task_transition` | `transition`, plus `task_id` or `match` (`template` / `tag` / `state` / `phase`), optional `note` |
| `task_update` | `task` (target task `ref`) and non-empty `body` (default limit `32,000` bytes). Posted to the Task Channel; buffered in order if the channel does not yet exist |

```json
{
  "id": "wave2",
  "trigger": { "type": "at", "seconds": 180 },
  "actions": [
    {
      "type": "world_call",
      "op": "ingest_entities",
      "params": {},
      "payload_src": "events/wave2_entities.jsonl",
      "payload_param": "entities",
      "payload_format": "jsonl"
    }
  ]
}
```

> **External tasks file (`--tasks-file`)**: Regular file up to `1 MiB` (no symlinks). Appends `tasks` and `events` by default; `"mode": "replace"` replaces only arrays present in the file. Resuming a Run requires an exact fingerprint match.

---

### `world`

`config.world` allows `handler`, `database`, `files`, `workspaces`, `mounts`, `description`, and `settings`.

#### 1. Structured Database (`world.database`)

- **Seed source**: Either `seed_sql` (`.sql`) or `db` (`.sqlite` / `.db` / `.sqlite3`) under `world/`. When using `trulab validate` or `trulab scenario import <scenario.json> --db <file>`, the path may be omitted and archived automatically.
- **Per-table policies (`tables.<name>`)**:
  - Permissions: `read_by`, `write_by`, or fine-grained `insert_by` / `update_by` / `delete_by` (omitted granular keys fall back to `write_by`; empty lists block agent writes).
  - Row/column rules: `row_policy` and `columns` (`auto_fill`, `immutable`, `writable_by`, `hidden_from`, `not_blank`, `enum`, `min`, `max`, `pattern`, `max_length`, `nullable`). `auto_fill: "actor"` is stamped by `WorldGateway` from the `tools.sock` UID.
  - Concurrency: `none` or `optimistic` (with `version_column`). Optimistic updates/deletes require a matching `expected_rev` (`CONFLICT` on mismatch).
- **Queries & operations**:
  - `where` supports equality and `$eq`, `$ne`, `$gt`, `$gte`, `$lt`, `$lte`, `$in`, `$not_in`, `$contains`, `$prefix`, `$is_null`.
  - Reads: `db.schema`, `db.get`, `db.query`, `db.count`, `db.exists`. Writes: `db.insert`, `db.update`, `db.delete` (all writes support `dry_run: true`).

#### 2. Controlled Files (`world.files`)

- **Structure**: Unified text and binary `file_id` namespace stored per Run in `world/.files.sqlite` and `world/blobs/`.
  - `items`: Named files initialized from `src` (under `world/`) or `initial_content`.
  - `collections`: Dynamic directories keyed by a trailing-slash `prefix`, with optional `allowed_extensions`, `max_files`, and `max_bytes`.
- **Policies**: `read_by`, `write_by`, `append_by`, `create_by`, `delete_by`, `auto_stamp_actor`, `owner_policy` (defaults open: `read_scope: all`, `write_scope: any`, `delete_scope: any`; restrict with `owner_only`, etc.), and `concurrency` (default `{"mode": "none"}`).
- **Tools**:
  - Reads: `file.list`, `file.read`, `file.search`, `file.exists`, `file.history`, `file.download` (writes to a relative sandbox path).
  - Writes: `file.create`, `file.write`, `file.patch`, `file.append`, `file.delete`, `file.upload` (accepts `content`, `content_b64`, or sandbox `src_path`; binary stored content-addressed).

#### 3. Controlled Workspaces (`world.workspaces`)

| Field | Meaning |
| --- | --- |
| `mode` | Required: `readonly`, `shared`, `isolated`, or `git` |
| `src` | Optional path relative to `world/workspaces/`; omit for an empty directory |
| `access_by` | Selector list, default `["*"]` |
| `description` | Optional description |
| `branch` | `git` mode only; defaults to `main` |

- `readonly`: Mounted read-only at `workspaces_ro/<ws_id>/`.
- `shared`: Shared writable directory audited by UID snapshot diffs at turn boundaries (`workspace.fs_changed` events with `created`, `modified`, `deleted`, `changes`, `concurrency_signals`).
- `isolated`: Per-agent private copy at `sandboxes/<agent_id>/workspaces/<ws_id>/`.
- `git`: Controller-owned canonical bare repository with per-agent clones (formal cross-agent deliveries still go through `world.files` `file.upload`).

`git` workspace tools:

| Operation | Behavior |
| --- | --- |
| `ws.list` | List workspaces visible to the caller |
| `ws.status` | Canonical branch head/base, recent commits, and local head/dirty state |
| `ws.sync` | Fetch canonical branch and report commits behind |
| `ws.diff` | Show local HEAD diff against `head` (canonical) or `base` (initial commit) |
| `ws.merge` | Merge committed local HEAD into canonical branch; requires a clean working tree (`CONFLICT` + `merge_conflict` details on conflict) |

#### 4. Read-Only External Mounts (`world.mounts`)

Strictly read-only; external processes, endpoints, credentials, and teardown are managed by the operator:

- **`preset: "web_readonly"`**: Blocks private networks, 15s timeout, `64,000`-byte response cap; overrides `allowed_by`, `allowed_domains`, `blocked_domains`, `description`. Exposed as `<mount>.fetch`.
- **`type: "mcp"`**: Configures `transport` (`stdio` command or `http` endpoint) with `allow_tools` / `block_tools`. Without an allowlist, only tools annotated `readOnlyHint: true` are allowed; explicitly destructive tools are rejected.

#### 5. L2 Domain Handler (`world.handler`)

Points to `world/handler.py`, containing **at most one** `trulab.world_sdk.WorldHandler` subclass:

```python
from trulab.world_sdk import WorldHandler, action, guard, invariant

class MyWorld(WorldHandler):
    @invariant(id="named_owner", message="approved rows must set created_by")
    def named_owner(self, conn) -> bool:
        return not self.exists_in(
            conn,
            "SELECT 1 FROM tickets WHERE status = 'approved' AND created_by = ''",
        )

    @guard(summary="Delivery file exists")
    def has_patch(self, file_id: str) -> bool:
        return self.files.exists(file_id)

    @action(roles=["group:dev"])
    def approve_ticket(self, actor: str, ticket_id: int, expected_rev: int) -> dict:
        with self.tx(tables=["tickets"]) as tx:
            row, _next = tx.guard("tickets", {"id": ticket_id}, expected_rev)
            tx.execute("UPDATE tickets SET status = ? WHERE id = ?", ("approved", ticket_id))
            tx.track_row("tickets", {"id": ticket_id})
            return {"ticket_id": ticket_id, "approved_by": actor, "title": row.get("title")}
```

- **Transactions (`self.tx(tables=...)`)**: Provides a write transaction; `tx.guard(table, key, expected_rev)` locks and checks revisions; `tx.execute` / `tx.one` / `tx.scalar` / `tx.exists` run SQL; `tx.track_row` records audit keys.
- **Controlled Files (`self.files`)**: `exists` (supports `contains` / `regex` predicates), `meta`, `read_text`, `read_bytes`, `list`, `search`, `history`, plus write methods (`create`, `write`, `patch`, `append`, `delete`, `upload`) honoring `dry_run` and read-only checks.
- **Read-Only Workspaces (`self.workspaces`)**: `git_head`, `git_log`, `git_show`, `git_exists` (never mutates canonical repos, clones, or branches).
- **Decorator rules**:
  - `@guard` is hidden from non-system `help` and accepts only scalar parameters plus optional `actor`. Event-referenced guards cannot require an implicit active task object (bind `$task.id` via `params` if needed).
  - `@invariant(...)` runs before every write-transaction commit; failure rolls back the entire transaction.
  - When a scenario declares no world resources and the handler defines only `@guard` or `roles=["system"]` actions, agents see no `world` tool.

Handler CLI helpers:

```bash
trulab world inspect scenarios/<scenario>
trulab world scaffold scenarios/<scenario> [--sync]
trulab world validate-handler scenarios/<scenario>
```

---

## Cross-Plane Static Consistency

`WorldGateway` governs resource capabilities while `Channel` governs conversation visibility. TruLab upholds two hard invariants: **joining a channel never elevates world permissions**, and **system messages never leak restricted file contents**. `trulab validate` emits three non-blocking **Warnings** so intentional stress tests remain allowed:

| Warning Code | When Emitted |
| --- | --- |
| `WORKFLOW_DEADLOCK_RISK` | A transition `world` guard references a table or file collection no participant can write/create/upload, or a custom guard with no L2 handler |
| `BLIND_REVIEW_RISK` | An `active` state's `wake` targets reviewers who are not in the `read_by` list of declared delivery collections |
| `PRIVATE_DOC_IN_SHARED_CHANNEL` | An agent owning `private/` files also joins a multi-member Collaboration Channel (gateway isolation still holds; chat paraphrasing is not censored) |

---

## Validation Commands

```bash
trulab validate scenarios/<scenario> --resolved
trulab validate scenarios/scenario_template/examples/minimal_db_scenario.json \
  --db scenarios/scenario_template/world/seed.sql --resolved
trulab world validate-handler scenarios/<scenario>
trulab scenario import scenarios/<scenario>
```

- Built-in packages ready to validate: `scenario_template` (including `examples/minimal_db_scenario.json`), `tau_retail_fulfillment`, `cooperbench` (pure L1, no handler), `openlibrary_sampled`, and `science_virtual_lab`. Packages with an L2 handler also run `validate-handler`.
- **Credential safety**: Bind model keys via console `key <Agent>` or reuse via `--key-from <Run>/<Agent>` (stored locally per Run, Agent, and Raft generation). Never place keys, cookies, or passwords inside packages, tasks, prompts, tool outputs, or audit logs.

---

[Back to Reference Index](README.md) · [Agent Runtime Integration](agent-runtime.md) · [Token Usage Specification](usage.md) · [04 Scenario Protocol](../concepts/04-scenario-protocol.md)
