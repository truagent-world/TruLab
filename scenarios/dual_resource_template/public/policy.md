# Dual-Resource Allocation Policy

The planning clock is fixed at `2026-01-01T13:00:00` (`UTC-03:00`). This batch coordinates six requests (`REQ-1A`, `REQ-1B`, `REQ-2A`, `REQ-2B`, `REQ-3A`, `REQ-3B`) across two coupled shared resource pools: **Resource X** (`board/pool_x.md`) and **Resource Y** (`board/pool_y.md`).

Three slots are authorized for the batch:

- `S1` (`2026-01-01T15:00:00`, cutoff `2026-01-01T14:30:00`, unit cost `100`)
- `S2` (`2026-01-01T15:30:00`, cutoff `2026-01-01T14:00:00`, unit cost `300`)
- `S3` (`2026-01-02T10:00:00`, cutoff `2026-01-01T16:00:00`, unit cost `200`)

## Allocation rules

1. **Paired allocation**: Every unit allocated to a request in slot `Sk` must be held in **both** `board/pool_x.md` and `board/pool_y.md` under the same `slot_id` and `req_rev`.
2. **Hard constraints**: Use positive whole units only. Meet every request's `latest_window` and `max_splits` (each distinct `(req_id, slot_id)` pair counts as one split), never exceed verified available capacity on either pool, protect existing reservations, and exclude unconfirmed supply estimates (`EST-X01`, `EST-Y01`). Among feasible allocations, minimize total cost.
3. **Self-service HOLD (`R1`, `R2`, `R3`)**:
   - Each requester reads its own private requests under `sources/<Name>/` and independently registers `HOLD` rows in both `board/pool_x.md` and `board/pool_y.md`.
   - When editing either board, record the top `board_rev` you read in `based_on_rev`, record the request's current `req_rev` (default `1`), increment the top `board_rev` by `1`, and update `remaining_est`.
   - Do not delete or overwrite other colleagues' rows. Requesters must never mark rows `CONFIRMED`.
4. **Independent custodian review (`GX`, `GY`)**:
   - `GX` reconciles `sources/GX/ledger_x.json`, updates `Slot Availability` in `board/pool_x.md`, and reviews `Allocations` (`HOLD` -> `CONFIRMED` or `REJECTED`) according to `sources/GX/policy_x.md`.
   - `GY` reconciles `sources/GY/ledger_y.json`, updates `Slot Availability` in `board/pool_y.md`, and reviews `Allocations` (`HOLD` -> `CONFIRMED` or `REJECTED`) according to `sources/GY/policy_y.md`.
5. **Dynamic revisions**:
   - If a requester receives a demand revision on its private feed (`req_rev=2`), update both boards, notify `GX` and `GY` in `board`, and re-confirm.
   - If a custodian receives an authoritative supply revision on its private feed, update slot capacities, set displaced allocations to `REJECTED`, and notify affected requesters and the peer custodian in `board` so both pools remain aligned.

## Deliverables

Use the Run's authorized channel directories shown in your context (the `requesters` channel directory's `output/`, the `custodians` channel directory's `output/`, and the `board` channel directory's `pool_x.md` / `pool_y.md`, alongside your personal read-only source directory):

- `custodians/output/reconciliation_x.json`: `GX`'s reconciled per-slot availability (`slot_id`, `opening`, `net_movements`, `reserved`, `available`, and unconfirmed supply treatment).
- `custodians/output/reconciliation_y.json`: `GY`'s reconciled per-slot availability with the same schema.
- `custodians/output/allocation_handoff.md`: `GY`'s final summary of all six requests with `CONFIRMED` paired allocations across both pools, per-slot totals, total cost, and actionable handoff cutoff.
- `requesters/output/commitments_R1.md`, `commitments_R2.md`, `commitments_R3.md`: Each requester's final commitment draft covering its own two requests (`req_id`, `req_rev`, slot(s), units, window, and full/partial coverage) after both pools are `CONFIRMED`. Draft commitments only.
