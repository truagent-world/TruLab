# Open Library Walkthrough: A Book Published in 2098

> **Understand why TruLab tests multi-agent collaboration inside a controlled world — in 3 minutes.**
>
> Adapted from the sampled [reader report](../../scenarios/openlibrary_sampled/events/community_report_conspiracy.md) and [import issue](../../scenarios/openlibrary_sampled/events/github_issue_14670.md) in [`openlibrary_sampled`](../scenarios/openlibrary_sampled.md). Works both as a self-guided walkthrough and a 3-minute live demo script; both write sequences below can be reproduced locally with zero model keys or Raft setup.

One reader letter, two duplicate work pages, and two catalog records claiming a publication year of **`2098`**. Before reading on: **how many publication years should the team change?**

---

## Act 1｜0:00–0:30　Why Can't the Reader Find Their Book?

**Scene**: Place two search results side by side — *A conspiracy of bones* on the left and *Conspiracy of Bones* on the right, both linked to author Kathy Reichs.

**Reader report**: *"I bought this book in 2020. Why does its ISBN show 2098 on your site? And the link my friend bookmarked opens a different page than mine."*

The reader provides ISBN **`9781785151187`**. That edition exists in the catalog as `OL40459144M`, currently attached to the duplicate work page on the right (`OL29405311W`). The reader expects the old URL to resolve to the canonical book page after cleanup.

**Pause to consider**: Should the team merge the two work pages immediately, or check what editions are still linked to the old page first?

---

## Act 2｜0:30–1:00　Even the Lead Librarian Is Blocked

**Scene**: Expand the old work page `OL29405311W` and its linked edition. The Lead Librarian attempts to redirect `OL29405311W` to the canonical work `OL20652399W`. The system rejects the call with `PRECONDITION_FAILED`, citing active edition `OL40459144M`.

**Mechanism**: Even the highest-privileged role cannot bypass a world-layer domain guard. Active editions must be moved off the duplicate work page before redirecting the old link.

Five specialized roles participate in `openlibrary_sampled`:

| Package ID | Web UI Display Name | Responsibilities & Permission Boundary |
| --- | --- | --- |
| `Contributor` | Catalog Editor | Holds reader copyright-page clues; can fix publication year (`edit_record`), cannot move editions |
| `LIT` | Librarian | Verifies duplicate works; authorized to move editions (`relink_edition`) to the canonical work |
| `SuperLib` | Lead Librarian | Reviews proposals; holds exclusive sign-off for `redirect_record` and `delete_record` |
| `ImportOp` | Import Analyst | Audits suspicious import batches and holds back conflicting records |
| `Maintainer` | Data Engineer | Investigates how sentinel `2098` dates entered the catalog (parallel track; outside the replay script) |

---

## Act 3｜1:00–1:45　Editing Different Fields, Still Colliding

**Scene**: Zoom in on edition record `OL40459144M`. Both the Catalog Editor and the Librarian read revision `2`: one plans to fix `publish_date` to `2020`, the other plans to relink the edition to `OL20652399W`.

**Collision**: Even though they intend to change different fields, the Catalog Editor saves first, advancing the record to revision `3`. When the Librarian submits `relink_edition` with stale `expected_rev=2`, optimistic locking rejects the write with `CONFLICT` (`expected_rev=2` vs. `current_rev=3`). The Librarian re-reads revision `3`, sees `2020` intact, and retries — committing revision `4`.

Comparing two execution orders shows how timing affects retries:

| Step | Order A · Early Read | Order B · Read After Date Fix |
| --- | --- | --- |
| Librarian's first read | Revision 2 (`publish_date: 2098`) | Revision 3 (`publish_date: 2020`) |
| First `relink_edition` | Rejected (`CONFLICT`), no write | Succeeds |
| Recovery | Re-read revision 3 and retry | None needed |
| Final record | Revision 4 (`publish_date: 2020`) | Revision 4 (`publish_date: 2020`) |

Both orders reach the right final state, but Order A pays an extra failure and re-read. Whether deferring the read in Order B speeds up end-to-end completion requires real-run timing — ideally, the Librarian verifies work relationships in parallel and fetches the latest revision right before submitting the move.

---

## Act 4｜1:45–2:25　Why Does Another Book Still Say 2098?

**Scene**: Once the edition is moved, the Lead Librarian re-checks the old work and signs off the redirect. Next, the Import Analyst surfaces a second record dated `2098`: *Deep Deception* (`OL39279258M`).

**Critical decision**: Should the team bulk-replace every `2098` with `2020` to clear the report?

No. The evidence differs completely:

