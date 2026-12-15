# Reference

Objective technical specifications for TruLab's scenario schema, Agent Runtime bindings and custom protocol, and token usage accounting. Intended for scenario authors and platform engineers.

## Core Platform Specifications

| Document | Coverage |
| --- | --- |
| [Scenario Contract Reference](scenario-contract.md) | `schema_version: "3.0"` package layout, five deterministic expansion rules, full config syntax, L2 `WorldHandler` SDK, and validation commands |
| [Agent Runtime Integration](agent-runtime.md) | `dsh`, `pi`, and `command` runtimes, Web & CLI per-role bindings, the `trulab-runtime-v1` JSONL protocol, and credential isolation |
| [Token Usage Specification](usage.md) | `runs/<run_id>/usage.json` schema, `partial` and coverage rules, multi-runtime deduplication, and `command` JSONL reporting contract |

## Module-Local Interface Specs

Maintained alongside their corresponding frontend modules for UI development and offline trace parsing:

- [Web Backend API](../../frontend/builder/API.md): Local HTTP endpoints, Custom Code parsing, and security boundaries
- [Trace Event Contract v1](../../frontend/viewer/docs/EVENTS.md): Canonical trace event schema and Trace viewer input formats

---

[Back to Documentation Index](../README.md)
