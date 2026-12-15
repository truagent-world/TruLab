# Trace Event Contract v1

The Trace viewer accepts a single canonical event, an array of events, `{"events": [...]}`, JSONL streams, or legacy `dsh` session exports.

```json
{"event_id":"evt-1","run_id":"run-1","type":"agent.state_changed","occurred_at":"2026-01-01T00:00:01.123Z","observed_at":"2026-01-01T00:00:01.130Z","source":"controller","source_seq":42,"agent_id":"stock","channel_id":"demo-channel","session_id":null,"turn_id":null,"invocation_id":"call-1","data":{"from":null,"to":"running"}}
```

## Core Event Semantics

- **Identifiers & timestamps**: `event_id` is unique within a `run_id`. `occurred_at` is the producer's event timestamp and `observed_at` is the observer's timestamp (both timezone-aware). When `occurred_at` is absent, fallback to `observed_at` is explicitly marked and never guessed; events with no timestamp remain in exports but are omitted from the timeline.
- **Implementation-level IDs**: A controller `run_id` represents one controller session, not automatically a business task. `channel_id` maps to a `Channel` (or task thread; `Group` is purely an actor label and never creates channels or directories), `session_id` maps to a runtime session, `invocation_id` identifies an execution, and `attempt_id` identifies retries. `source_seq` orders events only within the same source; `monotonic_ns` computes durations only within the same `clock_id`.
- **Message links**: Linked within the same `experiment_id` + `channel_id` (falling back to `run_id` isolation when `experiment_id` is absent) only when `context.prepared.data.message_slice.included` explicitly lists the message ID and body SHA-256 digests match. Channel observations may link to receiving contexts without guessing a missing sender execution. Partial slices are retained; dropped, self-sent, future, and ambiguous sources are excluded. Links attest context inclusion only, never model adoption or causal influence.
- **Tools & models**: Tool calls pair via session/turn/call IDs; background jobs merge via job/call IDs, leaving unfinished calls open-ended. Model bars denote observable response intervals, not pure inference time. Original events are always preserved verbatim.
- **Legacy blocks**: Future block events must originate from explicit CRUD commit boundaries carrying `block_id` / `revision`; legacy block configs were migrated to `groups`.

## WorldGateway & Scenario Events

- **`resource.service_called`** (`source: "controller"`): Emitted when an agent invokes `tools.py world <op>` or an event runs `world_call`. `data` carries `op`, `ok`, `mutated`, `target_keys`, optional `concurrency_signals` (`stale_overwrite`, `blind_write`, `optimistic_conflict`, `post_conflict_overwrite`), and structured `error_code` / `error` / `details` on failure.
- **`scenario.event_fired`**: Records triggered `at` / `task` / `file` / `observer` / `world` rules. Silent condition polling (`check_world` / `file` / `observer`) neither resets the activity clock nor emits `resource.service_called`.
- **`data.revisions[]`**: Successful service calls may attach handler-reported revisions: `{resource_key, read_rev}` on reads and `{resource_key, before_rev, after_rev}` on commits (recorded by Open Library for get, edit, relink, redirect, and delete). Dry runs and failures never report commits; `target_keys` or error details alone never prove version transfer.

## Identity & Observation Extension

Optional `task_id` and `experiment_id` accompany run/invocation IDs. New controller sessions generate an experiment UUID when none is supplied; `task_id` stays `null` unless specified. Viewer filters and metadata expose both; imported legacy logs remain unknown.

Native live observation separates producer `occurred_at` / `clock_id` / `monotonic_ns` / `source_seq` from adapter `observed_at` / `observer_clock_id` / `observed_monotonic_ns` / `record_seq`. Absent producer fields stay `null`; offline imports explicitly label export-read observation time.

Context records include message body and exact submitted fragment SHA-256, prompt SHA-256, and a bounded available-resource manifest (not a read audit or guarantee of the file version consumed later). `harness.stream_ended` reports stdout transport integrity, not internal harness completeness.

Integrity classification: missing run end = `open_or_interrupted_unknown`; truncated stream or ended run with open calls = `incomplete`. Only a malformed trailing unterminated JSONL line may be skipped with a warning; interior corruption is an error. Source files are never repaired or overwritten.

## Readable Projection

The viewer derives typed records, layered statuses, and same-path file operation lists without mutating raw events. Tool exit codes are extracted only from structured fields or a trailing `[exit code: N]` marker (plain text containing `"error"` is not treated as failure).

Optional `recovery_receipts` hold read-only redelivery receipts matched by `result_id`, sender, channel, `message_id`, and body hash while preserving historical `publication_failed` events. Version-transfer edges are never drawn when version metadata is missing.
