# 平台抽象表达力与真实场景观察记录

本文档持续记录在真实业务与社区协作场景（`scenarios/openlibrary_sampled`、`scenarios/tau_retail_fulfillment` 等）中，使用 `Context-server`（`maslab`）现有**环境（Environment）**抽象运行实验时观察到的**语义缺口、近似失真与演进方向**。

> 术语与演进原则（已更新至 **v2 正交内核**）：
> - 在 **v2 内核** 中，`Group`（身份标签）、`Channel`（协作工作空间与 `wake_mode`）、`Task`（3 阶段 × 场景自定义状态机）、`EventRule`（`Trigger (at/task/file/observer/world) × Action[]`）与统一的 **`Resource`**（包含**文件型资源** `public/`、`channels/<cid>/`、`sources/<aid>/` 与**服务型资源** `config.world`）实现正交解耦；`world.expose_to_agents` 已移除，事件观测由 `events` 的 `file` / `observer` 触发器独立承担；平台工程限制集中收拢至 `RuntimeConfig`。
> - 下文“实跑观察日志”保留 v1 历史实验原文；议题 2 / 4 的架构债已随 v2 内核重构落地解决。

---

## 一、待讨论的核心抽象议题

### 1. 领域专用工具 / 世界 API（Domain-Specific Tools）— 已落地

- **真实世界语义**：
  在 Open Library、零售客服等真实业务系统中，领域状态并非裸文件，而是一个带 Schema 校验、权限拦截与确定性副作用的受控服务（例如 `edit_work` 自动递增 `revision` 并写入 `recentchanges`、`merge_authors` 原子迁移作品并生成 `redirect`、普通用户调 `delete` 直接返回权限拒绝）。
- **演进前失真与实跑证据（`OLRun1`）**：
  早期所有业务动作降维为 `dsh` 对裸文件的 Shell 读写，业务不变式依赖 Prompt 软约束；实跑中 Agent 会在共享目录遗留临时分析脚本（如 `inspect.py`），合并/删除只能事后补写清单文件。
- **平台落地（2026-11-27，并于 2026-12-01 收敛至子包）**：
  已复用 `maslab/runtime/tools.py` 的 Unix Socket（`tools.sock`）+ `SO_PEERCRED` 进程 UID 鉴权机制，引入领域无关的可写世界网关 [maslab/app/world/](../maslab/app/world/gateway.py)。场景通过 `config.world` 声明 `world.database` 与可选 `world.handler`（暂存至 `0700` 控制器独占目录 `runs/<Run>/world/`），Agent 通过 `tools.py world <op>` 访问，定时事件通过 `world_call` 写入，全链路结构化记入 `events.jsonl`、`resource.service_called` 与 `report.md`。已在 `openlibrary_sampled` 与 `tau_retail_fulfillment` 两个真实采样场景完成实跑验证。

---

### 2. `Task` 状态机过窄与缺少前置依赖 / 审批语义 — 已通过可扩展状态机落地（v2）

- **真实世界语义**：
  真实社区与企业协作工单往往具有多阶段流转与角色分离：`调研中 → 待审批（in_review）→ 已生效关闭` 或 `受阻（blocked）→ 升级下游修复`；常见“执行人起草提案 + 审核人签发关闭”的双角色模型，且工单直接关联具体业务实体（如 `OLID`）。
- **v1 近似失真与实跑证据（`OLRun1`）**：
  - 早期 `maslab/app/tasks.py` 仅硬编码 `open / claimed / done` 三态。`OLRun1` Task #1 由 `LIT` 认领起草时，同频道 `SuperLib` 未等提案进入“待审”即抢先签发 `redirects.jsonl` 与 `catalog_changelog.md`。
- **v2 内核落地（2026-11-28）**：
  - 引入“**3 Kernel Phase（`unassigned` / `active` / `terminal`）× 场景自定义 `config.task_machine`**”正交状态机（[maslab/protocol/task_machine.py](../maslab/protocol/task_machine.py)），统一使用 `tools.py transition <task> <verb>` 与 `tools.py task-schema`，并在 `openlibrary_sampled` 落地 `open → claimed → in_review → done`（含 `super_librarians` 专属 `approve/reopen` 审签边）及 `max_claims_per_turn` 场景策略；同步保留原生 Raft 看板三阶段同步。

