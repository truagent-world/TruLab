# tau_retail_fulfillment

基于官方开源 [`sierra-research/tau-bench`](https://github.com/sierra-research/tau-bench)（MIT License）零售域（`τ-retail`）原汁原味构建的**可写 SQLite 客服履约环境（Environment）**。场景不捏造订单、不人为注噪，直接挂载上游完整零售数据库与官方 15 个工具语义，用于评测单客服串行队列或多同质客服并发协作下的政策遵从与状态一致性。

![tau_retail_fulfillment 场景说明图](../../docs/assets/scenario-tau-retail.svg)

---

## 环境对象与弹性客服分工

`tau_retail_fulfillment`（`schema_version: 2.0`）使用正交的 v2 核心原语表达单队列/并发客服场景：

- **身份组（`Group`）**：`support`（纯角色标签），与 `support-desk` 频道权限绑定；
- **工作空间（`Workspace / Channel`）**：`support-desk`（实现层由 Raft `Channel` 与 `channels/support-desk/` 承载，`wake_mode: "all"`），汇聚客户工单公告栏、事件投递的原始工单文件（`tickets/*.md`）与结案台账（`output/ticket_log.md`）；
- **公共政策文档**：`public/retail-policy.md` 完整保留原版 `τ-retail` `wiki.md` 客服政策（仅附录补充异步工单、`transition` 状态机与 `world` 工具调用方式）；
- **同质客服池（`Agent.count`）**：默认配置 `"name": "Support", "count": 1`（自动展开为 `Support_1`），可一键调整 `count`（或 `--num-agents N`）扩展为 `Support_1 … Support_N` 并发值班；
- **任务模板与状态机**：全部 6 张工单统一复用 `task_templates.support_ticket`。`support-desk` 只有 `group:support`，模板不再重复写 `eligible`，频道成员均可认领。默认三态机 `open -> claimed -> done` 已省略，内核仍限制每轮最多认领 1 张：
  - 每次 `CLAIM_CHECK` 最多领取 **1** 张工单（防单个客服囤积积压队列，确保多客服公平负载分担）；
  - 每张工单在独立 Raft `Thread` 与独立 `dsh Session` 中闭环处理，互不污染上下文；
  - 调用 `transition <task-id> complete` 结案后，若 `support-desk` 仍有 `open` 工单，通过同空间 `board_recheck_rev` 自动唤醒完成者续领。

---

## 两层零售世界（L1 只读表 + L2 WorldHandler）

零售数据库 `world/retail.sqlite` 独占于 `runs/<Run>/world/`（`0700`），包含原始全量 **`500` Users · `50` Products（591 Variants）· `1,000` Orders**（`pending` 423 · `delivered` 373 · `processed` 102 · `cancelled` 102）以及 `audit_log`、`escalations` 两张审计升级表。

- **L1 只读表**：`users`、`products`、`orders`、`audit_log`、`escalations` 全部以 `read_by: ["group:support"]` 暴露，只允许 `db.schema` / `db.get` / `db.query` / `db.count` / `db.exists`。`users` 与 `orders` 声明 `concurrency.mode: "none"` 且 `version_column: "revision"`。没有 `write_by` / `insert_by` / `update_by` / `delete_by`，因此 `db.update` 返回 `FORBIDDEN`。审计与升级记录用 `db.query` 读取 `audit_log` 和 `escalations`。
- **L2 `WorldHandler` SDK**：`world/handler.py` 的 `RetailWorldHandler` 暴露官方 15 个 `τ-retail` 工具（7 个 `@query` + 8 个 `@action`）。写操作在原子事务中递增 `revision`、支持可选 `expected_rev`，并追加 `audit_log`（转人工同时写入 `escalations`）。3 个 `@invariant`（`valid_order_status`、`orders_reference_existing_users`、`positive_revisions`）在提交前检查，违规整事务回滚并报 `INVARIANT_VIOLATION`。

| 工具类别 | 操作名（`world <op>`） | 说明 |
| --- | --- | --- |
| **L1 只读** | `db.schema` · `db.get` · `db.query` · `db.count` · `db.exists` | 五张表对 `group:support` 只读；查审计用 `db.query`，table 为 `audit_log` 或 `escalations` |
| **L2 查询（7）** | `find_user_id_by_email` · `find_user_id_by_name_zip` · `get_user_details` · `get_order_details` · `get_product_details` · `list_all_product_types` · `calculate` | 订单号须带前导 `#`（如 `#W1679211`）；`calculate` 只接受四则运算 |
| **L2 写操作（7）** | `cancel_pending_order` · `modify_pending_order_address` · `modify_pending_order_items` · `modify_pending_order_payment` · `modify_user_address` · `return_delivered_order_items` · `exchange_delivered_order_items` | 原子事务；自动递增 `revision` 并支持 `expected_rev`；校验状态、库存、支付方式与礼品卡余额 |
| **转人工升级（1）** | `transfer_to_human_agents` | 超出工具/政策范围时使用，写入 `escalations` 与 `audit_log`，不篡改原订单状态 |

---

## 默认采样工单流（`--mode random --seed 158`）

从官方 `tasks_test` 直接抽取 6 条唯一客户工单（保留原始英文表述，不经人工改写）；第 1 条在 `T+0s` 开班时待处理，其余 5 条按工作量自然错峰通过 `config.events` 注入 `support-desk`：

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
- `public/retail-policy.md`：原版 `τ-retail` `wiki.md` 政策文档
- `channels/support-desk/output/`：`support-desk` Channel 工单结案记录目录（`ticket_log.md`）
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
python3 -m maslab scenario validate scenarios/tau_retail_fulfillment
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
