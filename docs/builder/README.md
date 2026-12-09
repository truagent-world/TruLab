# Scenario builder

Entry: `docs/quick-start.html`. All current builder code and shared assets live in `docs/builder/`.

## Configuration flow

1. Scenario: choose Open Library or create a scenario.
2. Agent Teams: define Groups, then Agents and their group memberships.
3. Data: select the database and upload shared data-source files.
4. Channels & Tasks: configure workspace files and access, bind tasks to channels, and specify deliverables.
5. Run: configure the model connection and inspect execution and artifacts with a compatible backend.

Groups represent team functions; channels represent collaboration spaces. A channel can contain multiple tasks. Shared data and channel files are configured separately.

## Files

- `app.mjs`: UI, editing, uploads and configuration flow.
- `model.mjs`: draft validation, manifest serialization and ZIP export.
- `openlibrary.mjs` and `presets/openlibrary/`: preset configuration and bundled assets.
- `run.mjs` and `activity.mjs`: backend connection and activity display.
- `styles.css` and `refined.css`: builder styling.
- `landing.css`: homepage styling.

Serve `docs/` over HTTP or HTTPS; do not open the entry using `file://`. Static hosting supports configuration, but running agents requires a compatible backend on the same origin. See [API.md](API.md) for the API contract. Selected files and unsaved drafts stay in browser memory.

The previous implementation is preserved in Git history rather than a second builder directory.
