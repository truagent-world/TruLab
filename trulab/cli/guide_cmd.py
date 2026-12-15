"""Built-in CLI help guide (`trulab guide [topic]`) — CLI counterpart to the Web UI '?' help."""
from __future__ import annotations

import argparse

TOPICS: dict[str, tuple[str, str]] = {
    "quickstart": (
        "End-to-end CLI workflow: create/import scenarios, run experiments, inspect results",
        """TruLab CLI Quickstart
=====================
TruLab is the core kernel & CLI of the TruAgent ecosystem. Every experiment
needs a valid Scenario package (cloned from truagent-world/Scenarios, created
via `trulab scenario init`, or imported via `trulab scenario import`).

1. Check readiness:
     python3 tools/check_env.py --mode cli --strict

2. Get or create a Scenario:
     # Option A: clone the official Scenarios pack beside TruLab
     git clone https://github.com/truagent-world/Scenarios ../Scenarios
     # Option B: create a minimal Scenario directly from CLI
     trulab scenario init my_lab --with-agent Editor --with-agent Reviewer \\
       --with-task "Draft and review the target record" --with-file ./notes.md --custom_code
     # Option C: import an existing package directory or ZIP
     trulab scenario import /path/to/scenario.zip

3. Inspect, extend via Code Escape Hatch, and branch Cases:
     trulab scenario list
     trulab scenario show my_lab
     trulab scenario code export my_lab --out ./custom_code.py
     trulab scenario code apply my_lab ./custom_code.py
     trulab scenario case clone my_lab --out ./work_variant
     trulab scenario case save ./work_variant --as my_lab/variant_a

4. Run controlled experiments:
     trulab run DemoRun --scenario my_lab/variant_a --non-interactive --idle-timeout 30 --duration 600
     trulab batch plans/batch.json

5. Inspect canonical Run artifacts in the terminal (or with Frontend):
     trulab runs show DemoRun
     trulab runs chat DemoRun
     trulab runs trace DemoRun
     trulab report DemoRun
     trulab view DemoRun          # optional: requires truagent-world/Frontend

More help topics: trulab guide <topic>
  scenario | agents | world | tasks | custom-code | runs | artifacts | troubleshooting""",
    ),
    "scenario": (
        "Scenarios, Cases, `scenario init`, `scenario show`, and catalog discovery",
        """Scenarios & Cases
=================
- Scenario: A reusable v3.0 environment package.
- Case:     An independent variant saved under a parent Scenario (`<scenario>/<case>`),
            so you can change one variable at a time without touching the baseline.
- Run:      One isolated execution saved under `runs/<run_id>/`.

Catalog Discovery:
  TruLab requires at least one Scenario stored outside the TruLab repository:
    1. TRULAB_SCENARIOS_DIR environment variable (must point outside TruLab)
    2. Default sibling directory ../Scenarios beside TruLab (auto-created by init)
  TruLab never reads or creates scenarios inside the TruLab repository directory itself.

Minimal Creation (`trulab scenario init`):
  trulab scenario init <name> \\
    --with-agent <Name>          # repeatable (at least one required)
    --with-task "<Description>"  # repeatable (at least one required)
    [--with-file <path>]         # repeatable local file copied as read-only world file
    [--custom_code]              # attach scenario_custom_code.py escape-hatch template
    [--overwrite]                # replace an existing Scenario with the same name

Catalog & Case Commands:
  trulab scenario list
  trulab scenario show <ref>
  trulab scenario import <path-or-zip>
  trulab scenario case clone <ref> --out ./work
  trulab scenario case save ./work --as <parent>/<case>
  trulab scenario case delete <parent>/<case> --yes
  trulab validate <path-or-ref> --resolved

Need roles, groups, databases, workspaces, channels, events, or Python rules?
  Use the Code Escape Hatch (`trulab guide custom-code`).""",
    ),
    "agents": (
        "Agents, groups, homogeneous pools, and selectors",
        """Agents, Groups & Pools
======================
Every agent runs inside an isolated sandbox with its own `(Agent, Channel)` context.

Start with bare names in `trulab scenario init --with-agent Editor --with-agent Reviewer`,
then refine roles, groups, homogeneous pools (`count > 1`), or initial `enabled: false`
through the Code Escape Hatch (`OVERRIDES["agents"]`):

  OVERRIDES = {
      "agents": [
          {"name": "Editor", "role": "Fixes records.", "groups": ["staff"]},
          {"name": "Support", "role": "Handles tickets.", "groups": ["support"], "count": 3},
      ],
  }

Selector syntax (used in read_by / write_by / eligible / members):
  *                All agents
  group:<name>     Every agent in that group (bare group name also accepted)
  agent:<name>     One concrete agent (bare agent name also accepted)

Visibility note:
  Peers in the same channel can see each other's `role`. Keep role-private clues in
  `world/private/<Agent>/` instead of putting secrets into `role`.""",
    ),
    "world": (
        "Controlled World primitives (Database, Files, Workspaces, Mounts) & L2 WorldHandler",
        """World Resources (L1 Declarative Rules + L2 WorldHandler)
========================================================
All controlled resources are mediated by WorldGateway (joining a channel never grants World access).
Files passed to `trulab scenario init --with-file <path>` are placed under `world/public/`
and auto-registered as read-only for `*`.

Extend your Scenario's World via the Code Escape Hatch (`OVERRIDES["world"]`):
  1. Structured Database (`world.database`) — `db.*` tools
     Table/row/column RBAC, constraints, and `none` or `optimistic` (`rev`) locking.
  2. Controlled Files (`world.files`) — `file.*` tools
     Named writable/append-only `items` and dynamic `collections` (e.g. `deliveries/`).
  3. Controlled Workspaces (`world.workspaces`) — `readonly`, `shared`, `isolated`, `git` (`ws.*`)
     Shared filesystem auditing or per-agent Git clones with `ws.sync` / `ws.merge`.
  4. Read-Only External Mounts (`world.mounts`) — allowlisted `web_readonly` or read-only MCP tools.
  5. L2 Domain Handler (`WorldHandler`) — atomic multi-table `@action`s, `@query`, `@guard`, `@invariant`.

Run `trulab scenario code export <ref> --out ./custom_code.py` for full commented
copy-paste examples of all five sections, or see `trulab guide custom-code`.""",
    ),
    "tasks": (
        "Tasks, Collaboration Channels, Ad-hoc Channels, Task Machine & Timed Events",
        """Tasks, Channels & Events
========================
Start with short task descriptions in `trulab scenario init --with-task "..."`, then configure
channels, assignments, custom state machines, or timed events via `OVERRIDES` in Custom Code:

1. Tasks:
   - `assignee` starts a task immediately in `active` with its own Task Channel.
   - `eligible` starts a task in `unassigned` so eligible agents claim it on a claim turn.

2. Collaboration Channels:
   - Multi-agent scenarios auto-derive `#general` (`members: ["*"]`, `wake_mode: "all"`)
     unless `default_channel: false` is set.
   - `wake_mode`: `all`, `mention_only`, or `none`.
   - `adhoc_channels`: `off` (default), `shared_peers`, or `any` (never grants World permissions).

3. Task Machine:
   - Default 3-state machine: `open --claim--> claimed --complete--> done` (plus `release`).
   - Customize `states`, `transitions`, `@guard` predicates, and `max_claims_per_turn` via Custom Code.

4. Events (`at`, `task`, `world` triggers):
   - Future events default to `blocking: false`; set `blocking: true` when convergence must wait.

Run `trulab scenario code export <ref>` to see full commented examples.""",
    ),
    "custom-code": (
        "Code Escape Hatch (`OVERRIDES` + optional L2 `WorldHandler`) via `scenario code`",
        """Code Escape Hatch (L1 OVERRIDES + L2 WorldHandler)
==================================================
Just like Quick Start's top-right 'Code' button, the CLI uses a single Python
escape-hatch file (`scenario_custom_code.py`) for all advanced L1 & L2 customization:

1. L1 `OVERRIDES` dict (parsed statically via `ast.literal_eval` — zero code execution):
   - Allowed top-level keys (10): briefing, agents, channels, default_channel,
     adhoc_channels, task_templates, task_machine, tasks, events, world.
   - Merge precedence:
       * `world` and `task_templates` merge recursively; setting a nested key to `None` deletes it.
       * The other 8 keys replace atomically as a whole.

2. Optional L2 `WorldHandler` subclass (`trulab.world_sdk.WorldHandler`):
   - Define `@action`, `@query`, `@guard`, and `@invariant` methods using `self.tx`,
     `self.files`, and read-only `self.workspaces`.

CLI Escape Hatch Workflow:
  # 1. Generate during init, or export anytime from an existing Scenario/Case
  trulab scenario init my_lab --with-agent Editor --with-task "Fix record" --custom_code
  trulab scenario code export my_lab --out ./custom_code.py

  # 2. Edit OVERRIDES and/or WorldHandler locally, then statically parse, merge & validate
  trulab scenario code apply my_lab ./custom_code.py

  # 3. Validate L2 handler decorators & read-only guarantees in a subprocess
  trulab world inspect <scenario-dir>
  trulab world scaffold <scenario-dir> --sync
  trulab world validate-handler <scenario-dir>

Web security note: In `trulab.web`, custom L2 handlers require `--allow-custom-handler`.""",
    ),
    "runs": (
        "Running, resuming, interactive chat, batching, and convergence rules",
        """Running Experiments & Convergence
=================================
Single controlled run (recommended for A/B Case comparisons):
  trulab run BaseRun --scenario my_lab/baseline --non-interactive --idle-timeout 30 --duration 600

Interactive console (manual messages, `key <Agent>`, step debugging):
  trulab run DevRun --scenario my_lab --init-only
  trulab chat --run DevRun

Parallel batch runs:
  trulab batch plans/batch.json

Key flags:
  --scenario <ref>          <scenario> or <scenario>/<case>
  --non-interactive         Run without requiring a TTY
  --idle-timeout <sec>      Quiescence exit window (off by default in CLI; 30 matches Web UI)
  --duration <sec>          Hard wall-clock time limit
  --agent-runtimes <json>   Per-agent dsh / pi / command runtime bindings
  --tasks-file <json>       Append (or "mode": "replace") external tasks & events

Convergence vs. Completion:
  A Run converges when the idle window elapses with no active turns, schedulable work,
  pending retries, or `blocking: true` events. Always check exit status, task completion,
  and final world state separately.""",
    ),
    "artifacts": (
        "Canonical Run bundle (`runs/<run_id>/`) and CLI vs. Frontend observation",
        """Run Artifacts & Observation (CLI + Frontend Parity)
===================================================
Every Run writes the exact same canonical bundle under `runs/<run_id>/`, whether
launched from the CLI or Web UI:
  state.json                    Run status, exit reason, agents, tasks, config fingerprint
  trace/merged.json             Canonical merged trace events (turns, tools, messages, revisions)
  usage.json                    Token breakdown by agent, model, and task (+ coverage / partial)
  report.md                     Offline Markdown summary report
  artifacts/chat.html           Zero-dependency standalone offline chat transcript
  files/                        Controlled file deliveries

Observe directly in the terminal (no Frontend required):
  trulab runs list [--scenario <ref>]
  trulab runs show <run_id>                              Summary, token totals & canonical artifacts
  trulab runs chat <run_id> [--channel <name>]           Read channel conversations in terminal
  trulab runs trace <run_id> [--agent A] [--errors-only] Inspect turns, tool calls & conflicts
  trulab report <run_id>                                 Rebuild report.md & usage.json offline
  trulab trace <run_id>                                  Merge native harness sessions offline

Observe visually (optional — requires https://github.com/truagent-world/Frontend):
  trulab view <run_id> --port 8771                       Interactive Metro map & Detailed timeline

Cleanup:
  trulab delete <run_id> --yes                           Remove Run, Raft server & local state
  trulab runs delete <run_id> --yes                      Remove Run artifact bundle""",
    ),
    "troubleshooting": (
        "Diagnostics (`check_env.py`), companion repos, Raft, runtimes, and common fixes",
        """Troubleshooting & Companion Repositories
========================================
1. Run built-in diagnostics first:
     python3 tools/check_env.py --mode cli --strict

2. Missing Scenarios or Frontend:
   - Clone companion repos beside TruLab:
       git clone https://github.com/truagent-world/Scenarios ../Scenarios
       git clone https://github.com/truagent-world/Frontend  ../Frontend
   - Or point to custom paths:
       export TRULAB_SCENARIOS_DIR=/path/to/Scenarios
       export TRULAB_FRONTEND_DIR=/path/to/Frontend
   - Or create a minimal Scenario directly:
       trulab scenario init my_lab --with-agent Editor --with-task "Complete task"

3. Local Raft service (port 13051):
     cd ~/code/raft-source && ./raftdev start trulab && ./raftdev ports trulab

4. Agent runtimes:
   - Pi: Node >= 22.19 and `npm install -g @earendil-works/pi-coding-agent@1.8.0`
   - dsh: verify `dsh --version` and `zstd --version`

5. Full online docs: https://github.com/truagent-world/Documentation""",
    ),
}


def add_guide(sub: argparse._SubParsersAction) -> None:
    guide = sub.add_parser(
        "guide",
        help="Built-in help & reference guide (CLI equivalent of the Web UI '?')",
    )
    guide.add_argument(
        "topic",
        nargs="?",
        default=None,
        choices=sorted(TOPICS.keys()),
        help="Help topic to display (omit to list all topics)",
    )


def format_guide(topic: str | None = None) -> str:
    if topic is None:
        lines = [
            "TruLab Built-In CLI Guide",
            "=========================",
            "Run `trulab guide <topic>` to read any section:\n",
        ]
        width = max(len(k) for k in TOPICS)
        for key, (summary, _body) in TOPICS.items():
            lines.append(f"  {key:<{width}}  {summary}")
        lines.append("\nStart here: trulab guide quickstart")
        lines.append("Online docs: https://github.com/truagent-world/Documentation")
        return "\n".join(lines)
    if topic not in TOPICS:
        raise ValueError(f"Unknown guide topic: {topic}. Choose from: {', '.join(sorted(TOPICS))}")
    return TOPICS[topic][1]


def handle(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    try:
        print(format_guide(args.topic))
    except ValueError as exc:
        parser.error(str(exc))