---

### 3. 非对称共享读写权（R vs RW）与动作级 RBAC

- **真实世界语义**：
  同一份共享对象在不同角色面前权限往往不对称：例如《编目规范》和正式书目库对普通贡献者应为**只读**，对超级馆员为**可写**；对同一个 `Work` 对象，普通人允许 `edit_metadata`，仅超级馆员允许 `merge / redirect / delete`。
- **当前近似方式与失真**：
  `maslab/runtime/environment.py` 支持“个人 `sources/<Agent>/` 只读”和“共享作用域（`public/`、`channels/<cid>/`）成员同权读写（`0o660`）”，尚不直接对单一共享目录区分组别 R vs RW。v2 中 `Group` 与 `Channel` 完全解耦（无 `groups/` 目录），可通过独立受限 `Channel` 共享目录（如仅绑定目标组的专用频道）或 `world` RBAC（按 `actor["group_names"]` 鉴权）表达；纯文件型场景的细粒度组内只读挂载可继续观察按需引入。

---

### 4. 只读事件流（Feed）与工作空间（Workspace）的全员广播唤醒 — 已通过 `wake_mode` 与条件事件落地（v2）

- **真实世界语义**：
  `/recentchanges` 等系统审计流是只读追加源，并非多人聊天室；高噪声工作空间中，部分角色只在被 `@` 或满足业务条件时介入，而非每条普通发言都全员思考。
- **v2 内核落地（2026-11-28）**：
  - 每个 `Channel` 显式配置 `groups`、`agents` 与 **`wake_mode`（`all` | `mention_only` | `none`）**（`openlibrary_sampled` 的 `super_librarians` 即为 `mention_only`）。
  - 统一事件模型 `EventRule`（`Trigger (at/task/file/observer/world) × Action[]`）支持声明式 `file` 检查、`events/observer.py` 独立观测脚本、`world` 条件静默轮询（默认 `blocking: false`，不刷活跃时钟）与 `task` 阶段条件触发，彻底消除对 `world.expose_to_agents: false` 变通观测器的依赖。

---

### 5. 非 LLM 的确定性系统角色 / 后台 Bot

- **真实世界语义**：
  Open Library 中的 `ImportBot`、`WorkBot`、`solr-updater` 属于确定性脚本或后台异步索引作业，会对人类编辑产生持续、规则化的响应，而非对话式 LLM Agent。
- **当前近似方式与失真**：
  平台目前仅支持 `dsh` LLM Agent，暂不支持声明确定性脚本 Actor。现阶段通过 `config.events` 定时投放固定数据近似表达**单向外部输入**，但尚未覆盖“Agent 修改数据后触发后台校验/索引同步”的闭环反馈。

---

## 二、工程基线调整记录

