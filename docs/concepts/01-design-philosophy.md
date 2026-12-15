# 01 Design Philosophy

> How far an agent can go depends on the world it is placed in.

A single agent can reason sharply and still break things when it joins a team. Two well-meaning agents can each make sensible local calls and still overwrite each other's work — simply because they read different versions of the same record. **TruLab moves those real-world collaboration pressures directly into the experiment environment**: role boundaries, private vs. public information, shared mutable state, cross-system dependencies, and events that unfold over time.

## The Environment Layer for the Agentic AI Stack

TruLab gives agents an interactive, controlled world to work in. You declare the starting state and rules of the world, then watch how agents coordinate, compete, and recover when things go sideways.

The name is a nod to *The Truman Show*. Truman's town feels completely real — streets, jobs, coworkers, deadlines — yet everything sits inside a controlled studio. Good multi-agent environments need that exact balance:

- **Realism**: Keep the messy conditions that actually trip teams up — record revisions, access control, arrival delays, and irreversible actions.
- **Isolation**: Give every Run its own disposable copy of the world. Agents can update SQLite rows, edit files, merge Git branches, and chat freely without touching anything in production (model API calls and explicitly configured read-only mounts stay separately controlled).

## Controlled Experiments Instead of Guesswork

Most organizational questions are hard to settle on paper and risky to test in production:

- How should we split roles so handoffs don't eat all the gains of specialization?
- Should agents coordinate via chat, structured task states, or shared artifacts?
- What belongs in public guidelines versus role-private notes?
- How much autonomy helps before reliability drops?

With TruLab, you clone a parent **Scenario** into independent **Cases**, change **one variable at a time** (say, locking mode or review gating), and compare what actually happened across runs.

## Three Guiding Principles

TruLab treats the environment as standalone infrastructure — decoupled from models, harnesses, and orchestration libraries:

- **Realism**: Actions have real consequences. When a support agent refunds an order, every other agent querying that order sees the updated state immediately.
- **Reliability**: Identical scenario packages always compile to the exact same initial Core IR, and every Run logs task transitions, events, and world mutations independently so you can trace who read or wrote what and when. (Models and concurrent timing still vary across runs — that's part of what you're measuring.)
- **Scalability**: Start simple with **L1 declarative rules** in `scenario.json`, and drop into an optional **L2 Python `WorldHandler`** whenever a domain needs atomic multi-table logic. Mix Scenarios, Cases, and runtimes freely while the kernel schedules agents in parallel.

## Making Collaboration Failures Visible

**Strong individual agents don't automatically make a reliable team.** TruLab surfaces where collaboration actually breaks instead of hiding it:

- Under `concurrency: none`, a stale write silently clobbers an earlier edit. Switch to `optimistic` locking and the stale write returns `CONFLICT`, showing whether the agent re-reads and retries.
- TruLab enforces whatever rules you declare and records the result. Allow self-approval, and you can measure how often agents approve their own work. Require an independent reviewer, and the platform enforces it on every call.

When reviewing an A/B experiment, check the hard facts first — permissions, events, and final world mutations — then read the chat and traces to see *why* agents made those choices.

---

[Concepts Index](README.md) · [Next · 02 Overall Architecture](02-overall-architecture.md)
