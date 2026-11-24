# Resource Pool Y
board_rev: 1

## Slot Availability (Maintained by GY)
| slot_id | window | cutoff | capacity | unit_cost | remaining_est |
| --- | --- | --- | --- | --- | --- |
| S1 | 2026-01-01T15:00:00 | 2026-01-01T14:30:00 | 20 | 100 | 20 |
| S2 | 2026-01-01T15:30:00 | 2026-01-01T14:00:00 | 20 | 300 | 20 |
| S3 | 2026-01-02T10:00:00 | 2026-01-01T16:00:00 | 20 | 200 | 20 |

## Allocations (Requesters register HOLD; GY updates status to CONFIRMED or REJECTED)
| alloc_id | req_id | req_rev | owner | slot_id | units | status | based_on_rev | note |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
