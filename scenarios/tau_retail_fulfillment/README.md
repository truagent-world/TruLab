# tau_retail_fulfillment

基于官方开源 [`sierra-research/tau-bench`](https://github.com/sierra-research/tau-bench)（MIT License）零售域（`τ-retail`）原汁原味构建的可写 SQLite 客服履约场景。

- **数据底座**：直接加载原始 `τ-retail` 数据库（`500` Users · `50` Products / 591 Variants · `1000` Orders），未捏造订单或人为注入噪声。
- **受控可写世界网关**：`world/handler.py` 完整复现官方 `τ-retail` 15 个读写工具（客户鉴权、订单/商品查询、取消/改址/改项/改支付、退货/换货、改默认地址、转人工升级），在控制器独占 SQLite（`runs/<Run>/world/retail.sqlite`，`0700`）中原子执行，并自动递增 `revision`、记录 `audit_log` 与 `escalations`。
- **客服角色配置**：当前配置 `1` 名同质客服 Agent（`Support_1`），默认 `1` 名；可通过 `--num-agents N` 一键扩展为多名并发值班客服，当一位客服处理当前工单时，其他空闲客服自动领取新到达工单。
- **自然工单流**：采用 `--mode random --seed 158` 从官方 `tasks_test` 直接采样 `6` 条唯一客户工单（保留原始英文表述，不经人工改写）；第 1 条在 `T=0s` 开班时待处理，其余 `5` 条按工单工作量与紧急度自然错峰通过 `config.events` 注入 `#support-desk`。

## 当前采样工单流

| Ticket | 到达时刻 | 上游来源 | Customer (`user_id`) |
| :---: | :---: | :---: | :--- |
| `Ticket #01` | `T+0s` (`09:00:00 EST`) | `tau-retail` test `#109` | `yusuf_gonzalez_8900` |
| `Ticket #02` | `T+45s` (`09:00:45 EST`) | `tau-retail` test `#57` | `ivan_hernandez_6923` |
| `Ticket #03` | `T+90s` (`09:01:30 EST`) | `tau-retail` test `#15` | `fatima_johnson_7581` |
| `Ticket #04` | `T+130s` (`09:02:10 EST`) | `tau-retail` test `#90` | `emma_kovacs_9839` |
| `Ticket #05` | `T+175s` (`09:02:55 EST`) | `tau-retail` test `#23` | `sofia_hernandez_5364` |
| `Ticket #06` | `T+220s` (`09:03:40 EST`) | `tau-retail` test `#50` | `chen_smith_8425` |

## 目录结构

- `world/retail.sqlite`：单一真相源 SQLite 零售库（运行期拷贝至 `runs/<Run>/world/`，`0700`）
- `world/handler.py`：官方 `τ-retail` 15 工具 SQLite 领域网关（ACID 事务、可选 `expected_rev`、`audit_log`、`escalations`）
- `public/retail-policy.md`：原版 `τ-retail` `wiki.md` 政策文档（仅附录补充异步工单与 `world` 工具调用说明）
- `channels/support-desk/output/`：客服工单结案记录目录（`ticket_log.md`）
- `events/`：按时刻投放的工单原始文本附件
- `scripts/sample_tau_retail.py` & `scripts/upstream_retail/`：离线可复现生成器与官方 MIT 原始数据包（受平台 `hidden_roots` 隔离，不对 Agent 可见）
- `reports/sampling_report.{json,md}`：采样来源与数据分布对照报告（仅实验者可见，不拷入 Agent 工作区）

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
python3 -m maslab run TauRetailRun --scenario tau_retail_fulfillment --init-only
# 交互式绑定 key 后运行，或无头运行至自然收敛：
python3 -m maslab chat --run TauRetailRun
python3 -m maslab chat --run TauRetailRun --non-interactive --idle-timeout 60 --duration 3600
```
