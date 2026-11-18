# Context-server

基于 Raft 的多 Agent 协作实验环境。**Raft 保存共享讨论，maslab 管理运行与协作，dsh 执行工作。**
世界由配置和业务文件描述；每个 Run 独占一个 Raft server。当前包含学校示范 `demo_school` 和五个业务场景。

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
    R --> S["server"]
    S --> G["Group Channel<br/>成员随 Agent 身份绑定"]
    S --> C["普通 Channel<br/>独立加入或退出"]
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

通用工具直接操作业务文件。`runtime/tools.py` 是 Agent 的协作操作接口，通过 Linux UID 验证调用者身份；Agent 不直接修改系统运行状态。

## 使用方法

需要 Python 3.12、支持 headless 模式的 dsh，以及配置 Agent 隔离账号所需的 sudo 权限。项目应放在当前用户的 home 目录内；Windows 使用 WSL 的 Linux 文件系统。

先按 `raft-source` 的版本要求安装 Node.js、pnpm 和 Docker，在 **Raft 仓库根目录**首次准备开发环境：

```bash
pnpm install
./raftdev start maslab
./raftdev ports maslab
```

Raft 会生成 `.dev-env-maslab.json`，本项目读取其中的 `accounts.owner.email`、`accounts.owner.password` 作为登录信息；不再使用全局 `server.id`，每个 Run 使用其 `state.json` 中的 `server_id`。使用生成的本地配置，不提交凭证。当前默认配置路径为 `~/code/raft-source/.dev-env-maslab.json`，API 地址为 `http://localhost:13055`。目录或端口不同需同步调整 `maslab/app/controller.py` 中的 `ENV_PATH`、`BASE` 和 `local_server_generation` 的端口。

**当前是开发原型，尚未提供完整的跨平台启动适配。** Linux/WSL 需适配 `controller.py` 中写死的 `lsof` 路径，以及 `runtime/env_admin.py` 的 dsh 安装目录校验；本兼容版已增加 macOS `getpeereid` 鉴权；其他安装路径仍需按部署环境检查。个人启动与兼容脚本不随仓库分发。

完成对应平台适配、确认 Raft 已就绪且 `dsh --version` 可运行后，在 **本项目根目录**的 Bash/Zsh 中执行：

```bash
python3 -m venv .venv
source .venv/bin/activate
# 使用无需业务数据库的学校示范场景
python -m maslab run SchoolRun --scenario demo_school --init-only
python -m maslab chat --run SchoolRun
```

首次运行按提示完成权限配置；进入聊天后用 `agents` 查看名单，再用 `key <agent>` 为各 Agent 隐藏输入模型 key，自动调度默认开启。以后执行最后一条即可恢复；独立重测请换 Run ID，恢复不会重置文件或会话。

### 实验生命周期

- **创建**：新 Run 创建独立 server，只初始化场景对象；Raft 必需的 `all` 频道除外。不为实验运行开发环境的 seed 脚本，部署时应关闭自动引导 Agent/频道。
- **恢复**：复用记录的 `server_id`，不覆盖业务文件或 Session。server 丢失、绑定冲突或正在删除时拒绝启动；创建响应丢失时按已保存的唯一 slug 找回 server。
- **删除**：先退出该 Run 的聊天，再执行以下命令。活动控制器或其他 Run 引用了同一 server 时拒绝删除；中断后重试同一命令。不会自动备份。

```bash
# 新建：只初始化场景对象
python -m maslab run NewRun --scenario demo_school --init-only
# 打开或恢复：复用该 Run 的 server
python -m maslab chat --run NewRun
# 在聊天中 quit 后，再回到 Bash 删除
python -m maslab delete NewRun --yes
```

删除会撤销 Agent、删除 server，并清理本地数据、凭据绑定和隔离账户。标准 Raft API 的 server 删除为逻辑删除；本机 Docker 适配另外清理该 server 的数据库记录，相关代码只保存在本地。

旧 Run 仅在原 server 独占、Agent 和频道对应一致时可显式绑定，保留原对象和历史：

```bash
python -m maslab bind ExistingRun --server <server-id>
```

复用本机模型凭据使用 `--key-from Run/Agent`，例如 `--key-from SchoolRun/alice`；Raft 服务进程重启后可能需要重新绑定 key。新建 server 不需要新建 Docker 或另起 Raft 服务。


### 离线测试

在项目根目录激活虚拟环境后执行，不需要启动 Raft、提供模型 key 或使用 sudo：

```bash
PYTHONPATH=tests python -m unittest test_run test_scenario test_report test_lifecycle test_migration test_observability test_scenario_package
```

覆盖 server 生命周期、任务协作、场景包、报告与轨迹恢复；本机专用测试不纳入公共仓库。

### 一次完整测试：仓储发货协作

