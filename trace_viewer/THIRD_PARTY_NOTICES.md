# Third-party code

This viewer includes adapted portions of **dsh-maze**, https://github.com/lamost423/dsh-maze, pinned source revision `fb83f3076b4683f23672cefd571e63534f5bc166`.

Copyright (c) 2026 DeepSeek. MIT License. Full text: `vendor/DSH-MAZE-LICENSE` (must be included when distributing these files/bundle).

Borrowed code:

- `src/client/verdict.js`: `argTokens`, `argSimilarity`, `analyzeFailureChains`, with their original 0.6 similarity / 120-second recovery-window constants isolated in `vendor/dsh-maze-core.js`.
- `src/client/maze-upload.html`: `prog` adapted as `progress`, failure out/return cubic path construction, duration capsule rendering and progressive path reveal adapted in `maze-renderer.js`.

Our additions: canonical controller/dsh adapters, exact message-context relations, multi-agent/user invocation lanes, green published-message caps, lifecycle semantics, canvas navigation controls and deployment/export scripts.

Differences/limits: successful execution after a failure is not evidence the original business issue was solved. Failure verdicts currently rely on actual tool error flags/job failure states, without importing all upstream empty-search/blind-retry heuristics. We do not invent empty-result or blind-retry judgments. Message associations are listed as text, with no message connector arrows; failure detours/returns are dashed without arrowheads. No idle-gap time compression is currently enabled; timestamps and intervals remain wall-clock proportional. Playback controls are not exposed. Live host integration and upstream plugin APIs are not copied.
