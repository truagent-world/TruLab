# scenario_template

基于 `Context-server`（`maslab`）当前 **v2 正交内核**设计的**零代码参考场景模板**。本模板不依赖任何业务 Python 代码或自定义离线报告脚本，直接通过声明式 `scenario.json`、SQLite 底座与事件规则完整覆盖平台核心后端能力，并可在 `trace_viewer` 中直接观测全链路运行轨迹。

---

## 核心原语覆盖

| 平台能力 | 本模板中的对应配置 |
| :--- | :--- |
| **`Group` 与 `Channel` 解耦** | `groups`: `operators` / `reviewers`；`channels`: `workspace`（`wake_mode: "all"`）、`review-desk`（`wake_mode: "mention_only"`）、`alerts`（指定成员 `Reviewer`） |
| **同质池展开（`Agent.count`）** | `Operator` 配置 `count: 2`，初始化自动展开为 `Operator_1` / `Operator_2` 并共享 `sources/Operator/` 只读 SOP |
| **多态状态机 + `world` 门禁** | `open -> claimed -> in_review -> done`（`max_claims_per_turn: 1`），`approve_close` 挂载 `guard: {"type": "world", "op": "has_decided_allocation"}` |
| **可复用任务模板与外部覆写** | `config.task_templates.process_request` 配合 `examples/tasks_overlay.json`（`--tasks-file`）演示静态与包外任务展开 |
| **无代码声明式服务型资源** | `world/seed.sql` + `world/invariants.json`（5 条写事务全局不变量）+ `world/operations.json`（7 个声明式读写操作，含 `dry_run`、RBAC、乐观锁与多步原子写） |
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
│   ├── invariants.json        # 全局写事务不变量（INVARIANT_VIOLATION）
│   └── operations.json        # 无代码声明式读写操作（DeclarativeOpProvider）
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
# 1. 离线校验场景包（含声明式 SQL EXPLAIN 与沙盒静态检查）
python3 -m maslab validate scenarios/scenario_template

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

## 可选扩展点（按需启用）

当前模板保持**零自定义 Python 代码**；如果只需最精简的双文件纯数据库场景，还可把 `operations` 与 `invariants` 全部内联到单个 `scenario.json` 中（省略 `outputs`），配合一个 `.sqlite`/`.db`/`.sqlite3`/`.sql` 文件直接用 `python3 -m maslab validate <scenario.json> --db <file>` 与 `python3 -m maslab scenario import <scenario.json> --db <file>` 校验并导入。如具体业务需要以下能力，可按需追加配置：
- **只读外部挂载（`config.world.mounts`）**：在 `world` 中增加 `"mounts": {"docs": {"preset": "web_readonly", "allowed_by": ["group:reviewers"], "allowed_domains": ["..."]}}`，即可暴露只读 `docs.fetch`。
- **专用处理器逃生舱（`config.world.handler`）**：当无代码声明式 SQL 无法表达复杂领域逻辑时，添加 `world/handler.py` 提供 `create_handler(store=..., run_dir=..., config=...)`，仍共享同一 `SqliteStore` 与 `invariants`。
- **独立事件观测脚本（`events/observer.py`）**：当事件条件需要解析自由格式文件而非声明式 `file` / `world` 触发器时，配置 `"trigger": {"type": "observer", "script": "events/observer.py", "op": "...", "params": {...}}`。