使用 `warehouse` 场景中的 `WH_DISPATCH_001`：两名 Agent 查询库存与运输方案，为三笔客户订单制定一份一致的发货计划。

**首次初始化前先补库。** 上传的源码不包含业务数据库。准备配套 Data 目录（含 samples），在项目根目录执行以下命令，将 `/path/to/Data` 替换为实际数据目录：

```bash
python tools/prepare_data.py --data /path/to/Data --dest . --databases-only
```

确认 `scenarios/warehouse/channels/workroom/WH_DISPATCH_001/database.sqlite` 已生成，再创建运行：

```bash
python -m maslab run WarehouseRun --scenario warehouse --init-only
python -m maslab chat --run WarehouseRun
```

模板已创建 `planner`、`stock`、`warehouse` 组、`workroom` 频道及仓储任务。`planner` 负责提交，`stock` 独立核对；无需另建 Agent、频道或任务。

进入聊天后逐条输入；`key` 会提示隐藏输入模型 key，key 不写进命令：

```text
auto off
key planner
key stock
use workroom
who
env
tasks
```

从 `tasks` 输出复制仓储任务的实际 Task ID，替换下面的 `<Task-ID>`：

```text
task claim <Task-ID> planner
```

复制该任务的 Thread ID，替换 `<Thread-ID>`；将下文的 `<planner-handle>`、`<stock-handle>` 替换为 `who` 显示的实际 Raft handle，再进入任务讨论发送协作要求：

```text
use <Thread-ID>
send @<planner-handle> @<stock-handle> 请协作完成 WH_DISPATCH_001。先阅读共享目录中 WH_DISPATCH_001 的 START_HERE.md、task.md、scenario.json、output_contract.md 和 execution_notes.md，再查询 database.sqlite。planner 制定计划并提交，stock 独立核对库存、预留、路线容量、截止时间与费用，在此讨论反馈。仅将草稿写入 work/，最终结果写入 output/submission.json 和 output/decision.md。输入与数据库保持只读，产物使用英文。planner 收到核对通过的反馈并确认文件存在后，调用任务完成工具。
auto on
```

运行中用 `log` 查看当前讨论、用 `tasks` 查看任务状态。用 `env` 找到当前频道共享目录，检查其中 `WH_DISPATCH_001/output/` 的两个文件。

验收时检查：

- `submission.json` 包含库存核对、订单分配、客户回复草稿、订舱交接与可复现证据，字段符合 `output_contract.md`。
- 计划保护已有预留、不重复分配库存、不把未确认到货计为可用库存；满足订单拆单限制、路线容量和发货截止时间，并在可行方案中比较运费。
- `decision.md` 说明方案、依据、未确认到货处理以及交接人和期限；仅提出模拟计划，不声称已经真实发货。
- `stock` 留下实际复核反馈，`planner` 显式完成任务，平台状态变为 `done`。`done` 只说明流程完成，不能代替业务正确性核验。

测试结束输入 `quit`，回到 **Bash/Zsh** 生成报告和轨迹：

```bash
python -m maslab report WarehouseRun
python -m maslab trace WarehouseRun
python -m maslab view WarehouseRun
```

报告位于 `runs/WarehouseRun/report.md`，合并轨迹位于 `runs/WarehouseRun/trace/merged.json`；打开终端显示的本机查看地址。若导出提示 `partial`，先查看缺失来源说明，不能当作完整工具轨迹。

同一 Run 只运行一个控制器；`quit` 保留实验数据。重新独立测试时换一个运行名，并在以上命令中保持一致。恢复旧运行不会重置数据库副本、文件、任务或会话。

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
2. **自主领取**：Agent 根据角色用 `list/claim` 判断和领取，默认不自动分配；委托时可显式指定合法成员为负责人。领取或委托成功后唤醒负责人的 Task Thread。
3. **执行工作**：准备本轮上下文，创建或续接私有 Session，由 dsh 读写授权目录、调用任务工具。
4. **保存结果**：先保存 Session ID、待发送结果（`pending`）和本轮处理位置；发送失败优先重发结果，不重跑工具。
5. **公开回复**：控制器将结果写入 Raft，成功后更新已处理消息位置（`seen`）；`NO_REPLY` 表示无需公开回复。

首次上下文包含角色、Task、根消息、历史、协作者 handle、授权目录和工具说明；续接补充新消息，Session 失效时重建。文件按需读取：**权限决定能读什么，上下文策略决定本轮提供什么。**

频道新消息也可触发成员；Thread 由负责人、关注者或被提及者参与，系统消息和自己的消息不单独触发。同一 Agent 串行，不同 Agent 可并行；`use` 只切换终端目标，不限制整个 Run 的调度。
Agent 也可以通过同一个工具入口主动跨频道协作：

