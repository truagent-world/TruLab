# Reference

Concise technical specs for TruLab's scenario package contract and token usage accounting — meant to be kept open as a lookup when authoring scenarios or analyzing runs.

## Core Specs

| Document | What It Covers |
| --- | --- |
| [Scenario Contract](scenario-contract.md) | `schema_version: "3.0"` layout, five deterministic expansion rules, full `config` syntax, L2 `WorldHandler` SDK, and static validation |
| [Token Usage](usage.md) | `runs/<run_id>/usage.json` schema, `partial` / coverage rules, multi-runtime deduplication, and custom `command` reporting |

## Module-Local Specs

Kept right next to the frontend code they describe:

- [Web Backend API](../../frontend/builder/API.md) — Local HTTP endpoints, Custom Code parsing, and security boundaries
- [Trace Event Contract v1](../../frontend/viewer/docs/EVENTS.md) — Canonical trace event schema and Trace viewer inputs

---

[Back to Documentation Index](../README.md)
