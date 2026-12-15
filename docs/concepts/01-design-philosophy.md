# 01 Design Philosophy

> How far an agent can go depends on the world it is placed in.

Even when a single agent reasons well and uses tools effectively, multi-agent collaboration inside an organization still breaks down. Two roles can each make sound local decisions yet produce conflicting outcomes because they read different versions of a record. **TruLab puts the conditions that shape collaboration directly into the experiment environment** — role boundaries, information visibility, shared mutable state, cross-system dependencies, and time evolution.

## The Environment Layer for the Agentic AI Stack

**TruLab (The Environment Layer for the Agentic AI Stack)** provides an interactive, controlled world for agents. Researchers declare the world's initial state and operational rules, then observe how agents coordinate, compete, and make decisions.

The name pays tribute to *The Truman Show*. Truman's town contains streets, neighbors, jobs, and relationships — all unfolding inside a well-defined studio boundary. Designing an agent experimentation environment demands the same balance of realism and isolation:

- **Realism** preserves data relationships, cross-system dependencies, operational constraints, and time pressure.
- **Isolation** gives every Run its own disposable copy of the world. Agents can write databases, edit files, merge Git branches, and exchange messages without touching production systems (model API calls and explicitly configured external mounts remain managed separately).

## Controlled Experiments for Simulation and Decision-Making

Around any "what-if" question, researchers derive multiple **Cases** from the same parent **Scenario**. Changing one condition at a time makes it possible to measure how organizational design changes collaboration:

- How should work be divided to balance specialization against handoff overhead?
- How should roles coordinate — synchronous chat, asynchronous tasks, or indirect shared artifacts?
- Where should information boundaries sit — what belongs in public guidelines versus role-private files?
- How much autonomy should agents have to balance initiative, reliability, and control?

These questions cannot be answered reliably on paper, nor is it safe to test them directly in production. Running identical business semantics under different team topologies, permission boundaries, and concurrency policies lets decision-makers observe collaboration under stress before paying real-world costs.

## Three Design Principles

TruLab treats the environment layer as standalone infrastructure, decoupled from models, agent harnesses, and orchestration frameworks. Scenario authors can evaluate three independent dimensions:

### Realism

Scenarios retain the business conditions that actually affect collaboration: concurrency, contention, arrival delays, record revisions, role-based access control, and irreversible actions. When a support agent issues a refund, subsequent queries from any role must observe the updated order state.

### Reliability

Identical scenario inputs deterministically compile to the same initial configuration. Every Run records task transitions, event triggers, and world mutations independently so researchers can trace who read or wrote what and when. Model nondeterminism and concurrent timing can still produce different trajectories across runs.

### Scalability

Scenarios extend world semantics via **L1 declarative rules** and an optional **L2 domain handler** (`WorldHandler`). Experimenters freely combine Scenarios, Cases, and Agent Runtimes. The kernel tracks context per `(Agent, Channel)` pair and schedules distinct agents in parallel.

## Making Collaboration Failures Observable

**Strong single-agent capability does not guarantee reliable multi-agent collaboration.** Roles holding different pieces of evidence can reach conflicting conclusions or drop updates during handoffs. TruLab surfaces these failures transparently for inspection.

For example, if two agents submit edits based on the same stale record revision: under `concurrency: none`, the later write overwrites the earlier one; under `optimistic` locking, the stale write triggers `CONFLICT`, letting the agent decide whether to re-read and retry.

**The platform enforces declared rules and records outcomes.** If a scenario allows self-approval, an agent approving its own work is an observable behavioral outcome. If the scenario requires an independent reviewer, the platform enforces that rule on every call.

When designing a controlled experiment, save two Cases from the same Scenario and change only one variable — such as locking mode or review gating. During review, verify permissions, events, and world mutations first, then analyze agent reasoning and chat messages.

---

[Back to Documentation Index](../README.md) · [Concepts Overview](README.md) · [Next · 02 Overall Architecture](02-overall-architecture.md)
