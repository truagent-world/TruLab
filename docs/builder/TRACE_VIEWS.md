# Trace views

`docs/trace-explorer.html` adapts the user's `Desktop/dist/trace-explorer.html` presentation, with its embedded Warehouse dataset removed. `?run=web_<id>#metro` loads the selected run through the existing trace endpoint; `#timing` opens proportional execution bars. Without a run ID, the user can import JSON locally.

The explorer uses the current `docs/viewer/trace-model.js` so resource operations and failures match the original viewer. File paths refer only to recorded file operations. Successful completed reads pulse from file to step; writes pulse from step to file. Failed or unconfirmed operations have static evidence links only. Pulses appear on selection/hover and are hidden with reduced motion. Same-path association does not establish version transfer.

The original detailed viewer remains at `/runs/<id>/view/`. Its package was restored from the user-supplied Desktop source after it was found absent from the project. Pre-change copies remain in `backups/trace-viewer-20261202-210116/`.

Verified with the existing Open Library run: 11 executions, 248 tools, 102 model steps, 34 failed tools; five file objects; no SVG marker-end arrowheads. Imported/embedded demo traces are not used as run results.
