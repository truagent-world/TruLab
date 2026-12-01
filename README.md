# Context-server

**Context-server**（CLI 包名 `maslab`）是一个基于 **Raft** 与 **dsh** 的多 Agent 共享上下文协作与受控世界实验平台（Playground）。每个实验（Run）从声明式场景模板启动，在独立隔离的**环境（Environment）**中管理多 Agent 身份、上下文游标、协作工作空间与可写业务数据库，并输出可追溯的完整运行轨迹。

## 平台架构

平台内核按四层职责解耦：**纯内存协议层**（`maslab/protocol/`，零 I/O，承载数据结构、上下文切片、任务状态机、模板展开与工具契约）、**控制平面**（`maslab/app/`，负责调度主循环、任务状态机、事件驱动与世界网关）、**运行时与存储层**（`maslab/runtime/` + Raft 协作服务 + 分层目录与世界库），以及贯穿全链路的 **Observability**（`events.jsonl`、离线报告与轨迹回放）：

![Context-server (maslab) 平台内核架构](docs/assets/platform-kernel-architecture.svg)

`RunController` 负责生命周期管理、事件驱动、Agent 调度与上下文装配；`dsh` 负责隔离环境内的模型循环与本地执行；所有跨 Agent 通信、任务状态流转与受控世界读写均经 `tools.sock` 鉴权路由并写入可观测轨迹。

---

## 核心设计

### 1. 语义对象与上下文装配（v2）

每个独立 `Run` 构成一个封闭可交互的**环境（Environment）**。平台内核采用正交语义对象与两层配置分离：**`RuntimeConfig`** 集中管理平台级工程阈值（如上下文字节预算、退避与并发控制），**`scenario.json`（`schema_version: "2.0"`）** 声明角色身份、协作频道、文件作用域、受控世界、事件规则、任务模板与状态机：

![Context-server 语义对象与上下文装配](docs/assets/kernel-objects-and-context.svg)

#### 语义对象与运行载体对照

| 概念 / 对象 | 语义职责 | 对应运行载体 |
| --- | --- | --- |
| **Environment（Run）** | 一次独立实验所构成的完整可交互环境 | Raft 独占 `Server` + 本地 `runs/<Run>/` 目录（`RuntimeConfig` 控制工程阈值） |
| **Group（身份标签）** | 纯角色主体集合（`{"name"}`），**完全解耦于频道与目录**；用于组合频道成员与 `world` 动作级 RBAC | `state.json["groups"]` 主体标记 + `world` RBAC `group_names`（不创建 `groups/` 目录或默认频道） |
| **Channel（协作工作空间）** | 场景显式声明的讨论域与共享空间，通过 `groups` + `agents` + `wake_mode`（`all` / `mention_only` / `none`）组合权限与唤醒策略 | Raft `Channel` + `channels/<cid>/` 共享目录 |
| **Task（可扩展状态机）** | **3 Kernel Phase**（`unassigned` / `active` / `terminal` → Raft `todo` / `in_progress` / `done`）× 场景自定义状态与转换边（`config.task_machine`），支持 `task_templates` 模板展开与统一 `transition` 动词 | 挂载于根消息的 Raft `Thread` + 原生看板同步 |
| **Resource（资源作用域）** | 统一抽象环境中两类可交互资源：<br>• **文件型资源（File Resource）**：`public/`、`channels/<cid>/`、`sources/<aid>/` 与可选顶层 `outputs` 白名单（初始化自动创建目录）；<br>• **服务型资源（Service Resource，`config.world`）**：`world.database`（`.sqlite`/`.db`/`.sqlite3`/`.sql` + 表权限/逐表 `concurrency` + 全局 `invariants`）、`world.operations`（无代码声明式操作）、`world.mounts`（只读 Web/MCP）与 `world.handler`（专用逃生舱适配器），经 `WorldGateway` 路由 | 文件型资源映射至隔离本地目录；服务型资源由控制器独占 `runs/<Run>/world/`（`0700`）+ `maslab/app/world/`（`WorldGateway`、`SqliteStore`、`DeclarativeOpProvider`、`ConcurrencyTracker`）经 `tools.py world <op>` 暴露 |
| **EventRule（事件规则）** | `Trigger × Action[]`：通过定时（`at`）、任务条件（`task`）、文件条件（`file`）、事件观测器（`observer`，`events/observer.py`）或服务型资源谓词（`world`）静默触发 `file_write` / `world_call` / `message_send` / `task_create` | 控制器独占 `.events/`（`0700`）+ 按步骤幂等落盘（与 `config.world` 完全解耦） |
| **Agent（执行主体）** | 具名岗位与权限范围内的自主执行者 | 独立 OS 隔离账号 + 受限 `dsh` 进程 + 按 `Agent × Target` 持久化的私有 `Session` |

