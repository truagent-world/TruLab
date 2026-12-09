# Scenario builder prototype

Entry: `docs/quick-start.html`. The previous scripted Quick Start is preserved at `docs/quick-start-demo.html`.

Run from the project root:

```sh
python3 -m maslab.web --port 8766
```

Open http://localhost:8766/quick-start.html. Serve over localhost or HTTPS (ES modules and crypto.randomUUID); do not open directly with file://.

## Implemented

- List-first Open Library entry; configuration is revealed only after choosing or creating a scenario.
- Four steps: scenario details, team, task selection, run. Optional settings are collapsed.
- Open Library uses the repository’s real database, handler, state machine and role source files, with six editable Quick Start task choices. Original timed events are not enabled by default. Fixed preset identities remain stable because runtime policies reference them; use a blank scenario for fully custom identities.
- Stable internal IDs, group/channel membership, permission-filtered task candidates, blocked deletion of referenced objects.
- Drawer editors, contextual optional settings, validation links back to affected objects.
- SQL/SQLite file selection; SQLite header check; 20 MiB per-file cap. Files remain in browser memory.
- Three time-triggered event actions and optional output descriptions.
- JSON preview/download and dependency-free ZIP export containing data, event payloads and output directories.

## Integration boundaries

The editor draft and selected files remain browser-local and are lost on refresh. Open Library now has a loopback HTTP backend, isolated worker, live polling dashboard, run history, artifact downloads, and embedded Trace viewer. See API.md for supported edits and local environment requirements.

`model.mjs` owns draft validation and manifest serialization. `app.mjs` owns DOM interaction. User-facing task candidates map to `eligible` selectors, not simultaneous assignees. All current groups receive read-only access to explicitly listed tables. Arbitrary database schema and operation semantics require platform validation. SQL is never executed in the browser.

The platform must replace prototype metadata (`custom_scenario`, version `1.0.0`, `LicenseRef-User-Provided`) with its own identity/version/provenance policy, provide table permissions/operation schemas, securely stage uploads, and run the existing `load_template` validation before starting a run. LicenseRef is a placeholder, not an assertion about uploaded data rights. Repeated imports need distinct platform IDs or versions.

Future multi-tenant API evolution: upload files -> return opaque references; validate draft + references -> return field-addressable errors and immutable package version; start that version -> return run ID; subscribe to run state/trace/artifact links. Never trust front-end paths or validation alone.

## Verification

`node --test tests/test_builder.mjs` exercises reference renames, lost permissions, invalid events and ZIP generation. It emits `/tmp/truagent-builder-check/package.zip` for integration checking with the existing Python `load_template` validator. A package containing all three event actions has passed that validator.

API integration details and runnable CLI instructions: [API.md](API.md).

## Current UI scope

Team configuration shows Groups first, then Agents; channel management is not exposed. Blank scenes receive a default `general` channel whose membership follows all configured Groups. Presets retain their runtime channels. Task settings, events and outputs are expanded on the task page. Explicit return controls lead to the scenario list and task templates.

The custom database table-name field has been removed. No table inference service is connected yet: blank-scene data can be selected and the draft edited, but runnable package export is blocked until the platform supplies recognized table metadata. Open Library already contains this metadata and can still export.