| 日期 | 问题 / 调整项 | 根因与处理 | 状态 |
| :--- | :--- | :--- | :---: |
| 2026-11-26 | Linux 容器 `maslab trace` 报 `FileNotFoundError: '/opt/homebrew/bin/zstd'` | `maslab/analysis/export.py` 回退硬编码了 macOS Homebrew 路径且容器未安装 `zstd`。已改为跨平台查找 `/usr/bin/zstd` → `/usr/local/bin/zstd` → `/opt/homebrew/bin/zstd` 并给出明确提示；同步在远端容器安装 `zstd`。 | 已修复 |
| 2026-11-26 | `OLRun1` 首轮 5 名 Agent 集体触发 180s 超时 | 真实多文件编目/SQLite 排查单轮耗时较长，180s 为实验启动脚本的人为短超时限制。平台 `maslab run/chat` 默认无超时（`timeout=None`），后续实验运行脚本统一取消人工短超时限制（或仅作为可选参数）。 | 已调整 |
| 2026-11-26 | 全部定时事件触发后活跃时钟停止刷新 | `maslab/app/scheduled_events.py` 在所有事件均已触发后提前返回，导致 `events` 命令显示停留在最后一个事件时刻。已调整为继续累加并定期持久化活跃秒数。 | 已修复 |
| 2026-11-26 | 安全隔离、防逃逸与调度首轮修复（`Run1 → Run2`） | 通过 `cordis.patch.yml` 禁用 `dsh` 6 个外网/内置多 Agent 插件；注入 Agent 私有 `TMPDIR` 修复 heredoc；将 `tools.py` 装至 `/usr/local/libexec/maslab/tools.py` 并固化 `0711`/`0700` 目录隔离；引入严格 `CLAIM_CHECK` 轮次与多粒度协作提示。禁用调用 43→0，仓库泄漏 51→0，协作消息 4→28。 | 已修复 |
| 2026-11-26 | 并发锁、游标对齐与工程体验二轮修复（`Run2 → Run3`） | 拆分 `RunController.lock` 解除 `poll()` 对 `tool_dispatch()` 的阻塞（`tools.py` 均值 2.87s→0.84s，≥5s 慢调用 28→0）；对齐 `tools.py send` 游标并补充 Agent 视角 `send_held` 报错与 `tool_send_held` 日志；`_named()` 支持 `raft_name`/`@handle`；后台 1s 文件同步消除跨 Agent `output/` 权限拒绝；新增 `--duration` / `--non-interactive`、`--message-file` / `--instruction-file`、`zstd -dcq` 与停机去重统计。 | 已修复 |
| 2026-11-26 | 仓库边界整理与场景包灵活校验 | 外部仅保留平台代码，`tests/` 精简为平台单测；场景脚本、报告与单测统一收拢至 `scenarios/`；放宽 `scenario_package.py` 对 `.py` 与附属目录/文件清单的强制阻断。 | 已完成 |
| 2026-11-27 | 补齐受控可写 SQLite 世界网关（议题 1 落地） | 平台新增领域无关的 `maslab/app/world_tools.py` 并复用 `tools.sock` / `tools.py world <op>`（`runs/<Run>/world/` 0700 控制器独占，UID 鉴权、`world_calls` 定时写入、`events.jsonl`/`world.tool_called`/`report.md`/`trace_viewer` 全链路埋点）；`openlibrary_sampled` 升级为单一真相源可写 SQLite 场景（`world/handler.py` 强制动作级 RBAC、乐观锁 `expected_rev`、Schema 校验、引用完整性前置条件与实时 `recentchanges` 流）。 | 已完成 |
| 2026-11-27 | 无头自然收敛退出（`--idle-timeout`） | `maslab run/chat` 新增 `--idle-timeout` 与 `RunController.is_quiescent()`，当全部定时事件触发完毕、无在途轮次/重试/待发回执且全部 Agent 无待办时，持续静默达阈值即安全退出并记录 `run_converged`。 | 已完成 |
| 2026-11-27 | 任务队列积压重检、状态竞态与单次限领规则（`TauRetailRun1 → Run2`） | `Tasks._change` 在 `release/complete` 同步清零 Thread `wake`，并在 `complete` 后若同频道仍有 `open` 任务时仅递增完成者私有 `board_recheck_rev`（不广播扰动其他成员，队列清空即静默）；`_spawn_thinkers` 改为先拉取目标再读最新状态并优先调度活跃 Thread，消除陈旧快照误唤醒；平台规则层强制单次 `CLAIM_CHECK` 最多领取 1 个任务（两阶段原子占位拦截并发双领，竞争失败回滚、同任务幂等、`release` 释放）。 | 已修复 |
| 2026-11-28 | **v2 正交内核重构落地（议题 2 / 4 解决）** | 彻底解耦 `Group`（纯主体标签 `{"name"}`，移除 `groups/` 目录与组频道）与 `Channel`（显式 `groups + agents + wake_mode`）；拆分平台 `RuntimeConfig` 与场景语义策略；引入统一 `EventRule`（`Trigger (at/task/world) × Action[]` 与 `blocking` 语义）及“3 Kernel Phase × 场景自定义 `config.task_machine`”状态机（统一 `tools.py transition / task-schema`、`max_claims_per_turn` 与 `eligible` 选择器）；4 个内置场景全部切换至 `schema_version: "2.0"`。 | 已完成 |
| 2026-11-28 | **World 只读外部挂载扩展（`web` / `mcp`）** | 在 `maslab/app/world_mounts.py` 与 `WorldGateway` 引入 `config.world.mounts` 多后端只读挂载（`web` `GET` 与 `mcp` `stdio` / `http`）：默认禁写（MCP 默认仅放行 `readOnlyHint: true`，拦截 `destructiveHint` / `readOnlyHint: false`）、支持 `allowed_by` 角色过滤、域名/工具黑白名单及私有/回环网段拦截；外部 I/O 脱离本地世界锁，`RunController._halt_agents()` 负责关闭连接与回收子进程。 | 已完成 |
| 2026-12-01 | **Resource 语义收敛与事件观测器剥离** | 概念与文档统一归口为 `Resource`（文件型资源 `public/`/`channels/`/`sources/` + 服务型资源 `config.world`）；移除 `world.expose_to_agents`，`events` 新增内置声明式 `file` 触发器与独立 `events/observer.py`（`trigger.type = "observer"`，暂存 `.events/` 0700/0600）；迁移 `dual_resource_template` / `warehouse_v2` 并移除其 `world/` 目录；轨迹与查看器同步升级为 `resource.service_called` / `service_resource_call` 与 `scenario.event_fired`（`trace_viewer/` 与 `docs/viewer/`）。 | 已完成 |
| 2026-12-01 | **`maslab/app/world/` 子包收敛、逐表并发策略与运行期并发监测** | 将原 `world_tools.py`/`generic_db.py`/`world_mounts.py` 重构为 `maslab/app/world/` 子包（`store.py`/`concurrency.py`/`provider.py`/`generic_db.py`/`mounts.py`/`gateway.py`）；移除顶层 `world.db` 与 `version_column`，统一收口为 `world.database`（可与 `world.handler` 共存）及逐表 `concurrency: {"mode": "none" \| "optimistic", "version_column"?: ...}`；处理器工厂统一为 `(store, run_dir, config)`，`world help` 返回规范包络 `{actor, description, providers}`，冲突码统一为 `CONFLICT`；新增 `ConcurrencyTracker` 在运行期实时监测 `stale_overwrite` / `blind_write` / `optimistic_conflict`（含 `conflict_streak`）/ `post_conflict_overwrite` 并记入 `events.jsonl` 与 `resource.service_called`。 | 已完成 |
| 2026-12-01 | **无代码声明式操作引擎与共享全局不变式（Phase 2）** | 新增 [maslab/app/world/ops.py](../maslab/app/world/ops.py)（`DeclarativeOpProvider`），支持在 `world.operations`（内联或 `world/*.json`）无代码声明具名 `read`/`write` 操作（动作级 RBAC、强类型参数契约、`guards` 并发守卫、跨表 `preconditions`、多步原子 `steps`、`supports_dry_run` 与 `returns_sql`），并在 `SqliteStore.write_tx()` 下沉全局 `world.database.invariants`（统一护航 `db.*` / `operations` / `handler` 三层写入）；`maslab validate` 通过词法分析与 SQLite `EXPLAIN` + authorizer 沙盒离线校验全部声明式 SQL。 | 已完成 |
| 2026-12-02 | **纯 DB 双文件零代码接入、全场景 v2 对齐与轨迹可观测收口** | 允许纯数据库场景省略 `outputs`（默认 `[]`）并在 `initialize()` 中按需自动创建声明的产物目录（`02770`）；`world.database.db` 兼容 `.sqlite`/`.db`/`.sqlite3` 并修复相对数据库路径 URI 解析；新增 `import_files()` 与 `maslab validate / scenario import <scenario.json> --db <file>` 双文件直接校验入库入口；`trace_viewer` 补齐 `resource.service_called` 详情中的 `concurrency_signals` 展示；全部 6 个现有场景同步对齐至最新 v2 契约，并新增标准无代码参考模板 [scenarios/scenario_template/](../scenarios/scenario_template/README.md) 与双文件示例 `examples/minimal_db_scenario.json`。 | 已完成 |