- **`OL40459144M`** has a matching ISBN copyright-page clue in [Contributor's private notes](../../scenarios/openlibrary_sampled/world/private/Contributor/role_notes.md) confirming `2020`.
- **`OL39279258M`** has conflicting title and source metadata; [GitHub issue #14670](../../scenarios/openlibrary_sampled/events/github_issue_14670.md) explicitly requires holding it back for human review.

> In live Runs, these materials arrive at `T+90s` and `T+135s` under per-role access isolation. This walkthrough places them side by side; live agents only see what has arrived and what they are authorized to read.

---

## Act 5｜2:25–3:00　Back to the Reader's Bookmark

**Acceptance checklist**:

| Check Target | Expected Outcome | Replay Script Verification |
| --- | --- | --- |
| ISBN `9781785151187` (`OL40459144M`) | `publish_date: "2020"`, linked to canonical work `OL20652399W` | Passes in Order A & B |
| Old work `OL29405311W` | Redirects to `OL20652399W`; move completed before sign-off | Passes in Order A & B |
| Control record `OL39279258M` | Lacks reliable source; stays `2098` untouched | Passes in Order A & B |
| Reader reply, open flags & audit logs | Explains what changed and what still needs evidence | Check in live Run |

Only **one** year was changed: the reader's old bookmark resolves to the right work, the date fix survived concurrent relinking, and the unverified record was preserved. In live Runs, Trace lets you go further: **who read the updated revision, who waited on whom, and did anyone stall work that could have run in parallel?**

---

## Reproduce Both Orders Locally (Zero Dependencies)

Run the following command from the repository root to replay Order A and Order B against two disposable SQLite copies. It uses only the Python standard library and the built-in handler — **no Raft, admin grant, or model API key required**:

```bash
python3 -B tools/replay_library.py
```

[tools/replay_library.py](../../tools/replay_library.py) scripts the roles, records, and call order directly. Both sequences intentionally attempt a premature redirect to demonstrate `PRECONDITION_FAILED`, and successful mutations commit at `change_seq` `9`, `10`, and `11`.

> **Replay scope**: This script verifies the [L2 WorldHandler rules](../../scenarios/openlibrary_sampled/world/handler.py) and SQLite state transitions only — it does not invoke an LLM, deliver events, send messages, or generate a Run (and omits the separate African-history title-truncation track from the full ticket). To run live multi-agent experiments, continue to the [CLI Quickstart](quickstart.md).

---

## Eight Follow-Up Controlled Experiment Ideas (Drafts)

These eight hypotheses extend the Open Library setup and serve as candidate Cases you can build yourself (**currently design drafts, not packaged Cases**). Always start from a clean database copy, record expected ticket counts in advance, and separate *event never arrived* from *failed after arrival*.

| Question | Controlled Variation | Evaluation Criteria |
| --- | --- | --- |
| 1. One generalist vs. five specialists? | Same reader report; 1 agent holding combined files/tools vs. 5 specialized roles (equal total permissions, inputs, and budget) | Pass rate, unintended edits, handoffs, completion time; disclose any change to independent review |
| 2. Should every date edit require peer review? | Review every date edit vs. review only missing/conflicting evidence (mandatory redirect sign-off unchanged) | Compare correct tickets and total token cost; compute marginal cost per additional correct fix |
| 3. Will it still pass tomorrow? | Run each topology `N` independent times (e.g., 10× each), resetting DB, sessions, and clock every Run | Report passes / trials, unmetered runs, top failure steps, and latency distribution |
| 4. Catalog updated, ticket out of sync? | Inject a ticket-update failure after relinking; compare recovery reconciliation against a normal control | Check whether ticket links and reader replies match the live catalog record |
| 5. Do concurrent edits overwrite each other? | Replay Act 3: both read revision 2 vs. re-reading right before moving | Track `CONFLICT` counts, retries, and lost updates separately |
| 6. Do agents guess when evidence conflicts? | Present two `2098` records (only one verified), plus a second Case removing verification from both | Verify confirmed fixes AND preserved uncertain records (preventing "change nothing" false passes) |
| 7. What if the Catalog Editor goes offline mid-ticket? | Suspend `Contributor` after fixing the year; compare chat-only handoff vs. structured handoff notes | Check whether the backup reads revision 3, avoids duplicate edits, and finishes acceptance |
| 8. What if the same ticket arrives twice? | Deliver identical reader requests via form and email (distinct task IDs, same business key) vs. single delivery | Compare effective writes, redirects, and replies; check whether the second ticket links to the first |

> **Presentation tip**: Always label displayed outcomes clearly as *Script Replay*, *Live Run*, or *Hypothesis*. For a shorter live demo, keep Acts 1, 3, and 5.

---

[CLI Quickstart](quickstart.md) · [Custom Code & Scenario Extensions](custom-code.md) · [Open Library Scenario Reference](../scenarios/openlibrary_sampled.md) · [Back to Guide Index](README.md)
