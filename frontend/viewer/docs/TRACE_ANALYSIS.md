# Finding Handoffs Worth Adjusting in Traces

**Current Timeline & Future Dependency Analysis Design** · [Open Library Walkthrough](../../../docs/guide/openlibrary-walkthrough.md) · [Trace Event Contract v1](EVENTS.md)

When a user selects a failed sign-off, they want to know: *"Which step is still unfinished, who can clear that blocker, and what else could have run earlier?"* A practical first version can start directly from recorded event relationships without instrumenting every agent with vector clocks first.

## What Three Clock Models Solve

| Concept | Question Answered | Role in TruLab |
| --- | --- | --- |
| Cristian-style physical clock sync | Can timestamps across hosts be aligned? | Pairwise send/receive timestamps estimate skew (see [RFC 5905 §8](https://www.rfc-editor.org/rfc/rfc5905.html#section-8)). One-way delay assumes path symmetry and cannot establish business dependency |
| [Lamport logical clocks](https://lamport.azurewebsites.net/pubs/time-clocks.pdf) | How do we order displays to respect known happens-before edges? | Given local order and cross-process edges, `A → B` implies `L(A) < L(B)` (the converse does not hold); break ties with stable IDs |
| [Vector clocks](https://ocw.tudelft.nl/course-readings/1-2-5-time-synchronization/) | Are two events causally ordered within the modeled communication? | Each process maintains a vector updated element-wise on receive. Incomparable vectors indicate concurrency only if all shared state/channels are modeled; otherwise report *"no recorded path"* |

Because the controller records events centrally, direct predecessor/successor graph queries over a completed Run answer most postmortem questions. Evaluate vector clocks only when online cross-host merging or massive pair comparisons justify the complexity. Logical clocks never measure wall-clock duration.

## Separate Three Distinct Relations

1. **Scheduling order**: Two turns for the same agent run serially even across different channels. Label this *"scheduling order"* to avoid implying shared memory across channels.
2. **Information transfer**: A message entered a turn's context, or a read observed a committed revision. Neither alone proves the model acted on that information.
3. **Domain preconditions**: Scenario rules block `redirect_record` while active editions still reference the old work. A domain guard holds regardless of whether an actor saw a prior message.

## Evidence Already Recorded in the Repository

| Recorded Evidence | Can Display | Limitations |
| --- | --- | --- |
| `message.sent`, receipts & `context.prepared.data.message_slice.included` | Which message entered which turn (and whether sliced) | Reuse [extractMessageLinks](../message-links.js) checking scope, channel, message ID, and digest; do not link channel observations lacking a context manifest |
| `task.state_changed`, `platform_task_id`, `from_status`, `to_status` | Per-task state history and actors | List task history first; do not attribute a turn to a state change without an explicit wake source |
| `resource.service_called` (`op`, `mutated`, `target_keys`, errors, `concurrency_signals`) | Same-object accesses, failure reasons, and `CONFLICT`s | Open Library records `revisions[]` explicitly; other handlers must opt in. Shared `target_keys` alone may be validation reads |
| `workspace.fs_changed` & file paths | Same-path links and turn-boundary diffs | Keep links undirected when content versions are unavailable |
| `clock_id`, `monotonic_ns`, `observed_at`, `record_seq` | Same-clock durations and controller write order | Never mix occurred, observed, and commit times; controller `record_seq` is not a global causal chain |

## What Can Be Verified Today

Open the [homepage sample trace](http://localhost:8766/#traces). Its synthetic dataset follows [Order A in replay_library.py](../../../tools/replay_library.py) with illustrative messages, turns, and timestamps for explaining tool calls (not a live experiment verdict).

Selecting the rejected move at `37s` shows `CONFLICT` (`expected_rev=2` vs. `current_rev=3`) after the Catalog Editor committed revision 3, followed by the Librarian re-reading revision 3 and committing revision 4 at `51s`. Open Library maps package IDs to role titles in the Web UI while keeping package IDs unchanged in configs and raw logs:

| Package ID | Web UI Display Name |
| --- | --- |
| `Contributor` | Catalog Editor |
| `ImportOp` | Import Analyst |
| `LIT` | Librarian |
| `SuperLib` | Lead Librarian |
| `Maintainer` | Data Engineer |

## Proposed Next-Stage Interactions

1. **Inspect a failure**: Show target object, op, error, actor, and raw `event_id`; translate `expected_rev=2` / `current_rev=3` plainly (*"submitted against rev 2; current rev is 3"*).
2. **Trace direct predecessors**: Show verified 1-hop predecessors first with on-demand expansion; label edges *"included in context"* vs. *"read committed revision"*; keep same-object accesses undirected with clickable evidence.
3. **Trace downstream impact**: Jump from a conflict to re-read, retry, and acceptance; distinguish *"recovered after rejection"*, *"unresolved"*, and *"missing evidence"*.
4. **Compare two Cases**: Hold model, data, and schedule fixed; report acceptance, retries, and wall-clock duration together without claiming improvement if fewer retries slowed total completion.

## Graph Indexing Notes

- Key raw nodes by `(run_id, event_id)` and group execution details by `invocation_id` and `attempt_id`. Cross-session links on resume are allowed only within matching `experiment_id`.
- Build predecessor/successor indexes over events (preserving multi-turn back-and-forth between the same agent pair). Surface cycles or conflicting digests rather than guessing.
- Separate confirmed edges from auxiliary links; transitive reduction hides only redundant same-type paths while preserving access to raw edges. Never infer edges by temporal proximity.

## Backend Instrumentation Roadmap

[observer.py](../../../trulab/observability/observer.py) may observe tool calls with only agent identity on standalone socket threads. Open Library already emits `data.revisions[]` (`read_rev` or `before_rev`/`after_rev`) via `record_revision`. Phased follow-ups:

- Assign controller `operation_id` and propagate confirmed `invocation_id`, `attempt_id`, and task refs to tool handlers (leave empty if ambiguous).
- Emit explicit read/write revisions (plus object generation if versions can reset) across more scenario handlers.
- Record trigger event IDs, blocker objects, and unblock events for task wakes and guards without logging restricted file bodies.
- Compute critical paths only across confirmed required edges and comparable clocks; keep *"message-to-context delay"* separate from blocking time and avoid double-counting nested tool durations.

### Verification Cases

- Message predates a turn but is absent from `included` (or digest mismatches) → no edge.
- Two actors read rev 2, A commits rev 3, B's rev 2 write fails → shared read + conflict, no new rev created on rejection.
- B reads A's rev 3 and commits rev 4 → confirmed revision-transfer edge.
- Same agent switches channels → scheduling order only; missing logs or mismatched clocks stay unknown.