---

## 三、真实场景实跑观察日志

### Run `OLRun1`（2026-11-26 · 远端 Linux 容器 · `scenarios/openlibrary`）
- **配置**：5 Agent（`Contributor`、`LIT`、`SuperLib`、`ImportOp`、`Maintainer`），DeepSeek 模型，定时事件 `T+60s / T+120s / T+180s`，总计运行 6 分钟（注：本轮启动脚本误带 180s 单轮超时，且当时容器缺 `zstd`）。
- **核心结果**：
  - 3 波定时事件均按活跃时钟准时触发（`T+61.8s`、`T+122.6s`、`T+182.8s`），零泄露、零重复。
  - 5 条任务中 3 条 `done`、2 条 `claimed`：产出 `redirects.jsonl`、`catalog_changelog.md`、`curation_notes.md`、`schema_fix_proposal.md`、`contributor_feedback_report.md`，所有核心书目判断（Orwell 合并、Herbert 同名不同人 `DO_NOT_MERGE`、MARC `\u0098`/`\u009c` 控制符、`OL893415W` 悬空重定向、`/type/dict` `SchemaTypeError`）均准确。
- **关键抽象信号**：
  1. `SuperLib` 在无 `in_review` 门禁下跳过 `LIT` 提案直接独立复核落盘；
  2. `LIT` 并发期间自然触发 2 次 Raft `held`；
  3. 无领域工具下，`Contributor` 在共享频道目录遗留临时分析脚本 `inspect.py` / `inspect2.py`。

