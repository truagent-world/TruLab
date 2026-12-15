# Frontend Information Architecture & Case Display

Intended for product, design, and frontend contributors. Notes below distinguish current behavior from proposed UX improvements. For CLI user workflows, see the [CLI Quickstart](../../docs/guide/quickstart.md).

## Current Entrypoints

| Entrypoint | Current Behavior | Common Misconceptions |
| --- | --- | --- |
| [Homepage](../TruLab.html) | Leads from general questions into examples, then interactive sample traces for three environments | Homepage examples are curated demos; locally saved **Cases** live in Quick Start's catalog |
| [Catalog](app.mjs) | Reads `GET /api/scenarios`; shows **Open** on hover and opens on click | Click the numeric badge beside a Scenario to inspect its saved Cases |
| [Builder](../quick-start.html) | Five steps: `Scenario → Agents → World → Tasks → Run`; saving lives under `Run → Final configuration` | Users saving a variant may think they must start a Run first |
| [Run History](run.mjs) | **Current** shows full cards for the active Scenario/Case; **All Runs** lists all runs by ID and update time | Parent Scenarios and child Cases have distinct refs; viewing a parent does not roll up child Cases |
| [Trace Viewer](../viewer/README.md) | **Metro map** scales execution and handoffs by time; **Detailed timeline** expands steps | Homepage traces are built-in synthetic examples; live run traces open from **Run History** |

## Separating "Browse an Example" from "Edit an Experiment"

Presenters care about a concrete failure mode, scenario authors care about configuration, and reviewers care about comparing runs. All three share scenarios and evidence but benefit from direct entrypoints:

| Goal | First Screen Answers | Primary Action | Next Step |
| --- | --- | --- | --- |
| Learn TruLab | How do agents handle races and write conflicts? | View example | Read ticket, guardrails, two edit orders, and acceptance evidence |
| Author experiment | What can I reuse, and what one variable will I change? | Open Scenario / Edit Case | Enter the 5-step builder with persistent parent Scenario & Case header |
| Compare runs | Which runs answer the same question? | Inspect Run History | Compare acceptance results, coverage, and clickable trace evidence per Case |

## Homepage Reading Flow

The hero introduces TruLab as the environment layer. Top navigation links **Exploration** and **Trace**; utility icons on the right open [User Guide](../user-guide.html) and [Quick Start](../quick-start.html) with hover/focus labels.

1. **Exploration** groups domain-agnostic questions into three themes: system design & optimization (team size, [coordination](../case.html?id=coordination), specialization), capability & reliability (correctness, stability, adaptability), and risk & resilience (unintended effects, interference, fault recovery, agent offline continuity). Concrete plots, controls, and metrics live on dedicated example pages.
2. **Trace** defaults to Open Library concurrent edits and switches to Retail Operations duplicate returns or Scientific Research peer verification. All three are synthetic examples maintained separately from live experimental results.

Clicking **Scenario diagram** on an example page opens a zoomable modal preview (`Esc` or backdrop closes). Loadable packages live in Quick Start's catalog.

Platform internals are documented in [02 Overall Architecture](../../docs/concepts/02-overall-architecture.md) and [03 Kernel Design](../../docs/concepts/03-kernel-design.md).

[case.html](../case.html) reads entries keyed by URL `id` from [cases.js](cases.js) and displays the story, test design, and acceptance checks. Unpublished outcomes show *Results pending*; when published, `results` records conclusions, sample counts, and methodology backed by actual runs.

Styling lives in [landing.css](landing.css), navigation/scroll in [landing.js](landing.js), and sample timeline interactivity in [trace-example.js](trace-example.js).

## Proposed Catalog & Detail Enhancements

- **Catalog**: Show the first Case's question and a "View all N" trigger directly beneath each Scenario; give "Open Scenario" and "Expand Cases" separate focusable controls; retain parent Scenario names on Case search hits; prioritize title/status/actions on narrow screens.
- **Detail views**: Lead with the reader letter/ticket and two handling orders; highlight only relevant records when an outcome is selected; tuck raw config/JSON behind "View experiment setup"; expose restricted materials only in authorized review views.

## Copy Guidelines

- Keep list questions general (e.g., *"What happens when agents interfere with each other?"*).
- Tell the concrete story inside the detail page (see [Open Library Walkthrough](../../docs/guide/openlibrary-walkthrough.md)): one agent corrects `2098` to `2020` while another moves the edition — do both edits survive?
- Show "Edit Case" only when a real Case package exists, and "View Trace" only when a real Run exists.

## Code & Data Boundaries

- **Catalog**: Reuse `cases[]` and `ref` from `GET /api/scenarios`. Handle loading, empty catalog, zero Cases, no search hits, and offline backend distinctly (the offline Open Library preset must not imply zero local Cases).
- **Builder**: [bundle.mjs](bundle.mjs) handles reading, hydration, and merging; [model.mjs](model.mjs) validates and packages forms; [custom-code.mjs](custom-code.mjs) and [residual.mjs](residual.mjs) preserve non-form rules. Display pages read summaries without duplicating draft state.
- **Story content**: Keep narratives, scripts, acceptance checklists, and public excerpts in docs/presentation layers referenced by scenario ID rather than leaking spoilers into agent `briefing` or injecting undocumented keys into v3 manifests.
- **Results**: Query `GET /api/runs?scenario=<scenario>/<case>`. Always preserve Run ID and config fingerprint when comparing runs; keep task progress separate from human acceptance scoring.
- **Traces**: Reuse [message-links.js](../viewer/message-links.js). See [Trace Analysis Design](../viewer/docs/TRACE_ANALYSIS.md) for causality analysis plans. Rebuild viewer bundles with `python3 frontend/viewer/build_viewer.py` after editing viewer sources.

## UI Acceptance Checklist

- [x] Visitors without starting a Run can finish a concrete story and distinguish synthetic examples from live runs.
- [ ] Parent Scenarios open cleanly when zero Cases exist, and offline catalog state is surfaced clearly.
- [ ] Multi-Case catalogs support keyboard search, expand, open, and state preservation on back navigation.
- [ ] Saving a Case copy never overwrites its parent and preserves roles, permissions, residual rules, and seed files.
- [ ] Chat and Trace links opened from a Run point to the same Run; missing data never displays inferred verdicts.
- [ ] Core question, status, and primary action remain legible on desktop and narrow screens without relying on hover or color alone.
