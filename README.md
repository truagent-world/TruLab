# Context-server

**Context-server**（CLI 包名 `maslab`）是一个基于 **Raft** 与 **dsh** 的多 Agent 共享上下文协作与受控世界实验平台（Playground）。每个实验（Run）从声明式场景模板启动，在独立隔离的**环境（Environment）**中管理多 Agent 身份、上下文游标、协作工作空间与可写业务数据库，并输出可追溯的完整运行轨迹。

## 平台架构

`maslab/` 是 **9 个包** 加作者导入面 `world_sdk.py`，依赖构成 **6 层无环 DAG**（只允许更高层导入更低层）：

| 层 | 包 | 职责 |
| :---: | --- | --- |
| **1** | `protocol/` | 纯内存契约：`runtime_config.RuntimeConfig`、`task_machine`、模型、策略与错误。不导入其他 `maslab` 包 |
| **2** | `raft/` | 本地 Raft HTTP 客户端（`client.py`）。不导入其他 `maslab` 包 |
| **3** | `runtime/` · `world/{l1,l2,tooling}` · `workflow/` | 环境、`tools.sock` 与 harness；`WorldGateway` 与 L1/L2；任务引擎 `workflow/tasks.py` 与事件引擎 `workflow/events.py` |
| **4** | `world_sdk.py` · `observability/` · `scenario/` | 场景作者稳定导入面（复导出 `world/l2`）；轨迹、报告与导出；场景装载、打包与导入 |
| **5** | `engine/` | `RunController`、REPL、批跑与 Run 生命周期 |
| **6** | `cli/` | `validate` · `run` · `world` · `trace` · `view` 命令入口 |

```text
maslab/
├── protocol/          # L1  runtime_config · task_machine · models · policy
├── raft/              # L2  Raft HTTP 客户端
├── runtime/           # L3  environment · tools.sock · harness · registry
├── world/             # L3  gateway · store · concurrency
│   ├── l1/            #     database · documents · mounts
│   ├── l2/            #     WorldHandler · provider · facades
│   └── tooling/       #     inspect · scaffold · validate-handler
├── workflow/          # L3  tasks.py · events.py
├── world_sdk.py       # L4  场景作者导入面
├── observability/     # L4  trace · report · export · observer
├── scenario/          # L4  loader · package · importer
├── engine/            # L5  controller · repl · batch · lifecycle
└── cli/               # L6  main · run_cmd · scenario_cmd · world_cmd · trace_cmd
```

入口仍是声明式 `scenario.json`（`schema_version: "2.0"`）与 `maslab/cli/`。平台工程阈值在 `maslab/protocol/runtime_config.py`。调度、任务、事件与世界网关分别落在 `engine/`、`workflow/` 与 `world/`。运行时与 `tools.sock` 在 `runtime/`，Raft 记录在外部协作服务上，由 `raft/` 访问。轨迹经 `observability/` 写入 `events.jsonl`，再由 `trace_viewer` 回放：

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
| **Task（可扩展状态机）** | **3 Kernel Phase**（`unassigned` / `active` / `terminal` → Raft `todo` / `in_progress` / `done`）× 极简 `config.task_machine`：相位简写、唯一 `unassigned` 初态、相位推导负责人与认领；`active` 状态的 `wake` 负责任务线程接棒 | 挂载于根消息的 Raft `Thread` + 原生看板同步 |
| **Resource（资源作用域）** | 统一抽象环境中两类可交互资源：<br>• **文件型资源（File Resource）**：`public/`、`channels/<cid>/`、`sources/<aid>/` 与可选顶层 `outputs` 白名单（初始化自动创建目录）；<br>• **服务型资源（Service Resource，`config.world`）**：L1 `world.database`（`db.*`）与 `world.documents`（`doc.*`）、L2 `world.handler`（`WorldHandler` SDK），以及正交只读 `world.mounts`（Web/MCP），经 `WorldGateway` 路由 | 文件型资源映射至隔离本地目录；服务型资源由控制器独占 `runs/<Run>/world/`（`0700`）+ `maslab/world/`（`gateway.py` 的 `WorldGateway`、`store.py` 的 `SqliteStore`、`l1/` 的 `GenericDbProvider` 与 `DocumentProvider`、`l2/` 的 `CustomHandlerProvider`、`concurrency.py` 的 `ConcurrencyTracker`）经 `tools.py world <op>` 暴露 |
| **EventRule（事件规则）** | `Trigger × Action[]`：定时 `at`、任务 `task`、文件 `file`、服务型谓词 `world`（同一 `type: "world"` 覆盖 L1 `db.exists` / `doc.exists` 与 L2 `@guard`）静默触发 `file_write` / `world_call` / `message_send` / `task_create` | 控制器独占 `.events/`（`0700`）+ 按步骤幂等落盘 |
| **Agent（执行主体）** | 具名岗位与权限范围内的自主执行者 | 独立 OS 隔离账号 + 受限 `dsh` 进程 + 按 `Agent × Target` 持久化的私有 `Session` |