### Run `OLSampledRun1`（2026-11-26 · 远端 Linux 容器 · `scenarios/openlibrary_sampled`）
- **配置**：5 Agent，DeepSeek 模型，纯真实配套采样场景（3 条真实 `open` GitHub Issue `#14381/#14666/#14670` + 1 条历史回滚 `v=1` 的 `merge-authors` + 正常背景书目与变更流），**取消 Harness 单轮超时（`timeout=None`）**，总计运行 9 分钟（`542.7s`），容器已装 `zstd`。
- **核心结果**：
  - 全程 **0 次 Harness 超时**；3 波定时事件按压缩节拍准时触发（`T+60.4s`、`T+117.0s`、`T+180.9s`），活跃时钟在全部事件触发后持续正常推进至 `T+542.7s`。
  - `maslab trace OLSampledRun1` 一次达到 **`ready`**（`4` 个原生 `dsh` session、`1,528` 条原生工具/执行事件、`1,730` 条总事件、`unassigned=0`）。
  - 任务推进：`Maintainer` 完成 `#14666`（`done`，单轮耗时约 `7m43s`），产出 `schema_fix_proposal.md`；`ImportOp` 认领 `#14381` 与 `#14670` 产出详尽的 `import_incident_report.md`（并准确排除了正常背景记录，**零误伤**）；`LIT` 认领重复作者合并核查；`SuperLib`、`ImportOp`、`LIT` 均在 9 分钟总时限时仍处于首轮深度执行中被优雅中止。
- **关键实验与抽象信号**：
  1. **无超时下的“单轮超级独白（Mega-Turn）”现象**：放开单轮超时后，Agent 倾向于在一轮内把全库排查、脚本验证和千字报告一口气做完（单个 session 日志达 `1.8–2.36 MB`，总工具调用 `297` 次），导致前 7–9 分钟频道内几乎没有公开中间回复，多轮异步协作反而被拉长、延后；说明“协作粒度/阶段性汇报”与“单轮无超时”之间存在明显张力。
  2. **真实样本对采样器保真度的反向检验**：Agent 实跑中直接抓出了采样器 `v1` 的三个可改进细节——(a) `EDITION_KEEP` 漏保留 `location` 与 `source_records` 字段；(b) `route_issue_channel` 正文关键词过宽，把 3 条 Issue 全部吸进 `openlibrary-imports`，导致 `openlibrary-general` 空置、`Contributor` 全程未被唤醒；(c) 即使是 `open` Issue，线上实体也可能在 Issue 创建后几天内已被人工部分修改（如 `#14670` 里的 `OL39279258M` / `OL29371931M`），需要在采样报告中显式标注或按 `created_at` 回溯历史版本。
  3. **并发 Raft `held` 再次自然复现**：`Maintainer` 在 `T+464s`、`T+481s` 触发 2 次消息暂缓，进一步印证长思考轮次极易跨越频道 `seq` 更新窗口。

