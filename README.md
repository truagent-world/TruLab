# Context-server

**Context-server**（CLI 包名 `maslab`）是一个基于 **Raft** 与 **dsh** 的多 Agent 共享上下文协作与受控世界实验平台。每次实验（Run）从声明式场景定义启动，在相互隔离的可交互环境中运行多个角色 Agent，统一管理上下文边界、协作工作空间、任务流转与受控业务状态，并沉淀完整可回放的运行轨迹。

---

## TruAgent 网页入口

在本仓库根目录运行 `python3 -m maslab.web --port 8766`，打开
[TruAgent](http://localhost:8766/) 或 [Quick Start](http://localhost:8766/quick-start.html)。
页面与 `/api/health`、`/api/runs` 由同一个本机服务提供；普通静态服务器只能预览和编辑配置，不能检查环境或启动 Agent。

网页服务直接使用本仓库的 `engine`、`scenario`、`observability` 和运行环境模块。
Open Library 预设以 `scenarios/openlibrary_sampled/` 为准；更新场景后运行
`python3 tools/build_frontend.py` 同步用于静态发布与导出的前端预设。
本机服务直接读取当前场景，世界权限、处理器和任务状态机由服务端安装版本决定。
具体接口、环境准备与当前运行范围见 [网页接口说明](docs/builder/API.md)。

## Agent runtime

支持原有 DeepSeek/dsh、Pi 和用户自有 Agent 混合运行。网页直接选择 Pi 或 dsh，填写模型 API Key 即可提交运行；Pi 支持选择 DeepSeek、Kimi、Google Gemini、OpenAI，并从下拉菜单选择模型。高级用法通过 `--agent-runtimes` 按 Agent 名称绑定 harness，配置与 scenario 分离，会话在同一 Run 内恢复。接入协议、密钥配置和示例见 [Agent runtime 接入](docs/AGENT_RUNTIME.md)。

## 核心抽象与语义模型

为了让复杂多 Agent 协作能够被清晰建模与复现，Context-server 将实验环境抽象为一组正交的语义对象，并以**权限即上下文边界**作为贯穿全局的基本约束——每个角色所属的身份组与授权配置，直接决定了它能看到哪些讨论、任务、文件与业务能力。

| 维度 | 语义对象 | 抽象职责 |
| --- | --- | --- |
| **环境与主体** | **Environment（Run）** | 一次独立实验对应的封闭可交互环境，拥有独占的协作服务空间、隔离工作目录与受控世界实例 |
| | **Group** | 纯角色身份标签，与目录和频道解耦，用于组合频道准入范围与受控世界的动作级权限 |
| | **Agent** | 在具名岗位与权限边界内自主协作的执行主体，持有跨轮持久化的私有会话经历 |
| **协作与驱动** | **Channel** | 显式声明成员与唤醒策略（`all` / `mention_only` / `none`）的协作讨论域与共享文件目录 |
| | **Task** | 承载协作交付的工作单元，基于三阶段内核相位（未认领 / 进行中 / 终态）支持自定义多态工作流与角色接棒 |
| | **EventRule** | 由时间（`at`）、任务（`task`）、文件（`file`）或世界状态（`world`）触发的静默规则，自动驱动消息、任务与世界演进 |
| **交互资源** | **Resource** | 统一覆盖两类可交互资源：隔离的**文件型工作区**（公共只读、频道共享、角色私有线索）与经网关访问的**服务型受控世界** |

围绕这组语义对象，平台按 **`(Agent, Target)`** 维度隔离上下文（`Target` 为具体频道或任务线程）：每个 Agent 在不同讨论域与任务线程中维护独立的消费游标与持久化会话——首轮全量注入角色设定、背景简报与协作契约，续轮仅按统一上下文预算增量推进未读变化，使多条并行工作流彼此清晰隔离、互不串台。

![Context-server 核心语义对象与上下文装配](docs/assets/kernel-objects-and-context.svg)

---

## 系统架构：解耦与控制面 / 执行面分离

有了上述语义底座，Context-server 在系统架构上通过**声明式解耦**与**控制面/执行面分离**，把这些抽象组织成可复现的多 Agent 协作闭环：

- **平台能力与场景语义解耦（声明式驱动）**：
  - 前文定义的所有业务语义（角色组织、频道与唤醒策略、任务工作流、事件规则、资源与权限边界）全部通过声明式场景包（`scenario.json` 及可选扩展）外置输入；上下文预算、退避策略与沙盒护栏等平台工程参数则收拢在独立运行配置（`RuntimeConfig`）中。
  - 平台内核只实现通用的语义引擎，不耦合任何具体任务或行业逻辑；同一套底座无需改代码即可承载截然不同的多 Agent 协作实验。
- **控制面与执行面分离**：
  - **控制面（编排与状态托管）**：由控制器主循环（`RunController`、`TaskEngine`、`EventEngine`）集中承担语义编排——监听 `EventRule` 触发、驱动 `Task` 状态流转、按 `(Agent, Target)` 装配增量上下文，并以「跨 Agent 并行、同 Agent 串行」的方式协调调度；同时独占托管协作服务与受控世界状态，将全过程事件写入 `events.jsonl` 供离线分析与时间线回放。
  - **执行面（隔离沙盒执行）**：每个 Agent 运行在独立的受限沙盒（独立 OS 账号 + `dsh`）中，专注局部推理与任务执行，仅可访问自身权限边界内的工作区目录；所有跨 Agent 通信、看板流转与受控世界读写均经统一受控接口发往控制面，产生的新消息与状态变化再回流驱动下一轮调度。

![Context-server 系统架构与运行闭环](docs/assets/platform-kernel-architecture.svg)

在代码组织上，`maslab/` 采用单向无环的 6 层结构落地上述架构：`protocol/`（数据契约与运行配置）与 `raft/`（协作服务客户端）位于底层；`runtime/`（隔离沙盒与工作区）、`workflow/`（任务与事件引擎）和 `world/`（受控世界网关）构成核心能力层；其上是 `world_sdk.py`（场景扩展接口）、`scenario/`（装载与入库）和 `observability/`（轨迹与报告），最终由 `engine/`（主控制器）和 `cli/` 统一编排。

---

## 受控世界抽象与场景注入

在前文的资源抽象中，文件型工作区负责文档与代码产物协作；而真实协作场景往往还需要对共享数据库、受控文档或外部数据源进行受约束的读写。Context-server 不将底层存储直接暴露给 Agent，而是通过 **`WorldGateway`** 建立了一层统一的服务型受控世界抽象：

- **权限裁剪与统一裁决**：所有世界操作均经网关统一受理，按角色权限动态裁剪每个 Agent 可见的工具面，拦截越权访问、字段违规或版本冲突，并将调用过程纳入审计轨迹。
- **两级能力分层（L1 声明式 × L2 代码扩展）**：
  - **L1 声明式策略**：直接通过 JSON 声明数据库（表/行/列权限、防伪造填充、约束校验）与受控文档（独立于频道的细粒度读写与追加权限），零代码覆盖大部分通用交互场景。
  - **L2 `WorldHandler` 扩展**：当场景需要跨表原子事务、复杂领域动作或业务红线时，只需附加单个 Python 处理器（继承 `maslab.world_sdk.WorldHandler`），以 `@action` / `@query` / `@invariant` / `@guard` 表达领域逻辑，并可只读核验工作区产物与任务看板。
- **一致性底座与只读挂载**：底层数据库与文档存储由控制面独占托管，L1 与 L2 共享乐观锁与提交前不变量校验；外部只读数据源（Web / MCP）则通过正交的 `mounts` 并发接入。

![Context-server 受控世界网关与场景规则注入](docs/assets/world-gateway-and-semantics.svg)

### 如何在不改平台代码的前提下注入新场景

依托上述解耦架构，构建或迁移一个新场景只需提供声明包：

1. **声明组织与资源策略（`scenario.json`）**：定义 `groups`、`agents`、`channels`、背景简报与文件目录，并在 `world` 中配置 L1 数据库/文档策略；最简纯数据库场景仅需 `scenario.json` 与初始数据库文件即可运行。
2. **按需注入领域规则与流程门禁**：通过 `task_machine` 定制多阶段审签或实验流，在状态迁移边上挂载 L1 谓词或 L2 `@guard` 作为放行门禁；通过 `events` 配置定时或条件触发器，经 `world_call`、发消息或建任务推动环境演化。复杂领域事务与不变量按需放入 `world/handler.py`。
3. **离线校验并入库复用**：通过 `maslab validate`（以及含处理器时的 `maslab world validate-handler`）完成契约、引用与隔离冒烟校验后，用 `maslab scenario import` 不可变入库；后续运行还可通过 `--tasks-file` 替换任务流，复用同一场景底座。

仓库内置 **4 个完整场景**与 **1 个参考模板**（`scenario_template`、`cooperbench`、`openlibrary_sampled`、`science_virtual_lab`、`tau_retail_fulfillment`），每个场景均配有逻辑说明图，详见 [scenarios/README.md](scenarios/README.md)；完整配置与世界契约见 [docs/USER_INPUT_CONTRACT.md](docs/USER_INPUT_CONTRACT.md) 与 [docs/README.md](docs/README.md)。

---

独立实验：[Open Library 中断接手实验](experiments/openlibrary_handoff/README.md)，包含正常/接手对照、离线验收和客观指标汇总。

## 快速开始

### 1. 环境准备

需要 **Python 3.12**、支持 headless 模式的 **`dsh`**、**`zstd`**，以及创建隔离账号所需的 `sudo` 权限（Linux 或 macOS；Windows 需使用 WSL Linux 文件系统）。

先在本地启动 Raft 协作服务：

```bash
# 在 raft-source 根目录执行
pnpm install
./raftdev start maslab
./raftdev ports maslab
```

控制器默认连接本机 Raft 服务（`http://localhost:13055`）并读取 `~/code/raft-source/.dev-env-maslab.json` 凭据。

### 2. 校验场景并运行实验

```bash
python3 -m venv .venv
source .venv/bin/activate

# 1. 离线校验场景（支持目录 / ZIP / 单文件 + --db），带 L2 处理器时同步校验 handler
python -m maslab validate scenarios/scenario_template
python -m maslab world validate-handler scenarios/scenario_template

# （可选）导入自定义场景包
python -m maslab scenario import my_scenario.json --db app.db

# 2. 初始化实验并进入交互式控制台（用 `agents` 查看成员，`key <agent>` 绑定模型密钥）
python -m maslab run TauRetailRun --scenario tau_retail_fulfillment --init-only
python -m maslab chat --run TauRetailRun
```

**无头自动运行、任务覆写与并行批跑**：

```bash
# 一步初始化、复用已有凭据、叠加外部任务流并无头运行至空闲结束
python -m maslab run OLSampledRun --scenario openlibrary_sampled \
  --tasks-file plans/custom_tasks.json --key-from PrevRun/LIT \
  --non-interactive --idle-timeout 60 --duration 3600

# 多实验并行批跑
python -m maslab batch plans/batch.json
```

**实验恢复与清理**：

- **恢复运行**：重复执行 `python -m maslab chat --run <RunID>` 即可恢复原环境、世界库与 Agent 会话。
- **删除清理**：在控制台退出后执行 `python -m maslab delete <RunID> --yes`，清理对应协作服务、本地目录与隔离账号。

<details>
<summary>展开查看交互式控制台常用命令</summary>

| 用途 | 命令 |
| --- | --- |
| 查看组织与成员 | `channels` · `groups` · `agents` · `who` |
| 管理成员与绑定密钥 | `group <组名>` · `agent <名字> dsh` · `key <agent>` · `join/leave <agent> <group>` |
| 频道与消息讨论 | `create <频道> [group]` · `use <频道/Thread>` · `send <文本>` · `log` · `threads` |
| 任务看板与人工流转 | `tasks` · `task create "标题" "说明"` · `task claim/release/complete/transition ...` |
| 调度控制与退出 | `auto on` · `auto off` · `run` · `events` · `env` · `help` · `quit` |

</details>

### 3. 轨迹观测与可视化

```bash
# 合并 Agent 原生轨迹与平台事件，并启动本地时间线查看器（默认 http://localhost:8771）
python -m maslab trace <RunID> --sudo-read   # Linux 隔离账号环境读取原生 session 时加上 --sudo-read
python -m maslab view <RunID> [--port 8772]

# 生成离线文本摘要报告
python -m maslab report <RunID>
```

也可以直接打开静态页面 [docs/viewer/](docs/viewer/) 并导入本地 `runs/<RunID>/trace/merged.json` 离线查看；事件格式与前端说明见 [docs/viewer/README.md](docs/viewer/README.md) 与 [docs/viewer/docs/EVENTS.md](docs/viewer/docs/EVENTS.md)。
