# scenario_template

基于 `Context-server`（`maslab`）两层世界的参考场景模板。L1 用 `db.get` / `db.query` 读表、用 `doc.read` / `doc.create` / `doc.append` 管文档；L2 `world/handler.py` 里的 `WorldHandler` 实现 `reserve_resource`、`decide_allocation` 与 `system_restock`。轨迹可在 `trace_viewer` 中回放。

![scenario_template 场景说明图](../../docs/assets/scenario-template.svg)

---

## 核心原语覆盖

| 平台能力 | 本模板中的对应配置 |
| :--- | :--- |
| **`Group` 与 `Channel` 解耦** | `groups`: `operators` / `reviewers`；`channels`: `workspace`（`wake_mode: "all"`）、`review-desk`（`wake_mode: "mention_only"`）、`alerts`（指定成员 `Reviewer`） |
| **同质池展开（`Agent.count`）** | `Operator` 配置 `count: 2`，初始化自动展开为 `Operator_1` / `Operator_2` 并共享 `sources/Operator/` 只读 SOP |
| **多态状态机 + 字符串 `world` 门禁** | `open: unassigned`、`claimed: active`、`in_review`（active，`wake: ["group:reviewers"]`）、`done: terminal`；`approve_close` 使用 `"guard": "has_decided_allocation"`。每轮认领上限沿用内核默认 `1`，清单里不再写 `max_claims_per_turn` |
| **可复用任务模板与外部覆写** | `config.task_templates.process_request` 配合 `examples/tasks_overlay.json`（`--tasks-file`）演示静态与包外任务展开 |
| **两层服务型资源** | L1：`world/seed.sql` 三张表（`db.get` / `db.query`）+ `world/docs/guidelines.md` 与集合 `decisions`；L2：`world/handler.py`（`reserve_resource` / `decide_allocation` / `system_restock`，含 `dry_run`、角色、乐观锁与 `@invariant`） |
| **声明式事件规则（`Trigger × Action[]`）** | `world` 触发器（`ev_hold_notify`）、`at` 定时触发器（`ev_timed_restock` 串联 `world_call` + `file_write` + `task_create`）、`file` 文件条件触发器（`ev_handoff_detected`） |

---

## 目录结构

```text
scenarios/scenario_template/
├── scenario.json              # schema_version "2.0" 清单
├── public/guidelines.md       # 全员共享规范
├── sources/
│   ├── Operator/sop.md        # Operator_1 / Operator_2 共享只读 SOP
│   └── Reviewer/sop.md        # Reviewer 私有只读 SOP
├── world/
│   ├── seed.sql               # SQLite 建表与初始数据
│   ├── handler.py             # L2 WorldHandler（占位、审签、系统补货与 @invariant）
│   └── docs/guidelines.md     # L1 受控文档 guidelines 的种子正文
├── events/
│   └── restock_notice.md         # T+60s 投放至 workspace 频道的补货通知载荷
├── examples/
│   ├── tasks_overlay.json        # --tasks-file 包外追加任务示例
│   └── minimal_db_scenario.json  # 仅配单个 --db 文件即可导入运行的双文件示例（省略 outputs）
└── tests/
    └── test_scenario_template.py
```

---

## 校验、运行与 `trace_viewer` 观测

```bash
# 1. 离线校验场景包，并严格检查 L2 handler
python3 -m maslab validate scenarios/scenario_template
python3 -m maslab world validate-handler scenarios/scenario_template

# 1b. 或直接使用“单个 JSON + 单个数据库文件（--db）”模式离线校验双文件示例
python3 -m maslab validate scenarios/scenario_template/examples/minimal_db_scenario.json \
  --db scenarios/scenario_template/world/seed.sql

# 2. 运行场景离线单元测试（含 trace_viewer 规范轨迹导出校验）
python3 -m unittest discover -s scenarios/scenario_template/tests -v

# 3. 叠加包外任务文件初始化实验（运行在完整 Raft + dsh 环境时）
python3 -m maslab run TemplateRun --scenario scenario_template \
  --tasks-file scenarios/scenario_template/examples/tasks_overlay.json --init-only

# 4. 导出完整轨迹并用 trace_viewer 观察状态流转、服务资源调用与并发信号
python3 -m maslab trace TemplateRun --sudo-read
python3 -m maslab view TemplateRun
```

在 `trace_viewer` 中可直接观测以下规范事件与字段：
- `registry.snapshot` / `registry.changed`：Agent、Group、Channel 与目录映射快照
- `task.state_changed`：`open -> claimed -> in_review -> done` 全状态迁移（含 `world` 门禁校验结果）
- `resource.service_called`：`world` 读写调用、`dry_run`、权限拒绝（`FORBIDDEN`）、前置拒绝（`PRECONDITION_FAILED`）、不变量拦截（`INVARIANT_VIOLATION`）、乐观锁冲突（`CONFLICT`）及 `concurrency_signals`
- `scenario.event_fired`：`world`、`at`、`file` 三类事件触发记录与后续 `message.sent` / `task_create`

---

## 两层渐进模板

本目录同时给出两档入口：

- **L1 零代码配套示例**：`examples/minimal_db_scenario.json` 只声明 `db.get` / `db.update` 与 SQL `invariants`，用 `--db scenarios/scenario_template/world/seed.sql` 校验或导入，不需要 `world/handler.py`。
- **L1 + L2 统一逃生舱**：根目录 `scenario.json` 在同一份 `world/handler.py` 上同时服务 Agent 可见动作（`reserve_resource`、`decide_allocation`、`system_restock`）和内部 `@guard`。`has_pending_holds` 与 `has_decided_allocation` 不出现在 Agent 的 `world help` 里，但仍作为 `approve_close` 的状态机门禁和 `ev_hold_notify` 的 `type: world` 触发器。定时与文件事件省略默认的 `blocking` 和 `max_fires: 1`。

可按需追加：
- **只读外部挂载（`config.world.mounts`）**：`"mounts": {"web": {"preset": "web_readonly", "allowed_by": ["group:reviewers"], "allowed_domains": ["..."]}}` 暴露 `web.fetch`。
- **同步处理器上下文**：改完 `scenario.json` 或表结构后运行 `python3 -m maslab world scaffold scenarios/scenario_template --sync`，只刷新 `# === MASLAB SCENARIO CONTEXT ===` 块。
