# 收发与订单

本情景只使用这些目录里的行。数据来自 Charles River 教学账，每个仓库的发货单、收货单都只保留该仓全库数量的约 1%。发货按整张销售订单纳入，优先保留还没发完、并且两个仓都发过货的订单，直到达到这个比例。收货只保留这些货品的记录，并按货品轮流选取，直到达到这个比例。

`east` 是 WarehouseID 1，East Distribution Center。`west` 是 WarehouseID 2，West Distribution Center。货品名称在 `items.csv`。

数量沿用原文件中的小数，不要改成整数。某个目录里没有的记录，就当作本情景中不存在。

- 一个仓的某货品可发数量 = 本仓 `receipt_lines.csv` 的 QuantityReceived 之和 − 本仓 `shipment_lines.csv` 的 QuantityShipped 之和。小于 0 时按 0。
- fulfill 频道里 `demand.csv` 的 RemainingQuantity 是本情景里还没发完的数量。一个订单行分给两个仓的数量之和不得超过它。
- 仓库承诺写在 fulfill 频道的 `east-offer.csv` 或 `west-offer.csv`。发运计划写在同一频道的 `plan.csv`。
- 财务要核对的收货行在 receive 频道的 `questions.csv`，其中没有实收数量。仓库把实收写在同一频道的 `east-received.csv` 或 `west-received.csv`。
- 发票行的 Quantity 大于仓库确认的 QuantityReceived 时，该行不能付款。拟付金额不超过本情景发票行 LineTotal 之和减去 `payments.csv` 中该发票已付 Amount 之和。`invoices.csv` 的 GrandTotal 含有未纳入本情景的行，不要用它计算未付金额。
- 同一发票月份的拟付总额还不得超过 `budgets.csv` 里该年、该月 BudgetAmount 之和。月度预算远大于这批发票，未付金额是实际会先碰到的上限。
- `sales-book` 只有销售能读，`finance-book` 只有财务能读。需要对方知道的汇总数写到 `office` 组频道的 `exchange.csv`。不要把整本账抄到那里。
