# Context-server

Context-server 是基于 Raft 的多 Agent 协作实验环境。每个 Run 从场景模板启动，由 maslab 调度 Agent，dsh 执行任务，Raft 保存共享讨论。

## 实现流程

```mermaid
%%{init: {"theme": "neutral", "flowchart": {"curve": "linear"}}}%%
flowchart LR
    UI["终端"] -->|创建 · 领取 · 查看| C["maslab 控制器"]
    C <-->|频道 · Thread · 消息| R["Raft 服务"]
    C <-->|任务 · 进度 · 待发送结果| S["Run 状态"]
    C <-->|上下文 · 结果 · 任务工具| A["dsh Agent"]
    A <-->|按成员权限读写| F["共享业务文件"]
    A <-->|创建或续接| H["私有 Session"]
```

控制器选择执行者、组装上下文并保存结果。Harness 负责调用 dsh，模型循环和通用工具都在 dsh 中执行。

## 核心术语与关系

| 术语 | 含义 |
| --- | --- |
| World / 世界 | 场景所模拟的业务环境 |
| Scenario / 场景 | 世界的可执行模板，包含配置和初始文件 |
| Run | 一次独立实验，绑定一个 server，并保存本地文件、状态和私有会话 |
| server | Raft 中该 Run 独占的逻辑空间，容纳 Agent、Channel、Thread 和消息；多个 server 共用服务和数据库 |
| Agent | 有身份、角色和私有会话的执行者；角色描述职责，成员关系决定共享权限 |
| Channel | 共享讨论、文件和任务公告栏的协作空间 |
| Group | 与 Agent 组身份绑定的特殊 Channel，能力与普通 Channel 相同 |
| Task | 属于一个 Channel、有状态和负责人的工作项 |
| Thread | Raft 的讨论子频道，沿用父 Channel 的权限和文件 |
| Session | 一个 Agent 在一个讨论目标（Channel 或 Thread）下的私有执行会话 |
| Context / 上下文 | 本轮提供给 Agent 的角色、任务、消息、协作者及目录信息 |
| Report | 从本地状态和事件生成的运行快照，不是业务评分 |

```mermaid
%%{init: {"theme": "neutral", "flowchart": {"curve": "basis"}}}%%
flowchart TB
    R["Run"] --> P["public/<br/>全体 Agent 共享"]
    R["Run"] --> G["Group Channel<br/>成员随 Agent 身份绑定"]
    R["Run"] --> C["普通 Channel<br/>独立加入或退出"]
    G --> GF["共享文件<br/>groups/G1/"]
    G --> GK["Task"]
    GK --> GT["Thread"]
    GT --> GS["各 Agent 的私有 Session"]
    C --> CF["共享文件<br/>channels/C1/"]
    C --> CK["Task"]
    CK --> CT["Thread"]
    CT --> CS["各 Agent 的私有 Session"]
```

Group 成员随组身份变动，普通 Channel 单独管理成员。每个 Task 的根消息保存任务说明，并关联一个 Thread。普通 Thread 也可以单独创建。同一频道的多个 Thread 共用父频道文件，每位 Agent 在各个讨论中分别保存 Session。

## 世界的数据与工具

实验者配置岗位的持续职责和信息来源，再注入世界文件与业务工具。Emulator 提供身份、访问权限、协作和运行记录。

