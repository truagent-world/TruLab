# Context-server

**Context-server**（CLI 包名 `maslab`）是一个基于 **Raft** 与隔离沙盒的多 Agent 共享上下文协作与受控世界实验平台。每次实验（Run）从声明式场景定义启动，在相互隔离的可交互环境中运行多个角色 Agent，统一管理上下文边界、频道协作、任务流转与受控业务状态，并沉淀完整可回放的运行轨迹。

## TruAgent 网页入口

在本仓库根目录运行 `python3 -m maslab.web --port 8766`，打开
[TruAgent](http://localhost:8766/) 或 [Quick Start](http://localhost:8766/quick-start.html)。
页面与 `/api/health`、`/api/runs` 由同一个本机服务提供；普通静态服务器只能预览和编辑配置，不能检查环境或启动 Agent。

网页服务直接使用本仓库的 `engine`、`scenario`、`observability` 和运行环境模块。
Open Library 预设以 `scenarios/openlibrary_sampled/` 为准；更新场景后运行
`python3 tools/build_frontend.py` 同步用于静态发布与导出的前端预设。
具体接口、环境准备与当前运行范围见 [网页接口说明](docs/builder/API.md)。

## Agent runtime

支持 DeepSeek/dsh、Pi 和用户自有 Agent 混合运行。网页端可直接选择 Pi 或 dsh，填写模型 API Key 提交运行；Pi 支持选择 DeepSeek、Kimi、Google Gemini、OpenAI 及其对应模型。高级用法可通过 `--agent-runtimes` 按角色绑定不同 harness，运行配置与场景解耦，会话在同一 Run 内持续恢复。接入协议与示例见 [Agent runtime 接入](docs/AGENT_RUNTIME.md)。

## 核心抽象与语义模型

为了让复杂多 Agent 协作能够被清晰建模与复现，Context-server 将一次实验收拢为 **3 类正交原语**、**2 条对称管道**与一块**控制面**，并以**权限即上下文边界**作为贯穿全局的基本约束——每个角色所属的身份与授权配置，直接决定它能进入哪些频道、领取哪些任务以及调用哪些世界能力。

| 层 | 语义对象 | 抽象职责 |
| --- | --- | --- |
| **正交原语** | **Agent** | 在具名岗位与权限边界内自主协作的执行主体，持有跨轮持久化的私有会话；**Group** 作为可选分组标签用于复用权限 |
| | **World** | 统一承载所有可交互资源的受控世界，覆盖文档、数据库、工作区、外部只读服务及可选领域处理器 |
| | **Task** | 承载协作交付的独立工作单元，基于三阶段内核相位（未认领 / 进行中 / 终态）支持自定义多态工作流与角色接棒 |
| **对称管道** | **WorldGateway** | 连接 `Agent ↔ World` 的唯一资源门控，集中执行身份鉴权、工具面裁剪、一致性校验与全量审计 |
| | **Channel** | 连接 `Agent ↔ Task` 与跨任务协作的统一通信管道，以同构形态承载按需建立的**任务频道**与显式/动态的**协作频道** |
| **控制面** | **RunController & EventEngine** | 统筹并发调度与上下文装配，并由时间（`at`）、任务（`task`）与世界状态（`world`）事件静默驱动任务流转、世界演进与 Agent 启停 |

围绕这组抽象，平台按 **`(Agent, Channel)`** 维度严格隔离上下文：每个 Agent 在不同协作频道与任务频道中维护独立的消费游标与持久化会话——首轮全量注入角色设定、背景简报与环境契约，续轮仅按统一上下文预算增量推进未读变化，使多条并行工作流彼此清晰隔离、互不串台。

![Context-server 核心抽象与上下文装配](docs/assets/kernel-objects-and-context.svg)

## 系统架构：解耦与控制面 / 执行面分离

有了上述语义底座，Context-server 在系统架构上通过**声明式解耦**与**控制面 / 执行面分离**，将多 Agent 协作组织成可观测、可复现的运行闭环：

- **平台能力与场景语义解耦（声明式驱动）**：
  - 全部业务语义（角色与分组、协作频道与唤醒策略、任务工作流、事件规则、受控世界与权限边界）通过声明式场景包外置输入；上下文预算、退避策略与沙盒护栏等工程参数则收拢在独立运行配置（`RuntimeConfig`）中。
  - 平台内核只实现通用语义引擎，不耦合具体行业逻辑；同一套底座无需改代码即可承载截然不同的协作实验。
- **控制面与执行面分离**：
  - **控制面（编排与状态托管）**：由 `RunController`、`TaskEngine` 与 `EventEngine` 集中承担编排——监听事件触发、驱动任务状态流转、按 `(Agent, Channel)` 装配增量上下文，并以「跨 Agent 并行、同 Agent 串行」协调调度；同时独占托管 Raft 协作服务与受控世界状态，将全过程事件写入 `events.jsonl` 供离线分析与时间线回放。
  - **执行面（隔离沙盒执行）**：每个 Agent 运行在独立的受限沙盒（支持 `dsh` / `Pi` / 自定义 Agent）中专注局部推理与本地计算，沙盒内仅以只读或独立副本方式投影获权工作区；所有跨 Agent 通信、任务流转与受控世界读写及产物提交均经受控接口发往控制面，产生的新消息与状态变化再回流驱动下一轮调度。

![Context-server 系统架构与运行闭环](docs/assets/platform-kernel-architecture.svg)

在代码组织上，`maslab/` 采用单向无环的 6 层结构落地上述架构：`protocol/`（数据契约与运行配置）位于底层；其上是 `raft/`（协作服务客户端）与 `runtime/`（隔离沙盒与多运行时适配）；`world/`（受控世界网关）、`workflow/`（任务与事件引擎）和 `observability/`（轨迹与报告）构成核心能力层；再向上依次为 `scenario/`（装载、校验与入库）、`engine/`（主控制器）和 `cli/`（命令行入口）。

## 受控世界抽象与场景注入

真实协作场景往往同时涉及规范与私有材料、结构化数据库、代码或数据工作区以及外部信息源。Context-server 不向 Agent 暴露共享可写存储，而是通过 **`WorldGateway`** 建立统一的受控世界抽象：

- **四类统一资源与统一裁决**：所有资源调用均经网关受理，按角色身份动态裁剪可见工具面，统一执行权限校验、乐观锁与全量审计：
  - **受控文档（`documents`）**：统一承载公共规范、角色私有材料与可写文档集，全程记录读写轨迹。
  - **结构化数据库（`database`）**：支持表/行/列级权限、自动署名、约束校验与乐观锁并发控制。
  - **受控工作区（`workspaces`）**：按只读或每角色独立副本投影至各自沙盒，跨角色正式交付产物经网关提交归档与读取。
  - **只读外部挂载（`mounts`）**：并发接入受控 Web 文档与只读 MCP 服务。
- **两级扩展（L1 声明式 × L2 代码扩展）与单向解耦**：
  - **L1 声明式策略**：通过 JSON 直接声明数据库、文档、工作区与外部挂载规则，零代码覆盖大多数通用场景。
  - **L2 `WorldHandler` 扩展**：需要跨表原子事务、复杂领域动作或业务红线时，附加单个 Python 处理器（继承 `maslab.world_sdk.WorldHandler`），以 `@action` / `@query` / `@invariant` / `@guard` 表达领域逻辑。世界层仅感知调用方身份与自身状态，不反向依赖频道与任务；流程门禁由控制面单向查询网关。

![Context-server 统一受控世界网关与场景注入](docs/assets/world-gateway-and-semantics.svg)

### 如何在不改平台代码的前提下注入新场景

依托上述解耦架构，构建或迁移一个新场景只需提供声明包：

1. **声明角色、世界与流程（`scenario.json`）**：定义 `agents`（按需附加分组）、受控世界策略、任务状态机、初始任务与事件规则，并按需声明协作频道；单 Agent 工单场景无需额外配置频道即可直接运行。
2. **准备初始资源与可选处理器**：放入公共与私有文档、数据库种子、工作区文件与事件载荷，复杂领域事务与不变量按需放入 `world/handler.py`。
3. **离线校验并入库复用**：通过 `maslab validate`（含处理器时同步运行 `maslab world validate-handler`）完成静态一致性与隔离冒烟检查，再通过 `maslab scenario import` 入库复用；运行时还可用 `--tasks-file` 覆写任务流或用 `maslab batch` 并行批跑。

仓库内置 **4 个完整场景**与 **1 个参考模板**（`scenario_template`、`cooperbench`、`openlibrary_sampled`、`science_virtual_lab`、`tau_retail_fulfillment`），每个场景均配有逻辑说明图，详见 [scenarios/README.md](scenarios/README.md)；完整字段契约见 [docs/USER_INPUT_CONTRACT.md](docs/USER_INPUT_CONTRACT.md) 与 [docs/README.md](docs/README.md)。

## 快速开始

### 1. 环境准备

需要 **Python 3.12**、支持 headless 模式的 **`dsh`**（或 **Pi**）、**`zstd`**，以及创建隔离账号所需的 `sudo` 权限（Linux 或 macOS；Windows 需使用 WSL Linux 文件系统）。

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
python3 -m maslab validate scenarios/scenario_template --resolved
python3 -m maslab world validate-handler scenarios/scenario_template

# （可选）导入自定义场景包
python3 -m maslab scenario import my_scenario.json --db app.db

# 2. 初始化实验并进入交互式控制台（用 `agents` 查看成员，`key <agent>` 绑定模型密钥）
python3 -m maslab run TauRetailRun --scenario tau_retail_fulfillment --init-only
python3 -m maslab chat --run TauRetailRun
```

**无头自动运行、任务覆写与并行批跑**：

```bash
# 一步初始化、复用已有凭据、叠加外部任务流并无头运行至空闲结束
python3 -m maslab run OLSampledRun --scenario openlibrary_sampled \
  --tasks-file plans/custom_tasks.json --key-from PrevRun/LIT \
  --non-interactive --idle-timeout 60 --duration 3600

# 多实验并行批跑
python3 -m maslab batch plans/batch.json
```

**实验恢复与清理**：

- **恢复运行**：重复执行 `python3 -m maslab chat --run <RunID>` 即可恢复原环境、世界库与 Agent 会话。
- **删除清理**：在控制台退出后执行 `python3 -m maslab delete <RunID> --yes`，清理对应协作服务、本地目录与隔离账号。

<details>
<summary>展开查看交互式控制台常用命令</summary>

| 用途 | 命令 |
| --- | --- |
| 查看组织与成员 | `channels` · `groups` · `agents` · `who` |
| 管理成员与绑定密钥 | `group <组名>` · `agent <名字> dsh` · `key <agent>` · `join/leave <agent> <group>` |
| 频道与消息讨论 | `create <频道> [group...]` · `use <频道名或ID>` · `send <文本>` · `log` |
| 任务看板与人工流转 | `tasks` · `task create "标题" "说明"` · `task schema` · `task transition <K-ID> <动作> <agent>` |
| 调度控制与退出 | `auto on` · `auto off` · `run` · `events` · `env` · `help` · `quit` |

</details>

### 3. 轨迹观测与可视化

```bash
# 合并 Agent 原生轨迹与平台事件，并启动本地时间线查看器（默认 http://localhost:8771）
python3 -m maslab trace <RunID> --sudo-read   # Linux 隔离账号环境读取原生 session 时加上 --sudo-read
python3 -m maslab view <RunID> [--port 8772]

# 生成离线文本摘要报告
python3 -m maslab report <RunID>
```

也可以直接打开静态页面 [docs/viewer/](docs/viewer/) 并导入本地 `runs/<RunID>/trace/merged.json` 离线查看；事件格式与前端说明见 [docs/viewer/README.md](docs/viewer/README.md) 与 [docs/viewer/docs/EVENTS.md](docs/viewer/docs/EVENTS.md)。