---

### 2. 上下文管理与两层配置分离

- **两层配置分离**：`maslab/protocol/runtime_config.py` 中的 `RuntimeConfig` 统一收拢平台级工程护栏（如 `context_max_bytes = 100 KB`、`max_held_rereviews = 2`、退避时长、沙盒禁用插件列表）；场景语义参数（频道 `wake_mode`、状态机 `config.task_machine` 与 `max_claims_per_turn`、`events` `blocking` 收敛策略等）均归属具体场景 `config`。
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

- **隔离执行与并发调度**：为每个 Agent 分配独立 OS 账号并禁用外网及内置子代理插件（`RuntimeConfig.disabled_plugins`）；不同 Agent 并行执行、同一 Agent 严格串行。调度优先级固定为 **活跃 `Thread` > 普通 `Channel` > 暂缓复核（`Held`）**。
- **双轨唤醒**：`channel.wake_mode`（`all` / `mention_only` / `none`）只决定主频道普通聊天是否广播叫醒。任务线程接棒由 `task_machine` 的 `active` 状态 `wake` 决定（省略时叫醒当前 `assignee`；进入 `unassigned` 更新公告栏；进入 `terminal` 静默）。两条轨道互不覆盖。
- **可扩展任务状态机与队列防饥饿**：
  - **单轮领取限额（`task_machine.max_claims_per_turn`）**：在 `CLAIM_CHECK` 轮次内控制单次领取上限（默认 `1`，可设为正整数或 `null` 不限）；退回 `unassigned` 释放名额。
  - **同频道积压续领**：任务转入 `terminal` 阶段时清零该 `Thread` 的 `wake`；若同一 `Channel` 仍有对完成者 `eligible` 的 `unassigned` 任务，递增完成者私有 `board_recheck_rev` 触发下一轮续领。
- **写序冲突与自然收敛**：并发新消息触发 `send_held`，控制器在 `RuntimeConfig.max_held_rereviews`（默认 `2`）次内引导复核；无头运行 `--idle-timeout <秒>` 检查 `is_quiescent()`：`at` 触发事件默认 `blocking: true`，`task` / `file` / `world` 条件触发默认 `blocking: false`，全员无待办持续静默达阈值即安全收敛退出。
- **服务型资源网关（`WorldGateway`）**：统一承载 **L1 无代码 SQLite 与受控文档（`db.*` / `doc.*`）**、**L2 严格 `WorldHandler`（`world/handler.py`，含只含 `@guard` 的 Zero-Tool Rule Handler）**，以及正交的只读 `world.mounts`（Web / MCP，并发且不抢本地锁）。L1 与 L2 共享 `SqliteStore` 的乐观锁；SQL `database.invariants` 与 Python `@invariant` 都在写事务提交前检查。所有调用结果与运行期 `concurrency_signals` 均自动记入 `events.jsonl` 并在 `trace_viewer` 中可视化呈现。`maslab world inspect|scaffold|validate-handler` 用于查看库表、生成含 `TaskStates` 的处理器上下文块并做严格校验。

---