| 数据 | 内容与位置 |
| --- | --- |
| 场景配置 | 模板定义岗位、组织和初始任务，字段见[场景与源码](#场景与源码)。 |
| 世界文件 | `public/` 对全员开放读写，`groups/` 和 `channels/` 分别对组成员和频道成员开放读写。`sources/<Agent 名>/` 向本人投放只读材料。 |
| 系统记录 | 本地 `state.json` 保存运行状态，`events.jsonl` 保存事件，Raft 保存共享消息与 Thread。 |
| 私有会话 | dsh 将对话与执行历史存入 Run 内的 `agents/<Agent ID>/sessions/<讨论 ID>/`，供该 Agent 续接。 |

| 工具 | 用途 |
| --- | --- |
| 通用执行工具 | dsh 在操作系统权限范围内读写文件、执行命令；默认通过私有 `cordis.patch.yml` 禁用外网与内置多 Agent 插件，并注入私有 `TMPDIR`。 |
| 协作工具 | Agent 通过已安装的 `/usr/local/libexec/maslab/tools.py`（源码 `maslab/runtime/tools.py`）读写消息与操作任务，支持 `--message-file` / `--instruction-file`（含 `-` 读 stdin）及 `--assignee @handle`。控制器按进程 UID 验证身份。 |
| 世界专用工具 | 平台内置通用的受控可写世界网关（`maslab/app/world_tools.py`），复用 `tools.sock` + `tools.py world <op>` 与进程 UID 鉴权；可写 SQLite 独占于 `runs/<Run>/world/`（`0700`），由场景 `world/handler.py` 强制执行动作级 RBAC、乐观锁、Schema/引用不变量与实时审计流，全部调用自动写入 `events.jsonl` 与轨迹。 |

## 使用方法

需要 Python 3.12、支持 headless 模式的 dsh、`zstd`，以及配置隔离账号所需的 sudo 权限。项目应放在当前用户的 home 目录内，Windows 用户使用 WSL 的 Linux 文件系统。

按独立仓库 `raft-source` 的版本要求准备 Node.js、pnpm 和 Docker（或在无 Docker 容器中独立启动 Postgres/Redis/RustFS），然后在 **Raft 仓库根目录**启动服务。

```bash
pnpm install
./raftdev start maslab
./raftdev ports maslab
```

控制器默认从 `~/code/raft-source/.dev-env-maslab.json` 读取 `accounts.owner.email` 和 `accounts.owner.password`，连接 `http://localhost:13055`。该文件含凭据，请保存在本机。部署目录或端口不同时，调整 `maslab/app/controller.py` 的 `ENV_PATH`、`BASE` 和 `local_server_generation` 的端口。

Linux/WSL 与 macOS 的 `lsof`、`/opt/deepseek-harness`、`zstd` 路径及 GECOS 格式已内置适配。确认 Raft 就绪且 `dsh --version` 可用后，在**本项目根目录**运行以下命令（以真实采样场景 `openlibrary_sampled` 为例，更多场景见[场景目录说明](scenarios/README.md)）：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m maslab run OLSampledRun --scenario openlibrary_sampled --init-only
python -m maslab chat --run OLSampledRun
```

如需无交互定时跑满指定时长（例如 9 分钟）并自动收尾，可在绑定或复用凭据后使用：

```bash
python -m maslab run OLSampledRun2 --scenario openlibrary_sampled --key-from OLSampledRun/LIT --non-interactive --duration 540
# 或对已初始化的 Run：
python -m maslab chat --run OLSampledRun2 --non-interactive --duration 540
```

首次启动按提示配置权限。进入聊天后用 `agents` 查看成员，用 `key <agent>` 为每位 Agent 隐藏输入模型 key。自动调度默认开启。创建其他 Run 时，可用 `--key-from <Run>/<Agent>` 复用已绑定的本机凭据。Raft 服务重启后可能需要重新绑定。

全部可用场景（含 Open Library 采样场景、双资源通用模板与仓储系列）的说明、补库与评测方式见[场景目录](scenarios/README.md)；平台抽象演进观察见[抽象观察记录](docs/abstraction-observations.md)。

### 实验生命周期

- **创建**时用新的 Run ID。每个 Run 在现有 Raft 服务上创建一个 server，只初始化场景对象及 Raft 必需的 `all` 频道。部署时应关闭自动引导 Agent 和频道，并跳过开发环境的 seed 脚本。
- **恢复**时重复执行 `chat --run`。控制器按 `state.json` 的 `server_id` 找回原 server，沿用已有文件和 Session。完成初始化的 Run 可脱离原模板恢复。创建响应丢失时按已保存的唯一 slug 找回 server，绑定冲突、server 丢失或正在删除时停止启动。
- **绑定旧 Run** 可用 `python -m maslab bind ExistingRun --server <server-id>`。原 server 必须由该 Run 独占，Agent 和频道对应一致。
- **删除**前在聊天中输入 `quit`，再运行 `python -m maslab delete TradeRun --yes`。此操作会撤销 Agent，删除 server，清理本地数据、凭据绑定和隔离账户，不会自动备份。活动控制器或其他 Run 仍引用该 server 时会拒绝删除。中断后可重试同一命令。Raft API 执行逻辑删除，本机 Docker 适配还会清理数据库记录。

### 常用命令

下表命令输入在聊天提示符中；`<...>` 替换为实际名称或 ID，含空格的标题与说明使用引号。

| 用途 | 命令 |
| --- | --- |
| 查看组织与成员 | `channels` · `groups` · `agents` · `who` |
| 创建身份频道 / Agent | `group <组名>` · `agent <名字> dsh` |
| 绑定或更新模型 key | `key <agent>` |
| 加入 / 退出组身份 | `join <agent> <group>` · `leave <agent> <group>` |
| 创建普通频道 / 限定组成员的频道 | `create <频道>` · `create <频道> <group>` |
| 加入 / 移出频道 | `allow <agent> [agent...]` · `deny <agent> [agent...]` |
| 切换讨论目标 | `use <频道名、频道 ID 或 Thread ID>` |
| 消息与讨论 | `send <文本>` · `log` · `threads` · `thread <说明>` |
| 公告栏 / 创建任务 | `tasks` · `task create "标题" "详细说明"` |
| 领取 / 释放 / 完成 | `task claim <Task-ID> <agent>` · `task release <Task-ID> <agent>` · `task complete <Task-ID> <agent>` |
| 恢复中断的任务创建 | `task retry <创建请求 ID>` |
| 自动 / 手动调度 | `auto on` · `auto off` · `run` |
| 定时外部事件 | `events`（查看活跃时钟与已触发/待触发事件） |
| 发送已保存结果 | `flush <agent> <target-id>` |
| 文件与资源 | `env` · `doc <名字>` · `resource <名字> <数量>` |
| 帮助 / 退出 | `help` · `quit` |

`send/log` 使用当前讨论目标。`who/tasks/threads/allow/deny/doc/resource` 使用父频道。在 Group Channel 中，`allow/deny` 同时调整组成员身份。`resource` 写入该共享目录的 `resources.sqlite`。

## 一次协作如何运行

1. **发布与领取。** 新建或释放的 Task 进入 `open`，频道成员根据职责用 `list/claim` 查看并领取。同一公告变化处理后不会重复触发。领取是原子的，也可在委托时直接指定有权限的成员。任务进入 `claimed` 后唤醒负责人的 Thread。
2. **执行与讨论。** 首轮上下文包含职责、任务根消息、历史、协作者 handle、授权目录和工具说明。dsh 按需读取材料，续接时补充新消息，Session 失效时重建。频道消息可触发成员，任务 Thread 的新消息可唤醒负责人、关注者或被提及者。系统消息和自己的消息不会单独触发。不同 Agent 可并行，同一 Agent 串行。
3. **保存与发布。** 控制器先保存 Session ID、处理位置和待发送结果（`pending`），成功写入 Raft 后更新消息位置（`seen`）。发布失败时优先重发已保存的结果。公开回复可使用 `raft-send` 代码块，普通文本也兼容发布，`NO_REPLY` 表示静默。
4. **交付与完成。** 只有负责人能 `release` 回 `open` 或 `complete` 到 `done`。完成后保留负责人并停止常规调度，待发送结果仍可重试。委托任务向 `reply-to`（默认任务频道）发送一次回执并唤醒委托人。业务文件保留在原授权目录。

本地 Task 保存 `id`、`channel_id`、`thread_id`、`title`、`status`、`assignee_agent_id`。控制器把同一条根消息关联到 Raft 原生看板任务，按本地状态和负责人同步 `todo / in_progress / done`。创建操作记录 `native_task_id`。委托人及回执位置也保存在操作日志中。同步或回执失败时重试，回执重发前再次核对权限，恢复 Run 时核对已有任务。

Agent 可以在有权限的频道或任务讨论中读取消息、联系同事，也可以创建后续任务并指定负责人。交付文件后，需要发消息通知接手人。

### 使用边界

- `use` 只切换终端目标。`auto off` 停止后续自动执行，`run` 手动检查待处理工作，`quit` 停止控制器和正在执行的 Agent。每个 Run 只允许一个控制器。
- 领取、关注和 @ 均沿用原有访问权限。撤权前应停止对应的 Agent 和工具进程。
- Raft 暂缓发送（`held`）时用 `log` 查看原因，`flush` 可发送已保存的结果。工具已执行但结果尚未保存时若发生崩溃，仍可能需要人工核对。
- 默认消息上下文预算为 10 万字节。超长未读消息会报错并保留游标，需缩短后继续。

## 场景与源码

仓库外部保持平台代码纯净，所有场景数据、采样/补库脚本、评测器、报告文档与场景专属单测统一收拢在 `scenarios/` 下。`scenarios/<name>/` 可使用声明式的 `scenario.json`（`config` 字段），或可信的本地 Python 模板 `scenario.py`（`SCENARIO` 字典）；`scenario.json` 校验保持灵活，允许在场景目录内直接存放 `scripts/`、`eval/`、`reports/`、`tests/` 等附属目录（初始化时仅拷贝 `public/`、`groups/`、`channels/`、`sources/` 并暂存 `events/` 载荷）。

| 配置项 | 字段与用途 |
| --- | --- |
| `briefing` | 可选，全员共用的背景说明 |
| `groups` | 组名列表，每组对应一个身份频道 |
| `agents` | `name`、`role`、`groups`。`role` 描述持续职责，同频道成员可在名册中查看 |
| `channels` | `name`、`members`，可选 `group` 限定成员来源 |
| `tasks` | `channel`、`title`、`instruction`。初始任务的 `channel` 可直接引用组名 |
| `events` | 可选，声明式定时外部事件（`at_seconds`、`action`、`channel`、`files`、`world_calls`），按活跃实验时钟自动投放文件、写入世界数据库并触发通知/工单 |
| `world` | 可选，声明式受控可写世界配置（`handler`、`db`、`description`）；初始化时暂存至 `runs/<Run>/world/`（`0700`），由控制器统一通过 `tools.py world` 暴露 |

组、频道和个人材料在模板中按名称归档，初始化时映射到 Run 内的稳定 ID。例如，`sources/B/inbox/order.txt` 会复制到 `runs/<Run>/sources/<B 的 ID>/inbox/order.txt`，B 可在不同讨论中读取。初始化会校验名称与引用，原子复制文件时保留已有内容。中途恢复初始化时会核对场景指纹，防止混用不同版本。私有信息源在 Linux 上使用文件 ACL（`setfacl`），同时 Run/仓库父目录设为 `0711`、敏感目录设为 `0700`，并在初始化时用实际 Agent 身份检查模板原件及敏感目录是否可被越权读取。

| 阅读目标 | 实现位置 |
| --- | --- |
| 命令入口、调度与回写 | `maslab/__main__.py`、`maslab/app/controller.py` |
| 任务状态、原子保存、Run 与 server 的绑定 | `maslab/app/` 下的 `tasks.py`、`registry.py`、`lifecycle.py` |
| 场景、定时事件、世界网关、上下文策略与报告 | `maslab/app/` 下的 `scenario.py`、`scenario_package.py`、`scheduled_events.py`、`world_tools.py`、`policy.py`、`trace.py`、`report.py` |
| 轨迹导出与可观测性 | `maslab/app/observability.py`、`maslab/analysis/export.py`、`trace_viewer/`、`tools/build_public_viewer.py` |
| dsh 调用、Agent 协作接口、目录与系统账号 | `maslab/runtime/` 下的 `harness.py`、`tools.py`、`environment.py`、`env_admin.py` |
| Raft 客户端 | `maslab/raft/client.py` |
| 场景集合与专属脚本/单测 | `scenarios/`（索引见 [scenarios/README.md](scenarios/README.md)） |
| 本地数据 | `state/` 保存配置、凭据与账号映射，`runs/<id>/` 保存实验数据。两者默认不提交，当前运行时在本机执行 |

## 报告与轨迹

在已激活虚拟环境的终端中指定 Run ID。`report` 生成运行快照，`trace` 导出轨迹，`view` 启动本机查看器（Linux 隔离账户下导出原生 dsh 记录可加 `--sudo-read`）。

```bash
python -m maslab report OLSampledRun
python -m maslab trace OLSampledRun
python -m maslab view OLSampledRun
```

默认地址为 `http://localhost:8771`。同时查看其他 Run 时用 `--port 8772` 指定空闲端口，终端会打印实际地址。端口占用时报错。页面可按 Agent、频道和任务筛选，刷新可读取最新轨迹。`Ctrl+C` 只关闭查看器。静态版 `docs/viewer/` 可导入本地 `merged.json`。

<details>
<summary>报告与日志的恢复边界</summary>

报告基于采集到的状态和事件，两者可能来自不同时间点。旧日志、损坏或缺失的记录会标注统计限制。`done` 表示负责人已完成任务，业务结果需另行核验。`report.md` 单独统计 `已暂缓结果（send_held）` 与 `主动停机中断轮次`（`HarnessStopped` 去重），不与常规故障混计。控制器在独占锁下保存并修复未完成的尾段，遇到中段或 Run 状态损坏时停止恢复。

</details>

## 测试

`tests/` 目录仅保留平台核心离线测试（共 9 个模块），无需 Raft、模型 key 或 sudo：

```bash
python3 -m unittest discover -s tests -v
python3 trace_viewer/check.py
```

各场景的专属测试随场景存放在 `scenarios/<场景>/tests/` 下，可按需单独运行（例如 `python3 -m unittest discover -s scenarios/openlibrary_sampled/tests -v`）。
