# Context-server

基于 Raft 的多 Agent 协作实验环境。**Raft 保存共享讨论，maslab 管理运行与协作，dsh 执行工作。**
世界由配置和业务文件描述；每次实验是一个独立 Run。当前自带一个可测试的学校场景 `school`。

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

控制器选择执行者、准备上下文并保存结果；Harness 是调用 dsh 的适配层，模型循环和通用工具执行在 dsh 内部。Raft 服务端位于独立的 `raft-source` 仓库。

## 核心术语与关系

| 术语 | 含义 |
| --- | --- |
| World / 世界 | 模拟的业务环境，如学校；是设计概念 |
| Scenario / 场景 | 世界的可执行模板，包含配置和初始文件 |
| Run | 从场景启动的一次独立实验，拥有自己的状态、文件和会话 |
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
    R --> G["Group Channel<br/>成员随 Agent 身份绑定"]
    R --> C["普通 Channel<br/>独立加入或退出"]
    G --> GF["共享文件<br/>groups/G1/"]
    G --> GK["Task"]
    GK --> GT["Thread"]
    GT --> GS["各 Agent 的私有 Session"]
    C --> CF["共享文件<br/>channels/C1/"]
    C --> CK["Task"]
    CK --> CT["Thread"]
    CT --> CS["各 Agent 的私有 Session"]
```

Group 成员随组身份加入或退出，普通 Channel 独立管理成员；`public/` 是全 Run 的文件范围，不是公共频道。
每个 Task 对应一个 Thread，详细说明放在根消息；普通 Thread 可以没有 Task。Task、Thread 不另建共享目录。

例如 A1、A2 在 T1 各有私有 Session，共用父频道文件；A1 切换到同频道的 T2 时，文件范围不变，会话切换到 A1＋T2。

| Task 状态 | 含义 | 负责人 |
| --- | --- | --- |
| `open` | 待领取 | 无 |
| `claimed` | 已领取 | 唯一负责人 |
| `done` | 已完成 | 保留负责人 |

`claim`：open → claimed；`release`：claimed → open；`complete`：claimed → done。领取是原子的，只有负责人能释放或完成；回复“完成了”不会改变状态，其他 Agent 可协助。
Task 只有六个字段：`id`、`channel_id`、`thread_id`、`title`、`status`、`assignee_agent_id`。

## 世界的数据与工具

世界提供配置和文件，系统提供运行、权限、协作和记录。当前更换世界主要更换数据，通用执行工具保持不变。

| 数据 | 内容 | 存放与使用 |
| --- | --- | --- |
| 场景配置 | Agent、角色、Group、Channel、初始 Task | `scenarios/<name>/scenario.py` 中的 `SCENARIO`，初始化时读取 |
| 共享文件 | 规则、业务数据、协作产物 | 模板复制到 Run 的 `public/`、`groups/`、`channels/`，按成员权限读写 |
| 系统记录 | 任务状态、会话关联、处理进度、事件、共享讨论 | 本地 `state.json`、`events.jsonl`；消息和 Thread 存在 Raft |
| 私有会话 | 各 Agent 的对话与工具执行记录 | Run 内 `agents/<agent-id>/sessions/<target-id>/`，由 dsh 保存和续接 |

`public/` 供本 Run 全员读写，`groups/<id>/` 供组成员读写，`channels/<id>/` 供频道成员读写。Agent 修改运行副本；恢复 Run 不覆盖业务文件，私有会话不在 Agent 间共享。

| 工具类别 | 能力 | 当前实现 |
| --- | --- | --- |
| 通用执行工具 | 读写文件、执行命令 | dsh 执行，受 Linux 文件权限约束 |
| 协作操作 | 创建、领取、释放、完成任务，以及消息交流 | 任务工具连接 maslab 控制器；公开回复由控制器写入 Raft |
| 世界专用工具 | 特定业务操作、外部服务 | 当前未提供，按实际需要扩展 |

通用工具直接操作业务文件。`runtime/tools.py` 是 Agent 的任务操作接口，通过 Linux UID 验证调用者身份；Agent 不直接修改系统运行状态。

## 使用方法

需要 Python 3.12、支持 headless 模式的 dsh，以及配置 Agent 隔离账号所需的 sudo 权限。项目应放在当前用户的 home 目录内；Windows 使用 WSL 的 Linux 文件系统。

先按 `raft-source` 的版本要求安装 Node.js、pnpm 和 Docker，在 **Raft 仓库根目录**首次准备开发环境：

```bash
pnpm install
./raftdev start maslab
./raftdev ports maslab
```

Raft 会生成 `.dev-env-maslab.json`，本项目读取其中的 `accounts.owner.email`、`accounts.owner.password` 和 `server.id`；使用生成的本地配置，不提交凭证。当前默认配置路径为 `~/code/raft-source/.dev-env-maslab.json`，API 地址为 `http://localhost:13055`。目录或端口不同需同步调整 `maslab/app/controller.py` 中的 `ENV_PATH`、`BASE` 和 `local_server_generation` 的端口。

