# 02 Custom Code & Scenario Extensions

Built-in scenarios work out of the box without writing any Python. When you need **L1 rules that aren't exposed in Quick Start's web forms** (like fine-grained row policies or custom task machines), or **L2 domain logic** (atomic multi-table transactions, `@guard`s, and `@invariant`s), you have two paths that produce the exact same package format:

- **Web UI**: Download, edit, and re-upload a single `scenario_custom_code.py` file in Quick Start.
- **CLI**: Edit `scenario.json` and `world/handler.py` directly in a local folder.

---

## 1. Inside `scenario_custom_code.py`

Quick Start bundles both extension tiers into one Python file:

1. **`OVERRIDES` (L1 declarative rules)** — A top-level Python literal dict parsed statically with `ast.literal_eval` (your Python is never executed just to read config).
   - Accepts up to 10 top-level `config` keys: `briefing`, `agents`, `channels`, `default_channel`, `adhoc_channels`, `task_templates`, `task_machine`, `tasks`, `events`, `world`.
   - **Merge rules**: Keys in `OVERRIDES` always override the web form draft. `world` and `task_templates` **merge recursively** (set a nested key to `None` to remove a form-generated entry); the other 8 keys **replace as a whole**.
2. **`WorldHandler` subclass (optional L2 logic)** — At most one subclass of `trulab.world_sdk.WorldHandler` using `@action`, `@query`, `@guard`, and `@invariant`. On upload, Quick Start inspects its AST for class and method names without importing or running it.

```python
"""Combine L1 OVERRIDES with an optional L2 WorldHandler."""

# L1: pure Python literals only (parsed via ast.literal_eval)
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
        # Set a nested entry to None to delete a form-generated default
        "files": {"collections": {"deliveries": None}},
    }
}

# L2 (optional): requires --allow-custom-handler when run from the Web UI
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

> For the full L1 schema and `WorldHandler` SDK (`self.tx`, `self.files`, `self.workspaces`), see [Scenario Contract · `world`](../reference/scenario-contract.md#world).

---

## 2. Quick Start Web Workflow

1. Open any scenario in [Quick Start](http://localhost:8766/quick-start.html) and click **Code** (the orange wrench in the top-right corner).
2. Click **Download Current .py** to grab `scenario_custom_code.py` pre-filled with existing non-form rules, any handler, and commented examples.
3. Edit it locally and click **Upload .py File**:
   - Pure additions merge right away.
   - Changes that overwrite or delete form values open a diff so you can pick **Apply & Merge** or **Cancel**.
4. Form-backed keys hydrate back into normal UI inputs; extra code-only rules and handler summaries show up under the collapsed **Defined in Code** panels.
5. Check the final result in **Run → Final configuration → Preview scenario.json**. Saving or exporting writes merged L1 rules to `scenario.json` and packs any L2 handler as `world/handler.py`.

### Running L2 Handlers Safely in Web Mode

Pure L1 `OVERRIDES` work immediately in Quick Start. If your package includes a custom L2 `WorldHandler`, the web server blocks it by default (`CUSTOM_HANDLER_DISABLED`) so untrusted Python never runs by accident. Once you've reviewed the code, either:

- Restart the server with `--allow-custom-handler`:
  ```bash
  python3 -m trulab.web --session-admin --port 8766 --allow-custom-handler
  ```
- Or click **Download Package (.zip)** under **Final configuration**, unzip it, and run via the CLI below.

---

## 3. CLI Authoring & Validation Workflow

If you prefer living in your editor and terminal, clone a starter package and work directly on `scenario.json` and `world/handler.py`:

```bash
# 1. Start from scenario_template (or any existing Scenario)
trulab scenario case clone scenario_template --out ./my_scenario_work

# 2. Inspect SQLite tables offline to help write L1 rules or L2 SQL
trulab world inspect ./my_scenario_work

# 3. Generate or sync a world/handler.py skeleton
trulab world scaffold ./my_scenario_work --sync
```

Validate offline before saving back to the catalog:

```bash
# 4. Validate the manifest, inspect Core IR, and check cross-plane warnings
trulab validate ./my_scenario_work --resolved

# 5. Validate WorldHandler decorators and signatures in an isolated subprocess
trulab world validate-handler ./my_scenario_work

# 6. Save as a Scenario (or as a Case with: trulab scenario case save ... --as <parent>/<case>)
trulab scenario save ./my_scenario_work --name my_scenario
```

> Adding `--overwrite` to `trulab scenario save` updates the parent Scenario while leaving its existing `cases/` directory untouched.

---

## 4. Common Extension Errors

| Error / Warning | What Happened & How to Fix It |
| --- | --- |
| `Unknown OVERRIDES key(s)` | Only the 10 allowed `config` keys can sit at the top level of `OVERRIDES`; nest everything else under `world`, `task_machine`, etc. |
| Non-literal expression on upload | `OVERRIDES` only allows pure Python literals (dicts, lists, strings, numbers, bools, `None`) — no variables or function calls. |
| `CUSTOM_HANDLER_DISABLED` | Package includes a custom `world/handler.py`; restart `trulab.web` with `--allow-custom-handler` or run via CLI. |
| `WORKFLOW_DEADLOCK_RISK` / `BLIND_REVIEW_RISK` | Non-blocking static warning from `validate`; check permissions against [Cross-Plane Consistency](../reference/scenario-contract.md#cross-plane-static-consistency). |

---

[Previous · 01 CLI Quickstart](01-quickstart.md) · [Guide Index](README.md) · [Next · 03 Environment & Troubleshooting](03-troubleshooting.md)
