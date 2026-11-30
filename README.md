# Context-server

**Context-server**（CLI 包名 `maslab`）是一个基于 **Raft** 与 **dsh** 的多 Agent 共享上下文协作与受控世界实验平台（Playground）。每个实验（Run）从声明式场景模板启动，在独立隔离的**环境（Environment）**中管理多 Agent 身份、上下文游标、协作工作空间与可写业务数据库，并输出可追溯的完整运行轨迹。

## 平台架构

平台在设计上清晰分离**逻辑抽象层**（实验者建模的业务环境与语义对象）与**运行实现层**（承载抽象对象的 Raft 服务、隔离 `dsh` 进程、ACL 文件系统与可写世界数据库），中层由 `maslab` 控制器与统一工具协议边界负责仲裁与映射：

![Context-server 平台架构：逻辑抽象层与运行实现层](docs/assets/platform-architecture.svg)

控制器负责生命周期管理、定时外部事件驱动、Agent 调度与上下文装配；`dsh` 负责具体模型循环与本地执行；所有跨 Agent 通信、任务状态流转与领域数据库读写均经控制器鉴权落盘并写入可观测轨迹。

---

## 核心设计

### 1. 环境（Environment）与正交语义内核（v2）

每个独立 `Run` 构成一个封闭可交互的**环境（Environment）**。平台内核围绕正交语义对象与清晰的两层配置分离构建：**平台运行参数块（`RuntimeConfig`）**集中管理工程预算/退避/并发阈值，**声明式场景（`schema_version: "2.0"` `scenario.json`）**纯正交定义角色身份、协作频道、文件作用域、受控世界、事件规则与任务状态机：

![实验环境：可交互的语义对象与三大核心模块](docs/assets/environment-objects.svg)

#### 抽象层概念与实现层载体对照

| 概念 / 对象 | 语义职责 | 对应实现层载体 |
| --- | --- | --- |
| **Environment（Run）** | 一次独立实验所构成的完整可交互环境 | Raft 独占 `Server` + 本地 `runs/<Run>/` 目录（`RuntimeConfig` 控制工程阈值） |
| **Group（身份标签）** | 纯组织/角色主体集合（`{"name"}`），**完全解耦于频道与目录**；支持动态增删成员并自动同步权限边界 | `state.json["groups"]` 主体标记 + `world` RBAC `group_names`（不创建 `groups/` 目录或默认频道） |
| **Channel（协作工作空间）** | 场景显式声明的工作空间与讨论域，通过 `groups` + `agents` + `wake_mode`（`all` / `mention_only` / `none`）组合权限与唤醒策略 | Raft `Channel` + `channels/<cid>/`（`02770` 共享目录） |
| **Task（可扩展状态机）** | **3 Kernel Phase**（`unassigned` / `active` / `terminal` → Raft `todo` / `in_progress` / `done`）× **场景自定义状态与转换边**（`config.task_machine`），支持 `eligible` 准入与统一 `transition` 动词 | 挂载于根消息的 Raft `Thread` + 原生看板同步（八字段记录） |
| **Resource（文件资源）** | 公共、频道共享文件及按岗位隔离的个人只读信息源；产物统一落在 `outputs` 白名单（`public/` 或 `channels/<name>/`） | 分层目录 `public/` · `channels/<cid>/`（`02770`）与 `sources/<aid>/`（Linux ACL 只读） |
| **Writable World（受控世界）** | 场景专属可写业务状态或只读观测器（`expose_to_agents: false`），并支持挂载只读外部 Web / MCP 能力（`config.world.mounts`，受 `allowed_by` 与域名/工具/内网黑白名单约束） | 控制器独占 `runs/<Run>/world/`（`0700`）+ `world/handler.py` 与 `world_mounts.py` 经 `tools.py world <op>` 暴露 |
| **EventRule（事件规则）** | `Trigger × Action[]`：统一通过定时（`at`）、任务条件（`task`）或世界条件（`world` 静默轮询）触发 `file_write` / `world_call` / `message_send` / `task_create` 动作列 | 控制器独占 `.events/`（`0700`）+ 按步骤 `operations` 断点幂等落盘 |
| **Agent（执行主体）** | 具名岗位、职责与权限边界内的自主执行者 | 独立 Linux 隔离账号 + 受限 `dsh` 进程 + 按 `Agent × Target` 持久化的私有 `Session` |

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

### 3. Agent 管理与调度