**当前是开发原型，尚未提供完整的跨平台启动适配。** Linux/WSL 需适配 `controller.py` 中写死的 `lsof` 路径，以及 `runtime/env_admin.py` 的 dsh 安装目录校验；macOS 需适配 `runtime/tools.py` 的 Linux `SO_PEERCRED` 鉴权。个人启动与兼容脚本不随仓库分发。

完成对应平台适配、确认 Raft 已就绪且 `dsh --version` 可运行后，在 **本项目根目录**的 Bash/Zsh 中执行：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m maslab run SchoolRun --scenario school --init-only
python -m maslab chat --run SchoolRun
```

以后激活虚拟环境后执行最后一条即可恢复；独立重测请换一个 Run ID。恢复不会重置文件或会话，首次运行按提示完成权限配置。

### 离线测试

在项目根目录激活虚拟环境后执行，不需要启动 Raft、提供模型 key 或使用 sudo：

```bash
PYTHONPATH=tests python -m unittest test_run test_scenario test_report
```

覆盖 Run 与任务协作、场景初始化、报告与日志恢复；本机专用测试不纳入公共仓库。

### 一次完整测试

进入聊天后，**逐条输入**下面的命令。每条 `agent` 命令都会提示隐藏输入模型 key，完成后再输入下一条；key 不写进命令。

```text
auto off
agent writer dsh
agent checker dsh
create demo
allow writer checker
who
env
task create "文件交接测试" "负责人在当前频道共享目录创建 handoff.txt，内容仅为 SCHOOL_DEMO_OK，然后 @同频道另一位 Agent 实际读取核对；核对者回复 VERIFIED。负责人收到确认后调用任务完成工具。"
tasks
```

从 `tasks` 输出复制实际 Task ID 和 Thread ID，再输入：

```text
task claim <Task-ID> writer
auto on
use <Thread-ID>
log
tasks
```

通过标准：`writer` 写出文件，`checker` 读取后回复 `VERIFIED`，任务从 `claimed` 变为 `done`。用 `env` 查看共享目录并核对 `handoff.txt`；仅回复“完成了”不代表任务状态已更新。

测试结束输入 `quit`，回到 **Bash/Zsh** 生成报告：

```bash
python -m maslab report SchoolRun
```

报告位于 `runs/SchoolRun/report.md`，记录任务、Session 关联和活动，不是业务评分。模板已创建 `alice`、`bob`、`teachers` 和数学名单任务；想测试学校业务时，重新进入聊天，先 `auto off`，用 `key alice`、`key bob` 绑定模型，再 `use teachers`、`tasks`、`auto on`。

同一 Run 只运行一个控制器；`quit` 保留实验数据。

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
| 发送已保存结果 | `flush <agent> <target-id>` |
| 文件与资源 | `env` · `doc <名字>` · `resource <名字> <数量>` |
| 帮助 / 退出 | `help` · `quit` |

`send/log` 作用于当前讨论目标；`who/tasks/threads/allow/deny/doc/resource` 作用于父 Channel。Group Channel 的 `allow/deny` 等同于加入/退出组身份；`resource` 写入该共享目录的 `resources.sqlite`。

## 一次协作如何运行

1. **检查公告**：新 Task 或任务释放回 open 时，合法成员收到领取检查；同一公告变化成功处理后不会反复触发。
2. **自主领取**：Agent 根据角色用 `list/claim` 判断和领取，系统不自动分配；成功后唤醒负责人的 Task Thread。
3. **执行工作**：准备本轮上下文，创建或续接私有 Session，由 dsh 读写授权目录、调用任务工具。
4. **保存结果**：先保存 Session ID、待发送结果（`pending`）和本轮处理位置；发送失败优先重发结果，不重跑工具。
5. **公开回复**：控制器将结果写入 Raft，成功后更新已处理消息位置（`seen`）；`NO_REPLY` 表示无需公开回复。

首次上下文包含角色、Task、根消息、历史、协作者 handle、授权目录和工具说明；续接补充新消息，Session 失效时重建。文件按需读取：**权限决定能读什么，上下文策略决定本轮提供什么。**

频道新消息也可触发成员；Thread 由负责人、关注者或被提及者参与，系统消息和自己的消息不单独触发。同一 Agent 串行，不同 Agent 可并行；`use` 只切换终端目标，不限制整个 Run 的调度。
公开内容使用 `raft-send` 代码块；单独输出或块内的 `NO_REPLY` 均静默，其他无代码块输出仍兼容发布。完成的 Task 停止常规推进，但待发送结果仍可重试。

### 使用边界

- `auto off` 只停止后续自动执行；`run` 手动检查待处理工作；`quit` 停止控制器及运行中的 Agent，每个 Run 只允许一个控制器。
- 领取任务、关注 Thread 或被 @ 都不增加权限；撤权前停止对应 Agent 和工具进程。
- Raft 暂缓发送（`held`）时先查看 `log`；`flush` 明确发送已保存结果，不让模型重新思考。
- 默认消息上下文预算为 10 万字节；超长未读消息会报错并保持游标，需缩短后继续。
- Run 状态和私有 Session 当前保存在本机；工具已执行但结果未保存时崩溃，仍可能需要人工检查，不保证任意工具恰好执行一次。

<details>
<summary>日志与报告的恢复边界</summary>

报告是采集快照，不保证状态与事件跨文件事务一致。旧日志、缺失日志或损坏记录会标注统计限制；done 只代表显式完成，不代表业务正确。
报告不修复源日志。控制器持有独占锁时，保留未完成尾段后再修复；中间损坏会阻止恢复。损坏的 Run 状态不会被初始化覆盖。

</details>

## 场景与源码

只自带 `scenarios/school/`。新增世界时沿用 `scenario.py` 的 `SCENARIO` 字典，无需修改核心代码：

| 配置项 | 字段 |
| --- | --- |
| `groups` | 组名列表；每组对应一个身份频道 |
| `agents` | `name`、`role`、`groups` |
| `channels` | `name`、`members`；可选 `group` 限定成员来源 |
| `tasks` | `channel`、`title`、`instruction`；`channel` 可直接引用组名 |

初始文件按名称放入模板的 `public/`、`groups/<组名>/`、`channels/<频道名>/`，初始化时映射为 Run 内的稳定 ID。名称和引用先校验，文件原子复制且不覆盖已有文件；场景绑定与指纹防止错误恢复或混用中途变更的模板。模板是可信的本地 Python 配置。

```text
maslab/
  __main__.py        run / chat / report 入口
  app/               运行、任务、上下文与记录
  runtime/           dsh 调用、任务工具、身份与文件权限
  raft/client.py     Raft 通信
