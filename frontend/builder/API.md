# Local Web Backend & API

Start the local web server from the repository root:

```sh
python3 -m trulab.web --port 8766
```

When running custom scenarios that ship an L2 `WorldHandler`, the operator launching the server must explicitly opt in with `--allow-custom-handler`:

```sh
python3 -m trulab.web --port 8766 --allow-custom-handler
```

Open `http://localhost:8766/` for the TruLab homepage, or `http://localhost:8766/quick-start.html` for Quick Start. Plain `python3 -m http.server` can only preview static pages and run browser-local Custom Code parsing; it does not serve health checks, server-side Custom Code validation, or run endpoints.

## Quick Start Five-Step Builder

Quick Start organizes scenario authoring into **Scenario → Agents → World → Tasks → Run**.

- Core fields center on the three orthogonal primitives: **Agent** (execution actor), **World** (controlled environment), and **Task** (work unit). Groups, database policies, dynamic file collections, Git branches, read-only external mounts, collaboration channels, and timed events expand on demand.
- When connected to the local backend, the catalog reads `GET /api/scenarios` to show **Open Library**, **Retail Operations**, **Scientific Research**, plus locally saved Scenarios and Cases. `cooperbench` and `scenario_template` are available via the CLI.
- Offline preview bundles only the Open Library preset. Click **Create Custom Scenario** to start an empty three-primitive draft.

### Custom Code

Quick Start edits both L1 declarative rules and an optional L2 `WorldHandler` through a single `.py` file:

1. In `#custom-code-dialog`, **Download Current .py** calls `buildCurrentCustomCodePy(draft, uploads)` to generate `scenario_custom_code.py` containing all current non-UI `OVERRIDES` and existing `WorldHandler` source. Empty drafts may also request `GET /api/custom-code/template?title=<scenario title>` for a commented template.
2. Edit locally and click **Upload .py File**. The browser posts to `POST /api/custom-code/parse` for side-effect-free AST parsing and receives `overrides`, `has_handler`, `handler_class`, `override_keys`, and structured `handler_summary`.
3. L1 `OVERRIDES` is read strictly with `ast.literal_eval` (never executed) and merged into `scenario.json`. Pure-L1 files leave only merged `scenario.json` without packing an unused `world/handler.py`.
4. An L2 `WorldHandler` subclass packs as `world/handler.py` with `config.world.handler = "world/handler.py"`. It validates and runs only when the server started with `--allow-custom-handler`; otherwise `POST /api/runs` returns `400` with `CUSTOM_HANDLER_DISABLED`.
5. Non-conflicting uploads merge immediately. When keys would be replaced or deleted, **Confirm Custom Code merge** lists affected fields so you can choose **Apply & Merge** or **Cancel**. `world` and `task_templates` merge recursively (`None` deletes nested entries); all other top-level keys replace atomically.
6. Form-supported L1 keys hydrate back into editable controls, while remaining non-form config and handler summaries show under **Defined in Code** / **Rules**.

## Staying in Sync with the Backend

The web server imports `trulab.engine`, `trulab.scenario`, and `trulab.observability` directly.
`/builder/presets/openlibrary/` mirrors `scenarios/openlibrary_sampled/`. Run `python3 tools/build_frontend.py` before static publishing — never maintain a second copy of world permissions, handlers, or task machines by hand.

Unmodified Open Library worlds submit the installed manifest plus an optional database replacement; modified worlds submit a complete ZIP package just like custom scenarios and Cases. Both paths go through the same scenario loader.

## HTTP API

All mutating `POST` / `DELETE` requests require `X-Quickstart-Request: 1` (except side-effect-free `POST /api/custom-code/parse`). The server binds exclusively to `127.0.0.1`, validates Host/Origin, and disables CORS.

- `GET /api/health?harness=pi` (or `dsh`): Checks prerequisites, Raft config/login, sandbox helper, local admin grant, and the selected harness. Returns `runtime_options`, `workspace_note`, `ready`, `checks`, and `capabilities`:
  - `database_upload`: always `true`.
  - `custom_scenarios`: always `true` (supports `package_zip_base64`).
  - `custom_handler`: `true` only when launched with `--allow-custom-handler`.
  - `custom_code`: always `true`.
