# Scenario builder

Entry: `frontend/quick-start.html`. All builder code and shared assets live in `frontend/builder/`.

## Configuration flow

The builder is a five-step English flow: `Scenario -> Agents -> World -> Tasks -> Run`.

1. **Scenario**: pick a Scenario or one of its nested Cases from the catalog, or choose `Create Custom Scenario`, then name it and write the shared briefing.
2. **Agents**: define the actors, their optional roles, groups and initial enabled state.
3. **World**: configure the optional SQLite database, managed files, workspaces and read-only mounts.
4. **Tasks**: select tasks for this run and edit the task cards. Use Channels, Events and Rules to configure collaboration and delivery.
5. **Run**: choose harness, provider and model, check the environment, then start the run, save the Scenario or Case, or download the package.

**Choose a scenario** shows Open Library, Retail Operations and Scientific Research in homepage order, followed by locally saved scenarios. Quick Start filters the response from `GET /api/scenarios` for both the catalog and the case parent selector. Search by display name, ID, title or description. Matching cases expand their parent rows automatically. Hover over a scenario or focus it with the keyboard to reveal Open. Select the row to open it directly. Select the case count to browse saved cases. The Run step also counts scheduled tasks. If the catalog is unavailable, the bundled Open Library example stays available for preview.

**Open Library is the only example bundled for offline preview.** It ships five librarian roles, a live SQLite catalog, managed files, a trusted L2 WorldHandler and timed events. Its World step uses the exact same editable `Database`, `Files`, `Workspaces` and `Mounts` controls as every other Scenario, including per-file visibility, read/write/append permissions and collections. Choose `Create Custom Scenario` to start with an empty draft.

The loader (`draftFromBundle` in `bundle.mjs`) maps ANY local Scenario or Case bundle into the same editable draft and records provenance on `draft.origin` (`{kind, scenario, case}`) and `draft.scenarioRef` (`<scenario>` or `<scenario>/<case>`). It preserves the untouched package assets (`world/` seeds, SQLite database, `events/` payloads, `world/handler.py`) when saving or running. Scenario-declared rules the five-step UI does not expose stay read-only and round-trip unchanged: a trusted `world/handler.py`, task machine states and transitions, task templates, `template` + `params` tasks, world-triggered or multi-action events, row policies and collection formats.

For custom scenarios, Cases and any loaded non-Open-Library Scenario, the browser submits one complete ZIP package through `POST /api/runs` as `package_zip_base64`: `scenario.json`, the database, public and private files, workspace seeds, event payloads and the optional Python Custom Code file. An untouched Open Library draft keeps using the installed manifest plus an optional database replacement; once any World control is edited it submits a complete ZIP like every other Scenario. Both paths are validated by the same v3 loader; there is no legacy fallback.

## Save Scenario or Case

The Run step has a `Save` button next to `Preview scenario.json` and `Download Package (.zip)`. It validates the draft, builds the complete ZIP and posts `{target_kind, scenario_name, case_name, editing_origin, package_zip_base64}` to `POST /api/scenarios/save` with `X-Quickstart-Request: 1`.

- **Opening a Scenario or creating a custom scenario** allows `Save as Scenario` or `Save as Case`. A Case needs an existing Parent Scenario selected from the catalog and a Case Name.
- **Opening a Case locks saving to `Save as Case` only.** The scenario option is not shown. The parent Scenario is read-only and the Case Name defaults to the current Case: keep it to update that Case, or enter a new Case Name to save a copy under the same parent.
- Names must match `[a-z][a-z0-9_-]{0,39}`. An existing name is rejected with a `409` shown inline in `#save-error`; nothing is overwritten silently.
- Effective content that duplicates an existing Scenario, the parent Scenario or a sibling Case does **not** block saving. The response carries `warnings` (`DUPLICATE_SCENARIO_CONTENT`, `DUPLICATE_PARENT_CONTENT`, `DUPLICATE_CASE_CONTENT`) and the Run page shows `Saved <ref> (Warning: ...)` prominently.
- On success the draft origin and `scenarioRef` move to the saved target, the cached catalog is refreshed, and the per-Scenario Run Artifact list is refreshed.

## Run History

During a run, use the status bar to track progress, open **Chat** or **Trace**, or stop the run early. After the run, open **Run History**.

- **Current** shows full cards for the active scenario or case. Select **Chat** to follow discussions and **Trace** to inspect actions. Select the token or file count for a usage breakdown or downloads.
- **All Runs** lists run IDs and update times across scenarios, newest first. Select a row to view the same details in place.
- `Delete Run` confirms first, then calls `DELETE /api/runs/<id>` with `X-Quickstart-Request: 1` and refreshes the list. It deletes the whole bundle (`runs/<id>` and `state/web-runs/<id>`) and is disabled while the worker is active.
- `POST /api/runs` now sends `scenario_ref` so every run is associated with its Scenario or `<scenario>/<case>` Case and can be filtered later.

