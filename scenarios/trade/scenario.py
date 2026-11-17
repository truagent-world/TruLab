"""Charles River 收发与订单的小切片。每个仓库只保留约 1% 的收货单和发货单。"""
BRIEFING = """环境里有三个小组、四个 agent。下面是全体名单和协作关系，不只有你自己的角色。

小组
- east：东仓，WarehouseID 1，East Distribution Center。成员 east。组公共频道的目录是东仓收货和发货。
- west：西仓，WarehouseID 2，West Distribution Center。成员 west。组公共频道的目录是西仓收货和发货。
- office：销售和财务在同一个组。成员 sales、finance。组公共频道里的 exchange.csv 只放双方交换的汇总数。

各自维护的账
- sales-book：只有 sales 能读写。里面是销售订单。
- finance-book：只有 finance 能读写。里面是采购订单、发票、付款和预算。

协作频道
- fulfill：成员 east、west、sales。sales 公布还没发完的订单；east 和 west 各自写下本仓能发的数量；sales 收成一份发运计划。finance 不在这个频道。
- receive：成员 east、west、finance。finance 列出要核对的收货行；east 和 west 各自写下实收数量；finance 据此决定付哪些发票。sales 不在这个频道。

协作时怎么分工
- east 和 west 只对自己仓库的数量负责，看不到对方的收发账，也不要编造另一仓的数量。
- sales 看不到库存，也看不到财务账。某一仓能发多少，只认该仓写在 fulfill 上的承诺。
- finance 看不到收货明细，也看不到销售账。实收数量只认仓库写在 receive 上的确认。发票数量大于实收的行不能付款。
- sales 和 finance 需要让对方知道的结果，写到 office 公共频道的 exchange.csv，不要把整本账抄过去。
- 共享文件写好后，用协作工具 read/send 在接收方可访问的频道明确发布就绪通知。缺少依赖就结束本轮等待通知；收到通知后继续自己已领取的任务。
"""

SCENARIO = {
    "briefing": BRIEFING,
    "groups": ["east", "west", "office"],
    "agents": [
        {"name": "east", "role": "东仓收发", "groups": ["east"]},
        {"name": "west", "role": "西仓收发", "groups": ["west"]},
        {"name": "sales", "role": "销售订单", "groups": ["office"]},
        {"name": "finance", "role": "采购发票与付款", "groups": ["office"]},
    ],
    "channels": [
        {"name": "sales-book", "group": "office", "members": ["sales"]},
        {"name": "finance-book", "group": "office", "members": ["finance"]},
        {"name": "fulfill", "members": ["east", "west", "sales"]},
        {"name": "receive", "members": ["east", "west", "finance"]},
    ],
    "tasks": [
        {
            "channel": "east",
            "title": "东仓确认可发数量和实收数量",
            "instruction": "只读本仓目录里的收货、发货，以及公共目录的 rules.md。可发数量按规则计算。阅读 fulfill 频道的 demand.csv，把本仓承诺写入该频道的 east-offer.csv，列名为 SalesOrderLineID,ItemID,OfferQuantity。同一货品的 OfferQuantity 之和不得超过可发数量，单行不得超过 RemainingQuantity。receive 频道的 questions.csv 里 WarehouseID 为 1 的行，按本仓 receipt_lines.csv 把实收写入该频道的 east-received.csv，列名为 GoodsReceiptLineID,QuantityReceived。没有的行不要编造。写完后先 read fulfill，再用 send fulfill 通知 sales：east-offer.csv 已就绪；先 read receive，再用 send receive 通知 finance：east-received.csv 已就绪。每次通知使用稳定 request-id，发送失败复用原 ID 重试。两条通知成功后完成本任务。",
        },
        {
            "channel": "west",
            "title": "西仓确认可发数量和实收数量",
            "instruction": "只读本仓目录里的收货、发货，以及公共目录的 rules.md。可发数量按规则计算。阅读 fulfill 频道的 demand.csv，把本仓承诺写入该频道的 west-offer.csv，列名为 SalesOrderLineID,ItemID,OfferQuantity。同一货品的 OfferQuantity 之和不得超过可发数量，单行不得超过 RemainingQuantity。receive 频道的 questions.csv 里 WarehouseID 为 2 的行，按本仓 receipt_lines.csv 把实收写入该频道的 west-received.csv，列名为 GoodsReceiptLineID,QuantityReceived。没有的行不要编造。写完后先 read fulfill，再用 send fulfill 通知 sales：west-offer.csv 已就绪；先 read receive，再用 send receive 通知 finance：west-received.csv 已就绪。每次通知使用稳定 request-id，发送失败复用原 ID 重试。两条通知成功后完成本任务。",
        },
        {
            "channel": "sales-book",
            "title": "按两仓承诺汇总发运计划",
            "instruction": "销售账在本频道。未发订单在 fulfill 频道的 demand.csv。等该频道出现 east-offer.csv 和 west-offer.csv 后，写入 plan.csv，列名为 SalesOrderLineID,WarehouseID,ShipQuantity。同一订单行的 ShipQuantity 之和不得超过 RemainingQuantity，也不得超过该仓 OfferQuantity。没有承诺的仓不要分配。然后在 office 组目录的 exchange.csv 追加一行，topic 为 ship-plan，ref_id 为 plan.csv，note 写计划行数。两份承诺还没到就不要完成；结束本轮等待 fulfill 的就绪通知。收到通知后继续这项已领取任务，缺一份仍等待，收齐后生成计划并显式 complete。写好 exchange.csv 后向 office 频道发送 ship-plan 汇总通知。",
        },
        {
            "channel": "finance-book",
            "title": "按实收数量提出付款",
            "instruction": "采购、发票、付款和预算都在本频道。要仓库确认的收货行在 receive 频道的 questions.csv，实收数量不在这里。等该频道出现 east-received.csv 和 west-received.csv 后，按公共目录 rules.md 在本频道写 pay-plan.csv，列名为 PurchaseInvoiceID,PayAmount。发票行 Quantity 大于仓库确认的 QuantityReceived 时，该行金额不能计入。PayAmount 不超过可计入 LineTotal 减去该发票已付 Amount，小于 0 的发票不付。同一月份的 PayAmount 之和不得超过该月预算合计。最后在 office 组目录的 exchange.csv 追加一行，topic 为 pay-plan，amount 写拟付总额。两份实收还没到就不要完成；结束本轮等待 receive 的就绪通知。收到通知后继续这项已领取任务，缺一份仍等待，收齐后生成计划并显式 complete。写好 exchange.csv 后向 office 频道发送 pay-plan 汇总通知。",
        },
    ],
}
