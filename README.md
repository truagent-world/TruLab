# Context-server

**Context-server**（CLI 包名 `maslab`）是一个基于 **Raft** 与 **dsh** 的多 Agent 协作实验平台。每次实验（Run）从 `schema_version: "3.0"` 的声明式场景启动，在相互隔离的沙盒里运行多个角色，统一管理上下文边界、任务流转与受控世界，并留下可回放的轨迹。

加载期把简洁声明展开成唯一的 **Core IR**。引擎只消费这份 IR。`python3 -m maslab validate <场景> --resolved` 会打印展开结果。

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

## 核心原语与两条管道

平台把一次实验收成 **3 个正交原语**、**2 条对称管道** 和一块 **控制面**。权限就是上下文边界：身份只决定能进哪些频道、能领哪些任务、能调用哪些世界操作。

| 层 | 对象 | 职责 |
| --- | --- | --- |
| **原语** | **Agent** | 自主执行主体。`Group` 只是可选标签：来自 `agents[].groups`，或在 `count > 1` 时由同质池自动成组。`count = 1` 仍是单个具名 Agent，不生成同名池。 |
| | **World** | 全部可交互资源：`documents`、`database`、`workspaces`、`mounts`，以及可选的 L2 `WorldHandler`。 |
| | **Task** | 独立工作单元。创建时不绑定频道，第一次进入 `active` 才激活自己的任务频道。 |
| **管道** | **WorldGateway** | `Agent ↔ World`。所有资源调用的唯一门控。 |
| | **Channel** | `Agent ↔ Task`，以及跨任务协作。一种管道，两种形态。 |
| **控制面** | **RunController / EventEngine** | 按 `(Agent, Channel)` 串行调度，并用纯事件驱动世界、任务与频道。 |

![三正交原语、双对称管道与控制面](docs/assets/kernel-objects-and-context.svg)

### WorldGateway（Agent ↔ World）

`WorldGateway` 是全部资源的唯一门控，按调用方身份裁剪工具面，并写入审计事件：

- `db.*`：表、行、列策略，乐观锁，以及 `database.defaults` 上的只读基线。
- `doc.*`：受控文档。`world/public/` 自动注册为全员只读文档，`world/private/<Agent>/` 自动注册为该 Agent（或同质池）只读文档。
- `ws.*`：工作区投影与产物提交（`ws.submit`、`ws.artifacts`、`ws.read`、`ws.fetch`，另有 `ws.list`）。
- 只读 `mounts`：外部 Web / MCP，不占用本地写锁。
- L2 自定义操作：`WorldHandler` 上的 `@action` / `@query` / `@guard`。

World 只识别 `Agent`、`Group` 与 `system`。它不读取频道成员，也不读取任务看板。任务边上的门禁由控制面单向调用网关谓词。

### Channel（Agent ↔ Task，以及跨任务协作）

对话与任务记录都在 Channel 上。底层只有一种频道对象，按是否绑定 `task_id` 分成两种形态：

| 形态 | 标识 | 何时出现 | 成员 |
| --- | --- | --- | --- |
| **Task Channel** | `kind="task"`，`task_id != null` | 任务第一次进入 `active` 时懒创建，1:1 绑定该任务 | 最小需要：当前 `assignee` 与该状态要叫醒的角色。执行者换人后，责任立刻切走；默认 `member_policy: "retain"` 把前任降为 `silent_members`（只在被 `@` 时醒来）。`strict_replace` 则把前任移出频道。 |
| **Collaboration Channel** | `kind="collab"`，`task_id == null` | 作者声明，或由加载器衍生 | 见下面三层 |

协作频道分三层：

1. **L1**：Agent 不少于 2 人时，自动追加全员频道 `general`（`wake_mode: "all"`）。若已经有名为 `general` 的频道，或已有频道覆盖全体成员，则不重复创建。`default_channel: false` 关闭这一条。只有 1 个 Agent 时，协作频道数量为 0。
2. **L2**：作者用 `config.channels` 声明静态语义频道（制度隔离、`mention_only` 值守、系统入口）。
3. **L3**：运行期 `channel-open`，由 `adhoc_channels` 控制：`"off"`（默认）、`"shared_peers"`（只能拉已经同频道的人）、`"any"`（可拉任意 Agent）。拉人不会附带 World 权限。

