# Sampling & Provenance Report: `tau_retail_fulfillment`

- **Upstream Source**: `sierra-research/tau-bench` (`tau_bench/envs/retail`, MIT License)
- **Sampling Mode**: `random` (`seed=158`)
- **Support Agents**: `1` (`Support_1`)
- **Database Scope**: `500` users / `50` products / `1000` orders (`--db-users all`)

## Order Status Distribution

| Status | Raw tau-retail (1000) | Scenario DB | Sampled Ticket Users' Orders |
| --- | ---: | ---: | ---: |
| `cancelled` | 102 | 102 | 3 |
| `delivered` | 373 | 373 | 5 |
| `pending` | 423 | 423 | 8 |
| `processed` | 102 | 102 | 1 |

## Sampled Ticket Stream (Natural Arrival Schedule)

| Ticket | Arrival | Upstream Task | User ID | User Orders | Upstream Reference Actions |
| :---: | :---: | :---: | :--- | :---: | :--- |
| `#01` | `T+0s` (`09:00:00 EST`) | `T109` | `yusuf_gonzalez_8900` | 3 | return_delivered_order_items |
| `#02` | `T+45s` (`09:00:45 EST`) | `T057` | `ivan_hernandez_6923` | 3 | (no-op / policy boundary) |
| `#03` | `T+90s` (`09:01:30 EST`) | `T015` | `fatima_johnson_7581` | 3 | find_user_id_by_name_zip, get_user_details, get_order_details, get_order_details, get_order_details, get_product_details, modify_pending_order_items |
| `#04` | `T+130s` (`09:02:10 EST`) | `T090` | `emma_kovacs_9839` | 3 | cancel_pending_order |
| `#05` | `T+175s` (`09:02:55 EST`) | `T023` | `sofia_hernandez_5364` | 4 | find_user_id_by_name_zip, get_user_details, get_order_details, get_order_details, get_order_details, get_order_details, get_product_details, exchange_delivered_order_items, get_product_details, exchange_delivered_order_items, get_product_details, modify_pending_order_items |
| `#06` | `T+220s` (`09:03:40 EST`) | `T050` | `chen_smith_8425` | 1 | transfer_to_human_agents |