### Run `OLSampledRun2` & `OLSampledRun3`（2026-11-26 · 远端 Linux 容器 · `scenarios/openlibrary_sampled`）
- **配置**：同场景 9 分钟实跑（`OLSampledRun3` 使用原生 `--non-interactive --duration 540`），分别验证第一轮与第二轮平台级修复。
- **核心结果演进（`Run1 → Run2 → Run3`）**：
  - 有效模型轮次 `4 → 19 → 35`（5 位 Agent 全员参与，`CLAIM_CHECK` 轮次 `0 → 7 → 8` 且零误发）；
  - 公开协作消息 `4 → 28 → 34`（Thread 15 / Group 9 / Channel 10，多粒度均衡协作），任务完成率 `1/5 → 7/9 → 8/9`；
  - 禁用工具/heredoc 失败/仓库泄漏/root agent 提醒均清零；`create --assignee @handle` 4/4 一次成功；跨 Agent `output/` 权限拒绝清零；`tools.py` 均值延迟由 `2.87s` 降至 `0.84s`（≥5s 慢调用 `28 → 0`）；控制台日志由 `954 KB` 降至 `4.1 KB`（零 `zstd` 噪音、零 `BrokenPipeError`）。
- **结论**：平台层面的安全隔离、多 Agent 调度、锁并发、游标语义与可观测性已趋于稳定，后续观察重点可转向业务场景保真度与上层领域抽象。

### Run `TauRetailRun1` & `TauRetailRun2`（2026-11-27 · 远端 Linux 容器 · `scenarios/tau_retail_fulfillment`）
- **配置**：基于官方 `sierra-research/tau-bench` 零售域原味数据库（500 Users · 50 Products / 591 Variants · 1,000 Orders）与 15 工具 SQLite 网关，单客服 `Support_1`，`seed=158` 采样 6 条唯一客户工单（`T+0s ~ T+220s`），无头自然收敛模式（`--non-interactive --idle-timeout 60 --duration 3600`）。
- **核心结果演进（`TauRetailRun1 → TauRetailRun2`）**：
  - `TauRetailRun1` 暴露出两项平台队列调度缺陷：(1) 多条工单积压在同一频道时，`board_seen` 追平全局 `board_revisions` 后完成当前任务不会再重检剩余 `open` 任务，导致 `#05/#06` 饿死（`done: 4, open: 2`）；(2) `_spawn_thinkers` 在 `_targets()` 前读取状态导致 2 次陈旧快照误唤醒。
  - 修复队列重检（同频道 `board_recheck_rev`）、`complete` 清零 `wake` 与 `_spawn_thinkers` 状态竞态后，`TauRetailRun2` 于 `T+394.9s` 自然收敛安全退出，**6/6 工单全部 `done` 且与上游 `τ-retail` Ground Truth 100% 一致**（精确修改 6/1000 目标订单 + 1 条 `escalations` 记录，0 背景误改、0 失败/冲突、0 父频道误唤醒、`trace/status.json` 一次 `ready`）。
  - 同时从 `TauRetailRun2` 轨迹观察到 Agent 在同一 `CLAIM_CHECK` 轮内可能一次领取多条积压工单，随后在平台规则层补充了“单次 `CLAIM_CHECK` 最多领取 1 个任务”的原子约束，为后续多客服并发场景提供公平的队列分流保障。