- `GET /api/custom-code/template?title=<title>`: Returns `text/x-python` attachment `scenario_custom_code.py` with comments and empty `OVERRIDES = {}`.
- `POST /api/custom-code/parse`: Body `{"source": "<python>"}`. Returns `{"ok": true, "overrides": {...}, "has_handler": bool, "handler_class": str|null, "override_keys": [...], "handler_summary": {...}|null}` where `handler_summary` is `{class_name, actions, queries, guards, invariants}`. Syntax errors, unknown keys, non-literals, or duplicate handlers return `400`.
- `POST /api/runs`: Accepts two mutually exclusive payloads:
  - Open Library unmodified: `manifest` + optional `database` (base64).
  - Custom scenario or Custom Code: `package_zip_base64` (complete ZIP with `scenario.json`, `world/`, `events/`, and optional `world/handler.py`).
  - Both require `api_key`, `duration` (60–3600s), and optional `runtime = {"harness": "pi", "provider": "google", "model": "gemini-2.5-flash"}`.
- `GET /api/runs?scenario=<ref>`: Lists Runs sorted newest-first by `updated_at`, optionally filtered by `<scenario>` or `<scenario>/<case>`. Includes `run_id`, `status`, `scenario`, `task_summary`, `size_bytes`, `updated_at`, `worker_active`, and `files`.
- `GET /api/runs/:id`: Returns live status, tasks, agents, latest 200 controller events, `chat_url`, `trace_url`, `trace_json_url`, `task_summary`, and `worker_active` (polled every 1.5s).
- `usage` on Run list/detail returns the latest token snapshot (may be empty before generation), matching `usage.json`; see [Token Usage Specification](../../docs/reference/usage.md).
- `POST /api/runs/:id/stop`: Requests clean worker shutdown.
- `DELETE /api/runs/:id`: Deletes the full Run bundle (`runs/<id>` and `state/web-runs/<run_id>`); requires `X-Quickstart-Request: 1` and returns `409` if the worker is active. `GET /api/runs/:id/artifacts` lists downloadable artifacts (`artifacts/chat.html`, `artifacts/trace.html`, `files/...`, `report.md`, `usage.json`, `trace/merged.json`, `events.jsonl`, `state.json`); `GET /api/runs/:id/artifact?path=...` downloads one file.
- `GET /runs/:id/chat.html`: Standalone Chat view generated on demand from `state.json` and event logs.
- `GET /runs/:id/trace.html` / `GET /runs/:id/trace.json`: Standalone Trace HTML and JSON.
- `/runs/:id/view/`: Embedded unified Trace viewer.

## Scenario & Case Endpoints

Scenarios live under `scenarios/<name>/`; Cases live under `scenarios/<scenario>/cases/<case>/`. Both use `<scenario>` or `<scenario>/<case>` refs:

- `GET /api/scenarios`: Returns `{"scenarios": [...]}` with `name`, `id`, `title`, `description`, `version`, `agents_count`, `tasks_count`, `has_handler`, and `cases[]` (`name`, `parent`, `ref`, `id`, `title`, `description`, `agents_count`, `tasks_count`, `has_handler`). Returns `404` if catalog is unavailable.
- `GET /api/scenarios/<scenario>` / `GET /api/scenarios/<scenario>/cases/<case>`: Returns bundle `{kind, scenario, case, ref, manifest, files, handler_summary}` (excluding `cases/`).
- `GET /api/scenarios/<scenario>/files/<path>` and `GET /api/scenarios/<scenario>/cases/<case>/files/<path>`: Downloads package files (rejects traversal, `cases/`, and symlinks).
- `POST /api/scenarios/save`: Body `{"target_kind": "scenario"|"case", "scenario_name": "...", "case_name": "...", "overwrite": false, "editing_origin": {"kind": "scenario"|"case", "scenario": "...", "case": "..."} | null, "package_zip_base64": "..."}` (`X-Quickstart-Request: 1` required). Allows overwriting the exact `editing_origin`; other name collisions return `409`. Success returns `{"ok": true, "kind", "name", "ref", "path", "content_fingerprint", "warnings": [...]}` (duplicate fingerprints emit non-blocking `DUPLICATE_PARENT_CONTENT` / `DUPLICATE_CASE_CONTENT` warnings).
- Optional `scenario_ref` on `POST /api/runs` persists into `state/web-runs/<run_id>/status.json` and `runs/<run_id>/state.json` for filtering and `trulab runs list|show`.