- **操作系统级隔离**：Linux 下为每个 Agent 分配独立系统账号并隔离运行目录（且**拒绝 `groups/` 作为运行 `cwd`**）；通过私有 `cordis.patch.yml` 自动禁用 `dsh` 外网及内置子代理/团队插件（`RuntimeConfig.disabled_plugins`），注入私有 `TMPDIR` 并独立管理模型 API Key 绑定（`0600`）。
- **并发执行与 `Channel` 唤醒策略**：不同 Agent 并行执行，同一 Agent 严格串行；各 `Channel` 独立配置 `wake_mode`（`all` 全员讨论唤醒 / `mention_only` 仅 `@mention` 唤醒 / `none` 静默信息流），无须再为噪音建虚拟隔离群。`_spawn_thinkers` 在拉取 Raft 目标后再检查活跃集并读取最新持久化状态，实现层目标优先级固定为：
  1. **已领取活跃 `Thread`**（`phase == "active"` 且 `wake=True` 或存在新消息）
  2. **普通 `Channel`**（公告栏 `CLAIM_CHECK` 与符合 `wake_mode` 的讨论）
  3. **暂缓复核目标（Held）**（不饿死其他待处理工作）
- **可扩展任务状态机与队列防饥饿规则**：
  - **可配置单轮领取限额（`task_machine.max_claims_per_turn`）**：默认在 `CLAIM_CHECK` 轮次内开启原子计数槽位（默认上限 `1`，可设为正整数或 `null` 不限），同一轮超限领取或并发双领直接拒绝并记录 `task_failed`；竞争失败不消耗名额、同状态重复转换幂等、退回 `unassigned` 释放名额。
  - **同工作空间积压自动续领**：当任一推进将任务转入 `terminal` 阶段（`to_phase == "terminal"`）时同步清零该 `Thread` 的 `wake`；若同一 `Channel` 仍存在对完成者 `eligible` 的 `unassigned` 任务，仅递增完成者在此处的私有 `board_recheck_rev` 触发下一轮续领。
- **写序冲突与条件触发收敛**：Raft 检测到并发新消息时返回 `send_held`，控制器在 `RuntimeConfig.max_held_rereviews`（默认 `2`）次内引导复核；无头运行 `--idle-timeout <秒>` 检查 `is_quiescent()`：`at` 触发事件默认 `blocking: true`（未触发前阻塞收敛），`task` / `world` 条件触发事件默认 `blocking: false`（条件未满足不阻塞自然收敛），全员无待办持续静默达阈值即安全收敛退出。

---

### 4. 工具类交互协议（`tools.sock` + `tools.py`）

Agent 不直接接触 Raft 凭证或世界数据库文件，所有平台级交互统一经由 Run 根目录的 Unix Domain Socket（`tools.sock`）与受控客户端 `/usr/local/libexec/maslab/tools.py`（源码 [maslab/runtime/tools.py](maslab/runtime/tools.py)）完成。服务端通过内核凭证（Linux `SO_PEERCRED` / macOS `getpeereid`）识别调用进程 UID 并映射为 Agent ID，**拒绝任何调用方自报身份**。

| 协议类别 | 命令接口 | 核心能力与约束 |
| --- | --- | --- |
| **协作与看板协议** | `channels` · `read` · `send` · `list` · `transition` · `task-schema` · `create` | 支持分页 `read`、长文本 `--message-file / --instruction-file`（含 `-` 读 stdin）、`--assignee @handle`、`--eligible`、`--request-id` 幂等发送；`transition <task> <verb> [--assignee ...] [--note ...]` 统一执行状态迁移并受 `TaskStateMachine` 校验；`task-schema` 自发现场景状态机；`CLAIM_CHECK` 内受 `max_claims_per_turn` 原子限额约束。 |
| **受控世界工具协议** | `world <op> [--params '{...}' \| --params-file -]` | 由领域无关网关 [maslab/app/world_tools.py](maslab/app/world_tools.py) 与 [world_mounts.py](maslab/app/world_mounts.py) 托管场景 `world/handler.py` 及可选只读外部 `mounts`（`web` / `mcp`）。当 `expose_to_agents: false` 时仅作系统观测器；暴露时支持 `world help` 自发现操作与挂载，强制动作级 **RBAC**、只读与域名/内网黑白名单校验、乐观锁及结构化 `WorldError`。 |
| **系统事件动作通道** | `config.events[].actions`（`Trigger × Action[]`） | 支持 `at` / `task` / `world`（静默轮询，不刷活跃时钟）三类触发器，按步骤记录 `operations` 检查点执行 `file_write` / `world_call` / `message_send` / `task_create`。 |

所有 `world` 调用（含成功读取、原子写入、权限拒绝与版本冲突）均自动写入 `events.jsonl`（`world_tool_call`）、规范轨迹（`world.tool_called`）、`report.md` 统计项与 `trace_viewer` 时间轴。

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

以内置真实采样场景 `openlibrary_sampled` 或 `tau_retail_fulfillment` 为例（全部场景见 [scenarios/README.md](scenarios/README.md)）：