---

### 2. 上下文管理与两层配置分离

- **两层配置分离**：`maslab/app/runtime_config.py` 中的 `RuntimeConfig` 统一收拢平台级工程护栏（如 `context_max_bytes = 100 KB`、`max_held_rereviews = 2`、退避时长、沙盒禁用插件列表）；场景语义参数（频道 `wake_mode`、状态机 `config.task_machine` 与 `max_claims_per_turn`、`events` `blocking` 收敛策略等）均归属具体场景 `config`。
- **权限即上下文边界**：Agent 仅能访问自身有权的公共目录（`public/`）、所属 `Channel` 目录（`channels/<cid>/`）与本人只读信息源（`sources/<aid>/`）；`world/`、`.events/` 及场景模板中的 `scripts/`、`reports/`、`eval/`、`tests/` 均受目录权限（`0711` / `0700` / Linux ACL）与初始化反向白名单探针隔离，杜绝越权读取或剧透。
- **多维度游标与私有经历**：控制器按实现层 `(Agent, Target)`（`Target` 为具体 Raft `Channel` 或 `Thread`）维护独立状态：
  - 消息游标 `seen`（调度已消费位置）与 `tool_seen`（`tools.py read` 显式读取位置互不覆盖）；
  - 看板游标 `board_seen`（全局公告版本）与完成者私有重检游标 `board_recheck_rev / board_recheck_seen`；
  - 唤醒标记 `wake` 与发送暂存箱 `pending`（含 `send_held` 草稿状态）。
- **首轮全量、续轮增量、失效重建**：新建 `Session` 注入角色定义、背景简报、协作名册、授权目录、工具说明、状态机契约、完整历史与 `Thread` 根消息；续接 `Session` 仅增量注入未读消息；若底层 `dsh Session` 失效，自动清空并全量重建。
- **预算与可归因性**：`ContextPolicy` 按 `RuntimeConfig.context_max_bytes` 切片消费未读批次，超长单条消息报错且保留游标不跳读；每次上下文装配记录正文与提交片段 SHA-256 及可见资源清单，供轨迹查看器精确绘制消息关联边。

---

### 3. 运行机制：调度、状态机、事件与世界网关

![Context-server 运行机制：调度、事件、状态机与世界网关](docs/assets/kernel-runtime-mechanics.svg)

- **隔离执行与并发调度**：为每个 Agent 分配独立 OS 账号并禁用外网及内置子代理插件（`RuntimeConfig.disabled_plugins`）；不同 Agent 并行执行、同一 Agent 严格串行。各 `Channel` 独立配置 `wake_mode`（`all` / `mention_only` / `none`），调度优先级固定为 **活跃 `Thread` > 普通 `Channel` > 暂缓复核（`Held`）**。
- **可扩展任务状态机与队列防饥饿**：
  - **单轮领取限额（`task_machine.max_claims_per_turn`）**：在 `CLAIM_CHECK` 轮次内控制单次领取上限（默认 `1`，可设为正整数或 `null` 不限）；退回 `unassigned` 释放名额。
  - **同频道积压续领**：任务转入 `terminal` 阶段时清零该 `Thread` 的 `wake`；若同一 `Channel` 仍有对完成者 `eligible` 的 `unassigned` 任务，递增完成者私有 `board_recheck_rev` 触发下一轮续领。
