# scenario_template：两层世界参考模板

`scenario_template` 是编写新场景的起点。它把一次资源分配拆成两个角色、两种审批动作和一条可审计的 HOLD 账本：`Operator` 申请并占位，`Reviewer` 裁决并结案。场景同时演示 L1 声明式数据库与文件、L2 `WorldHandler`、任务状态机门禁和时间/世界事件四类机制。

![scenario_template 场景说明图](../assets/scenario-template.svg)

## 角色拓扑

| Agent | 数量 | Group | 职责 |
| --- | :---: | --- | --- |
| `Operator` | `count: 2`，展开为 `Operator_1` / `Operator_2` | `operators` | 认领资源分配任务，读取 `guidelines` 与私有 SOP，调用 `reserve_resource` 登记 HOLD，把工作日志写入 `worklogs` 后提审 |
| `Reviewer` | 1 | `reviewers` | 使用 `db.query` 核查 HOLD 分配单，调用 `decide_allocation` 裁决，把最终决策写入 `decisions`，并执行 `approve_close` 结案 |

三条声明式协作频道：

| Channel | 成员 | `wake_mode` | 用途 |
| --- | --- | :---: | --- |
| `workspace` | `*` | `all` | 全员日常协作与资源口径对齐 |
| `review-desk` | `reviewers` | `mention_only` | 审签讨论与被 `@` 唤醒 |
| `alerts` | `Reviewer` | `all` | 接收系统提醒与补货通知 |

同质池共享 `world/private/Operator/sop.md`。任务首次进入 active 后自动拥有独立的 Task Channel。

## 受控世界

`config.world` 同时使用三类资源：

- **L1 数据库**：`world/seed.sql` 初始化 `resources`（可用量、占用量与 `rev`）、`allocations`（HOLD / APPROVED / REJECTED）和 `audit_log`。`resources` 与 `allocations` 声明乐观锁，所有读取经 `db.get` / `db.query`。
- **L1 文件**：具名文件 `guidelines`（Reviewer 可写）与 `restock_notice`（系统事件写入）；集合 `worklogs/`（Operator 工作日志）与 `decisions/`（Reviewer 决策书）。
- **L2 `WorldHandler`**：`world/handler.py` 暴露 `reserve_resource`、`decide_allocation`、`system_restock`，以 `@invariant` 保证余额非负、分配单状态合法，并用 `has_pending_holds` / `has_decided_allocation` 两个 guard 支撑任务门禁。

Agent 只能通过 `WorldGateway` 访问这些资源，读写与交付调用都会进入审计轨迹。

## 任务状态机与事件

```text
open --claim--> claimed --submit_review--> in_review --approve_close--> done
                    ^                          |
                    +-------- reopen ----------+
claimed / in_review --release--> open
```

- `open` 为未分派，`claimed` 与 `in_review` 为 active，`done` 为终态。
- `in_review` 声明 `wake: ["reviewers"]`，提交审签后自动唤醒 Reviewer。
- `approve_close` 仅允许 Reviewer 执行，并通过 `has_decided_allocation` 门禁检查是否已有裁决记录。
- `reopen` 允许 Reviewer 或当前 assignee 把任务退回修改，`release` 允许负责人释放任务。

事件规则覆盖 `world` 与 `at` 两类触发器：

| 事件 | 触发 | 动作 |
| --- | --- | --- |
| `ev_hold_REQ-1/2/3` | `db.exists` 检测到对应申请单出现 `HOLD` | 向对应任务发送 `task_update`，提醒 Reviewer 裁决 |
| `ev_timed_restock` | `T+60s` | `system_restock` 为 `RES-A` 补货 5 单位；把 `events/restock_notice.md` 写入 `restock_notice`；创建 `REQ-3` |
| `ev_handoff_detected` | `file.exists` 检测到 `decisions/final_decision` | 通知 `REQ-1/2/3` 按需执行 `approve_close` |

## 最小纯 L1 双文件示例

`examples/minimal_db_scenario.json` 与 `world/seed.sql` 组成最小双文件场景：只声明 `resources` / `allocations` 两张表，使用 `db.get` / `db.query` / `db.update`（携带 `expected_rev`），不声明 `world/handler.py`。它适合验证「场景清单 + 数据库种子」这一最薄部署形态。

`examples/tasks_overlay.json` 则演示如何用 `--tasks-file` 在包外追加任务，而不改动场景包本身。

## 校验与运行

```bash
python3 -m maslab validate scenarios/scenario_template --resolved
python3 -m maslab world validate-handler scenarios/scenario_template
python3 -m maslab validate scenarios/scenario_template/examples/minimal_db_scenario.json \
  --db scenarios/scenario_template/world/seed.sql --resolved
python3 -m maslab run TemplateRun --scenario scenario_template --init-only
python3 -m maslab run TemplateRun --non-interactive --idle-timeout 60 --duration 3600
```

运行后可用 `python3 -m maslab view TemplateRun` 查看状态流转、世界调用与门禁结果。

返回[场景总览](README.md) · 了解[场景构建与转换协议](../04-scenario-protocol.md) 与[场景声明契约](../reference/scenario-contract.md)。
