# Context-server

**Context-server**（CLI 包名 `maslab`）是一个基于 **Raft** 与 **dsh** 的多 Agent 共享上下文协作与受控世界实验平台（Playground）。每个实验（Run）从声明式场景模板启动，在独立隔离环境中管理多 Agent 身份、上下文游标、共享协作空间与可写业务数据库，并输出可追溯的完整运行轨迹。

## 平台架构

```mermaid
%%{init: {"theme": "neutral", "flowchart": {"curve": "linear"}}}%%
flowchart LR
    OP["终端 / 无头运行<br/>--idle-timeout · --duration"] -->|创建 · 调度 · 观察| CTL["maslab 控制器"]
    CTL <-->|频道 · Thread · 消息 · 看板| RAFT["Raft 服务<br/>(Run 独占 Server)"]
    CTL <-->|状态 · 游标 · 事件| STATE["Run 本地状态<br/>state.json · events.jsonl"]
    CTL <-->|定时事件 · 原子写入| WORLD["受控世界网关<br/>world_tools.py → world/*.sqlite"]
    SOCK["tools.sock<br/>SO_PEERCRED UID 鉴权"] <-->|协作协议 + world op| CTL
    AGENT["隔离 dsh Agent<br/>独立系统账号 · 禁用外网"] <-->|tools.py| SOCK
    AGENT <-->|按成员/组 ACL 读写| FS["分层目录<br/>public · groups · channels · sources"]
    AGENT <-->|续接 / 重建| SESS["私有 Session<br/>agents/<id>/sessions/"]
```

控制器负责生命周期管理、定时外部事件驱动、Agent 调度与上下文装配；`dsh` 负责具体模型循环与本地执行；所有跨 Agent 通信、任务状态流转与领域数据库读写均经控制器鉴权落盘并写入可观测轨迹。

---

## 核心设计

### 1. 可交互的语义对象

| 对象 | 语义与权限边界 |
| --- | --- |
| **Run** | 一次独立实验，绑定 Raft 中独占的 `server`，保存本地状态（`state.json`）、审计流（`events.jsonl`）、共享目录、可写世界与私有会话。 |
| **Group** | 与 Agent 组身份绑定的身份频道（`groups/<gid>/`），成员随 `join/leave` 自动同步，具备与普通 Channel 相同的讨论与看板能力。 |
| **Channel** | 共享讨论区、任务公告栏与共享文件区（`channels/<cid>/`），支持独立成员准入或限定归属某个 Group。 |
| **Task** | 归属于 Channel 的极简六字段工作项（`id / channel_id / thread_id / title / status / assignee_agent_id`），状态机为 `open → claimed → done`，与 Raft 原生看板双向同步；委托任务完成后向 `reply_to` 发送一次完成回执并唤醒委托人。 |
| **Thread** | 挂载在 Task 根消息（或普通消息）下的子讨论频道，沿用父 Channel 的成员权限与共享文件目录，隔离单任务执行上下文。 |
| **Session** | 单个 Agent 在单个讨论目标（Channel 或 Thread）下的私有 `dsh` 会话，跨目标隔离、同目标续接。 |
| **Scheduled Event** | 场景 `config.events` 声明的外部定时事件，按活跃实验时钟触发，可原子投放文件（`copy/append`）、调用系统级 `world_calls` 写库，并向频道发布 `task_create` 或 `send`。 |
| **Writable World** | 场景 `config.world` 声明的受控可写领域状态（如 SQLite 单一真相源），运行期暂存于 `runs/<Run>/world/`（`0700` 控制器独占），禁止 Agent 直接碰触底层库文件。 |

```mermaid
%%{init: {"theme": "neutral", "flowchart": {"curve": "basis"}}}%%
flowchart TB
    R["Run（独占 Raft Server）"] --> P["public/<br/>全体读写"]
    R --> W["world/ (0700)<br/>受控可写世界 · 经 world 工具访问"]
    R --> E[".scheduled_events/ (0700)<br/>定时事件载荷 · 按时钟投放"]
    R --> G["Group Channel<br/>groups/<gid>/"]
    R --> C["普通 Channel<br/>channels/<cid>/"]
    R --> SRC["sources/<aid>/<br/>个人只读信息源"]
    G --> GK["Task"] --> GT["Thread"] --> GS["Agent 私有 Session"]
    C --> CK["Task"] --> CT["Thread"] --> CS["Agent 私有 Session"]
```