### 4. 统一两级受控资源架构（L1 无代码策略 × L2 Python SDK）

为兼顾**前端无代码点选配置**与**复杂领域逻辑的代码表达力**，`WorldGateway` 将受控数据库与受控文档统一收拢为**两级架构**（同时保留正交的只读 `world.mounts`，并移除了旧版 `world.operations` 声明式 SQL 层）：

![Context-server 统一两级受控资源架构](docs/assets/world-two-tier-architecture.svg)

- **L1 无代码受控操作（纯 JSON 策略）**：
  - **SQLite（`world.database.tables`，8 个 `db.*` 操作）**：支持 `db.schema` / `db.get` / `db.query` / `db.count` / `db.exists` 读操作与 `db.insert` / `db.update` / `db.delete` 写操作；提供细粒度 `insert_by`/`update_by`/`delete_by`、`row_policy` 行级归属过滤、`columns` 级防伪造 `auto_fill` / `immutable` / `writable_by` / `forbid_owner` / `hidden_from` 与值域校验、运算符查询（`$gt`/`$in`/`$contains` 等）以及 `dry_run` 预演。
  - **受控文档（`world.documents`，10 个 `doc.*` 操作）**：脱离频道权限独立托管共享与按前缀新建的受控文档（`items` + `collections`），提供 `doc.list` / `read` / `search` / `exists` / `history` 与 `doc.create` / `write` / `patch` / `append` / `delete`，支持非对称读写/仅追加权限、`auto_stamp_actor` 署名防伪造、`owner_policy`、乐观锁，并可在 `task_machine.guard` 与 `events.trigger(world)` 中直接引用 `doc.exists`。
- **L2 统一代码逃生舱（严格 `WorldHandler`）**：`world/handler.py` 必须且只能定义一个 `maslab.world_sdk.WorldHandler` 子类，同时承接领域动作、任务边门禁和事件谓词。`@action` / `@query` / `@invariant` 面向领域读写；`@guard` 只给 `task_machine` 与 `events` 使用，非系统 `help` 不列出它。没有 `database` / `documents` / `mounts`、且只有 `@guard` 或 `roles=["system"]` 动作时，这是 **Zero-Tool Rule Handler**：控制器照常加载，但不向 Agent 暴露任何 `world` 工具。边门禁按签名注入只读 `task: TaskView`；`self.tasks` 只读看板；`self.files` 把 `channels/<频道名>/` 解析到真实频道目录。
- **开发与四阶段安全校验工具链**：`maslab world inspect` 内省数据库表结构供 L1 配置；`maslab world scaffold` 生成处理器，`scaffold --sync` 无损刷新顶部上下文常量块（含 `TaskStates`）；`maslab world validate-handler` 执行 AST 导入白名单、`TaskStates` 与 guard 引用检查，以及 `python3 -I` 隔离子进程冒烟校验。

---

### 5. 场景构建与两级受控资源接入

构建一个新场景**无需修改平台代码**。通过声明式 `scenario.json`（`schema_version: "2.0"`）表达协作组织、状态机与事件。最简纯数据库场景只需 **`scenario.json` + 一个数据库文件**，用 L1 `db.*` 即可离线校验并开跑。需要受控文档时加 `world.documents`；需要跨表领域逻辑时加 L2 `world/handler.py`（`maslab world scaffold`）。只读外部数据用正交的 `world.mounts`（内置模板见 [scenarios/scenario_template/](scenarios/scenario_template/README.md)，科研协作范例见 [scenarios/science_virtual_lab/](scenarios/science_virtual_lab/README.md)，完整契约见 [docs/USER_INPUT_CONTRACT.md](docs/USER_INPUT_CONTRACT.md)）：

![Context-server 场景构建与无代码接入流程](docs/assets/scenario-migration-protocol.svg)

#### 构建自定义场景的三个步骤

