# Capacity Board
board_rev: 1

## Route Capacities (Maintained by E)
| route_id | warehouse_id | dispatch_at | booking_deadline | capacity | cost_cents | remaining_est |
| --- | --- | --- | --- | --- | --- | --- |
| R1 | W001 | 2026-01-01T15:00:00 | 2026-01-01T14:30:00 | 20 | 100 | 20 |
| R2 | W002 | 2026-01-01T15:30:00 | 2026-01-01T14:00:00 | 20 | 300 | 20 |
| R3 | W003 | 2026-01-02T10:00:00 | 2026-01-01T16:00:00 | 20 | 200 | 20 |

## Bookings (Front registers HOLD; E updates status to CONFIRMED or REJECTED)
| booking_id | order_id | order_rev | owner | route_id | units | status | based_on_rev | note |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
