# Scenario Contract Reference

Complete input contract for `schema_version: "3.0"` Scenario packages. Authors define reusable packages; operators pick tasks, supply model credentials, and run services. All commands assume the repository root.

During validation, TruLab applies five deterministic expansion rules to build **Core IR**. Run `trulab validate <package> --resolved` anytime to see the exact expanded result and any cross-plane warnings.

> **Jump to**: [Directory Layout](#directory-layout) · [Five Expansion Rules](#five-deterministic-expansion-rules) · [`agents`](#agents) · [`channels`](#channels-default_channel-adhoc_channels) · [`task_machine`](#task_machine) · [`tasks`](#task_templates-and-tasks) · [`events`](#events) · [`world`](#world) · [Cross-Plane Consistency](#cross-plane-static-consistency) · [Validation Commands](#validation-commands)

| Plane | What You Declare | What TruLab Handles |
| --- | --- | --- |
| Actors | `config.agents` (`groups`, `count`, `role`, `enabled`) | Expands pools, collects implicit `Group`s, wires accounts & channel membership |
| Channels | Optional `config.channels`, `default_channel`, `adhoc_channels` | Derives `#general`, opens Task Channels on demand, enforces `adhoc_channels` |
| World | `world/` files, DB, workspaces, `handler.py`, `config.world` | `WorldGateway` resolves UID via `tools.sock`, dispatches `db.*`/`file.*`/`ws.*`/mounts/L2, logs calls |
| Workflow | `tasks`, `task_templates`, `task_machine`, `events`, `--tasks-file` | Validates references & limits, drives state transitions, persists Run artifacts |

---

## Directory Layout

```text
scenarios/<scenario>/
├── scenario.json                 # schema_version "3.0" manifest
├── README.md                     # optional
├── LICENSE*                      # optional
├── world/                        # interactive controlled resources
│   ├── public/                   # auto-registered read-only for "*" (optional)
│   ├── private/<Owner>/          # auto-registered read-only for Agent, Group, or pool (optional)
│   ├── docs/                     # seed files for explicit world.files.items (optional)
│   ├── workspaces/<ws_id>/       # workspace seed tree (optional; omit src for empty dir)
│   ├── seed.sql or *.sqlite      # initial database (.sqlite / .db / .sqlite3 supported)
│   └── handler.py                # optional single L2 WorldHandler subclass
├── events/                       # event payloads (Control Plane only)
├── cases/<case>/                 # independent Case variants (parent scenarios only)
├── scripts/  reports/  tests/    # experimenter materials (never enter agent sandboxes)
└── examples/                     # optional companion examples
```

### Manifest Basics

- **Required top-level keys**: `schema_version` (`"3.0"`), `id`, `version`, `title`, `description`, `license`, `config`.
- **Limits**: `id` is 1–40 chars (`[a-z0-9_-]`); `version` is `major.minor.patch` (`0–999` each); max `scenario.json` size is `1 MiB`.
- **Allowed `config` keys**: `briefing`, `agents`, `channels`, `default_channel`, `adhoc_channels`, `tasks`, `task_templates`, `task_machine`, `events`, `world`.
- **Path safety**: Relative POSIX paths only — no symlinks, absolute paths, `..`, or hidden files. Directories, ZIPs, and standalone `scenario.json` + `--db` go through the exact same validator.

---

## Five Deterministic Expansion Rules

1. **Implicit Groups**: No separate group table needed. TruLab collects every `agents[].groups`. Setting `{"name": "Support", "count": 3}` expands to `Support_1` … `Support_3` and tags each with an implicit group `Support`. Omitting `count` or setting `1` keeps the bare name (`count`: `1–50`).
2. **Default Collaboration Channel**: Single-agent scenarios derive `0` collaboration channels. Multi-agent scenarios (`>= 2`) auto-add `general` (`members: ["*"]`, `wake_mode: "all"`) unless `general` exists, another channel covers everyone, or `default_channel: false`.
3. **Unprefixed Selectors & Global Uniqueness**: Agent names, pool names, and Group names share one namespace and cannot collide (a pool may match its own implicit group). Selectors accept bare names (`DevA`, `reviewers`, `Support`, `*`) or explicit prefixes (`agent:`, `group:`).
4. **Auto-Registered Read-Only Directories**: `world/public/<rel>` registers as `public/<rel>` (`read_by: ["*"]`); `world/private/<Owner>/<rel>` registers as `private/<Owner>/<rel>` where `<Owner>` is a declared Agent, Group, or pool. Explicit `world.files.items` override auto entries; auto entries are strictly read-only.
5. **`database.defaults` & Table Introspection**: `world.database.defaults` allows only `read_by` and `concurrency` (putting write keys in `defaults` fails validation). When set, TruLab introspects SQLite user tables (skipping `sqlite_*`), applies defaults, and merges `tables.<name>` overrides. Set `"read_by": []` to revoke inherited reads; writes always require per-table rules or L2 actions.

> For prompt boundaries, see [Where Scenario Prompts Live](../concepts/04-scenario-protocol.md#where-scenario-prompts-live) and [What the Platform Provides to Agents](../concepts/03-kernel-design.md#what-the-platform-provides-to-agents).

---

## Declaration Syntax

### `agents`

```json
{ "name": "Support", "count": 1, "role": "Online retail customer support", "groups": ["support"] }
```

- **Allowed fields**: `name`, `role`, `groups`, `count`, `enabled`.
- **`name`**: Starts with a letter, followed by letters, digits, `_`, or `-`.
- **`enabled`**: Defaults to `true`. If `false`, the account and permissions exist from the start, but scheduling waits for an `agent_wake` event (inherited by pool instances).

---

### `channels`, `default_channel`, `adhoc_channels`

Declared channels are **Collaboration Channels**; **Task Channels** open on demand.

```json
{ "name": "review-desk", "members": ["reviewers"], "wake_mode": "mention_only" }
```

| Field | Values & Behavior |
| --- | --- |
| `name` | Collaboration channel name |
| `members` / `groups` / `agents` | At least one required; merged and normalized during expansion |
| `wake_mode` | `all` (default), `mention_only`, or `none` — who ordinary messages wake |
| `default_channel` | Boolean, default `true` (controls auto-derived `#general`) |
| `adhoc_channels` | `off` (default), `shared_peers` (invite peers sharing an existing channel), or `any` (invite anyone). Requires `>= 2` members, enforces a per-Run cap, and **never grants World permissions** |

---

### `task_machine`

Optional. Omit it to use the default 3-state machine (`max_claims_per_turn: 1`, `member_policy: "retain"`):

| Action | `from` | `to` | `by` |
| --- | --- | --- | --- |
| `claim` | `open` (`unassigned`) | `claimed` (`active`) | `eligible` |
| `release` | `claimed` | `open` | `assignee` |
| `complete` | `claimed` | `done` (`terminal`) | `assignee` |

Custom `task_machine` allows `states`, `transitions`, `max_claims_per_turn`, and `member_policy`:

- **`states`**: Maps state names to a phase (`unassigned`, `active`, `terminal`) or `{"phase", "wake?"}`. Exactly one `unassigned` initial state and at least one `terminal` state. `wake` is valid on `active` states only (`assignee`, groups, or agents; never `*`).
- **`transitions.<action>`**: Requires `from`, `to`, plus optional `by`, `guard`. `from` accepts a state or list; cannot mix `unassigned` with other phases or loop `unassigned → unassigned`.
- **`by` defaults**: `["eligible"]` from `unassigned`; `["assignee"]` otherwise. Explicit `by` accepts `eligible`, `assignee`, groups, or agents (no `assignee` from `unassigned`).
- **Assignee & claims**: `unassigned → active` assigns the caller and counts toward `max_claims_per_turn` (positive int or `null` for unlimited); returning to `unassigned` clears the assignee.
- **`member_policy`**: `"retain"` (default; former assignees stay as `silent_members`) or `"strict_replace"` (removes actors no longer assigned or woken).

#### `guard` Predicates

Supports world predicates, task predicates, and `all_of` / `any_of` combinators. A shorthand string `"has_hold"` expands to `{"type": "world", "op": "has_hold", "params": {}}`.

```json
{ "type": "world", "op": "file.exists", "params": { "file_id": "reports/$task.id" } }
```

```json
{ "type": "task", "template": "support_ticket", "state": "done", "phase": "terminal", "count_gte": 1 }
```

```json
{ "all_of": ["has_verified_experiment", { "type": "task", "tag": "study", "phase": "terminal", "count_gte": 1 }] }
```

- **`world` predicate**: L1 `db.exists` / `file.exists` or an L2 `@guard` / `@query`. String leaves in `params` expand `$task.id`, `$task.title`, `$task.status`, and `$actor`; requires `config.world`.
- **`task` predicate**: Needs at least one of `template`, `tag`, `state`, `phase`, `count_gte` (positive int).
- **Combinators**: `all_of` and `any_of` are mutually exclusive per object, non-empty, and nest up to 4 levels deep.

---

### `task_templates` and `tasks`

Tasks never specify channels. `assignee` (concrete agent name, never a group/pool) and `eligible` (non-empty selector list) are mutually exclusive; omitting both assigns directly in single-agent scenarios and defaults to `eligible: ["*"]` in multi-agent ones.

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

- **Templates**: Names match `[A-Za-z_][A-Za-z0-9_-]{0,63}`; placeholders `{param_name}` (`[A-Za-z_][A-Za-z0-9_]*`) require exact scalar matches in `params` (single-pass substitution). Limits: title `256` bytes, instruction `64 KiB` UTF-8.
- **Instances**: Supply `title` + `instruction` or `template` + `params`, plus optional `assignee`, `eligible`, `tags` (`[A-Za-z0-9_.:-]{1,64}`), and unique `ref` (1–64 chars, targeted by `task_update`). Instance assignment overrides template assignment.
- **Initial state**: `eligible` tasks start `unassigned` (`channel_id: null`); direct `assignee` tasks start `active` and open a Task Channel for the assignee and the state's `wake` targets.

---

### `events`

Each event defines `id`, `trigger`, `actions`, plus optional `blocking` (default `false`), `max_fires` (default `1`, or `null` for unlimited; `at` requires `1`), and `cooldown_seconds` (default `0`).

Actions run sequentially as `system` (bypassing agent RBAC while still enforcing schemas, optimistic locks, and `@invariant`s), with receipts persisted per `(event_id, fire_no, step_idx)`. Set `"blocking": true` if idle convergence must wait for the event.

| Trigger `type` | Fields | Notes |
| --- | --- | --- |
| `at` | `seconds` | Non-negative number |
| `world` | `op`, optional `params` | Requires `config.world`; read-only |
| `task` | At least `state` or `phase`; optional `template`, `tag`, `count_gte` | Global across tasks |

| Action `type` | Fields & Behavior |
| --- | --- |
| `agent_wake` | `agent`: enables scheduling for eligible messages and tasks |
| `agent_suspend` | `agent`: pauses scheduling and stops any active turn (preserves committed work and task ownership) |
| `world_call` | `op`, optional `params`. With `payload_src` (inside `events/`), `payload_param` is required; `payload_format` is `jsonl`, `json`, or `text` |
| `task_create` | Same shape as a task instance |
| `task_transition` | `transition`, plus `task_id` or `match` (`template`/`tag`/`state`/`phase`), optional `note` |
| `task_update` | `task` (`ref`) and non-empty `body` (default `32,000`-byte limit); buffered until the Task Channel exists |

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

> **External `--tasks-file`**: Regular file up to `1 MiB` (no symlinks). Appends `tasks` and `events` by default; `"mode": "replace"` replaces only arrays present. Resuming a Run requires a matching fingerprint.

---

### `world`

Allowed keys: `handler`, `database`, `files`, `workspaces`, `mounts`, `description`, `settings`.

#### 1. Structured Database (`world.database`)

- **Seed**: `seed_sql` (`.sql`) or `db` (`.sqlite` / `.db` / `.sqlite3`) under `world/` (may be omitted when passing `--db <file>` to `validate` / `scenario import`).
- **Per-table policies (`tables.<name>`)**:
  - Permissions: `read_by`, `write_by`, or granular `insert_by` / `update_by` / `delete_by` (omitted granular keys fall back to `write_by`; `[]` blocks agent writes).
  - Row/column rules: `row_policy` and `columns` (`auto_fill`, `immutable`, `writable_by`, `hidden_from`, `not_blank`, `enum`, `min`, `max`, `pattern`, `max_length`, `nullable`). `auto_fill: "actor"` is stamped by `WorldGateway` from the `tools.sock` UID.
  - Concurrency: `none` or `optimistic` (`version_column`; mismatched `expected_rev` returns `CONFLICT`).
- **Tools**: `where` supports equality and `$eq`, `$ne`, `$gt`, `$gte`, `$lt`, `$lte`, `$in`, `$not_in`, `$contains`, `$prefix`, `$is_null`. Reads: `db.schema`, `db.get`, `db.query`, `db.count`, `db.exists`. Writes: `db.insert`, `db.update`, `db.delete` (all support `dry_run: true`).

#### 2. Controlled Files (`world.files`)

- **Storage**: Unified text/binary `file_id` namespace per Run (`world/.files.sqlite` + `world/blobs/`).
  - `items`: Named files from `src` (under `world/`) or `initial_content`.
  - `collections`: Dynamic directories with trailing-slash `prefix`, plus optional `allowed_extensions`, `max_files`, `max_bytes`.
- **Policies**: `read_by`, `write_by`, `append_by`, `create_by`, `delete_by`, `auto_stamp_actor`, `owner_policy` (defaults open: `read_scope: all`, `write_scope: any`, `delete_scope: any`; restrict with `owner_only`, etc.), and `concurrency` (default `none`).
- **Tools**: Reads `file.list`, `file.read`, `file.search`, `file.exists`, `file.history`, `file.download`. Writes `file.create`, `file.write`, `file.patch`, `file.append`, `file.delete`, `file.upload` (`content`, `content_b64`, or sandbox `src_path`).

#### 3. Controlled Workspaces (`world.workspaces`)

| Field | Meaning |
| --- | --- |
| `mode` | Required: `readonly`, `shared`, `isolated`, or `git` |
| `src` | Optional seed path under `world/workspaces/` (omit for empty dir) |
| `access_by` | Selector list, default `["*"]` |
| `description` | Optional description |
| `branch` | `git` mode only (default `main`) |

- `readonly`: Mounted read-only at `workspaces_ro/<ws_id>/`.
- `shared`: Shared writable tree audited via UID diffs at turn boundaries (`workspace.fs_changed`).
- `isolated`: Per-agent copy at `sandboxes/<agent_id>/workspaces/<ws_id>/`.
- `git`: Controller-owned canonical bare repo + per-agent clones (`ws.list`, `ws.status`, `ws.sync`, `ws.diff`, `ws.merge` — returns `CONFLICT` with `merge_conflict` details on conflict). Formal deliveries still use `file.upload`.

#### 4. Read-Only External Mounts (`world.mounts`)

Strictly read-only; operators manage external processes, endpoints, and credentials:

- **`preset: "web_readonly"`**: Blocks private networks, 15s timeout, `64,000`-byte cap; supports `allowed_by`, `allowed_domains`, `blocked_domains`, `description`. Exposed as `<mount>.fetch`.
- **`type: "mcp"`**: `transport` (`stdio` or `http`) with `allow_tools` / `block_tools`. Without an allowlist, only `readOnlyHint: true` tools are allowed; destructive tools are rejected.

#### 5. L2 Domain Handler (`world.handler`)

Points to `world/handler.py` containing **at most one** `trulab.world_sdk.WorldHandler` subclass:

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

- **`self.tx(tables=...)`**: Write transaction with `tx.guard(table, key, expected_rev)`, `tx.execute`, `tx.one`, `tx.scalar`, `tx.exists`, `tx.track_row`.
- **`self.files`**: `exists` (`contains`/`regex`), `meta`, `read_text`, `read_bytes`, `list`, `search`, `history`, plus write helpers (`create`, `write`, `patch`, `append`, `delete`, `upload`) honoring `dry_run` and read-only checks.
- **`self.workspaces`**: Read-only `git_head`, `git_log`, `git_show`, `git_exists`.
- **Decorators**: `@guard` is hidden from agent `help` and takes scalar params + optional `actor`. `@invariant` runs before every write commit and rolls back on failure. If a scenario has no world resources and only `@guard` or `roles=["system"]` actions, agents see no `world` tool.

```bash
trulab world inspect scenarios/<scenario>
trulab world scaffold scenarios/<scenario> [--sync]
trulab world validate-handler scenarios/<scenario>
```

---

## Cross-Plane Static Consistency

TruLab upholds two hard invariants: **joining a channel never grants World permissions**, and **system messages never leak restricted files**. `trulab validate` also emits three non-blocking warnings so intentional stress tests remain possible:

| Warning | Trigger Condition |
| --- | --- |
| `WORKFLOW_DEADLOCK_RISK` | A transition `world` guard checks a table or collection no participant can write/create/upload, or references a custom guard without an L2 handler |
| `BLIND_REVIEW_RISK` | An `active` state's `wake` wakes reviewers who lack `read_by` on declared delivery collections |
| `PRIVATE_DOC_IN_SHARED_CHANNEL` | An agent with `private/` files also joins a multi-member Collaboration Channel (gateway isolation holds; chat paraphrasing is not censored) |

---

## Validation Commands

```bash
trulab validate scenarios/<scenario> --resolved
trulab validate scenarios/scenario_template/examples/minimal_db_scenario.json \
  --db scenarios/scenario_template/world/seed.sql --resolved
trulab world validate-handler scenarios/<scenario>
trulab scenario import scenarios/<scenario>
```

> **Credential safety**: Bind model keys via `key <Agent>` or `--key-from <Run>/<Agent>` — never embed keys, cookies, or passwords in packages, tasks, prompts, or tool outputs.

---

[Reference Index](README.md) · [Token Usage](usage.md) · [04 Scenario Protocol](../concepts/04-scenario-protocol.md)