- **写序冲突与自然收敛**：并发新消息触发 `send_held`，控制器在 `RuntimeConfig.max_held_rereviews`（默认 `2`）次内引导复核；无头运行 `--idle-timeout <秒>` 检查 `is_quiescent()`：`at` 触发事件默认 `blocking: true`，`task` / `file` / `observer` / `world` 条件触发默认 `blocking: false`，全员无待办持续静默达阈值即安全收敛退出。

---

### 4. 统一工具协议（`tools.sock` + `tools.py`）

Agent 不直接接触 Raft 凭据或世界数据库，所有协作与世界调用统一经由 `tools.sock` 与 `/usr/local/libexec/maslab/tools.py`（源码 [maslab/runtime/tools.py](maslab/runtime/tools.py)）完成。服务端通过内核凭证（`SO_PEERCRED` / `getpeereid`）将进程 UID 映射为 `actor` 身份，不接受调用方自报身份。

| 协议类别 | 命令接口 | 核心能力与约束 |
| --- | --- | --- |
| **协作与看板协议** | `channels` · `read` · `send` · `list` · `transition` · `task-schema` · `create` | 支持分页 `read`、长文本 `--message-file / --instruction-file`、`--assignee @handle`、`--eligible` 与 `--request-id` 幂等发送；`transition <task> <verb>` 统一执行状态迁移，`task-schema` 自发现场景状态机。 |
| **服务型资源协议** | `world help` · `world <op> [--params '{...}' \| --params-file -]` | 由 `WorldGateway`（[maslab/app/world/](maslab/app/world/gateway.py)）统一分发四类能力：声明式 SQLite CRUD（`world.database` 支持 `.sqlite`/`.db`/`.sqlite3`/`.sql`，内置 `db.schema/query/insert/update/delete`、逐表 `concurrency` 与全局 `invariants`）、无代码声明式操作（`world.operations` 支持内联或 `world/*.json`，含动作级 RBAC、参数校验、`guards`、`preconditions`、多步原子 `steps`、`dry_run` 与离线 `EXPLAIN` 校验）、只读外部挂载（`world.mounts`）、专用处理器（`world.handler` 逃生舱，可与前两者同库共存）。`world help` 返回规范包络 `{actor, description, providers}`；乐观锁冲突返回 `CONFLICT`、不变量违规回滚报 `INVARIANT_VIOLATION`，并由 `ConcurrencyTracker` 监测运行期 `concurrency_signals`。 |
| **事件驱动动作** | `config.events[].actions`（`Trigger × Action[]`） | 支持 `at` / `task` / `file`（声明式文件存在/正文/正则检查）/ `observer`（`events/observer.py` 隔离脚本）/ `world` 五类触发器，幂等执行 `file_write` / `world_call` / `message_send` / `task_create`。 |

所有服务型资源调用（含成功读取、原子写入、权限拒绝、不变量回滚、`CONFLICT` 与运行期 `concurrency_signals`）均自动写入 `events.jsonl`（`service_resource_call`）、规范轨迹（`resource.service_called`）并在 `trace_viewer` 中直接呈现时间轴与详情（`report.md` 统计项按需可选）。

---

## 快速开始

### 环境准备

需要 **Python 3.12**、支持 headless 模式的 **`dsh`**、**`zstd`**，以及配置隔离账号所需的 `sudo` 权限（项目目录应位于当前用户 home 下，Windows 使用 WSL Linux 文件系统）。

先在独立仓库 `raft-source` 根目录启动 Raft（或在无 Docker 容器中独立启动 Postgres / Redis / RustFS）：

```bash
pnpm install
./raftdev start maslab
./raftdev ports maslab
```

控制器默认读取 `~/code/raft-source/.dev-env-maslab.json` 凭据并连接 `http://localhost:13055`（部署路径或端口不同时调整 `maslab/app/controller.py` 中的 `ENV_PATH`、`BASE` 与 `local_server_generation`）。

### 初始化与运行实验

