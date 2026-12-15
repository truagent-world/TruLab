# Custom Code & Scenario Extensions

Built-in TruLab scenarios run out of the box without writing Python. When you need **L1 declarative rules not exposed by Quick Start forms**, or **L2 domain logic** (multi-table atomic transactions, custom transition `@guard`s, and `@invariant` checks), extend your scenario via **Custom Code** in Quick Start or direct local editing via the **CLI**.

Both workflows produce the exact same Scenario package format (see [04 Scenario Protocol](../concepts/04-scenario-protocol.md) and [Scenario Contract Reference](../reference/scenario-contract.md)).

---

## 1. Structure of a Custom Code File

Quick Start packages both extension tiers into a single downloadable Python file (`scenario_custom_code.py`):

1. **L1 Declarative Overrides (top-level literal dict `OVERRIDES`)**:
   - Parsed statically via `ast.literal_eval` — **no user Python code is ever executed** when reading `OVERRIDES`.
   - Allowed top-level keys (10 total): `briefing`, `agents`, `channels`, `default_channel`, `adhoc_channels`, `task_templates`, `task_machine`, `tasks`, `events`, `world`.
   - **Merge precedence**: Every key written in `OVERRIDES` wins over the form draft:
     - `world` and `task_templates` **merge recursively** — only named keys change while untouched UI entries stay intact. Assigning `None` to a nested key removes that UI-generated entry.
     - All other 8 keys (including lists such as `agents`, `channels`, `tasks`, `events`, and `task_machine`) **replace atomically as a whole**.
2. **L2 Domain Handler (optional; at most one `WorldHandler` subclass)**:
   - Subclass `trulab.world_sdk.WorldHandler` and decorate methods with `@action`, `@query`, `@guard`, and `@invariant`.
   - On upload, Quick Start extracts a static AST summary (class name and decorated method names) without importing or executing the module.

### Combined Example

```python
"""Example combining L1 OVERRIDES with an optional L2 WorldHandler."""

# L1: pure Python literals only (read with ast.literal_eval)
OVERRIDES = {
    "world": {
        "database": {
            "tables": {
                "tickets": {
                    "read_by": ["*"],
                    "write_by": ["group:staff"],
                    "concurrency": {"mode": "optimistic", "version_column": "rev"},
                }
            }
        },
        # Assign None to delete a UI-generated nested entry
        "files": {"collections": {"deliveries": None}},
    }
}

# L2 (optional): runs only after validation and with --allow-custom-handler in Web mode
from trulab.world_sdk import WorldHandler, action, guard, invariant


class CustomWorld(WorldHandler):
    @guard(summary="Final report has been uploaded")
    def has_final_report(self, file_id: str) -> bool:
        return self.files.exists(file_id)

    @invariant(id="approved_has_owner", message="Approved tickets must record created_by")
    def approved_has_owner(self, conn) -> bool:
        return not self.exists_in(
            conn,
            "SELECT 1 FROM tickets WHERE status = 'approved' AND created_by = ''",
        )

    @action(roles=["group:staff"])
    def approve_ticket(self, actor: str, ticket_id: int, expected_rev: int) -> dict:
        with self.tx(tables=["tickets"]) as tx:
            row, _next = tx.guard("tickets", {"id": ticket_id}, expected_rev)
            tx.execute("UPDATE tickets SET status = ? WHERE id = ?", ("approved", ticket_id))
            tx.track_row("tickets", {"id": ticket_id})
            return {"ticket_id": ticket_id, "approved_by": actor, "title": row.get("title")}
```

