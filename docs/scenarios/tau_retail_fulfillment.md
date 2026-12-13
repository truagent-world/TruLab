# tau_retail_fulfillment：τ-retail 客服履约台

`tau_retail_fulfillment` 直接使用官方 `sierra-research/tau-bench` 零售域（MIT）的完整数据库、政策与 15 个工具语义，构建一个可写的客服履约环境。场景不捏造订单、不人为注噪；客服需要在政策边界内完成身份核验、订单改写、退换货或转人工升级。

![tau_retail_fulfillment 场景说明图](../assets/scenario-tau-retail.svg)

## 角色与弹性分工

- 默认配置只有一名 `Support`（`count: 1`，Group 为 `support`），不声明任何协作频道；每张工单在自己的 1:1 Task Channel 中闭环。
- 任务模板 `support_ticket` 通过 `assignee: "Support"` 定向分派，工单到达时已处于 `claimed`，客服无需认领即可处理并 `complete`。
- 使用 `--num-agents N`（N > 1）时，`Support` 展开为 `Support_1 … Support_N`，任务模板改为 `eligible: ["Support"]`，空闲客服在队列中竞争领单；每轮最多认领 1 单，结案后自动续领下一张积压工单。

## 受控世界

`world/retail.sqlite` 运行期独占拷贝到 `runs/<run_id>/world/`，包含原始全量：

| 数据 | 规模 |
| --- | --- |
| `users` | 500 |
| `products` / variants | 50 个产品，591 个变体 |
| `orders` | 1,000 单（`pending` 423 · `delivered` 373 · `processed` 102 · `cancelled` 102） |
| `audit_log` / `escalations` | 写操作审计与转人工升级记录 |

- **L1 只读**：`database.defaults.read_by` 为 `["*"]`，全员可用 `db.schema` / `db.get` / `db.query` / `db.count` / `db.exists`；没有写权限，`db.update` 返回 `FORBIDDEN`。
- **L2 `WorldHandler`**：15 个官方 τ-retail 工具，分为 7 个 `@query`、7 个 `@action` 与 1 个 `transfer_to_human_agents`：
  - 查询与鉴权：邮箱/姓名邮编解析用户、用户详情、订单详情、商品详情、商品类型列表、四则计算；
  - 订单与账户写：取消待发订单、修改待发订单地址/商品/支付、修改用户地址、已送达订单退货/换货；
  - 越界升级：`transfer_to_human_agents` 写入 `escalations` 与 `audit_log`，不篡改原订单。
- **一致性护栏**：写操作在原子事务中递增 `revision`，支持可选 `expected_rev`，并校验订单状态、库存、支付方式与礼品卡余额。三个 `@invariant`（`valid_order_status`、`orders_reference_existing_users`、`positive_revisions`）在提交前检查，违规整事务回滚。
- **受控文件**：`public/retail-policy.md` 为只读政策原文；`ticket_log` 为结案台账；`tickets/` 集合存放随事件到达的工单附件。

## 工单节拍与工作流

默认采样为 `--mode random --seed 158`，从官方 `tasks_test` 抽取 6 条唯一工单，保留原始英文表述：

| 工单 | 到达 | 上游 | 业务类型 |
| :---: | :---: | :---: | --- |
| `Ticket #01` | `T+0s` | `#109` | 已送达订单部分退货 |
| `Ticket #02` | `T+45s` | `#57` | 物流查询与部分取消的政策边界 |
| `Ticket #03` | `T+90s` | `#15` | 待发订单修改变体与差价结算 |
| `Ticket #04` | `T+130s` | `#90` | 条件分支取消（超价规则） |
| `Ticket #05` | `T+175s` | `#23` | 跨多笔订单的退换货组合 |
| `Ticket #06` | `T+220s` | `#50` | 超范围请求，转人工升级 |

每张工单的处理顺序：

```text
读取 public/retail-policy.md 与工单附件
        ↓
鉴权客户（邮箱或姓名 + 邮编）
        ↓
核查用户、订单、商品与支付状态
        ↓
政策允许 → 执行 7 类写工具之一
政策禁止 → 不改库，说明原因
超出工具范围 → transfer_to_human_agents
        ↓
在 Task Channel 回复客户 → file.append 写入 ticket_log → complete
```

## 校验与运行

```bash
python3 -m maslab validate scenarios/tau_retail_fulfillment --resolved
python3 -m maslab world validate-handler scenarios/tau_retail_fulfillment
python3 -m maslab run TauRetailRun --scenario tau_retail_fulfillment --init-only
python3 -m maslab run TauRetailRun --non-interactive --idle-timeout 60 --duration 3600
```

默认单客服直接运行；需要并发客服时，先用 `scripts/sample_tau_retail.py --num-agents N` 重新生成场景清单，再以新的 Run ID 初始化。采样来源与分布对照见 `reports/sampling_report.{md,json}`。

返回[场景总览](README.md) · 了解[场景构建与转换协议](../04-scenario-protocol.md) 与[场景声明契约](../reference/scenario-contract.md)。
