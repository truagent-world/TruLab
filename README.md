# Context-server

**Context-server**（CLI 包名 `maslab`）是一个基于 **Raft** 与 **dsh** 的多 Agent 共享上下文协作与受控世界实验平台。每次实验（Run）从声明式场景定义启动，在相互隔离的可交互环境中运行多个角色 Agent，统一管理上下文边界、协作工作空间、任务流转与受控业务状态，并沉淀完整可回放的运行轨迹。

---

## 架构设计与核心理念

Context-server 的核心设计原则是**声明式驱动、控制面与执行面分离、受控交互与全程可观测**：

- **声明式场景驱动**：平台内核本身不耦合具体业务。角色组织、协作频道、文件边界、任务工作流、事件规则与受控世界均由场景声明定义，平台工程参数则收拢在独立配置中，实现平台能力与场景语义解耦。
- **控制面与执行面分离**：控制器负责事件触发、任务状态流转、上下文装配与并发调度；每个 Agent 运行在独立的受限沙盒（独立 OS 账号 + `dsh`）内，专注局部任务推理与执行，跨 Agent 并行、同 Agent 串行。
- **单一可信边界与自然收敛**：所有跨 Agent 通信、看板操作与受控世界读写均经 `tools.sock` 鉴权路由，由内核身份映射确保不可伪造；运行状态持续回流驱动下一轮调度，全员无待办时自然静默收敛，全过程写入 `events.jsonl` 供离线分析与时间线回放。

![Context-server 平台架构与运行闭环](docs/assets/platform-kernel-architecture.svg)

在代码组织上，`maslab/` 采用自底向上的清晰分层：`protocol/`（数据契约与工程配置）与 `raft/`（协作服务客户端）位于底层；`runtime/`（隔离环境与 `tools.sock`）、`workflow/`（任务与事件引擎）和 `world/`（受控世界网关）构成核心能力层；其上是 `world_sdk.py`（场景作者导入面）、`scenario/`（装载与入库）和 `observability/`（轨迹与报告），最终由 `engine/`（主控制器）和 `cli/` 统一编排。

---

## 语义对象与上下文抽象

为了让复杂多 Agent 协作能够被清晰建模与复现，平台将实验环境抽象为一组正交的语义对象，并以**权限即上下文边界**作为核心约束：

| 语义对象 | 抽象职责 |
| --- | --- |
| **Environment（Run）** | 一次独立实验对应的封闭可交互环境，拥有独占的协作服务空间、隔离工作目录与受控世界实例 |
| **Group** | 角色身份标签，用于组合频道准入范围与受控世界的动作级权限 |
| **Channel** | 显式声明成员与唤醒策略（`all` / `mention_only` / `none`）的协作讨论域与共享文件目录 |
| **Task** | 承载协作交付的单位，基于三阶段内核相位（未认领 / 进行中 / 终态）支持自定义多态工作流与接棒唤醒 |
| **Resource** | 统一覆盖两类可交互资源：隔离的**文件型工作区**（公共只读、频道共享、角色私有线索）与经网关访问的**服务型受控世界** |
| **EventRule** | 由时间（`at`）、任务（`task`）、文件（`file`）或世界状态（`world`）触发的静默规则，自动驱动消息、任务与世界演进 |
| **Agent** | 在具名岗位与权限边界内自主协作的执行主体，持有跨轮持久化的私有会话经历 |

![Context-server 语义对象与上下文装配](docs/assets/kernel-objects-and-context.svg)

围绕这组对象，控制器在运行期统一处理上下文与调度：

- **按 `(Agent, Target)` 隔离上下文**：每个 Agent 在不同频道与任务线程中维护独立的消费游标与 `dsh Session`（首轮全量注入角色与契约，续轮增量推进，失效自动重建），并受统一上下文预算约束，同时记录摘要与可见资源清单以支持精确归因。
- **有序调度与防饥饿**：按「活跃任务线程 > 普通频道 > 并发复核」优先级调度；频道日常广播与任务线程接棒双轨独立，配合单轮认领上限与终态自动续领，避免任务囤积或队列饥饿。

---

## 受控世界抽象与场景注入

真实协作任务往往不只涉及聊天和文件，还需要对共享数据库、受控文档或外部数据源进行受约束的读写。Context-server 没有将底层存储直接暴露给 Agent，而是通过 **`WorldGateway`** 建立了一层统一抽象：

- **身份鉴权与统一裁决**：所有世界操作经 `tools.sock` 进入网关，基于进程真实身份动态裁剪 Agent 可见的工具面，拦截越权、字段违规或版本冲突，并将调用与并发信号纳入审计轨迹。
- **两级能力分层（L1 声明式 × L2 代码扩展）**：
  - **L1 声明式策略**：直接通过 JSON 声明数据库（表/行/列权限、防伪造填充、约束校验）与受控文档（独立于频道的细粒度读写与追加权限），零代码覆盖大部分通用交互场景。
  - **L2 `WorldHandler` 扩展**：当场景需要跨表原子事务、复杂领域动作或业务红线时，只需附加单个 Python 处理器（继承 `maslab.world_sdk.WorldHandler`），以 `@action` / `@query` / `@invariant` / `@guard` 表达领域逻辑，并可只读核验工作区产物与任务看板。
  - **一致性底座与只读挂载**：底层数据库与文档存储由控制器独占托管，L1 与 L2 共享乐观锁与提交前不变量校验；外部只读数据源（Web / MCP）通过正交的 `mounts` 并发接入。

![Context-server 受控世界网关与场景规则注入](docs/assets/world-gateway-and-semantics.svg)

### 如何在不改平台代码的前提下注入新场景

构建或迁移一个新场景，只需围绕上述抽象提供声明包即可：

1. **声明组织与资源策略（`scenario.json`）**：定义 `groups`、`agents`、`channels`、背景简报与文件目录，并在 `world` 中配置 L1 数据库/文档策略；最简纯数据库场景仅需 `scenario.json` 与初始数据库文件即可运行。
2. **按需注入领域规则与流程门禁**：通过 `task_machine` 定制多阶段审签或实验流，在状态迁移边上挂载 L1 谓词或 L2 `@guard` 作为放行门禁；通过 `events` 配置定时或条件触发器，经 `world_call`、发消息或建任务推动环境演化。复杂领域事务与不变量按需放入 `world/handler.py`。
3. **离线校验并入库复用**：通过 `maslab validate`（以及含处理器时的 `maslab world validate-handler`）完成契约、引用与隔离冒烟校验后，用 `maslab scenario import` 不可变入库；后续运行还可通过 `--tasks-file` 替换任务流，复用同一场景底座。

仓库内置 **4 个完整场景**与 **1 个参考模板**（`scenario_template`、`cooperbench`、`openlibrary_sampled`、`science_virtual_lab`、`tau_retail_fulfillment`），每个场景均配有逻辑说明图，详见 [scenarios/README.md](scenarios/README.md)；完整配置与世界契约见 [docs/USER_INPUT_CONTRACT.md](docs/USER_INPUT_CONTRACT.md) 与 [docs/README.md](docs/README.md)。

---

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
# 一步初始化、复用已有凭据、叠加外部任务流并运行至自然收敛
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

也可以直接打开静态页面 [docs/viewer/](docs/viewer/) 并导入本地 `runs/<RunID>/trace/merged.json` 离线查看；事件格式与前端说明见 [trace_viewer/README.md](trace_viewer/README.md) 与 [trace_viewer/docs/EVENTS.md](trace_viewer/docs/EVENTS.md)。