> See [Scenario Contract Reference · `world`](../reference/scenario-contract.md#world) for the full L1 schema and `WorldHandler` SDK (`self.tx`, `self.files`, `self.workspaces`).

---

## 2. Quick Start Web Workflow

1. Open any scenario in [Quick Start](http://localhost:8766/quick-start.html) and select **Code** (the orange wrench in the top-right corner of any step).
2. Click **Download Current .py** to save `scenario_custom_code.py`. It already includes non-form L1 rules, any existing L2 handler, and commented reference templates.
3. Edit `OVERRIDES` and/or `WorldHandler` locally, then click **Upload .py File**:
   - Pure additions or identical values merge immediately with no conflict prompt.
   - Replacing or deleting existing draft values opens a diff review — choose **Apply & Merge** or **Cancel** (no changes made).
4. Form-supported L1 keys hydrate back into editable UI controls; remaining non-form config and handler summaries appear in the collapsed **Defined in Code** panels under **World** and **Tasks**.
5. Verify the merged output under **Run → Final configuration → Preview scenario.json**. When saved or exported, merged L1 config writes into `scenario.json` and any L2 handler packs as `world/handler.py`.

### Security Switch for L2 Custom Handlers in Web Mode

- **Pure L1 `OVERRIDES`**: Runs directly in Quick Start without extra server flags.
- **With an L2 `WorldHandler`**: The web server blocks custom package Python by default (`CUSTOM_HANDLER_DISABLED`). After verifying the code is trusted, either:
  - Restart the local web server with `--allow-custom-handler`:
    ```bash
    python3 -m trulab.web --session-admin --port 8766 --allow-custom-handler
    ```
  - Or click **Download Package (.zip)** under **Final configuration**, extract it, and run via the CLI workflow below.

---

## 3. CLI Local Authoring & Validation Workflow

When authoring packages or Cases from the command line, edit `scenario.json` and `world/handler.py` directly inside a working directory:

```bash
# 1. Clone an existing scenario or scenario_template into a working folder
trulab scenario case clone scenario_template --out ./my_scenario_work

# 2. Print offline SQLite table schema JSON to guide L1 rules or L2 SQL
trulab world inspect ./my_scenario_work

# 3. Generate or sync a world/handler.py skeleton (--sync updates an existing handler)
trulab world scaffold ./my_scenario_work --sync
```

After editing `./my_scenario_work/scenario.json` and `./my_scenario_work/world/handler.py`, validate offline and save into the catalog:

```bash
# 4. Validate the package, print resolved Core IR, and check cross-plane warnings
trulab validate ./my_scenario_work --resolved

# 5. Validate L2 WorldHandler decorators, signatures, and read-only guarantees in a subprocess
trulab world validate-handler ./my_scenario_work

# 6. Save as a standalone Scenario or as a Case under a parent Scenario
trulab scenario save ./my_scenario_work --name my_scenario
# Or: trulab scenario case save ./my_scenario_work --as scenario_template/my_case
```

> Passing `--overwrite` to `trulab scenario save` replaces the parent Scenario manifest and assets while preserving its existing `cases/` directory.

---

## 4. Common Extension Errors

| Error / Warning | Cause & Fix |
| --- | --- |
| `Unknown OVERRIDES key(s)` | Only the 10 allowed `config` keys may sit at the top level of `OVERRIDES`; move nested fields under `world`, `task_machine`, etc. |
| Non-literal expression error on upload | `OVERRIDES` must contain pure Python literals only (dicts, lists, strings, numbers, booleans, `None`) — no function calls or variables. |
| `CUSTOM_HANDLER_DISABLED` | Package includes a custom `world/handler.py`; restart `trulab.web` with `--allow-custom-handler` or run via CLI. |
| `WORKFLOW_DEADLOCK_RISK` / `BLIND_REVIEW_RISK` | Cross-plane static warning from `validate`; verify write/read permissions against [Cross-Plane Static Consistency](../reference/scenario-contract.md#cross-plane-static-consistency). |

For host environment, Raft, runtime, and run-lifecycle issues, see [Environment & Troubleshooting](troubleshooting.md).

---

[CLI Quickstart](quickstart.md) · [Environment & Troubleshooting](troubleshooting.md) · [Scenario Contract Reference](../reference/scenario-contract.md) · [Back to Guide Index](README.md)
