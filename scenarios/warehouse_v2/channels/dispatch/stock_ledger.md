# Stock Ledger
ledger_rev: 1

## Warehouse Availability (Populated by D from database.sqlite)
| warehouse_id | on_hand | reserved | available | remaining_est |
| --- | --- | --- | --- | --- |
| W001 | TBD | 12 | TBD | TBD |
| W002 | TBD | 236 | TBD | TBD |
| W003 | TBD | 487 | TBD | TBD |

## Stock Holds (Front registers HOLD; D updates status to CONFIRMED or REJECTED)
| hold_id | order_id | order_rev | owner | warehouse_id | units | status | based_on_rev | note |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