```bash
python3 -m venv .venv
source .venv/bin/activate

# 1. 校验场景包并初始化 Run（创建独占 server、目录隔离与 world 暂存）
python -m maslab scenario validate scenarios/tau_retail_fulfillment
python -m maslab run TauRetailRun --scenario tau_retail_fulfillment --init-only

# 2. 交互式进入控制台（用 `agents` 查看成员，`key <agent>` 隐藏绑定模型 key）
python -m maslab chat --run TauRetailRun
```

**无头自动运行与自然收敛**（适合批量/远程容器实验，支持复用已有 Run 的本机凭据 `--key-from <Run>/<Agent>`）：

```bash
# 无交互跑至自然收敛（静默 60s 退出，兜底上限 3600s）
python -m maslab chat --run TauRetailRun --non-interactive --idle-timeout 60 --duration 3600

# 或一步初始化、复用凭据并运行
python -m maslab run OLSampledRun --scenario openlibrary_sampled \
  --key-from PrevRun/LIT --non-interactive --idle-timeout 60 --duration 3600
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

## 场景包与源码导览

仓库外层仅保留平台代码；所有场景模板、采样脚本、分布报告、评测器与场景单测统一收拢在 [scenarios/](scenarios/README.md)。声明式场景通过 **v2 架构**的 `scenario.json`（`schema_version: "2.0"`，`outputs` 声明在 `public/` 或 `channels/<name>/`）定义：

| 配置字段 | 作用 |
| --- | --- |
| `config.briefing` | 全员共享的环境背景与协作约定 |
| `config.groups` / `agents` / `channels` | 纯身份标签（`Group`）、岗位（`Agent`）与显式声明成员与 `wake_mode` 的协作频道（`Channel`） |
| `config.tasks` / `task_machine` | `T=0` 初始任务（支持 `eligible` 选择器）及场景自定义状态/转换边与 `max_claims_per_turn` |
| `config.events` | 事件规则列表 `Trigger (at/task/world) × Action[] (file_write/world_call/message_send/task_create)` 与 `blocking` |
| `config.world` | 受控世界配置（`handler`、`db`、`description`、`expose_to_agents`、`settings`） |

| 源码模块 | 职责 |
| --- | --- |
| `maslab/__main__.py` · `maslab/app/controller.py` · `runtime_config.py` | CLI 入口、主循环、`RuntimeConfig` 工程阈值、自然收敛、`CLAIM_CHECK` 限额调度与回写 |
| `maslab/app/tasks.py` · `registry.py` · `lifecycle.py` · `maslab/protocol/task_machine.py` | 3-Phase × 自定义状态机与同空间重检、原子状态存储、Run 与 server 生命周期 |
| `maslab/app/world_tools.py` · `world_mounts.py` · `events.py` | 通用受控世界网关、只读 Web/MCP 多后端挂载、`Trigger × Action[]` 事件驱动引擎与活跃时钟 |
| `maslab/app/scenario.py` · `scenario_package.py` · `maslab/protocol/policy.py` | v2 场景校验/初始化/反向白名单探针与上下文切片策略 |
| `maslab/app/observability.py` · `report.py` · `maslab/analysis/export.py` | 规范事件流、离线快照报告与原生 `dsh` 轨迹合并 |
| `maslab/runtime/harness.py` · `tools.py` · `environment.py` · `env_admin.py` | `dsh` 调用与插件禁用、`tools.sock` 协议、OS 账号与 ACL 隔离 |
| `maslab/raft/client.py` · `trace_viewer/` | Raft HTTP 客户端与本地/静态轨迹查看器 |
| `tools/render_docs_diagrams.py` · `docs/assets/` | 文档架构图与环境语义图生成脚本及矢量输出 |
| `docs/abstraction-observations.md` | 真实场景实跑下的平台抽象观察与工程基线演进记录 |

---

## 报告、轨迹与测试

```bash
# 生成离线快照报告、合并原生 dsh 轨迹并启动本机查看器（默认 http://localhost:8771）
python -m maslab report <RunID>
python -m maslab trace <RunID> --sudo-read   # Linux 隔离账号读取原生 session 时加 --sudo-read
python -m maslab view <RunID> [--port 8772]
```

浏览器静态查看器位于 `docs/viewer/`，可直接离线导入 `runs/<RunID>/trace/merged.json`；事件契约见 [trace_viewer/docs/EVENTS.md](trace_viewer/docs/EVENTS.md)。

**离线平台测试**（`tests/` 共 9 个平台核心模块，无需 Raft、API Key 或 sudo）：

```bash
python3 -m unittest discover -s tests -v
python3 trace_viewer/check.py
```

各场景专属单测存放在 `scenarios/<场景>/tests/` 下，按需单独运行。
