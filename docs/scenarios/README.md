# Scenarios & Template

TruLab ships with **4 built-in domain scenarios** and **1 starter template**, all built on the same `Scenario` / `Case` / `Run` contract. Quick Start shows **Open Library**, **Retail Operations**, and **Scientific Research** in the default catalog; all five can be validated and run from the CLI.

| Scenario | Inspired By | Page · Diagram |
| --- | --- | --- |
| `openlibrary_sampled` | Open Library API + GitHub Issues + `recentchanges`| [Docs](openlibrary_sampled.md) · [SVG](../assets/scenario-openlibrary.svg) |
| `tau_retail_fulfillment` | `sierra-research/tau-bench` retail DB, policy & tasks | [Docs](tau_retail_fulfillment.md) · [SVG](../assets/scenario-tau-retail.svg) |
| `science_virtual_lab` | DKPES (ScienceAgentBench `#5`–`#8`) + *The Virtual Lab* | [Docs](science_virtual_lab.md) · [SVG](../assets/scenario-science-virtual-lab.svg) |
| `cooperbench` | CooperBench + `pallets/jinja` dual-feature benchmark | [Docs](cooperbench.md) · [SVG](../assets/scenario-cooperbench.svg) |
| `scenario_template` | Synthetic reference template (+ minimal L1 example) | [Docs](scenario_template.md) · [SVG](../assets/scenario-template.svg) |

## Quick CLI Commands

Every Scenario and Case (`<scenario>/<case>`) uses the exact same workflow (see [01 CLI Quickstart](../guide/01-quickstart.md)):

```bash
trulab validate scenarios/<scenario> --resolved                 # Validate and inspect Core IR
trulab world validate-handler scenarios/<scenario>              # Validate L2 handler (skip for cooperbench)
trulab run DemoRun --scenario <scenario> --non-interactive --idle-timeout 60 --duration 3600
```
---

[Documentation Index](../README.md) · [01 CLI Quickstart](../guide/01-quickstart.md) · [04 Scenario Protocol](../concepts/04-scenario-protocol.md) · [Scenario Contract](../reference/scenario-contract.md)