---

### 2. 上下文管理

- **权限即上下文边界**：Agent 仅能访问自身有权的 `public/`、所属 `groups/`、加入的 `channels/` 与本人只读 `sources/<Agent>/`；`world/`、`.scheduled_events/` 及场景模板中的 `scripts/`、`reports/`、`eval/`、`tests/` 均受目录权限（`0711` / `0700` / Linux ACL）与初始化探针隔离，杜绝越权读取或剧透。
- **精细化双游标与增量装配**：控制器按 `(Agent, Target)` 维护独立进度：
  - 消息游标 `seen`（调度已消费位置）与 `tool_seen`（`tools.py read` 显式读取位置互不覆盖）；
  - 看板游标 `board_seen`（全局公告版本）与完成者私有重检游标 `board_recheck_rev / board_recheck_seen`；
  - 唤醒标记 `wake` 与发送暂存箱 `pending`（含 `send_held` 草稿状态）。
- **首轮全量、续轮增量、失效重建**：新建 Session 注入角色定义、背景简报、协作名册、授权目录、工具说明、完整历史与 Thread 根消息；续接 Session 仅增量注入未读消息；若底层 `dsh` Session 失效，自动清空并全量重建。
- **预算与可归因性**：`ContextPolicy` 默认按 `100 KB` 预算切片消费未读批次，超长单条消息报错且保留游标不跳读；每次上下文装配记录正文与提交片段 SHA-256 及可见资源清单，供轨迹查看器精确绘制消息关联边。

---

### 3. Agent 管理与调度

- **操作系统级隔离**：Linux 下为每个 Agent 分配独立系统账号并隔离运行目录；通过私有 `cordis.patch.yml` 自动禁用 `dsh` 外网及内置子代理/团队插件（`tool-web`、`tool-subagent*`、`tool-agent-team`、`tool-workflow`），注入私有 `TMPDIR` 并独立管理模型 API Key 绑定（`0600`）。
- **并发执行与优先级调度**：不同 Agent 并行执行，同一 Agent 严格串行。`_spawn_thinkers` 在拉取 Raft 目标后再检查活跃集并读取最新持久化状态（避免竞态误唤醒），目标优先级固定为：
  1. **已领取的活跃 Thread**（`wake=True` 或存在新消息）
  2. **普通 Channel**（含看板 `CLAIM_CHECK` 与同事讨论）
  3. **暂缓复核目标（Held）**（不饿死其他待处理工作）
- **严格的看板领取与队列防饥饿规则**：
  - **单次 `CLAIM_CHECK` 最多领取 1 个任务（平台规则层强制约束）**：进入 `CLAIM_CHECK` 轮次时控制器为该 Agent 开启单槽位原子占位，同一轮内二次领取或并发并行领取不同任务均直接拒绝并记录 `task_failed`；竞争失败不消耗名额、同任务重复领取保持幂等、主动 `release` 后释放名额。
  - **同频道积压自动续领**：负责人调用 `complete` 时同步清零该 Thread 的 `wake`；若同频道仍存在 `open` 任务，仅递增该完成者在该频道的私有 `board_recheck_rev` 触发下一轮续领，既不造成多角色唤醒风暴，也在队列清空后自动静默不空转。
- **写序冲突与自然收敛**：Raft 检测到并发新消息时返回 `send_held`，控制器保留草稿并在有界次数内（`MAX_HELD_REREVIEWS = 2`）引导复核；无头运行支持 `--idle-timeout <秒>`，当全部定时事件触发完毕、无在途轮次/回执且所有 Agent 均无待办时（`is_quiescent()`）持续静默达阈值即安全收敛退出，配合 `--duration` 作为兜底上限。

---

### 4. 工具类交互协议（`tools.sock` + `tools.py`）

