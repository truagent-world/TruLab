# Token Usage Specification

Whenever traces are exported or a report is generated, TruLab writes or refreshes `runs/<run_id>/usage.json`.

- **Web UI (Quick Start → Run)**: The live status bar shows the latest token snapshot. Expand the token total in **Run History** for per-dimension breakdowns, or click the file count to download `usage.json`.
- **CLI & Batch**: `trulab runs`, `trulab report`, and `trulab batch` share the exact same accounting logic.

## CLI Inspection & Offline Rebuild

Run from the repository root; these commands read saved traces and controller events only and **make no model calls**:

```bash
trulab runs list               # List Runs with token usage summaries
trulab runs show DemoRun       # Show Run details and refresh HTML views
trulab report DemoRun          # Rebuild report.md and usage.json offline
trulab trace DemoRun           # Merge native dsh sessions first if rebuilding historical dsh Runs
```

## `usage.json` Schema & Fields

### Top-Level Structure

```json
{
  "run_id": "DemoRun",
  "partial": false,
  "records": 12,
  "metered": 12,
  "missing_attempts": 0,
  "input_tokens": 18400,
  "output_tokens": 2350,
  "cache_read_tokens": 9200,
  "cache_write_tokens": 600,
  "total_tokens": 30550,
  "by_agent": { "Contributor": { "...": "..." } },
  "by_model": { "deepseek-official/deepseek-flash": { "...": "..." } },
  "by_task": { "K-1": { "...": "..." }, "unknown": { "...": "..." } }
}
```

### Field Definitions

The top-level totals and every bucket under `by_agent`, `by_model`, and `by_task` share the same fields:

| Field | Type | Meaning |
| --- | --- | --- |
| `input_tokens` | `int \| null` | Uncached input tokens |
| `cache_read_tokens` | `int \| null` | Cache-hit read tokens |
| `cache_write_tokens` | `int \| null` | Cache-creation write tokens |
| `output_tokens` | `int \| null` | Model output tokens (reasoning tokens already included in output are not double-counted) |
| `total_tokens` | `int \| null` | Exact sum of the four buckets above |
| `records` | `int` | Total observed model response / usage records |
| `metered` | `int` | Number of records carrying valid token counts |
| `missing_attempts` | `int` | Launched turns (`harness.started`) with zero observed responses or usage records |

> When `metered == 0`, all five `*_tokens` fields are `null` in JSON and rendered as a dash (`—`) in the UI rather than a misleading `0`.

### Grouping Dimensions (Do Not Sum Across Dimensions)

`by_agent`, `by_model`, and `by_task` slice the **same underlying set of records** along three views — **never add totals across dimensions**:

- **`by_agent`**: Grouped by `agent_id`.
- **`by_model`**: Grouped by `<provider>/<model>`. Identical model names under different providers are tracked separately; missing provider or model names appear as `unknown` (`dsh` defaults to `deepseek-official` when provider is unset).
- **`by_task`**: Grouped by `platform_task_id`. Cross-channel coordination and claim turns not bound to a task appear under `unknown` (**No linked task** in the Web UI).

## Completeness & Coverage Rules

Before comparing costs across Runs, inspect `partial` and **Coverage** (`metered / records`).

`partial` is set to `true` (**Partial data** in the UI) if **any** of the following hold:

1. Zero records were observed (`records == 0`);
2. One or more launched attempts produced no response or usage (`missing_attempts > 0`);
3. Some observed records lacked valid token counts (`metered < records`);
4. Any `harness.stream_ended` event recorded `complete != true`.

## Collection Sources & Deduplication

TruLab counts at the granularity of individual model responses, preventing double-counting from streaming deltas, turn rollups, or duplicated native session exports:

| Runtime | Event Source | Deduplication |
| --- | --- | --- |
| `dsh` | `assistant` / `message` records | Deduplicated by `(run_id, agent_id, invocation_id, attempt_id, "dsh", source_seq)` |
| `pi` | Assistant `message_end` events | Deduplicated by `(run_id, event_id)` |
| `command` | `runtime.event` (`usage` or `result`) | If at least one `usage` event is emitted during a turn, usage on `result` is ignored |

- Tool-use loops, retries, and responses observed prior to turn failure are all included.
- Attempts cancelled before process launch (`cancelled_before_start`) do not increment `missing_attempts`.
- A single turn may produce multiple model responses; if it produces none, it counts once toward `missing_attempts`.

## Custom Runtime (`command`) Reporting Contract

Custom `command` adapters (see [Custom Agent Protocol](agent-runtime.md#custom-agent-protocol)) can report token usage in two ways:

### Option 1: Per-Request Incremental `usage` Events (Recommended)

Emit one JSONL line per model request before the final `result`. **Emit per-request deltas — never cumulative session totals**:

```jsonl
{"type":"usage","provider":"example","model":"my-model","usage":{"input":120,"cacheRead":30,"cacheWrite":0,"output":20}}
{"type":"result","status":"completed","text":"NO_REPLY"}
```

### Option 2: Turn Summary on the Final `result`

Alternatively, attach `provider`, `model`, and `usage` directly to the single `result` object for the turn. If any `type: "usage"` record was already emitted during that turn, usage on `result` is automatically ignored.

### Field Aliases & OpenAI Normalization

- All four buckets must be disjoint: `input` (or `inputTokens` / `input_tokens`) represents **uncached input only**.
- When OpenAI-style fields are reported (`prompt_tokens` or `input_tokens_details`), TruLab automatically subtracts `prompt_tokens_details.cached_tokens` (and any `cache_write_tokens`) from `prompt_tokens` so all four buckets remain disjoint.
- All-zero placeholder objects, negative values, or an explicit `totalTokens` / `total_tokens` that does not equal the sum of the four buckets are rejected as unmetered (`metered` is not incremented).

---

[Back to Reference Index](README.md) · [Agent Runtime Integration](agent-runtime.md) · [Scenario Contract Reference](scenario-contract.md)
