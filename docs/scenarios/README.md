# Scenarios & Template

TruLab ships with **4 built-in domain scenarios** and **1 starter template**, all built on the same `Scenario` / `Case` / `Run` contract. Quick Start shows **Open Library**, **Retail Operations**, and **Scientific Research** in the default catalog; all five can be validated and run from the CLI.

| Scenario | Inspired By | Agents | Tasks | World | Page · Diagram |
| --- | --- | --- | --- | --- | --- |
| `openlibrary_sampled` | Open Library API + GitHub Issues + `recentchanges` | 5 roles · 6 collab channels | 4-state review machine · 6 tickets + Wave 2 | Read-only SQLite + audit files + L2 catalog actions | [Docs](openlibrary_sampled.md) · [SVG](../assets/scenario-openlibrary.svg) |
| `tau_retail_fulfillment` | `sierra-research/tau-bench` retail DB, policy & tasks | 1 `Support` (scalable pool) · 0 collab channels | 3-state machine · 6 staggered tickets | Full retail SQLite + policy + 15 L2 tools | [Docs](tau_retail_fulfillment.md) · [SVG](../assets/scenario-tau-retail.svg) |
| `science_virtual_lab` | DKPES (ScienceAgentBench `#5`–`#8`) + *The Virtual Lab* | 5 research roles · 3 collab channels | Guarded 5-state machine · 4 studies | ELN DB + read-only `dkpes` workspace + L2 compute/review | [Docs](science_virtual_lab.md) · [SVG](../assets/scenario-science-virtual-lab.svg) |
| `cooperbench` | CooperBench + `pallets/jinja` dual-feature benchmark | `DevA` / `DevB` · `#engineering` | 3-state machine · 2 assigned tasks | **Pure L1**: `git` workspace + `submissions/` (no L2) | [Docs](cooperbench.md) · [SVG](../assets/scenario-cooperbench.svg) |
| `scenario_template` | Synthetic reference template (+ minimal L1 example) | `Operator` ×2 + `Reviewer` · 3 collab channels | Guarded 4-state machine · `at`/`world` events | L1 DB & files + L2 HOLD/decide/restock handler | [Docs](scenario_template.md) · [SVG](../assets/scenario-template.svg) |

## Quick CLI Commands

Every Scenario and Case (`<scenario>/<case>`) uses the exact same workflow (see [01 CLI Quickstart](../guide/01-quickstart.md)):

```bash
trulab validate scenarios/<scenario> --resolved                 # Validate and inspect Core IR
trulab world validate-handler scenarios/<scenario>              # Validate L2 handler (skip for cooperbench)
trulab run DemoRun --scenario <scenario> --non-interactive --idle-timeout 60 --duration 3600
```

## Two Ways We Sample Real-World Worlds

The two production-inspired scenarios illustrate two complementary offline sampling styles (both keep generator scripts and experimenter-only provenance reports under `reports/`):

| Dimension | Subgraph Sampling + Time Compression (`openlibrary_sampled`) | Full Upstream DB + Ticket Sampling (`tau_retail_fulfillment`) |
| --- | --- | --- |
| **World Seed** | 1-hop subgraph around real issues + clean background records; 6 entities rolled back (`?v=rev-1`); Wave 2 arrives at `T+180s` | Full upstream retail DB (500 users · 50 products · 1,000 orders), zero synthetic noise |
| **Schedule** | ~65 hours of community activity compressed into `T+0s ~ T+180s` | `--mode random --seed 158` samples 6 native tickets across `T+0s ~ T+220s` |
| **Best For** | Tiered RBAC, cross-group escalations, revision conflicts, change-stream audits | Policy compliance, auth checks, tool selection, and pool queue contention |

---

[Documentation Index](../README.md) · [01 CLI Quickstart](../guide/01-quickstart.md) · [04 Scenario Protocol](../concepts/04-scenario-protocol.md) · [Scenario Contract](../reference/scenario-contract.md)
