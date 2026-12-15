# Guide

This section focuses on TruLab's **CLI workflow**, **Custom Code scenario extensions**, **hands-on walkthroughs**, and **troubleshooting**. If you primarily use the browser UI, see the built-in [Web User Guide](http://localhost:8766/user-guide.html).

## Guides

| Document | Audience | What You Will Learn |
| --- | --- | --- |
| [Open Library Walkthrough: A Book Published in 2098](openlibrary-walkthrough.md) | First-time readers wanting a concrete example | Understand multi-agent concurrency conflicts and domain guards in 3 minutes — with a zero-dependency replay script ([tools/replay_library.py](../../tools/replay_library.py)) |
| [CLI Quickstart: Running Your First Controlled Experiment](quickstart.md) | Researchers running reproducible CLI & batch experiments | Full `trulab` workflow: environment checks, validation, cloning Cases, interactive/non-interactive/batch runs, traces, reports, and cleanup |
| [Custom Code & Scenario Extensions](custom-code.md) | Scenario authors adding L1 rules or an L2 `WorldHandler` | Quick Start's `scenario_custom_code.py` download/upload/merge flow, `--allow-custom-handler` boundary, and CLI `inspect` / `scaffold` / `validate-handler` tooling |
| [Environment & Troubleshooting](troubleshooting.md) | Operators hitting setup, Raft, runtime, or run issues | Diagnostic commands (`check_env.py`) plus fixes for 9 common failure modes |

## Continue Exploring

- Learn TruLab's design philosophy, architecture, kernel primitives, and scenario protocol → [Concepts](../concepts/README.md)
- Browse all four built-in scenarios and the reference template → [Scenarios](../scenarios/README.md)
- Look up schema fields, Agent Runtime bindings, or token accounting → [Reference](../reference/README.md)

---

[Back to Documentation Index](../README.md)