### 控制面（EventEngine 与 RunController）

- **调度**：同一 Agent 在所有频道上严格串行，不同 Agent 并行。每个 `(Agent, Channel)` 使用独立的 `dsh` 会话，目录为 `sandboxes/<agent_id>/sessions/<channel_id>/`。
- **领单轮**：尚未指派的池任务不把全员灌进空频道。空闲的合格 Agent 进入轻量竞争轮 `__claim_queue__`。这一轮不暴露 `world` 工具，并按 `max_claims_per_turn` 做原子占位。抢到之后才进入该任务的 Task Channel。定向 `assignee` 的任务由控制面直接激活，不经过领单轮。
- **EventEngine** 支持三种触发条件和六种动作。触发器 `at`、`world`、`task`（按 `template` / `tag` / `state` / `phase` 筛选）均可搭配 `world_call`（可用 `payload_src` 把 `events/` 文件直接注入参数）、`task_create`、`task_transition`、`task_update`（按任务引用发送到对应频道）、`agent_wake` 和 `agent_suspend`。
- **平台安全不变量（D2.5）**：进频道或被 `@` 不会获得 World 权限；拥有相同资源权限也不会自动打通聊天。白名单系统消息只写状态名、角色名和资源 ID，不会把受限世界正文展开进频道。`maslab validate` 在展开后打印静态跨平面警告，运行期不提权、不拦截聊天：
  - `WORKFLOW_DEADLOCK_RISK`
  - `BLIND_REVIEW_RISK`
  - `PRIVATE_DOC_IN_SHARED_CHANNEL`

---

## 系统架构

业务语义全部来自场景包。上下文预算、退避和沙盒护栏留在 `RuntimeConfig`。内核实现通用引擎，不内置具体行业流程。

- **控制面**托管 Raft 协作服务、任务状态、事件规则和受控世界，把过程写入 `events.jsonl`。
- **执行面**里每个 Agent 只在自己的沙盒中推理。跨 Agent 通信、任务流转和世界读写都经受控接口回到控制面。

![六层无环内核与控制面 / 执行面](docs/assets/platform-kernel-architecture.svg)

`maslab/` 是单向无环的六层：`cli` → `engine` → `scenario` → `world` / `workflow` / `observability` → `raft` / `runtime` → `protocol`。上层依赖下层，`protocol` 只使用标准库。

### 运行时沙盒隔离

每个 Agent 有固定工作目录 `sandboxes/<agent_id>/`（`0700`）。`dsh` 的家目录按频道分开，放在 `sandboxes/<agent_id>/sessions/<channel_id>/`。

工作区投影只有两种：

- `readonly`：只读树放在 `workspaces_ro/<ws_id>/`，获权 Agent 只能读。
- `isolated_copy`：可写副本放在该 Agent 自己的 `sandboxes/<agent_id>/workspaces/<ws_id>/`。

跨 Agent 的正式产物必须经网关提交：`ws.submit` 写入控制面独占归档，其他人用 `ws.artifacts`、`ws.read`、`ws.fetch` 读取。沙盒之间没有共享的可写目录。临时脚本留在本人沙盒里。

---

## 受控世界与场景注入

文件型共享目录不再作为资源模型。规范、私有材料、数据库、代码仓、数据集和外部只读服务都经 `WorldGateway`：

- **L1** 用 JSON 声明数据库与受控文档。写权限必须逐表、逐文档写出；`defaults` 只能给读权限和并发策略。
- **L2** 在 `world/handler.py` 放唯一的 `maslab.world_sdk.WorldHandler` 子类，用 `self.tx`、`self.docs`、`self.workspaces` 操作世界内部状态。
- **mounts** 接入只读 Web / MCP。

![统一 WorldGateway：L1 资源与 L2 处理器](docs/assets/world-gateway-and-semantics.svg)

注入一个新场景：

