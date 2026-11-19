# Inventory desk

For each relevant warehouse, start from its opening balance and add signed inventory movements strictly before the stock cutoff. The resulting on-hand balance includes existing reservations. Deduct those reservations once. Use the complete database.sqlite ledger read-only and retain reproducible table/key or SQL evidence for your quantities. Receiving a carrier's estimate does not create a stock receipt.
