# Trace Viewer

All Trace viewer pages, scripts, styles, Python launcher, and tests live in this directory. `index.html` is the single entry for both **Detailed timeline** and the time-scaled **Metro map** (`#metro`; legacy `#timing` links redirect to the same view). TruLab Web, CLI, and offline file imports share one implementation.

Launch from the repository root with `trulab view <run_id>` (default port `8771`; refreshing reads the Run's latest merged snapshot), or invoke standalone:

```bash
python3 frontend/viewer/viewer.py --input /path/to/merged.json --port 8771
```

## Interaction & Display Semantics

- **Execution & detail inspection**: Click an execution block to inspect typed details (raw JSON collapsed by default), then toggle **Expand steps in timeline** to inspect individual model and tool steps (execution count ≠ model call count). Execution status, model truncation, command exit codes, and message delivery are displayed separately.
- **Detail panel behavior**: Switching timeline selections collapses other top-level detail cards and reuses previously viewed detail blocks (preserving nested sub-item expand states and scroll position). Clicking the same block or link again deselects and hides details while keeping global link toggles intact.
- **Message links**: Select an execution and use incoming/outgoing toggles — or enable **All message links** globally — to draw solid purple arrows. Arrows indicate strictly that a message was included in a turn's submitted context (matched within the same experiment/channel by message ID and body SHA-256), never proving model reliance or fault. Clicking a link displays timestamps, elapsed delta, and clock provenance without fabricating missing timestamps.
- **Same-file operations & file links**: The **Shared files** picker and **All file links** toggle draw undirected dashed blue lines between executions/tools and a file summary node, labeling read/write/modify/failure outcomes. Blue lines indicate same-path access only — never inferring version transfer or causality, and excluding uncaptured in-script file I/O.
- **Compact timeline & gap folding**: Blocks render as compact 100×60 px 3-line cards with ≥44 px spacing. Drag the canvas or scrollbar (or use buttons / `Shift`+wheel) to pan while keeping time ticks and agent lanes pinned. **Collapse long gaps** compresses idle intervals longer than 90 seconds with no active executions while keeping real timestamps in ticks and details.
- **Outcome summary filters**: Top summary pills batch-select matching records (model truncations, tool failures, recovered deliveries, task state events) with green selection borders alongside purple message-link highlights.
- **Read-only recovery receipts**: Local viewer sessions optionally load sibling `*release*.json` receipts matching `result_id`, sender, channel, `message_id`, and body digest as supplementary delivery evidence without modifying original files.

## Building & Checks

After editing `viewer-ui.js`, `maze-renderer.js`, or other sources, rebuild `app.js` and run checks:

```bash
python3 frontend/viewer/build_viewer.py
python3 frontend/viewer/check.py
```

See [docs/EVENTS.md](docs/EVENTS.md) for the canonical event contract and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for attribution (preserve `vendor/DSH-MAZE-LICENSE` when distributing).