以标准无代码模板 `scenario_template` 或真实采样场景 `tau_retail_fulfillment` / `openlibrary_sampled` 为例（全部场景与双文件示例见 [scenarios/README.md](scenarios/README.md)）：

```bash
python3 -m venv .venv
source .venv/bin/activate

# 1. 离线校验场景（支持完整目录 / ZIP，或单个 scenario.json + --db 配套数据库文件）并入库/初始化
python -m maslab validate scenarios/scenario_template
python -m maslab validate scenarios/scenario_template/examples/minimal_db_scenario.json \
  --db scenarios/scenario_template/world/seed.sql
python -m maslab scenario import my_scenario.json --db app.db
python -m maslab run TauRetailRun --scenario tau_retail_fulfillment --init-only

# 2. 交互式进入控制台（用 `agents` 查看成员，`key <agent>` 绑定本机模型密钥）
python -m maslab chat --run TauRetailRun
```

**包外任务覆写、无头收敛与并行批跑**（详见 [docs/USER_INPUT_CONTRACT.md](docs/USER_INPUT_CONTRACT.md)）：

```bash
# 一步初始化、复用已有凭据、叠加包外任务文件并跑至自然收敛
python -m maslab run OLSampledRun --scenario openlibrary_sampled \
  --tasks-file plans/custom_tasks.json --key-from PrevRun/LIT \
  --non-interactive --idle-timeout 60 --duration 3600

# 多 Run 并行批跑（按 max_parallel 调度）
python -m maslab batch plans/batch.json
```

### 实验生命周期与交互命令

- **恢复**：重复执行 `python -m maslab chat --run <RunID>`，按 `state.json` 找回原 server，保留全部文件、世界库与私有 `Session`；已完成初始化的 Run 可脱离原模板恢复。
- **绑定旧 Run**：`python -m maslab bind <RunID> --server <server-id>`。
- **删除**：先在聊天中 `quit`，再运行 `python -m maslab delete <RunID> --yes`（会撤销 Agent、删除 server、清理本地数据与隔离账号，不自动备份）。

<details>
<summary>展开查看交互式控制台常用命令</summary>

| 用途 | 命令 |
| --- | --- |
| 查看组织与成员 | `channels` · `groups` · `agents` · `who` |
| 创建身份组 / Agent / 绑定 Key | `group <组名>` · `agent <名字> dsh` · `key <agent>` |
| 成员与权限调整 | `join/leave <agent> <group>` · `create <频道> [group]` · `allow/deny <agent...>` |
| 切换目标与消息讨论 | `use <频道名/ID 或 Thread-ID>` · `send <文本>` · `log` · `threads` · `thread <说明>` |
| 任务看板与人工操作 | `tasks` · `task create "标题" "说明"` · `task transition <id> <agent> <verb> [assignee] [note]` · `task claim/release/complete <id> <agent>` · `task retry <req-id>` |
| 调度、定时事件与重发 | `auto on` · `auto off` · `run` · `events` · `flush <agent> <target-id>` |
| 目录、文档与退出 | `env` · `doc <名字>` · `resource <名字> <数量>` · `help` · `quit` |

</details>

---

## 场景迁移协议与源码导览

场景构建者提交可复用的场景包（目录、ZIP，或单个 `scenario.json` + `--db <file>` 双文件组合），实验操作者按需组合包外任务文件（`--tasks-file`）、模型凭据与并行批跑清单（`maslab batch`），平台负责隔离执行与可观测轨迹落盘（完整契约见 [docs/USER_INPUT_CONTRACT.md](docs/USER_INPUT_CONTRACT.md)）：

![Context-server 场景迁移与用户输入协议](docs/assets/scenario-migration-protocol.svg)

所有场景模板、采样脚本与场景单测统一收拢在 [scenarios/](scenarios/README.md)（v2 标准无代码参考模板见 [scenarios/scenario_template/](scenarios/scenario_template/README.md)）。声明式场景通过 **v2** `scenario.json`（`schema_version: "2.0"`，可选 `outputs` 支持在 `public/` 或 `channels/<name>/` 自动建目录，纯 DB 场景可省略）定义：

