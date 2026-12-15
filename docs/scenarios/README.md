# Scenarios & Template

TruLab uses a single `Scenario` / `Case` / `Run` contract across domains. The repository ships **4 built-in domain scenarios** and **1 reference template**. Each scenario page documents its **data & architecture provenance** alongside its **Agent**, **Task**, and **World** setup.

> For package layout and full schema syntax, see [Scenario Contract Reference](../reference/scenario-contract.md). For Core IR compilation and two-tier world extensions, see [03 Kernel Design](../concepts/03-kernel-design.md) and [04 Scenario Protocol](../concepts/04-scenario-protocol.md).

## Overview

Quick Start displays **Open Library** (`openlibrary_sampled`), **Retail Operations** (`tau_retail_fulfillment`), and **Scientific Research** (`science_virtual_lab`) in the default catalog; all five packages can be validated and run from the CLI.

| Scenario | Source | Agents | Tasks | World | Docs · Diagram |
| --- | --- | --- | --- | --- | --- |
| `openlibrary_sampled` | Open Library API + GitHub Issues + `recentchanges` | 5 roles · 6 collaboration channels | 4-state review machine · 6 tickets + Wave 2 | L1 read-only SQLite + audit files + L2 domain actions & guards | [Docs](openlibrary_sampled.md) · [SVG](../assets/scenario-openlibrary.svg) |
| `tau_retail_fulfillment` | `sierra-research/tau-bench` retail DB, policy & tasks | 1 `Support` default (scalable pool) · 0 collaboration channels | Default 3-state machine · 6 staggered tickets | L1 full read-only retail DB + policy + 15 L2 official tools | [Docs](tau_retail_fulfillment.md) · [SVG](../assets/scenario-tau-retail.svg) |
| `science_virtual_lab` | DKPES (ScienceAgentBench `#5`–`#8`) + *The Virtual Lab* | 5 research roles · 3 collaboration channels | Guarded 5-state research machine · 4 studies | L1 ELN DB + read-only `dkpes` workspace + L2 compute/verify/review | [Docs](science_virtual_lab.md) · [SVG](../assets/scenario-science-virtual-lab.svg) |
| `cooperbench` | CooperBench + `pallets/jinja` dual-feature benchmark | `DevA` / `DevB` · 1 `#engineering` channel | Default 3-state machine · 2 assigned tasks | **Pure L1**: `git` workspace + `submissions/` collection (no L2) | [Docs](cooperbench.md) · [SVG](../assets/scenario-cooperbench.svg) |
| `scenario_template` | Synthetic reference template (+ minimal L1 example) | `Operator` pool ×2 + `Reviewer` · 3 collaboration channels | 4-state review machine (guarded) · `at`/`world` events | L1 DB & files + L2 HOLD/decide/restock handler | [Docs](scenario_template.md) · [SVG](../assets/scenario-template.svg) |

## Common Validation & Run Commands

Every Scenario and Case (`<scenario>/<case>`) shares the same CLI workflow (see [CLI Quickstart](../guide/quickstart.md)):

```bash
trulab validate scenarios/<scenario> --resolved                 # Validate and print resolved Core IR
trulab world validate-handler scenarios/<scenario>              # Validate L2 handler (skip for cooperbench)
trulab run DemoRun --scenario <scenario> --non-interactive --idle-timeout 60 --duration 3600
```

## Two Real-World Sampling Paradigms

The two realistic community/business scenarios illustrate complementary offline sampling paradigms. Both preserve reproducible generator scripts and keep provenance/bias reports under `reports/` (hidden from agents):

| Dimension | Paradigm A: Subgraph Sampling + Time Compression (`openlibrary_sampled`) | Paradigm B: Full Upstream DB + Native Ticket Sampling (`tau_retail_fulfillment`) |
| --- | --- | --- |
| **World Seed** | 1-hop subgraph around target issues + background pool; 6 entities rolled back via `?v=rev-1`; Wave 2 injected at `T+180s` | Full upstream retail DB (500 users · 50 products · 1,000 orders), zero synthetic orders or injected noise |
| **Schedule** | ~65 hours of real community activity compressed into `T+0s ~ T+180s` | `--mode random --seed 158` samples 6 native English tickets staggered across `T+0s ~ T+220s` |
| **Best For** | Tiered RBAC, cross-group escalations, revision conflicts, and change-stream audits | Policy compliance, tool selection, authentication, and homogeneous-pool queue contention |

---

[Back to Documentation Index](../README.md) · [CLI Quickstart](../guide/quickstart.md) · [04 Scenario Protocol](../concepts/04-scenario-protocol.md) · [Scenario Contract Reference](../reference/scenario-contract.md)
