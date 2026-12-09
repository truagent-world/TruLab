# tau_retail_fulfillment

基于官方开源 [`sierra-research/tau-bench`](https://github.com/sierra-research/tau-bench)（MIT License）零售域（`τ-retail`）原汁原味构建的**可写 SQLite 客服履约环境（Environment）**。场景不捏造订单、不人为注噪，直接挂载上游完整零售数据库与官方 15 个工具语义，用于评测单客服串行队列或多同质客服并发协作下的政策遵从与状态一致性。

![tau_retail_fulfillment 场景说明图](../../docs/assets/scenario-tau-retail.svg)

---

## 环境对象与弹性客服分工

`tau_retail_fulfillment`（`schema_version: "3.0"`）是单客服履约台。默认不声明协作频道：每张工单在自己的 1:1 Task Channel 里处理。

- **身份组（`Group`）**：`agents[].groups` 保留 `support`，供 `world/handler.py` 的 `Groups.SUPPORT` 使用。`count: 1` 不展开名称，Agent 仍叫 `Support`。
- **政策文档**：`world/public/retail-policy.md` 自动发现为只读文档，`doc_id` 为 `public/retail-policy.md`。
- **工单文档**：结案台账是文档项 `ticket_log`（`world doc.append`）。迟到工单附件由事件 `doc.create` 写入集合 `tickets`（doc_id `tickets/ticket_XX_TYYY.md`）。
- **同质客服池（`Agent.count`）**：默认 `"name": "Support", "count": 1`，模板 `assignee` 为 `Support`，工单到达时已处于 `claimed`，直接 `transition <task-id> complete`。`--num-agents N`（N>1）展开为 `Support_1` … `Support_N`，模板改为 `eligible: ["Support"]`。
- **任务模板**：6 张工单复用 `task_templates.support_ticket`，不再写 `channel`。

---

## 两层零售世界（L1 只读表 + L2 WorldHandler）

零售数据库 `world/retail.sqlite` 独占于 `runs/<Run>/world/`（`0700`），包含原始全量 **`500` Users · `50` Products（591 Variants）· `1,000` Orders**（`pending` 423 · `delivered` 373 · `processed` 102 · `cancelled` 102）以及 `audit_log`、`escalations` 两张审计升级表。

- **L1 只读表**：`database.defaults.read_by` 为 `["*"]`，五张表不再重复 `read_by`。只允许 `db.schema` / `db.get` / `db.query` / `db.count` / `db.exists`。`users` 与 `orders` 声明 `concurrency.mode: "none"` 且 `version_column: "revision"`。没有写权限，因此 `db.update` 返回 `FORBIDDEN`。审计与升级记录用 `db.query` 读取 `audit_log` 和 `escalations`。
- **L2 `WorldHandler` SDK**：`world/handler.py` 的 `RetailWorldHandler` 暴露官方 15 个 `τ-retail` 工具（7 个 `@query` + 8 个 `@action`）。写操作在原子事务中递增 `revision`、支持可选 `expected_rev`，并追加 `audit_log`（转人工同时写入 `escalations`）。3 个 `@invariant`（`valid_order_status`、`orders_reference_existing_users`、`positive_revisions`）在提交前检查，违规整事务回滚并报 `INVARIANT_VIOLATION`。

| 工具类别 | 操作名（`world <op>`） | 说明 |
| --- | --- | --- |
| **L1 只读** | `db.schema` · `db.get` · `db.query` · `db.count` · `db.exists` | 五张表按 `read_by: ["*"]` 只读；查审计用 `db.query`，table 为 `audit_log` 或 `escalations` |
| **L2 查询（7）** | `find_user_id_by_email` · `find_user_id_by_name_zip` · `get_user_details` · `get_order_details` · `get_product_details` · `list_all_product_types` · `calculate` | 订单号须带前导 `#`（如 `#W1679211`）；`calculate` 只接受四则运算 |
| **L2 写操作（7）** | `cancel_pending_order` · `modify_pending_order_address` · `modify_pending_order_items` · `modify_pending_order_payment` · `modify_user_address` · `return_delivered_order_items` · `exchange_delivered_order_items` | 原子事务；自动递增 `revision` 并支持 `expected_rev`；校验状态、库存、支付方式与礼品卡余额 |
| **转人工升级（1）** | `transfer_to_human_agents` | 超出工具/政策范围时使用，写入 `escalations` 与 `audit_log`，不篡改原订单状态 |

---

## 默认采样工单流（`--mode random --seed 158`）

从官方 `tasks_test` 直接抽取 6 条唯一客户工单（保留原始英文表述，不经人工改写）；第 1 条在 `T+0s` 开班时待处理，其余 5 条按工作量自然错峰通过 `config.events` 创建 `tickets/` 文档并 `task_create`：

| Ticket | 到达时刻 | 上游来源 | Customer (`user_id`) | 业务类型与核验要点 |
| :---: | :---: | :---: | :--- | --- |
| `Ticket #01` | `T+0s` (`09:00:00 EST`) | `tau-retail` `#109` | `yusuf_gonzalez_8900` | 已送达订单退货（保留平板，退其余 3 件至原 PayPal） |
| `Ticket #02` | `T+45s` (`09:00:45 EST`) | `tau-retail` `#57` | `ivan_hernandez_6923` | 政策边界（不支持部分取消及退至礼品卡，遵客户条件不改库） |
| `Ticket #03` | `T+90s` (`09:01:30 EST`) | `tau-retail` `#15` | `fatima_johnson_7581` | 待发订单修改变体（靴子改 8 码、保合成材质、差价退原支付） |
| `Ticket #04` | `T+130s` (`09:02:10 EST`) | `tau-retail` `#90` | `emma_kovacs_9839` | 条件分支取消（10x 变体有货但超 `$3,000`，按 `ordered by mistake` 取消） |
| `Ticket #05` | `T+175s` (`09:02:55 EST`) | `tau-retail` `#23` | `sofia_hernandez_5364` | 跨 3 笔订单复合改换货（2 笔已送达换货 + 1 笔待发改项，不误动 `processed` 订单） |
| `Ticket #06` | `T+220s` (`09:03:40 EST`) | `tau-retail` `#50` | `chen_smith_8425` | 越权/超范围需求（撤销已取消订单，调用 `transfer_to_human_agents` 升级） |

---

## 目录结构

- `world/retail.sqlite`：单一真相源 SQLite 零售库（运行期拷贝至 `runs/<Run>/world/`，`0700`）
- `world/handler.py`：L2 `WorldHandler`（官方 `τ-retail` 15 工具与 3 个 `@invariant`）
- `world/public/retail-policy.md`：原版 `τ-retail` `wiki.md` 政策文档（doc_id `public/retail-policy.md`）
- 文档项 `ticket_log` 与集合 `tickets`：结案台账与事件注入的工单附件
- `events/`：按时刻投放的工单原始文本附件（暂存至 `.events/` `0700`）
- `scripts/sample_tau_retail.py` & `scripts/upstream_retail/`：离线可复现生成器与官方 MIT 原始数据包（经 `hidden_roots` 隔离，不对 Agent 可见）
- `reports/sampling_report.{json,md}`：采样来源与数据分布对照报告（仅实验者可见，不拷入运行目录）

## 调整客服数量或切换随机种子 / 切片

```bash
# 默认：1 名客服 + seed=158（6 条工单）
python3 scenarios/tau_retail_fulfillment/scripts/sample_tau_retail.py

# 扩展为 3 名同质客服并发处理队列
python3 scenarios/tau_retail_fulfillment/scripts/sample_tau_retail.py --num-agents 3

# 改用上游连续唯一客户切片（例如 slice[18:24]）
python3 scenarios/tau_retail_fulfillment/scripts/sample_tau_retail.py --mode slice --slice-start 18 --num-tasks 6
```

## 校验与运行

```bash
python3 -m maslab validate scenarios/tau_retail_fulfillment --resolved
python3 -m maslab world validate-handler scenarios/tau_retail_fulfillment
python3 -m unittest discover -s scenarios/tau_retail_fulfillment/tests -v
python3 -m maslab run TauRetailRun --scenario tau_retail_fulfillment --init-only
# 交互式绑定 key 后运行，或无头运行至自然收敛：
python3 -m maslab chat --run TauRetailRun
python3 -m maslab chat --run TauRetailRun --non-interactive --idle-timeout 60 --duration 3600

# 导出并观察 trace_viewer 轨迹
python3 -m maslab trace TauRetailRun --sudo-read
python3 -m maslab view TauRetailRun
```