scenarios/school/    唯一自带测试场景
tests/              Run、Scenario、Report 公共测试
state/              本机配置、凭证、账号映射（不提交）
runs/<id>/          本地实验数据（默认不提交）
runs/SchoolTest/    已检查的示例报告与共享文件（可提交）
```

示例快照见 [runs/SchoolTest](runs/SchoolTest/README.md)。只开放报告与指定业务文件；私有 Session、运行状态、日志、凭证和其他 Run 继续忽略。快照不包含完整恢复信息，复现实验请使用 `school` 模板和新的 Run ID。

| 阅读目标 | 实现位置（相对 `maslab/`） |
| --- | --- |
| 命令、调度、上下文组装、回写 | `app/controller.py` 的 `RunController` |
| 任务状态、原子保存与进度 | `app/tasks.py`、`app/registry.py` |
| 场景、上下文策略、事件、报告 | `app/scenario.py`、`app/policy.py`、`app/trace.py`、`app/report.py` |
| 启动、续接、停止 dsh | `runtime/harness.py` |
| Agent 任务接口与身份校验 | `runtime/tools.py` |
| 工作目录、共享权限、系统账号 | `runtime/environment.py`、`runtime/env_admin.py` |

已有 Run 无需原模板即可恢复；旧聊天入口已移除，历史数据保留。当前未实现业务评分、场景专用工具和云端运行时。
