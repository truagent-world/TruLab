# TruLab Documentation

Welcome to the TruLab docs. Whether you are running your first controlled experiment, building a custom scenario, or hacking on the kernel, everything is organized into four short sections.

## Where to Start

- **New to TruLab?** Install via the [root README](../README.md), then follow [01 CLI Quickstart](guide/01-quickstart.md) (or open the in-app [Web User Guide](http://localhost:8766/user-guide.html) once the local server is running).
- **Authoring or customizing a scenario?** Read [04 Scenario Protocol](concepts/04-scenario-protocol.md), try [02 Custom Code & Extensions](guide/02-custom-code.md), and keep [Scenario Contract](reference/scenario-contract.md) open as a lookup.
- **Curious how the platform works under the hood?** Read [Concepts 01–04](concepts/README.md) in order — each chapter takes a few minutes and includes an architecture diagram.

---

## Documentation Map

### [Guide](guide/README.md) — Practical Workflows

1. [01 CLI Quickstart](guide/01-quickstart.md) — Clone Cases, run controlled or batched experiments, and review artifacts.
2. [02 Custom Code & Extensions](guide/02-custom-code.md) — Add L1 `OVERRIDES` or an L2 `WorldHandler` in Quick Start or the CLI.
3. [03 Environment & Troubleshooting](guide/03-troubleshooting.md) — Diagnose setup issues (`check_env.py`) and fix common errors.

### [Concepts](concepts/README.md) — How TruLab Works

1. [01 Design Philosophy](concepts/01-design-philosophy.md) — Why multi-agent systems need a dedicated environment layer.
2. [02 Overall Architecture](concepts/02-overall-architecture.md) — How the Web UI, CLI, packages, kernel, and run artifacts fit together.
3. [03 Kernel Design](concepts/03-kernel-design.md) — Three primitives (`Agent`, `World`, `Task`), two pipes (`WorldGateway`, `Channel`), and convergence.
4. [04 Scenario Protocol](concepts/04-scenario-protocol.md) — How scenario packages compile deterministically into Core IR.

### [Scenarios](scenarios/README.md) — Built-in Environments

- [Scenarios Overview](scenarios/README.md) — Side-by-side comparison and real-world sampling notes.
- [openlibrary_sampled](scenarios/openlibrary_sampled.md) · [tau_retail_fulfillment](scenarios/tau_retail_fulfillment.md) · [science_virtual_lab](scenarios/science_virtual_lab.md) · [cooperbench](scenarios/cooperbench.md) · [scenario_template](scenarios/scenario_template.md)

### [Reference](reference/README.md) — Specs & Contracts

- [Scenario Contract](reference/scenario-contract.md) — Full `schema_version: "3.0"` syntax, expansion rules, and `WorldHandler` SDK.
- [Token Usage](reference/usage.md) — `runs/<run_id>/usage.json` schema, coverage rules, and custom runtime reporting.
- Module-local specs: [Web Backend API](../frontend/builder/API.md) · [Trace Event Contract v1](../frontend/viewer/docs/EVENTS.md)

---

## Key Terms

| Term | Plain-English Meaning |
| --- | --- |
| **Scenario** | A reusable environment package (`scenario.json` + seed data + optional `world/handler.py`). |
| **Case** | An independent variant saved under `scenarios/<scenario>/cases/<case>/` so you can test one change cleanly. |
| **Run** | One isolated execution stored in `runs/<run_id>/` with its own chat log, trace, world state, and `usage.json`. |
| **Primitives & Pipes** | **Agents** work on **Tasks** inside a **World**. `WorldGateway` mediates tool access; `Channel` carries messages. |
| **L1 / L2** | **L1** is declarative rules in `scenario.json`. **L2** is optional Python domain logic (`WorldHandler`) for atomic transactions, `@guard`s, and `@invariant`s. |
| **Core IR** | The fully expanded internal config produced by `trulab validate <package> --resolved`. |
| **Converged** | The Run stopped cleanly after the idle window passed with no remaining active work — check task completion separately. |
