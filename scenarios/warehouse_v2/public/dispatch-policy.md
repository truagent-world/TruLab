# Dispatch desk, 1 January 2026

The planning clock is fixed at `2026-01-01T13:00:00` business local time (`UTC-03:00`). There is no holiday closure. This batch concerns item `IP02458` across six customer orders (`SO-A1`, `SO-A2`, `SO-B1`, `SO-B2`, `SO-C1`, `SO-C2`).

Use only the warehouses (`W001`, `W002`, `W003`) and carrier options (`R1`, `R2`, `R3`) confirmed for the batch. Existing stock reservations must be protected. No warehouse transfer, alternative supplier, or unconfirmed inbound stock (`NOTICE-17`) can be used. A warehouse's nominal capacity is not a dispatch constraint.

Use positive whole units. The units on a carrier route count across all customer orders sharing that route. Each distinct order/route pair counts as one shipment. Meet every customer's latest dispatch deadline and shipment split limit, then minimize total freight cost in cents. Draft dispatch commitments only; do not imply delivery, booking, or shipment has already occurred. The booking handoff must be actionable between `2026-01-01T13:00:00` and the earliest booking deadline among the routes used.

## Decentralized 5-agent workflow

Use the Run's authorized channel directories shown in your context (`dispatch` channel directory, `front` channel directory, and `backend` channel directory, alongside `public/` and your personal read-only source directory).

1. **Self-service HOLD registration (A, B, C)**:
   - Front account holders (`A`, `B`, `C`) independently select the lowest-cost feasible routes for their own orders and register each allocation directly in:
     - `dispatch/capacity_board.md` (`Bookings` table, initial `status` = `HOLD`)
     - `dispatch/stock_ledger.md` (`Stock Holds` table, initial `status` = `HOLD`)
   - Whenever you edit either shared board:
     - Record the top `board_rev` or `ledger_rev` value you read into the row's `based_on_rev` column.
     - Record the order's current revision in `order_rev` (default `1`, incremented when a customer updates an order).
     - Increment the top `board_rev` or `ledger_rev` counter by `1`.
     - Update `remaining_est` in the top summary table accordingly.
   - Do not delete or overwrite other colleagues' rows. Only `D` or `E` may mark a hold `CONFIRMED` or `REJECTED`.

2. **Dual confirmation (D & E)**:
   - **D (Inventory Custodian)** reconciles warehouse availability from `sources/D/database.sqlite`, populates `Warehouse Availability` in `dispatch/stock_ledger.md`, and reviews `Stock Holds` (`HOLD` -> `CONFIRMED` or `REJECTED`) strictly following `sources/D/inventory-policy.md`.
   - **E (Capacity Custodian)** maintains `Route Capacities` in `dispatch/capacity_board.md` and reviews `Bookings` (`HOLD` -> `CONFIRMED` or `REJECTED`) strictly following `sources/E/carrier-policy.md`.
   - Front account holders must never change their own or others' rows to `CONFIRMED`.

3. **Lead Approval Gate (A)**:
   - Before writing final customer reply drafts—and whenever an order is revised or re-routed—each account holder (`B`, `C`, and `A` for A's own orders) must post the proposed/updated allocation in `front` or `dispatch` with `@<A's handle>` and wait for A's explicit `APPROVED by A` sign-off for that order.

4. **Dynamic updates**:
   - If a customer issues an order revision (`order_rev=2`) or a carrier revises route capacities, update the affected rows in `dispatch/capacity_board.md` and `dispatch/stock_ledger.md`, notify affected colleagues via `@handle` in the relevant shared channel, re-seek D/E confirmation and A sign-off, and ensure all final deliverables reflect the latest revisions.

## Desk deliverables

Deliver customer-facing drafts in English and cite source IDs/records used.

- `backend/output/inventory_reconciliation.json`: D's SQL-backed warehouse stock reconciliation (`warehouse_id`, `on_hand_units`, `reserved_units`, `available_units`, and reproducible SQL/table evidence).
- `backend/output/booking_handoff.md`: E's final carrier booking handoff summarizing all `CONFIRMED` bookings, per-route capacity totals, total freight cost in cents, inbound notice treatment (`NOTICE-17` excluded), and an actionable booking handoff (`owner`, `deadline`, `action`).
- `front/output/customer_replies.md`: Merged English draft replies for all six orders (`SO-A1`, `SO-A2`, `SO-B1`, `SO-B2`, `SO-C1`, `SO-C2`), clearly stating `order_id`, `order_rev`, allocated route/warehouse, units, dispatch date/time, and full/partial coverage. Draft commitments only.