Agent 不直接接触 Raft 凭证或世界数据库文件，所有平台级交互统一经由 Run 根目录的 Unix Domain Socket（`tools.sock`）与受控客户端 `/usr/local/libexec/maslab/tools.py`（源码 [maslab/runtime/tools.py](maslab/runtime/tools.py)）完成。服务端通过内核凭证（Linux `SO_PEERCRED` / macOS `getpeereid`）识别调用进程 UID 并映射为 Agent ID，**拒绝任何调用方自报身份**。

| 协议类别 | 命令接口 | 核心能力与约束 |
| --- | --- | --- |
| **协作与看板协议** | `channels` · `read` · `send` · `list` · `claim` · `release` · `complete` · `create` | 支持分页 `read`、长文本 `--message-file / --instruction-file`（含 `-` 读 stdin）、`--assignee @handle`、`--request-id` 幂等发送；`send` 自动对齐游标并在 `send_held` 时返回可重试指引；`claim` 在 `CLAIM_CHECK` 轮内强制单次上限 1 个任务。 |
| **受控世界工具协议** | `world <op> [--params '{...}' \| --params-file -]` | 由领域无关网关 [maslab/app/world_tools.py](maslab/app/world_tools.py) 托管场景 `world/handler.py`（`create_handler` / `WorldHandler`）。支持 `world help` 自发现全部操作、表结构与权限矩阵；强制动作级 **RBAC**、乐观锁（`expected_rev`）、Schema/引用完整性不变量校验与结构化错误码（`WorldError`）。 |
| **系统事件写库通道** | 定时事件 `config.events[].world_calls` | 控制器以系统身份调用同一世界网关（支持 `payload_src` 暂存载荷），在指定实验时刻原子注入增量实体或外部变更流。 |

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

- **恢复**：重复执行 `python -m maslab chat --run <RunID>`，按 `state.json` 找回原 server，保留全部文件、世界库与私有 Session；已完成初始化的 Run 可脱离原模板恢复。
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
| 任务看板与人工操作 | `tasks` · `task create "标题" "说明"` · `task claim/release/complete <id> <agent>` · `task retry <req-id>` |
| 调度、定时事件与重发 | `auto on` · `auto off` · `run` · `events` · `flush <agent> <target-id>` |
| 目录、文档与退出 | `env` · `doc <名字>` · `resource <名字> <数量>` · `help` · `quit` |

</details>

---

## 场景包与源码导览

仓库外层仅保留平台代码；所有场景模板、采样脚本、分布报告、评测器与场景单测统一收拢在 [scenarios/](scenarios/README.md)。声明式场景通过 `scenario.json` 的 `config` 定义：

| 配置字段 | 作用 |
| --- | --- |
| `briefing` | 全员共享的背景与协作约定 |
| `groups` / `agents` / `channels` | 角色岗位、身份组与讨论频道拓扑 |
| `tasks` | `T=0` 初始工单（`channel` 可直接引用普通频道或组名） |
| `events` | 定时外部事件（`id / at_seconds / action / channel / files / world_calls`） |
| `world` | 受控可写世界配置（`handler / db / description / settings`） |

| 源码模块 | 职责 |
| --- | --- |
| `maslab/__main__.py` · `maslab/app/controller.py` | CLI 入口、主循环、自然收敛、`CLAIM_CHECK` 规则、调度与回写 |
| `maslab/app/tasks.py` · `registry.py` · `lifecycle.py` | 任务状态机与同频道重检、原子状态存储、Run 与 server 生命周期 |
| `maslab/app/world_tools.py` · `scheduled_events.py` | 通用可写世界网关、活跃实验时钟与声明式定时事件 |
| `maslab/app/scenario.py` · `scenario_package.py` · `policy.py` | 场景校验/初始化/隔离探针与上下文切片策略 |
| `maslab/app/observability.py` · `report.py` · `maslab/analysis/export.py` | 规范事件流、离线快照报告与原生 `dsh` 轨迹合并 |
| `maslab/runtime/harness.py` · `tools.py` · `environment.py` · `env_admin.py` | `dsh` 调用与插件禁用、`tools.sock` 协议、OS 账号与 ACL 隔离 |
| `maslab/raft/client.py` · `trace_viewer/` | Raft HTTP 客户端与本地/静态轨迹查看器 |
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