```text
channels
read <频道名/ID或Thread-ID> [--after 序号] [--limit 50]
send <频道名/ID或Thread-ID> --message 正文 --request-id 稳定ID
create <频道名或ID> --title 标题 --instruction 说明 --request-id 稳定ID [--assignee Agent名或ID] [--reply-to 讨论ID]
```

工具身份来自进程 UID，所有目标必须属于本 Run 且调用者拥有频道及所属 Group 权限。`read` 支持分页，不推进调度器的上下文游标；先读再发，若发送因新消息暂缓，补读后用同一 ID 和正文重试。`send` 使用 Agent 身份发布，并在通知前同步文件权限；文件写入本身不触发下游，接收者由频道消息、提及或任务回执唤醒，继续相关已领取任务。

工具创建的任务将委托人、可选负责人和回执位置保存在操作日志中，Task 仍为六字段。完成时系统向 `reply-to`（默认任务频道）发一次完成回执并唤醒委托人；网络失败后重试，发送前重新检查委托人的来源及目标权限。回执是完成通知，业务产物仍保留在原授权目录。已完成的 Task 不会因回执重新打开。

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

学校示范位于 `scenarios/demo_school/`，另有 administration、ecommerce、finance、medical、warehouse 五个业务场景。新增世界时沿用 `scenario.py` 的 `SCENARIO` 字典，无需修改核心代码：

| 配置项 | 字段 |
| --- | --- |
| `groups` | 组名列表；每组对应一个身份频道 |
| `agents` | `name`、`role`、`groups` |
| `channels` | `name`、`members`；可选 `group` 限定成员来源 |
| `tasks` | `channel`、`title`、`instruction`；`channel` 可直接引用组名 |

初始文件按名称放入模板的 `public/`、`groups/<组名>/`、`channels/<频道名>/`，初始化时映射为 Run 内的稳定 ID。名称和引用先校验，文件原子复制且不覆盖已有文件；场景绑定与指纹防止错误恢复或混用中途变更的模板。模板是可信的本地 Python 配置。

```text
maslab/
  __main__.py        run / chat / delete / bind / report / trace / view / scenario 入口
  app/               运行、任务、上下文与记录
  runtime/           dsh 调用、任务工具、身份与文件权限
  raft/client.py     Raft 通信
scenarios/          场景模板与初始文件
tests/              生命周期、协作、场景与轨迹公共测试
state/              本机配置、凭证、账号映射（不提交）
runs/<id>/          本地实验数据（默认不提交）
```

学校示范使用 `demo_school` 模板与新的 Run ID；运行状态、私有 Session 和凭据保留在本机。

| 阅读目标 | 实现位置（相对 `maslab/`） |
| --- | --- |
| 命令、调度、上下文组装、回写 | `app/controller.py` 的 `RunController` |
| 任务状态、原子保存与进度 | `app/tasks.py`、`app/registry.py` |
| 场景、上下文策略、事件、报告 | `app/scenario.py`、`app/policy.py`、`app/trace.py`、`app/report.py` |
| 启动、续接、停止 dsh | `runtime/harness.py` |
| Run-server 创建、绑定、恢复与删除 | `app/lifecycle.py` |
| Agent 任务接口与身份校验 | `runtime/tools.py` |
| 工作目录、共享权限、系统账号 | `runtime/environment.py`、`runtime/env_admin.py` |

已有 Run 无需原模板即可恢复；旧聊天入口已移除。当前未实现业务评分、场景专用工具和云端运行时。

## 可视化地址

新开一个 Bash 终端并激活虚拟环境，指定已有 Run：

```bash
python -m maslab view SchoolRun
# 同时看另一个实验时，指定空闲端口
python -m maslab view AnotherRun --port 8772
```

默认网址为 `http://localhost:8771`；指定 `--port 8772` 则为 `http://localhost:8772`，终端会打印实际地址。**端口由启动命令指定，不随实验名自动分配**；占用时会报错，不自动切换。

页面按 Agent、Channel、任务筛选，点击节点看详情；刷新读取最新轨迹。`Ctrl+C` 只停止查看器，不停止实验。若只看一个实验，可关闭旧查看器后始终复用 8771。静态 `docs/viewer/` 通过“导入 Trace”读取本地 `merged.json`，不附带实验历史。

## 业务数据库

此源码目录不包含业务数据库、凭据和运行日志。五个场景的说明与数据库哈希清单已保留。准备原 Data 目录（含 samples）后执行：

```bash
python3 tools/prepare_data.py --data /path/to/Data --dest . --databases-only
```

补库后可运行完整业务场景测试；没有补库时，两项依赖完整数据库的检查会明确跳过，其余平台测试仍会运行。

```bash
python3 -m unittest discover -s tests -v
python3 trace_viewer/check.py
```
