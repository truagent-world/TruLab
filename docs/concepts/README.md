# Concepts

This section introduces **TruLab itself**: why multi-agent systems need a dedicated environment layer, how the platform is layered, how the kernel schedules and isolates execution, and how scenario packages compile into runnable environments. Reading chapters `01` through `04` in order is recommended.

## Chapters

| Chapter | Document | Focus |
| --- | --- | --- |
| 01 | [Design Philosophy](01-design-philosophy.md) | Controlled experiments for simulation and decision-making; Realism, Reliability, and Scalability |
| 02 | [Overall Architecture](02-overall-architecture.md) | How the interactive layer, scenario assets, platform kernel, and run artifacts connect via packages and Core IR |
| 03 | [Kernel Design](03-kernel-design.md) | Three orthogonal primitives, two symmetric pipes, context boundaries, L1/L2 worlds, and Run convergence |
| 04 | [Scenario Protocol](04-scenario-protocol.md) | Five scenario inputs, deterministic Core IR compilation, and shared packages across Quick Start, Custom Code, and CLI |

## Next Steps

- Run your first controlled experiment → [Guide](../guide/README.md)
- Browse built-in environments and the reference template → [Scenarios](../scenarios/README.md)
- Look up schema fields, runtime bindings, or token accounting → [Reference](../reference/README.md)

---

[Back to Documentation Index](../README.md)