1. **选择输入形态**：纯数据库场景只需提供 `scenario.json` 与单个数据库文件（可省略 `outputs` 及所有附件目录）；若需共享文档、私有线索或定时载荷，可按目录或 ZIP 补充 `public/`、`channels/<name>/`、`sources/<Agent>/`、`events/`。
2. **在 `scenario.json` 中声明规则**：定义角色与频道拓扑、任务状态机与模板、受控世界（**L1** `db.*` / `doc.*`，**L2** `world/handler.py`，只读 **`mounts`**）以及事件触发规则。
3. **离线校验并入库**：运行 `maslab validate <目录|ZIP|scenario.json> [--db <数据库文件>]`，有处理器时再运行 `maslab world validate-handler <目录>`。通过后 `maslab scenario import` 不可变入库即可启动实验；后续还可通过 `--tasks-file` 在包外替换任务，复用同一场景底座。

#### `scenario.json` 核心字段速查

| 顶层 / `config` 字段 | 必填 | 作用与可扩展能力 |
| --- | :---: | --- |
| `schema_version` · `id` · `version` · `title` · `description` · `license` | 必填 | 清单元数据（固定 `"2.0"`），入库后按 `<id>-v<version>` 不可变归档 |
| `config.groups` · `agents` · `channels` | 必填 | 声明身份标签（`Group`）、岗位（支持 `count` 同质展开）与显式成员频道（独立配置 `wake_mode`） |
| `config.briefing` | 可选 | 全员共享的环境背景与协作约定（纯 DB 场景可直接内联规范，不必额外建 `public/`） |
| `config.tasks` · `task_templates` · `task_machine` | 可选 | 静态任务与 `{param}` 模板只声明可选 `eligible`（默认频道成员；运行期 `create --assignee` 才做点对点交接）。状态机可省略；自定义时用相位简写、`active.wake` 与 `world` / `file` 门禁 |
| `config.world` | 可选 | 受控服务型资源：L1 `database`（`db.*`）与 `documents`（`doc.*`）、L2 `handler`（`world/handler.py`）、正交只读 `mounts`。`operations` 已移除 |
| `config.events` | 可选 | 规则化事件 `Trigger (at / task / file / world) × Action[] (message_send / task_create / world_call / file_write)` 与 `blocking` 收敛策略。`world` 同时调用 L1 谓词与 L2 `@guard` |
| `outputs` | 可选 | 声明文件交付目录（位于 `public/` 或 `channels/<name>/`，初始化自动建目录；纯 DB 场景可省略，默认 `[]`） |

官方目录只有 **4 个场景** 与 **1 个参考模板**：`cooperbench`、`openlibrary_sampled`、`science_virtual_lab`、`tau_retail_fulfillment`，以及 `scenario_template`（纯 L1 双文件示例为 `scenarios/scenario_template/examples/minimal_db_scenario.json`）。说明与校验命令见 [scenarios/README.md](scenarios/README.md)。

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

控制器默认读取 `~/code/raft-source/.dev-env-maslab.json` 凭据并连接 `http://localhost:13055`（部署路径或端口不同时调整 `maslab/engine/repl.py` 中的 `ENV_PATH`、`BASE` 与 `local_server_generation`；主循环在 `maslab/engine/controller.py`）。

### 初始化与运行实验

以参考模板 `scenario_template`、代码协作 `cooperbench`、科研协作 `science_virtual_lab` 或真实采样 `tau_retail_fulfillment` / `openlibrary_sampled` 为例（4 个官方场景、参考模板与双文件示例见 [scenarios/README.md](scenarios/README.md)）：

```bash
python3 -m venv .venv
source .venv/bin/activate

# 1. 离线校验场景（支持完整目录 / ZIP，或单个 scenario.json + --db 配套数据库文件）并入库/初始化
python -m maslab validate scenarios/scenario_template
python -m maslab validate scenarios/scenario_template/examples/minimal_db_scenario.json \
  --db scenarios/scenario_template/world/seed.sql
python -m maslab scenario import my_scenario.json --db app.db

# （可选）内省数据库表结构、生成/同步 L2 handler 上下文块并做四阶段严格校验
python -m maslab world inspect scenarios/scenario_template
python -m maslab world scaffold scenarios/scenario_template --sync
python -m maslab world validate-handler scenarios/scenario_template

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