| 配置字段 | 作用 |
| --- | --- |
| `config.briefing` | 全员共享的环境背景与协作约定 |
| `config.groups` / `agents` / `channels` | 纯身份标签（`Group`）、岗位（`Agent`）与显式声明成员与 `wake_mode` 的协作频道（`Channel`） |
| `config.tasks` / `task_templates` / `task_machine` | 初始任务、参数化任务模板（`{param}` 单次替换）及场景自定义状态机与 `max_claims_per_turn` |
| `config.events` | 事件规则列表 `Trigger (at/task/file/observer/world) × Action[] (file_write/world_call/message_send/task_create)` 与 `blocking` |
| `config.world` | 服务型资源配置：`database`（声明式 `.sqlite`/`.db`/`.sqlite3`/`.sql` 与 `invariants`）、`operations`（无代码声明式操作，支持内联或 `world/*.json`）、`mounts`（只读 Web/MCP）、`handler`（专用逃生舱代码），始终面向 Agent 暴露 |

| 源码模块 | 职责 |
| --- | --- |
| `maslab/protocol/` | 零 I/O 纯内存契约层：`models`、`policy`、`task_machine`、`task_templates`、`tool_protocol`、`errors` |
| `maslab/__main__.py` · `maslab/app/controller.py` · `runtime_config.py` · `batch.py` | CLI 入口（`validate`/`scenario import --db`/`run`/`batch`/`trace`/`view`）、主循环、`RuntimeConfig`、自然收敛与多 Run 并行调度 |
| `maslab/app/tasks.py` · `registry.py` · `lifecycle.py` | 任务看板同步、同频道续领、原子状态存储与 Run 生命周期 |
| `maslab/app/world/` · `events.py` | `WorldGateway`、`SqliteStore`（含 `invariants`）、`GenericDbProvider`、`DeclarativeOpProvider`（含离线 `EXPLAIN` 校验）、只读 Web/MCP 挂载、运行期并发监测（`ConcurrencyTracker`）与 `Trigger × Action[]` 事件引擎 |
| `maslab/app/scenario.py` · `scenario_package.py` | v2 场景包（目录/ZIP/`import_files` 双文件组装）、`outputs` 自动建目录与包外 `--tasks-file` 校验及初始化 |
| `maslab/app/observability.py` · `report.py` · `maslab/analysis/export.py` | 规范事件流、`concurrency_signals` 采集、可选离线报告与原生 `dsh` 轨迹合并 |
| `maslab/runtime/harness.py` · `tools.py` · `environment.py` · `env_admin.py` | `dsh` 隔离执行、`tools.sock` 协议、OS 账号与 ACL 隔离 |
| `maslab/raft/client.py` · `trace_viewer/` | Raft HTTP 客户端与本地/静态轨迹查看器 |
| `tools/render_docs_diagrams.py` · `docs/assets/` | 平台架构图与场景矢量图生成脚本及输出 |

---

## 轨迹观测与测试

```bash
# 合并原生 dsh 轨迹与系统事件（含并发信号 concurrency_signals）并启动本机 trace_viewer（默认 http://localhost:8771）
python -m maslab trace <RunID> --sudo-read   # Linux 隔离账号读取原生 session 时加 --sudo-read
python -m maslab view <RunID> [--port 8772]
# （按需可选）生成离线文字摘要报告：
python -m maslab report <RunID>
```

浏览器静态查看器位于 `docs/viewer/`，可直接离线导入 `runs/<RunID>/trace/merged.json`；事件契约见 [trace_viewer/docs/EVENTS.md](trace_viewer/docs/EVENTS.md)。

**离线平台测试**（`tests/` 平台离线单测模块，无需 Raft、API Key 或 sudo）：

```bash
python3 -m unittest discover -s tests -v
python3 trace_viewer/check.py
```

各场景专属单测存放在 `scenarios/<场景>/tests/` 下，按需单独运行。
