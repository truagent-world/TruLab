# Token Usage Specification

Whenever traces are exported or a report is generated, TruLab writes (or refreshes) `runs/<run_id>/usage.json`. The Web UI (**Quick Start → Run** and **Run History**) and the CLI (`trulab runs`, `trulab report`, `trulab batch`) all read the exact same numbers.

## Offline CLI Commands

These commands read saved traces and controller logs only — **no model calls are made**:

```bash
trulab runs list               # List Runs with token usage summaries
trulab runs show DemoRun       # Show Run details and refresh HTML views
trulab report DemoRun          # Rebuild report.md and usage.json offline
trulab trace DemoRun           # Merge native dsh sessions first for older dsh Runs
```

## `usage.json` Schema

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

### Fields

Top-level totals and every bucket inside `by_agent`, `by_model`, and `by_task` share the same fields:

| Field | Type | Meaning |
| --- | --- | --- |
| `input_tokens` | `int \| null` | Uncached input tokens |
| `cache_read_tokens` | `int \| null` | Cache-hit read tokens |
| `cache_write_tokens` | `int \| null` | Cache-creation write tokens |
| `output_tokens` | `int \| null` | Model output tokens (reasoning tokens included in output are never double-counted) |
| `total_tokens` | `int \| null` | Exact sum of the four buckets above |
| `records` | `int` | Total observed model response / usage records |
| `metered` | `int` | Records carrying valid token counts |
| `missing_attempts` | `int` | Launched turns (`harness.started`) with zero observed responses or usage records |

> When `metered == 0`, all five `*_tokens` fields are `null` in JSON and shown as `—` in the UI instead of a misleading `0`.

### Slicing Dimensions (Don't Add Across Them)

`by_agent`, `by_model`, and `by_task` slice the **exact same records** three different ways — never sum them together:

- **`by_agent`**: Grouped by `agent_id`.
- **`by_model`**: Grouped by `<provider>/<model>` (`unknown` if missing; `dsh` defaults to `deepseek-official`).
- **`by_task`**: Grouped by `platform_task_id`. Coordination or claim turns not tied to a task land under `unknown` (**No linked task** in the Web UI).

## Completeness & Coverage

Always check `partial` and **Coverage** (`metered / records`) before comparing costs across Runs. `partial` becomes `true` (**Partial data** in the UI) if **any** of these happen:

1. No records were observed (`records == 0`).
2. At least one launched turn produced no response or usage (`missing_attempts > 0`).
3. Some observed records had invalid or missing token counts (`metered < records`).
4. Any `harness.stream_ended` event reported `complete != true`.

## Deduplication by Runtime

TruLab counts per model response so streaming deltas, turn rollups, and duplicate session exports never inflate totals:

| Runtime | Source Event | Deduplication Rule |
| --- | --- | --- |
| `dsh` | `assistant` / `message` records | `(run_id, agent_id, invocation_id, attempt_id, "dsh", source_seq)` |
| `pi` | Assistant `message_end` events | `(run_id, event_id)` |
| `command` | `runtime.event` (`usage` or `result`) | Any `usage` event in a turn suppresses usage on the final `result` |

- Tool-use loops, retries, and responses observed before a turn fails are all counted.
- Turns cancelled before process launch (`cancelled_before_start`) do not increment `missing_attempts`.

## Custom Runtime (`command`) Reporting

Custom `command` adapters can report usage in two ways:

1. **Per-request `usage` JSONL lines (recommended)** — Emit one delta per model request before the final `result` (never cumulative session totals):
   ```jsonl
   {"type":"usage","provider":"example","model":"my-model","usage":{"input":120,"cacheRead":30,"cacheWrite":0,"output":20}}
   {"type":"result","status":"completed","text":"NO_REPLY"}
   ```
2. **Turn summary on `result`** — Attach `provider`, `model`, and `usage` directly to the final `result` object (automatically ignored if any `usage` event was already emitted during that turn).

**Normalization rules**:
- Keep all four buckets disjoint: `input` (`inputTokens` / `input_tokens`) is **uncached input only**.
- For OpenAI-style `prompt_tokens` / `input_tokens_details`, TruLab automatically subtracts `cached_tokens` (and any `cache_write_tokens`) from `prompt_tokens`.
- All-zero placeholders, negative numbers, or a `totalTokens` / `total_tokens` value that disagrees with the four-bucket sum are rejected as unmetered.

---

[Reference Index](README.md) · [Scenario Contract](scenario-contract.md) · [Documentation Index](../README.md)