CLI equivalents use `trulab scenario`, `trulab scenario case`, and `trulab runs`; see [root README](../../README.md).

`runtime` never carries secrets and only permits allowlisted `pi` / `dsh` providers. When started with `--agent-runtimes`, the server enters pinned binding mode: the UI displays bindings read-only and hides pickers, while the backend rejects browser overrides.

## Package Validation & Security Boundaries

- ZIP archives are validated in memory before extraction to `state/web-runs/<run_id>/scenario`, rejecting path traversal, absolute paths, hidden files, symlinks, special files, duplicate paths, >500 entries, or >50 MiB archives.
- Packages must contain root `scenario.json`. After unpacking and applying Custom Code, `load_template` runs full validation; failure deletes the job directory and returns `400`.
- L1 databases need only declare `defaults.read_by`; the loader introspects all SQLite user tables automatically.
- Only `schema_version: "3.0"` is accepted; legacy v2 schemas (`world.documents`, `isolated_copy`, `outputs`) have no fallback.

## Storage & Credentials

Staged scenario copies live in `state/web-runs/<run_id>/scenario`; Run artifacts live in `runs/<run_id>/`. Each Web Run allows one active worker; restarting the web server does not resume active runs and marks orphaned jobs as failed.

API keys pass from the request body to the worker over `stdin` and are never written to CLI args, `localStorage`, or persisted config. Local admin authorization is handled in the terminal; Python 3.11+ supports `python3 -m trulab.web --session-admin --port 8766` (see [Web Quick Selection](../../docs/reference/agent-runtime.md#web-quick-selection)).

## Execution & Traces

Web workers share `RunController.is_quiescent` and the scheduling loop with the CLI, using `idle_timeout=30`. `selected_tasks` counts scheduled scenario tasks (excluding agent-created follow-ups) for progress display only; scheduling can continue after 100%.

`exit_reason` records `converged`, `duration_limit`, `manual_stop`, or `error`. On `converged` or `duration_limit`, `status` is `completed` when `selected_tasks` is non-empty, all selected tasks reached `terminal`, and no blocking events remain pending; otherwise `incomplete`. Manual stop and error map to `cancelled` and `failed`.

At completion, `export_snapshot` merges traces. Missing native-log permissions mark the trace `partial` with preserved warnings. Downloads serve the Run's controlled file index (`files/<file_id>`) with fallback for legacy `output/` directories, excluding symlinks (20 MiB per-file cap).

## Local Environment

Follow the [root README](../../README.md) to set up Raft (`localhost:13051`, config at `~/code/raft-source/.dev-env-trulab.json`), an Agent Runtime, and sandbox authorization. If Raft depends on containers, run `colima start` before `./raftdev start trulab`.

## Verification

```sh
python3 -m unittest discover -s tests -v
node --test tests/test_frontend_contract.mjs frontend/viewer/test-*.js
python3 frontend/viewer/check.py
```

Node→Python end-to-end tests in `tests/test_web.py` build real ZIPs with `frontend/builder/model.mjs` and `frontend/builder/custom-code.mjs`, verifying pure-L1 custom scenarios, default-deny vs. opt-in L2 `WorldHandler` execution, and field-for-field parity between JS `extractHandlerSummary` and Python `extract_handler_summary`. `tests/test_frontend_contract.mjs` verifies Open Library hydration, Custom Code UI hydration/residual panels, Python round-trips via `buildCurrentCustomCodePy`, and wrench state resets. Live model runs still require a ready host and valid user API keys.