1. 在 `scenario.json` 里声明 `agents`，按需声明 `world`、`channels`、`task_machine`、`tasks` 与 `events`。单 Agent 工单可以不写频道，直接用 `assignee`。
2. 把种子放进 `world/public/`、`world/private/<Agent>/`、`world/docs/`、`world/workspaces/<ws_id>/`，以及 `seed.sql` 或 `*.sqlite`、可选的 `handler.py`。外部事件载荷放在 `events/`。
3. 用下面的校验命令展开 Core IR。含处理器时再跑 `validate-handler`。之后用 `maslab scenario import` 入库，运行时还可以用 `--tasks-file` 替换任务流。

仓库里有 4 个官方场景和 1 个参考模板（另附纯 L1 双文件示例）。说明见 [scenarios/README.md](scenarios/README.md)。字段契约见 [docs/USER_INPUT_CONTRACT.md](docs/USER_INPUT_CONTRACT.md)，图和静态查看器见 [docs/README.md](docs/README.md)。

---

## 快速开始

### 1. 环境准备

需要 **Python 3.12**、支持 headless 的 **`dsh`**、**`zstd`**，以及创建隔离账号的 `sudo`（Linux 或 macOS；Windows 使用 WSL 的 Linux 文件系统）。

先在本地启动 Raft：

```bash
# 在 raft-source 根目录执行
pnpm install
./raftdev start maslab
./raftdev ports maslab
```

控制器默认连接 `http://localhost:13055`，并读取 `~/code/raft-source/.dev-env-maslab.json`。

### 2. 校验并运行

```bash
python3 -m venv .venv
source .venv/bin/activate

# 展开 Core IR（目录、ZIP，或单个 scenario.json）
python3 -m maslab validate scenarios/<name> --resolved

# 纯 L1 双文件示例
python3 -m maslab validate scenarios/scenario_template/examples/minimal_db_scenario.json \
  --db scenarios/scenario_template/world/seed.sql --resolved

# 含 world/handler.py 的场景：四阶段静态检查与隔离子进程冒烟
python3 -m maslab world validate-handler scenarios/<name>

# 初始化实验并进入控制台（agents 看成员，key <agent> 绑定模型密钥）
python3 -m maslab run TauRetailRun --scenario tau_retail_fulfillment --init-only
python3 -m maslab chat --run TauRetailRun
```

无头运行、任务覆写与批跑：

```bash
python3 -m maslab run OLSampledRun --scenario openlibrary_sampled \
  --tasks-file plans/custom_tasks.json --key-from PrevRun/LIT \
  --non-interactive --idle-timeout 60 --duration 3600

python3 -m maslab batch plans/batch.json
```

恢复同一个 Run 时再次执行 `python3 -m maslab chat --run <RunID>`。清理用 `python3 -m maslab delete <RunID> --yes`。

<details>
<summary>交互式控制台常用命令</summary>

| 用途 | 命令 |
| --- | --- |
| 查看组织与成员 | `channels` · `groups` · `agents` · `who` |
| 管理成员与密钥 | `group <名字>` · `agent <名字> dsh` · `key <agent>` · `join/leave <agent> <group>` |
| 频道与消息 | `create <频道> [group...]` · `use <频道名或ID>` · `send <文本>` · `log` |
| 任务 | `tasks` · `task create "标题" "说明"` · `task schema` · `task transition <K-ID> <动作> <agent>` |
| 调度与退出 | `auto on` · `auto off` · `run` · `events` · `env` · `help` · `quit` |

</details>

### 3. 轨迹、报告与查看器

```bash
python3 -m maslab trace <RunID> --sudo-read   # Linux 隔离账号读取原生 session 时加上 --sudo-read
python3 -m maslab report <RunID>
python3 -m maslab view <RunID> [--port 8772]
```

也可以直接打开静态页面 [docs/viewer/](docs/viewer/) 并导入本地 `runs/<RunID>/trace/merged.json` 离线查看；事件格式与前端说明见 [docs/viewer/README.md](docs/viewer/README.md) 与 [docs/viewer/docs/EVENTS.md](docs/viewer/docs/EVENTS.md)。