## Custom Code

There is exactly one optional `.py` file per scenario, covering both layers:

1. Click `Download Current .py` (or call `GET /api/custom-code/template` for the annotated blank template). The browser rebuilds `scenario_custom_code.py` from the current draft: the complete non-UI `OVERRIDES` dict across all steps plus the full existing `WorldHandler` source when one is active.
2. Edit the file in a local editor, building directly on top of the current scenario state.
3. Upload it in the dialog. The browser sends it to `POST /api/custom-code/parse`, which validates the literal `OVERRIDES` dict and reports the override keys, the `WorldHandler` subclass and its structured summary. There is no in-browser code editor. Uploading hydrates every UI-expressible L1 field straight into the editable controls (Custom Code wins on upload); only non-UI rules stay residual.

- **L1** `OVERRIDES` is read with `ast.literal_eval` and merged directly into `scenario.json`. A pure-L1 file therefore produces no `world/handler.py` entry in the ZIP.
- **L2** is one optional `WorldHandler` subclass using the `maslab.world_sdk` decorators (`@action`, `@query`, `@guard`, `@invariant`). It is packed as `world/handler.py`, referenced by `config.world.handler`, and runs only when the server is started with `--allow-custom-handler`.
- **Precedence is absolute**: Custom Code values always win over UI selections on conflict. `world` and `task_templates` merge recursively; a nested `None` deletes a UI-generated entry; list/atomic sections are replaced as a whole.

The World step shows additional database and workspace settings under **Defined in Code**. In Tasks, open **Rules** to inspect the task machine, templates and event rules. Use **Code** at the top of any step to edit the Python configuration.

Without `--allow-custom-handler`, a package whose Custom Code declares an L2 handler is rejected with `CUSTOM_HANDLER_DISABLED`. `/api/health` reports the current `capabilities.custom_handler` value so Quick Start can disable Start until the server supports the package. A failed environment check also disables Start. Follow the Troubleshooting link to the User Guide and use Environment to retry. `capabilities.custom_scenarios` and `capabilities.custom_code` are always true.

## Files

- `app.mjs`: UI, editing, uploads and the five-step flow.
- `model.mjs`: draft validation, manifest serialization and ZIP export.
- `custom-code.mjs`: template rendering, literal `OVERRIDES` parsing, zero-eval `extractHandlerSummary`, the recursive precedence merge and `buildCurrentCustomCodePy()` for the pre-populated download.
- `residual.mjs`: the single pure definition of what counts as non-UI configuration (world, task machine, templates, tasks, events) shared by the panel and the download.
- `code-view.mjs`: JSON-only `Defined in Code` panels driven by `definedInCodeForStep(draft, step, uploads)`.
- `page-help.mjs`: English field help for every step.
- `bundle.mjs` and `presets/openlibrary/`: the sole packaged example, its bundled assets and `hydrateDraft()`, the unified hydration pipeline used by every Scenario/Case loader and by Custom Code uploads.
- `run.mjs`: Run step, live run status bar and the per-Scenario Run Artifact Manager.
- `styles.css`, `refined.css` and `landing.css`: builder and homepage styling.

## CLI and Web API

The builder uses the same catalog as the CLI:

```sh
python3 -m maslab scenario list
python3 -m maslab scenario save ./package --name my_scenario
python3 -m maslab scenario case list my_scenario
python3 -m maslab scenario case clone my_scenario/case_one --out ./case_work
python3 -m maslab scenario case save ./case_work --as my_scenario/case_two
python3 -m maslab scenario case delete my_scenario/case_two --yes
python3 -m maslab runs list --scenario my_scenario
python3 -m maslab runs show <run_id>
python3 -m maslab runs delete <run_id> --yes
```

A Scenario or Case is addressed as `<scenario>` or `<scenario>/<case>`. The Web API mirrors it: `GET /api/scenarios`, `GET /api/scenarios/<scenario>`, `GET /api/scenarios/<scenario>/cases/<case>`, `GET .../files/<path>`, `POST /api/scenarios/save`, `GET /api/runs?scenario=<ref>`, `GET /api/runs/<id>`, `DELETE /api/runs/<id>`, plus `/runs/<id>/chat.html` and `/runs/<id>/trace.html`. See [API.md](API.md) for payloads and status codes.

Serve `frontend/` over HTTP or HTTPS; do not open the entry using `file://`. Static hosting supports configuration, template download, local Custom Code parsing, the `Defined in Code` panels and package download; browsing, saving and running Scenarios and Cases, and the Run Artifact Manager require a compatible backend on the same origin. Selected files and unsaved drafts stay in browser memory.
