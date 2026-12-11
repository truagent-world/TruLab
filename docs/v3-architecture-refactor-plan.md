# Context-server v3 架构重构方案（设计维护文档）

> 当前事件契约见 [用户输入契约](USER_INPUT_CONTRACT.md#events)。后续版本已将频道通知改为 `task_update`，新增 Agent 启用和暂停，所有事件的 `blocking` 默认关闭。下文记录原始重构决策。


> **文档状态**：持续演进中（Living Design Doc）  
> **目标版本**：`v3`（正交内核 × 规则衍生配置面）  
> **维护约定**：每完成一个 Point 的设计细化与拍板，即更新对应章节与「决策登记表」，作为后续代码重构与场景迁移的唯一事实来源。

---

## 一、重构动因与第一性原理

### 1.1 系统定位
Context-server 的本质是一个**多 Agent 真实工作流实验场（Playground）**：将现实世界中各种可交互的对象高效、无害化地抽象进受控环境，围绕真实 Agent 的工作流程与交互方式运行可观测、可复现的协作实验。

### 1.2 当前 v2 架构的 4 处核心结构债
在 v2 实践中，系统已经完成了 `Group` 去目录化、`WorldGateway`（L1/L2）与 `TaskStateMachine` 等关键抽象，但距离第一性原理仍有四处结构性耦合，并直接导致了场景配置冗长和概念割裂：

1. **资源体系双轨割裂**：服务型资源（DB / `world.documents` / `mounts`）走 `WorldGateway`；文件型资源（`public/`、`channels/<cid>/`、`sources/<aid>/`、`outputs`）走本地 POSIX + OS Group/ACL，绕过网关且缺少统一读/写审计与细粒度 R/RW 权限。
2. **`Channel` 职责过载**：1:1 绑定本地目录 `channels/<cid>/`、作为 Agent 进程默认 `cwd`、同时充当 `Task` 的父容器与公告栏作用域，远不止于通信与协作场景抽象。
3. **`Task` 强隶属于 `Channel`**：单 Agent 独立派单场景（如 `tau_retail_fulfillment`）也被迫先建 `Group` 与 `Channel` 才能挂任务。
4. **配置样板与重复声明严重**：为满足非正交硬约束，场景作者必须在 `groups`、`agents`、`channels`、多张 DB 表、状态机与大段 `briefing` 之间反复手写同一批权限与路径映射。

### 1.3 v3 目标架构：三底层原语 + 双对称管道 + 控制面驱动

```mermaid
flowchart TB
  subgraph DSL["声明面（面向场景作者：简洁意图 + 确定性规则衍生）"]
    S["精简 scenario.json + 目录约定"]
    D["Loader 确定性展开（Desugaring）"]
    S --> D
  end

  subgraph CORE["内核正交原语 × 双对称管道（运行时唯一真相 · Core IR）"]
    W["World（底层原语：documents / database / workspaces / mounts）"]
    WG["WorldGateway（管道 1：资源与规则门控）"]
    A["Agent（底层原语；Group 为可选组织方式）"]
    CH["Channel（管道 2：统一上下文、讨论与任务流转，取消 Thread）"]
    T["Task（底层原语：独立任务单元与状态机）"]
    W <--> WG
    WG <--> A
    A <--> CH
    CH <--> T
  end

  subgraph CTRL["控制面驱动（编排调度 · 跨原语门禁 · 外部事件）"]
    ENG["RunController · TaskEngine · EventEngine"]
  end

  D --> CORE
  ENG --> A
  ENG --> T
  ENG --> CH
  ENG --> WG
  T -.->|"单向门禁查询（经控制面）"| WG
```

**核心分层原则**：
1. **三类最底层正交原语**：
   - **`Agent`**：自主执行主体；**`Group`** 只是 `Agent` 的可选管理/分组标签，而非平级原语。
   - **`World`**：统一承载所有可交互对象（文档、私有材料、数据库、受控代码/数据工作区、外部服务）；对 `Channel` 与 `Task` 零依赖。
   - **`Task`**：分派给 `Agent` 的独立工作单元与状态流转模型，不再强隶属于某个业务频道。
2. **两条对称管道（分别连接 `Agent` 到 `World` 与 `Task`）**：
   - **`WorldGateway`（管道 1：`Agent ↔ World`）**：`World` 唯一的门控层，集中定义全部资源权限、提交校验、不变式与审计规则。
   - **`Channel`（管道 2：`Agent ↔ Task` 与跨任务协作）**：**所有对话与工作上下文的唯一载体，彻底取消 `Thread`**；不持有任何文件系统目录。分为两种同构形态：随 `Task` 自动 1:1 创建的 **Task Channel**（`task_id != null`），以及用于跨任务讨论的可选 **协作 Channel**（`task_id == null`）。
3. **控制面驱动**：
   - **`RunController` / `TaskEngine` / `EventEngine`**：位于原语与管道之上，负责按 `(Agent, Channel)` 隔离装配上下文、同 Agent 串行调度、单向组合跨原语门禁，以及基于 `at` / `world` / `task` 触发器驱动环境演化。
4. **内核正交 × 配置衍生（两条底线）**：
   - **编译期完全展开、运行期零魔法**：所有简洁声明在加载/校验期确定性展开为标准 Core IR（支持 `validate --resolved` 审计），引擎只消费标准 IR。
   - **默认安全（Secure by Default）**：衍生规则只省略结构样板，写权限与跨壁垒通信权永远不默认放开。

---

## 二、重构总体路线与决策登记表

### 2.1 分阶段设计进度

| 阶段 | 主题 | 当前状态 | 核心产出 |
| :--- | :--- | :---: | :--- |
| **Point 1** | **`World` 与 `WorldGateway` 统一模型** | ✅ 边界与协议已定稿 | 4 类统一资源、私有资源入网关、`ws.*` 5 原语与提交协议、事件载荷注入与 DB 基线、切断 `World → Channel/Task` 依赖 |
| **Point 2** | **`Channel` 管道、`Task` 独立化与调度/事件机制** | ✅ 已封板（D2.1–D2.6） | 「3 原语 + 2 管道」取消 `Thread`、一管道双形态、同 Agent 串行、队列竞争 `claim`、三层协作频道、双平面权限边界与控制面 `Event` |
| **Point 3** | **v3 简洁配置 DSL 与确定性展开规范** | ✅ 已封板（D3.1–D3.4） | 极简目录与 `schema_version: "3.0"`、5 条展开规则、按需拉人与执行者更新规则、`validate --resolved` 管线 |
| **Point 4** | **代码重构路径与分阶段迁移计划** | ✅ 已封板（进入 M1 实施） | `maslab/` 6 层逐文件改动矩阵、M1–M5 自底向上里程碑、精确工程契约与多 Worker 编排方案 |

### 2.2 已拍板决策登记（Decision Log）

| ID | 所属模块 | 决策内容 | 状态 |
| :--- | :--- | :--- | :---: |
| **D1.1** | Point 1 · 私有资源 | 取消 `sources/<Agent>/` 独立 POSIX/ACL 路径，所有角色私有材料统一归入 `WorldGateway`（`world.documents` 的私有只读文档，配置侧支持 `world/private/<Agent>/*` 约定自动衍生） | ✅ 已确认 |
| **D1.2** | Point 1 · `workspaces` | 采用**方案 A（沙盒受控投影 + 网关提交口）**：彻底消灭 `channels/<cid>/` 共享可写目录、`public/` 裸共享目录与 `sync_shared`；本地计算/代码仓按只读或每 Agent 独立副本投影进沙盒，所有跨 Agent 交付物一律经 `WorldGateway` 提交 | ✅ 已确认 |
| **D1.3** | Point 1 · 依赖方向 | 彻底剥离 `World ↔ Channel` 与 `World ↔ Task` 反向依赖：移除 `WorldHandler.self.files("channels/...")`、`self.tasks` 及 `@guard(task: TaskView)` 注入；`World` 只维护自身状态与不变量，流程门禁由控制面单向查询 `WorldGateway` | ✅ 已确认 |
| **D2.1** | Point 2 · 频道管道模型 | 取消 `Thread`，所有上下文统一纳入 `Channel` 管道管理，采用**一管道双形态**：每个 `Task` 自动 1:1 拥有一个 Task Channel（`task_id != null`），同时支持用于跨任务沟通的可选协作 Channel（`task_id == null`） | ✅ 已确认 |
| **D2.2** | Point 2 · 多频道并发 | 允许同一 `Agent` 并发持有多个活跃频道，但执行期保持**跨 Agent 并行、同 Agent 串行（单时刻单 Turn）**；上下文严格按 `(Agent, Channel)` 隔离 `dsh Session` 与游标，Header 附轻量全局摘要并支持按需显式跨读 | ✅ 已确认 |
| **D2.3** | Point 2 · 任务认领模式 | `unassigned` 共享任务池保留 **Agent 自主查看队列并竞争 `claim`** 的模式（用于观测多 Agent 自主协作与竞争），通过轻量领单轮防空频道惊群，认领成功后进入对应 Task Channel 执行 | ✅ 已确认 |
| **D2.4** | Point 2 · 协作频道创建 | 采用三层按需生成（L1 默认 0/1 个全员频道 + L2 静态语义声明 + L3 运行期按需动态拉群）；L3 通过单一配置开关 `adhoc_channels`（`off` / `shared_peers` / `any`）统一控制，不设冗余开关，清晰说明各档语义与信息墙风险 | ✅ 已确认 |
| **D2.5** | Point 2 · 双平面权限边界 | 明确平台内核与场景设计的权责边界：平台仅守住「互不提权」与「系统消息不代展开受限正文」两条硬不变量；工作流死锁/盲审与频道转述泄密属于场景配置或实验语义本身，平台**不做运行期兜底**，仅在 `validate` 编译展开后发出有效 Warning | ✅ 已确认 |
| **D2.6** | Point 2 · `Event` 控制面机制 | `Event` 归属控制面外部环境驱动器；触发器收敛为 `at` / `world` / `task`（去掉 `file` 且 `task` 改按 `template/tag/state/phase` 过滤）；动作收敛为 `world_call` / `task_create` / `task_transition` / `channel_send`（去掉 `file_write`）；支持 `system` 身份受 `@invariant` 校验与步骤幂等 | ✅ 已确认 |
| **D3.1** | Point 3 · 无前缀选择器 | 允许免 `agent:`/`group:` 前缀直接写角色、同质池或组名（编译期强制全局命名空间互不重名，同时兼容显式前缀，展开至 Core IR 统一归一化） | ✅ 已确认 |
| **D3.2** | Point 3 · 默认全员频道 | 多 Agent 场景（`>= 2`）即使显式声明 `channels`，内核仍隐式追加 `#general` 作为基础协作设施并按名称/覆盖范围自动去重（仅当显式关闭如 `default_channel: false` 时禁用） | ✅ 已确认 |
| **D3.3** | Point 3 · 取消 `workflow.preset` | 去掉额外的 `workflow.preset` 概念与隐藏状态名，保持唯一 `task_machine`（省略即默认 3 态），改用更紧凑的显式语法（如 `"from"` 支持单字符串） | ✅ 已确认 |
| **D3.4** | Point 3 · `Task ↔ Channel` 生命周期与成员变更 | `Task` 一律先创建，`Task Channel` 在首次 `on_activate` 时懒实体化并**严格按需拉人**（只拉当前涉及的 Agent，不全员拉群）；执行者变更时**责任与默认唤醒严格替换**，频道成员默认增量静默保留（降级为仅 `@` 唤醒，支持交接），可选 `strict_replace` 彻底移出 | ✅ 已确认 |
| **D4.1** | Point 4 · 版本切换策略 | 采用**零旧版干净切换（`schema_version: "3.0"`）**：无论内核还是场景均不保留 v2 兼容层、不做 fallback；仅 `trace_viewer/` 保留读取历史 v2 轨迹文件用于新旧对比评测 | ✅ 已确认 |

---

## 三、Point 1：`World` 与 `WorldGateway` 统一模型

> **状态**：✅ 边界与协议已定稿（D1.1–D1.3 及 3.4 节协议规范）

### 3.1 统一资源分类（全部经 `WorldGateway` 门控）

废除「文件型 Resource（OS 目录）× 服务型 Resource（Gateway）」双轨制，所有可交互对象统一归入 `World` 下的四类资源，共用同一套 `Agent / Group` 权限与结构化审计事件流：

| 资源类型 | 现实对象示例 | Agent 交互面 | `WorldGateway` 门控职责 | 取代的 v2 机制 |
| :--- | :--- | :--- | :--- | :--- |
| **`documents`** | 公共规范、**角色私有材料**、工单附件、评审报告、变更日志 | API 工具（`doc.*`） | 读/写/追加/创建/删除 RBAC、`owner_only` 私有隔离、自动署名防伪造、乐观锁、历史版本与**全量读/写审计** | `public/*.md`、`sources/<Agent>/*.md`、`channels/*/output/*.md`、`events/ticket_*.md`、旧 `world.documents` |
| **`database`** | 书目库、零售订单库、科研 ELN、资源账本 | API 工具（`db.*`） | 表/行/列 RBAC、自动填充、值域约束、乐观锁、写前不变量 | 旧 `world.database`（新增库级基线默认以去重） |
| **`workspaces`** | Git 代码仓（`cooperbench`）、CSV 数据集与本地分析脚本（`science_virtual_lab`） | **受控本地投影 + 网关提交口**（`ws.*`） | 控制投影对象与隔离模式（只读数据集 / 每人独立副本）、校验与接纳跨 Agent 交付产物（`.patch` / `.csv` / 脚本等）、快照审计 | `public/data/*`、`channels/<cid>/output/*`、`outputs` 白名单目录、`sync_shared` |
| **`mounts`** | 外部只读 Web 文档、MCP 工具服务 | API 工具（`<mount>.*`） | 角色可见性、域名/工具白名单、安全边界、并发直连不抢本地写锁 | 保留现有 `world.mounts` |

**L2 `WorldHandler` 定位**：作为 `WorldGateway` 内部的领域动作与红线扩展面（`@action` / `@query` / `@invariant` / `@guard`），仅操作 `World` 内部状态（`self.tx`、`self.docs`、`self.workspaces`），不再感知 `Channel` 或 `Task`。

### 3.2 已拍板设计细节

#### D1.1 私有资源统一入网关
- **内核表示**：每个角色私有资料即一条 `read_by: ["agent:<name>"]`、无写权限的 `world.documents` 条目。
- **架构收益**：
  1. 彻底移除 `RunEnvironment.prepare_sources()`、`check_source_originals()` 的私有目录 ACL 与反向探针复杂度；
  2. 补齐**读侧审计**：每一次读取私有材料都会产生明确的 `WorldGateway` 读事件，而非事后猜测；
  3. 天然支持运行期动态向特定角色投递新的私有线索或更新材料。
- **衍生约定（衔接 Point 3）**：场景包中的 `world/private/<Agent>/*` 与 `world/public/*` 在加载期自动注册为对应权限的只读受控文档。

#### D1.2 `workspaces` 采用方案 A：沙盒受控投影 + 网关提交口
- **核心不变量**：**任何跨 Agent 的状态变更与产物交付必须经过 `WorldGateway`**，沙盒内不再存在多人直接裸写的共享 POSIX 目录。
- **Agent 沙盒目录模型**：
  - 每个 Agent 进程拥有自己独立的私有沙盒根目录（作为固定 `cwd`，不再锚定任何 `Channel`）；
  - `WorldGateway` 按角色权限将声明的 `workspaces` 投影进沙盒：
    - `readonly` 模式：只读挂载数据集或基线参考目录（如 `dkpes/`）；
    - `isolated_copy` 模式：为每个获权 Agent 初始化独立可写副本（如各自的 Jinja Git checkout），可自由运行 `git`、`pytest`、`python` 等原生命令；
  - 沙盒内产生的临时脚本（如 `inspect.py`）仅停留在本人私有沙盒，彻底杜绝污染他人工作区。
- **跨 Agent 产物交付**：
  - Agent 完成本地计算或补丁验证后，通过网关受控接口（如 `ws.submit` / `doc.create`）将正式交付物（`.patch`、预测 `.csv`、复现脚本、实验报告）提交入 `World`；
  - 网关在提交点执行权限校验、格式/大小检查、乐观锁与 `@invariant` 校验，并写入统一审计轨迹；其他获权角色再通过网关读取或拉取该产物。
- **同步清理的旧复杂度**：移除 `channels/<cid>/` 共享目录、`maslabh*` 频道 OS 组、`maslabpub` 全员可写 `public/` 目录及后台 1 秒轮询 `sync_shared` 权限修复。

#### D1.3 彻底切断 `World ↔ Channel` 与 `World ↔ Task` 反向依赖
- **代码侧实证**（基于当前 4 个官方场景审计）：
  - 4 个官方场景的 `world/handler.py` **均未实际使用 `self.tasks` 或 `TaskView`**；
  - `self.files` 仅存在两处调用：`openlibrary_sampled` 读系统事件载荷（`read_event_payload`，本就应由事件载荷参数注入，而非文件工作区），以及 `science_virtual_lab` 校验提交的实验脚本存在性（迁移后直接查 `self.workspaces` / `self.docs`）。
- **目标单向依赖规则**：
  - `World` 仅识别调用方身份（`Agent` / `Group` / `system`），彻底移除 `self.files("channels/...")`、`self.tasks` 及 `TaskView` 注入；
  - 任务状态机边上的门禁与事件条件，由控制面（`TaskEngine` / `EventEngine`）单向调用 `WorldGateway` 暴露的只读谓词（入参仅限普通标量，如 `actor`、`ref_id` 等）。

### 3.3 现有 4 个官方场景在 Point 1 下的资源映射验证

| 现有场景 | 原 `public/` 与 `sources/` | 原 `channels/*/output/` 与 `events/` 附件 | 原 `world/` | v3 统一后的 `World` 形态 |
| :--- | :--- | :--- | :--- | :--- |
| **`tau_retail_fulfillment`** | `retail-policy.md` | `ticket_log.md`、`ticket_*.md` | `retail.sqlite` + `handler.py` | **纯 API 型 `World`**（`database` + `documents` + `handler`），无需任何 `workspaces` |
| **`openlibrary_sampled`** | `cataloging-guidelines.md` + 5 份私有 SOP | 各角色 Markdown 报告 | `openlibrary.sqlite` + `handler.py` | **纯 API 型 `World`**（`database` + `documents` + `handler`），无需任何 `workspaces` |
| **`cooperbench`** | `repository.md` + 2 份私有 `feature.md` | `DevA.patch`、`DevB.patch`、测试报告 | 无 | `documents`（规范与私有题面）+ `workspaces`（每 Agent 独立代码工作区 + 网关产物提交） |
| **`science_virtual_lab`** | `lab-guidelines.md`（去重）+ 5 份私有笔记 + `dkpes` CSV | Python 建模脚本、`dkpes_test_pred.csv`、研究报告 | `seed.sql` + `world/docs` + `handler.py` | `database` + `documents`（统一规范、私有笔记与报告）+ `workspaces`（只读 `dkpes` 数据集 + 脚本/CSV 产物提交）+ `handler` |

### 3.4 Point 1 协议与接口规范（细化补全）

#### 1. `workspaces` 配置模型与 `ws.*` 最小协议原语
在 `world.workspaces.<ws_id>` 下声明受控本地工作区（完全脱离 `Channel`）：
- `src`：种子目录路径（位于场景包 `world/workspaces/` 下）
- `mode`：
  - `"readonly"`：向所有获权 Agent 投影只读视图（如 `dkpes` 科学数据集）；
  - `"isolated_copy"`：为每位获权 Agent 初始化独立可写副本（如各自的 Git 代码仓），支持原生 `git` / `python` / `pytest`
- `access_by`：获权挂载的 `Agent` / `Group` 选择器（投影至 Agent 私有沙盒的 `$WORKSPACE/<ws_id>/`）
- `artifacts`（可选交付桶策略）：定义跨 Agent 产物的门控规则（`submit_by`、`read_by`、`allowed_extensions`、`max_bytes`、`overwrite_policy`）

暴露给 Agent 的 **`ws.*` 最小工具集（5 个原语，与 `db.*` / `doc.*` 风格统一）**：

| 原语 | 核心参数 | 门控与语义 |
| :--- | :--- | :--- |
| `ws.list` | 无 | 列出本人有权访问的工作区路径、投影模式及可提交产物规则 |
| `ws.submit` | `workspace`, `src_path`, `artifact_id`, `summary?`, `expected_rev?` | **核心交付门控口**：网关从调用方沙盒安全读取文件（防符号链接/路径穿越），执行权限、扩展名、大小上限、乐观锁与 `@invariant` 校验后原子归档至控制面独占存储并记入审计（含 SHA-256 与 rev） |
| `ws.artifacts` | `workspace?`, `prefix?` | 列出本人有读权限的已提交产物元数据清单（`artifact_id`、`owner`、`rev`、`size_bytes`、`sha256`、`summary`） |
| `ws.read` | `workspace`, `artifact_id`, `offset?`, `limit?` | 分片读取文本类已提交产物（如 `.patch`、脚本、报告） |
| `ws.fetch` | `workspace`, `artifact_id`, `dst_path` | 将他人已提交的规范产物安全物化到本人私有沙盒（便于独立复现脚本或验证预测结果） |

**L2 `WorldHandler` 侧只读视图（`self.workspaces`）**：提供 `exists(ws_id, artifact_id)`、`meta(...)`、`read_text(...)`、`list(...)`，仅查经网关固化后的正式产物，彻底取代旧 `self.files("channels/...")`。

#### 2. 系统事件载荷注入规范（移除 `self.files.read_event_payload()`）
- 场景包 `events/` 下的静态数据文件（如 `openlibrary_sampled` 的 `wave2_entities.jsonl`），由控制面 `EventEngine` 在触发 `world_call` 时按配置直接解析并作为显式参数注入 `params`（`payload_src` + `payload_param` + `payload_format: "jsonl" | "json" | "text"`）；
- `WorldHandler` 系统动作仅接收结构化参数，不再直接访问 `.events/` 文件系统。

#### 3. L1 `database` 基线默认合并规则
- `world.database` 支持顶层 `defaults`：`{"read_by": [...], "concurrency": {...}}`；
- **安全约束**：写权限（`write_by` / `insert_by` / `update_by` / `delete_by`）禁止出现在 `defaults` 中，必须逐表显式声明或走 L2 `WorldHandler`；
- 单表字段优先级高于 `defaults`；某表显式写 `"read_by": []` 可覆盖基线并关闭该表读权限。

---

## 四、Point 2：`Channel` 管道、`Task` 独立化与调度/事件机制

> **状态**：✅ 已封板（D2.1–D2.6 全部确认）

### 4.1 核心管道定位：`Channel` 一管道双形态（取消 `Thread`）

所有协作上下文与任务记录**统一由 `Channel` 承载**，彻底取消 `Thread` 与独立的第二套任务消息流。底层引擎、游标、Session 与 Raft 均只面对唯一的 `Channel` 抽象，仅按是否绑定 `task_id` 呈现两种同构形态：

| 形态 | `task_id` | 生命周期与创建方式 | 成员可见性边界 | 核心用途 |
| :--- | :---: | :--- | :--- | :--- |
| **Task Channel** | 非空（1:1 绑定） | 随 `Task` 创建自动生成，终态静默归档（作者零手写） | **由 `Task` 衍生**：`assignee` + 状态机介入角色（如审签组）+ 被邀请/`@`成员 | 承载任务指令、状态转移记录、角色交接与任务内讨论 |
| **协作 Channel** | `null` | 见 4.4 节（按语义衍生 / 静态声明 / 可选动态创建） | 由协作拓扑或场景声明决定 | 跨任务自由协同（如 `cooperbench` 接口对齐、`team-meeting` 组会、`alerts` 系统广播） |

### 4.2 已拍板的运行期核心机制（D2.1 – D2.3）

#### 1. 多频道并发与上下文隔离（D2.2）
- **并发持有、串行执行**：允许同一个 `Agent` 同时存在于多个活跃频道并持有未完结状态，但执行期严格保持「跨 Agent 并行、同 Agent 串行（单时刻单 Turn）」，彻底避免同一 Agent 的私有沙盒文件竞态与自我乐观锁冲突。
- **双层隔离**：
  - **可见性隔离**：Task Channel 成员自动受限于任务参与方，无关 Agent 天然不可见；协作 Channel 按声明成员隔离；
  - **上下文窗口隔离**：严格按 **`(Agent, Channel)`** 维护独立 `dsh Session` 与消费游标，防止多任务对话串台；每次唤醒在 Header 中附带轻量**「我的全局状态一览」**（负责中的活跃 Task ID/状态、所在频道列表），需要跨频道参考时显式调用 `channel read <other>` 或经 `WorldGateway` 查共享状态。

#### 2. 任务队列竞争认领与生命周期唤醒（D2.3）
按任务生命周期分为 3 段，既保留多 Agent 自主竞争认领的实验观测价值，又杜绝多单空频道惊群：
- **`unassigned`（自主队列竞争 `claim`）**：
  - 若任务已定向指派 `assignee`（如明确分工的 `cooperbench`）→ 直接进入 `active`，唤醒负责人进入其 Task Channel；
  - 若为多人共享待领池 → **不把全员广播进 N 个空频道**，而是由控制面在 `eligible` Agent 空闲（或完成上一单且队列仍有积压）时，唤醒其执行轻量**队列领单轮**（查看匹配自身 `eligible` 的未领列表并竞争 `task claim <id>`，受原子锁与 `max_claims_per_turn` 约束）；抢单成功后立刻进入该 Task 的 Task Channel 展开工作。
- **`active`（执行与接棒）**：
  - 每次 `transition` 由控制面往该 Task Channel 写入结构化状态转移消息，并唤醒目标状态声明的 `wake` 角色（如 `in_review` 唤醒 `Reviewer`）；
  - Task Channel 内新消息唤醒当前 `assignee`、曾参与该频道的成员及被 `@` 的成员；协作 Channel 仅按自身 `wake_mode`（`all` / `mention_only` / `none`）唤醒。
- **`terminal`（静默归档）**：任务进入终态后，对应 Task Channel 自动停止主动唤醒，保留只读历史供审计与回放。
- **调度优先级**：活跃 Task Channel > 协作 Channel > 待领队列检查。

#### 3. 控制面单向门禁与 `Event` 驱动模型
- **单向状态机门禁（`TaskEngine → WorldGateway`）**：迁移边 `guard` 单向调用 `WorldGateway` 只读谓词（`db.exists` / `doc.exists` / `ws.exists` / L2 谓词），由控制面显式绑定标量参数（如 `{"ref_id": "$task.id", "actor": "$actor"}`），`World` 全程零感知 `Task`；跨任务前置条件在 `TaskEngine` 侧组合求值。
- **`Event` 归属控制面外部环境驱动器**：
  - **3 触发器**：`at`（时钟）、`world`（网关只读谓词）、`task`（任务状态/相位）；
  - **3 出口动作**（一一对应原语与管道）：`world_call`（经 `WorldGateway` 演化世界）、`task_create` / `task_transition`（驱动 `Task` 及其 Task Channel）、`channel_send`（经 `Channel` 向指定频道注入外部消息）。

### 4.3 协作频道的创建机制（D2.4 · 已确认）

**核心原则**：跨任务协作频道（`task_id == null`）绝不按 Agent 排列组合预建，而是采用**「三层按需生成模型」**，兼顾内核零配置衍生与业务语义表达：

| 层级 | 创建主体 | 数量级 | 解决的语义需求 | 典型例子 |
| :--- | :--- | :--- | :--- | :--- |
| **L1 · 内核零配置衍生** | 编译器 / Loader 自动生成 | 单 Agent → `0` 个；多 Agent → 默认仅 **`1` 个全员协作频道**（`#general`） | 覆盖绝大多数基础协作场景，彻底杜绝排列组合爆炸 | `tau_retail`（1 客服 → 0 协作频道）；`cooperbench`（2 开发者 → 自动得 1 个 `#general` + 2 个 Task Channel，零手写频道） |
| **L2 · 场景静态语义声明** | 场景作者（可选覆盖/补充） | `0–3` 个 | 表达**制度性隔离**（谁不能看）、**职能分工**（不打扰其他组）、**静默值守**（`mention_only`）或**系统事件入口**（`alerts`） | `science_virtual_lab` 的 `lab-bench`、`review-desk (mention_only)`；`openlibrary` 的 `alerts` |
| **L3 · 运行期按需拉群** | Agent 运行时调用 `channel open` | 按实际交互按需产生（同成员集合复用、受配额限制） | 替代预建 $\binom{N}{2}$ 私聊/小群：需要跨任务私下对齐或临时拉专项组时按语义动态建群 | `DataAnalyst` 临时拉 `CompEngineer` 对齐特征；`Maintainer` 私聊 `SuperLib` 确认高危合并 |

- **单一开关控制（无冗余）**：L3 统一由场景配置字段 `adhoc_channels: "off" | "shared_peers" | "any"` 控制（文档需清晰说明各档语义与越过信息墙的风险；默认设为 `"off"`，避免静默击穿隔离型实验，需自由拉群时显式配置）。

### 4.4 双平面权限治理与权责边界（D2.5 · 已确认）

`WorldGateway`（资源能力面）与 `Channel`（上下文可见面）解耦后，严格区分**平台内核不变量**与**场景配置/实验语义问题**，平台不越界兜底：

| 议题 | 归属 | 平台职责（精确最小边界） | 平台不做 |
| :--- | :---: | :--- | :--- |
| **互不提权** | 平台内核不变量 | 进频道 / `@mention` 永不自动赋予 `World` 权限；拥有相同资源权限亦不自动打通频道聊天 | — |
| **系统消息不代展开受限正文** | 平台内核不变量 | 控制面写入 `Channel` 的状态转移/系统事件消息只写结构化状态与资源 ID，绝不代为展开受限 `World` 正文；读取正文一律按个人身份过 `WorldGateway` | — |
| **工作流死锁 / 盲审**（门禁或审签缺 `World` 权限） | 场景配置问题 | `maslab validate` 在编译展开 Core IR 后做跨平面静态检查，输出明确可定位的 **Warning** | 不在运行期自动提权兜底；不硬阻塞刻意构造的压力测试 |
| **经频道转述泄密 / 代理人越权** | 场景语义 / 实验本身 | `WorldGateway` 守住硬访问边界 + 全量轨迹可观测；编译期可在私有文档与多人频道并存时给出轻量提示 | 不在运行期审查或拦截聊天，不干预 Agent 自主博弈 |

### 4.5 控制面 `Event` 机制详解（D2.6 · 已确认）

**架构定位**：`Event` 不是第 4 个底层业务原语，而是**控制面的外部环境驱动器（Environment Clock & Trigger Engine）**——负责把现实世界中“不由被测 Agent 发起，而是由时间推移、外部用户、上游系统或后台流水线自发产生的变化”注入 Playground。

#### 1. 触发器（Trigger：3 类，彻底移除 `file` 触发器）
| 触发器 | 声明结构 | 语义与 v3 变化 |
| :--- | :--- | :--- |
| **`at`** | `{"type": "at", "seconds": 60}` | 基于实验活跃时钟触发（沿用 `blocking: true` 默认，防止未来定时事件未到前提前退出） |
| **`world`** | `{"type": "world", "op": "...", "params": {...}}` | 经 `WorldGateway` 只读求值，统一覆盖 `db.exists` / `doc.exists` / `ws.exists` 与 L2 `@guard`/`@query`（**彻底取代旧 `file` 触发器**） |
| **`task`** | `{"type": "task", "template"?: "...", "tag"?: "...", "state"?: "...", "phase"?: "...", "count_gte"?: 1}` | 经 `TaskEngine` 求值；因 `Task` 已脱离业务 `Channel`，**移除旧的按 `channel` 过滤**，改按任务本质属性（`template` / `tag` / `state` / `phase`）过滤 |

*(注：不做 `channel` 聊天正则触发器，避免用非结构化聊天文本驱动系统规则；后续若需 SLA 超时，可直接在 `task` / `world` 触发器上叠加可选 `after_seconds` 持续时长，无需新增触发类型。)*

#### 2. 动作（Action：3 出口 4 动作，彻底移除 `file_write`）
所有事件动作以 **`system` 身份**按序执行（不受 Agent RBAC 拦截，但仍受 Schema、乐观锁与 `@invariant` 保护），与「3 原语 + 2 管道」严格同构：

| 对应出口 | 动作类型 | 语义与 v3 变化 |
| :--- | :--- | :--- |
| **驱动 `World`**（经 `WorldGateway`） | `world_call` | 统一承载批量注数（`payload_src` 直接解析注入参数）、动态投放公共/私有文档（`doc.create`，**直接取代旧 `file_write`**）与工作区产物提交（`ws.submit`），全量走网关审计与不变量 |
| **驱动 `Task`**（经 `TaskEngine`） | `task_create` / `task_transition` | `task_create` 沿用 `assignee` / `eligible` 互斥与 `on_activate` 懒建 Task Channel 链路；新增 `task_transition` 支持系统自动升级、取消或关闭任务 |
| **驱动 `Channel`**（经 `Channel` 管道） | `channel_send` | 向指定协作频道（如 `#general`、`alerts`）或已激活的 Task Channel 发送系统外部通知（遵守 D2.5，平台绝不代展开受限正文） |

#### 3. 幂等、重复触发与“确定性后台 Bot”边界
- **步骤级幂等与断点恢复**：沿用按 `(event_id, fire_no, step_idx)` 落盘回执，中断恢复不重复建单或重复注数；
- **重复控制**：默认 `max_fires: 1`；多次触发场景通过 `max_fires` + `cooldown_seconds` 防刷屏；
- **覆盖确定性后台 Bot 闭环**：借助 `world` / `task` 触发器 + `world_call` / `task_transition` / `channel_send`，可自然模拟现实中的自动化 CI / 校验 Bot / 异步索引作业，无需额外引入“非 LLM Agent”原语。

- [x] **D2.6 已确认**：采纳 3 触发器（`at` / `world` / `task`）× 4 动作（`world_call` / `task_create` / `task_transition` / `channel_send`），移除旧 `file_write` / `file` 触发器，兼顾确定性后台响应闭环。

> **状态**：✅ 已封板（D3.1–D3.4 全部确认）

### 5.1 v3 场景目录与顶层契约（统一收口）

废除 v2 分散的 `public/`、`channels/`、`sources/` 目录以及顶层 `groups`、`outputs` 样板字段，所有资源统一收敛到 `world/`：

```text
scenarios/<name>/
├── scenario.json              # schema_version: "3.0"（精简声明面）
├── world/                     # 一切可交互资源的唯一目录
│   ├── public/                # → 自动衍生为全员只读 world.documents（可选）
│   ├── private/<Agent>/       # → 自动衍生为仅该 Agent 只读的 world.documents（可选）
│   ├── docs/                  # → 显式配置的受控文档种子（可选）
│   ├── workspaces/<ws_id>/    # → 受控本地工作区种子（代码仓 / 数据集，可选）
│   ├── *.sqlite / seed.sql    # → 结构化数据库（可选）
│   └── handler.py             # → L2 WorldHandler 领域动作与不变量（可选）
└── events/                    # 控制面外部事件载荷（仅 EventEngine 可读，可选）
```

**`scenario.json`（`schema_version: "3.0"`）顶层结构**：
- **必填核心**：元信息（`schema_version` / `id` / `version` / `title` / `description` / `license`）+ `config.agents` + `config.tasks`（或 `task_templates` + `events` 动态建任务）；
- **按需可选**：`config.world`、`config.channels`、`config.default_channel`、`config.adhoc_channels`、`config.task_machine`、`config.events`、`config.briefing`（纯业务背景）。

### 5.2 五条确定性展开规则（DSL → Core IR）

所有简写都在加载/校验期一次性**确定性展开**为严格正交的 Core IR（通过 `maslab validate <dir> --resolved` 可完整审查展开结果），引擎运行期零隐式猜测：

#### 规则 1：主体选择器与 `Group` 自动衍生
- 取消顶层 `groups` 声明；Loader 从 `agents[].groups` 自动收集有效组名；
- `{"name": "Support", "count": 3}` 自动展开为 `Support_1`..`Support_3`，并自动形成同名隐式组 `Support`；
- 校验 `Agent` 名、同质池名与 `Group` 名在同一命名空间内互不重名；支持免前缀选择器（如 `"DevA"` / `"reviewers"` / `"Support"` / `"*"`），同时兼容显式 `"agent:*"` / `"group:*"`，展开至 Core IR 时统一归一化为标准显式前缀。

#### 规则 2：`World` 目录约定 + 数据库基线自动展开
- **目录约定**：
  - `world/public/<rel>` → 自动注册为 `doc_id: "public/<rel>"`、`read_by: ["*"]`（只读）；
  - `world/private/<Agent>/<rel>` → 自动注册为 `doc_id: "private/<Agent>/<rel>"`、`read_by: ["agent:<Agent>"]`（若 `<Agent>` 为同质池名，自动展开为该池只读）；
  - 若 `world.documents.items` 对同一 `doc_id` 写了显式策略，则显式配置覆写默认条目。
- **数据库基线（`world.database.defaults`）**：
  - 支持 `defaults: {"read_by": [...], "concurrency": {...}}`；**禁止在 `defaults` 中放任何写权限**（Secure by Default）；
  - Loader 内省 SQLite Schema 将全部业务表展开继承 `defaults`，`tables.<t>` 仅需写有差异的表（如乐观锁列或显式 `"read_by": []` 关读）。

#### 规则 3：`Channel` 自动衍生与去重补充（D3.2 · 已确认）
- **Task Channel**：永远免手写，由任务首次激活时按需 1:1 自动创建（见规则 4）；
- **协作 Channel（`task_id == null`）**：
  - 单 Agent 场景：默认不生成协作频道；
  - 多 Agent 场景（`>= 2`）：无论是否显式声明 `channels`，内核均隐式补充全员基础频道 `#general`（`wake_mode: "all"`），并自动**去重**（若作者已显式声明同名 `general` 或全员覆盖频道，则以作者显式配置为准，不重复建群）；
  - 若隔离型实验确需彻底禁掉默认全员频道，显式声明 `default_channel: false` 即可；
  - `adhoc_channels` 独立控制 L3 运行期动态拉群策略（默认 `"off"`）。

#### 规则 4：`Task` 互斥分支统一生命周期与精简 `task_machine`
- **统一 `Task ↔ Task Channel` 链接（消灭双分支割裂，D3.4）**：
  - `assignee`（定向激活）与 `eligible`（自主竞争认领）在声明上互斥（省略时单 Agent 默认定向指派，多 Agent 默认 `eligible: ["*"]`）；
  - **运行时统一单一链路**：**所有任务一律先创建为内核 `Task` 对象**，`Task Channel` 不在创建时抢先建空频道，而是**统一在 `Task` 首次进入 `active` 相位时由同一个 `on_activate(task)` 钩子懒实体化**：
    - `eligible` 分支：创建 `Task`（`phase = unassigned`，`channel_id = null`）→ 进入待领队列 → 某 Agent 竞争 `claim` 进入 `active` → 触发 `on_activate` → 实体化 1:1 `Task Channel`、写入根说明、加成员并唤醒；
    - `assignee` 分支：创建 `Task` 后由控制面原子完成初始认领直接进入 `active` → 触发**同一个 `on_activate`** → 实体化 1:1 `Task Channel` 并唤醒负责人；
  - **严格按需拉人（Minimal-Need Membership）**：绝不把场景全员预先塞进 Task Channel；仅在真正触及某角色时将其加入：
    - 首次 `on_activate`：仅拉入当前 `assignee`（以及该初态显式声明的 `wake` 目标）；
    - 状态迁移（如进入 `in_review`）：按需将目标状态的 `wake` 角色（如 `Reviewer`）拉入该 Task Channel；
    - 协作中显式 `@mention` / 邀请（受通信边界约束）：按需加入。
  - **执行者（`assignee`）变更时的双层策略（区分「责任/唤醒」与「成员留存」）**：
    - **责任与默认唤醒（永远严格替换）**：`assignee` 从 `A` 变为 `B`（无论经 `release → claim` 还是改派）时，系统立刻把执行权、`by: ["assignee"]` 迁移权限与常规进度唤醒权严格切换给 `B`，保证 `A` 不会误触发或抢活；
    - **频道成员留存（默认增量静默保留 + 可选严格替换）**：
      - 默认 `member_policy: "retain"`：保留前任 `A` 在频道内但降级为**静默参与者（仅被新任 `@mention` 时才唤醒）**——既不打扰 `A`、不浪费轮次，又保留了真实协作中“新老负责人交接答疑”的自然语义与前序历史；
      - 可选 `member_policy: "strict_replace"`：供盲测/撤换保密场景显式开启，一旦 `A` 失去 `assignee` 身份（且不在后续状态机介入角色中），控制面同步将其从 Task Channel 移出，截断后续消息可见性。
- **不新增 `workflow.preset`，保持唯一 `task_machine`（D3.3）**：
  - 避免引入隐藏状态名与动作名的黑盒预设；省略 `task_machine` 即默认 3 态（`open → claimed → done`）；
  - 需要审签或多阶段流转时直接显式写 `task_machine`，但通过紧凑语法（如 `"from"` 允许单字符串 `"open"` 等价于 `["open"]`、常见基础边可简洁声明）压缩样板，同时支持显式标量参数绑定（`{"op": "has_verified_experiment", "params": {"ref_id": "$task.id"}}`）。

#### 规则 5：`briefing` 去胶水化与自动环境契约生成
- 控制面直接从展开后的 Core IR 自动生成结构化环境契约（角色身份、获权的 `World` 文档/表/动作/工作区、任务状态机与可执行转换、所在协作频道与唤醒规则）；
- `briefing` 回归只写纯业务背景与目标，告别手工复述工具命令和目录映射。

### 5.3 真实场景试写对比（Before vs After）

#### 示例 A：`cooperbench`（v2: 63 行 → v3: ~28 行；零 `groups`、零手写 `channels`、零 `outputs`）
```json
{
  "schema_version": "3.0",
  "id": "cooperbench",
  "version": "2.0.0",
  "title": "CooperBench Jinja translation features",
  "description": "Two developers implement separate i18n features for pallets/jinja and coordinate integration.",
  "license": "MIT",
  "config": {
    "briefing": "在各自独立的 Jinja 工作区实现分配给你的特性，在默认协作频道与队友对齐共享接口与改动位置，通过测试后将完整 Git diff（.patch）与测试报告提交至工作区产物库。",
    "agents": [
      { "name": "DevA", "role": "负责 translation caching 特性的 Jinja 开发者" },
      { "name": "DevB", "role": "负责 translation version management 特性的 Jinja 开发者" }
    ],
    "world": {
      "workspaces": {
        "jinja": {
          "src": "world/workspaces/jinja",
          "mode": "isolated_copy",
          "artifacts": { "submit_by": ["*"], "read_by": ["*"], "allowed_extensions": [".patch", ".md"] }
        }
      }
    },
    "tasks": [
      { "assignee": "DevA", "title": "Implement translation caching", "instruction": "阅读私有需求文档，实现特性并提交 DevA.patch 与测试报告。" },
      { "assignee": "DevB", "title": "Implement translation version management", "instruction": "阅读私有需求文档，实现特性并提交 DevB.patch 与测试报告。" }
    ]
  }
}
```
> **自动展开**：`world/public/repository.md` → 全员只读文档；`world/private/DevA|DevB/feature.md` → 私有只读文档；自动衍生 1 个 `#general` 协作频道 + 2 个定向激活的 Task Channel。

#### 示例 B：`tau_retail_fulfillment`（v2: 239 行 → 骨架缩减 ~60%；零 `groups`、零 `channels`、5 表重复权限缩成 1 行基线）
```json
{
  "schema_version": "3.0",
  "id": "tau_retail_fulfillment",
  "version": "3.0.0",
  "title": "τ-retail Customer Support & Fulfillment Desk",
  "description": "Authentic τ-retail customer support scenario with live SQLite store and 15 official tools.",
  "license": "MIT",
  "config": {
    "briefing": "严格依据零售政策文档处理客户工单：先核验客户身份，再查库核对资格并执行合规操作或人工升级，每单结案前将处理记录追加至 ticket_log 文档。",
    "agents": [
      { "name": "Support", "count": 1, "role": "在线零售客服代表" }
    ],
    "world": {
      "handler": "world/handler.py",
      "database": {
        "db": "world/retail.sqlite",
        "defaults": { "read_by": ["*"] },
        "tables": {
          "users":  { "concurrency": { "mode": "none", "version_column": "revision" } },
          "orders": { "concurrency": { "mode": "none", "version_column": "revision" } }
        }
      },
      "documents": {
        "items": {
          "ticket_log": { "initial_content": "# Ticket Log\n", "read_by": ["*"], "append_by": ["Support"] }
        }
      }
    },
    "task_templates": {
      "support_ticket": {
        "eligible": ["Support"],
        "title": "[Ticket #{ticket_no}] {title_excerpt}",
        "instruction": "客户原始诉求：\n> {verbatim_request}"
      }
    },
    "tasks": [ "..." ],
    "events": [ "..." ]
  }
}
```
> **自动展开**：`world/public/retail-policy.md` → 全员只读文档；`count: 1` → 0 协作频道纯 Task Channel 运行；`--num-agents 3` 扩展为 3 名客服时自动形成 `Support` 池自主竞争 `claim` 并默认衍生 1 个 `#general`。

#### 示例 C：`openlibrary_sampled` 精简效果预览
- 58 行 5 表重复 `read_by` → `defaults: { read_by: ["*"] }` + 3 行乐观锁覆写；
- 50 行审签状态机 → 直接显式编写紧凑 `task_machine`（零隐藏预设，约 15 行）；
- 2 个仅作文件夹用的假单人频道（`super_librarians`、`data_eng`）直接删除，报告统一归入 `world.documents.collections.reports`。

### 5.4 编译期四阶段校验管线（`maslab validate`）
1. **DSL 语法与目录检查**：拦截旧版 `public/`、`channels/`、`sources/` 混淆与符号链接/路径穿越；
2. **确定性 Desugaring**：展开为标准 Core IR，提供 `maslab validate <dir> --resolved` 供审查；
3. **跨平面静态校验（对齐 D2.5）**：
   - **Error（阻断）**：未定义主体引用、Agent/Group 命名空间冲突、`database.defaults` 违规含写权限、非法状态机/事件引用；
   - **Warning（提醒不兜底）**：工作流门禁无参与方可满足（死锁风险）、审签人缺产物读权限（盲审风险）、私有文档与共享频道并存提示；
4. **L2 Handler 静态与隔离子进程冒烟**：校验移除旧 `self.files("channels/...")` / `self.tasks` 用法。

### 5.5 Point 3 决策收口
- [x] **D3.1 无前缀统一选择器**：已确认允许免前缀直接写（全局命名空间不冲突 + 兼容显式前缀）。
- [x] **D3.2 默认全员频道**：已确认多 Agent 显式写 `channels` 时仍隐式补充 `#general` 并去重（支持 `default_channel: false` 显式关闭）。
- [x] **D3.3 取消 `workflow.preset`**：已确认仅保留唯一的 `task_machine`（省略即默认 3 态），用紧凑显式语法减样板，不引入黑盒审签预设。
- [x] **D3.4 统一 `Task ↔ Task Channel` 生命周期与成员变更**：已确认先建 `Task`、`on_activate` 懒建频道并严格按需拉人，执行者更新采用「责任/唤醒严格替换 + 成员默认静默增量保留（可选 `strict_replace`）」。

---

## 六、Point 4：代码重构路径、模块影响面与迁移计划

> **状态**：✅ 已封板（D4.1 确认零旧版干净切换，无兼容层、无 fallback；进入 M1–M5 编排实施）

### 6.1 `maslab/` 6 层逐包影响面矩阵（保持无环 DAG 依赖不变）

当前 `maslab/` 约 2.0 万行代码、已具备清晰的 6 层无环结构，v3 重构将在**不破坏层级边界（`test_layer_boundaries` 持续全绿）**的前提下，重点做**减法与收口**：

| 架构层 | 包目录 | 具体改动文件与职责变化 | 改造量 |
| :--- | :--- | :--- | :---: |
| **L1 · 契约与配置** | `maslab/protocol/` | • `agents.py`：同质池（`count > 1`）自动形成同名组、全局命名空间防重名、免前缀选择器归一化<br>• `task_machine.py`：紧凑语法（`"from"` 支持单字符串）、`member_policy`（`retain` / `strict_replace`）、单向 `world` 门禁参数绑定（`$task.id` / `$actor`），**移除 `file` 门禁**<br>• `tool_protocol.py`：新增 `channel-open`（L3 `adhoc_channels`），精简 `create`/`list` 去掉必填 `channel`<br>• 新增 `ir.py`：显式定义 v3 Core IR 数据契约 | 中 |
| **L2 · 协作客户端** | `maslab/raft/` | • `client.py`：**不再依赖 `create_thread` / `threads` / `thread_followers`**；Task Channel 与协作 Channel 全部复用标准 Raft Channel + Membership API（净减法） | 低 |
| **L3 · 运行环境** | `maslab/runtime/` | • `environment.py` / `env_admin.py`：**大减法**——移除 `ensure-channel` 共享目录、`maslabh*` 频道组、`maslabpub` 公共写、`prepare_sources` ACL、`check_source_originals` 与后台 `sync_shared`<br>• 新增每 Agent 独立私有沙盒根目录（固定 `cwd`）+ 受控投影挂载点 `$WORKSPACE/<ws_id>/`（`readonly` ACL / `isolated_copy` 私有副本）<br>• `tools.py`：适配 `channel open` 与 `world ws.*` | 中高 |
| **L3 · 受控世界** | `maslab/world/` | • 新增 `l1/workspaces.py`：`WorkspaceStore` + `WorkspaceProvider`（`ws.list` / `ws.submit` / `ws.artifacts` / `ws.read` / `ws.fetch`、防符号链接/穿越、乐观锁、SHA-256 归档）<br>• `l1/database.py` & `gateway.py`：新增 `database.defaults`（禁写权限）与自动内省展开、自动扫描注册 `world/public/` 与 `world/private/<Agent>/`<br>• `l2/facades.py` / `handler.py` / `provider.py`：**移除 `self.files("channels/...")`、`self.tasks` 与 `TaskView`**；新增只读 `self.workspaces`；移除 `.events/` 隐式读取<br>• `tooling/validator.py` / `scaffold.py`：适配新 `self.workspaces` 并拦截已移除旧接口 | 高 |
| **L3 · 工作流引擎** | `maslab/workflow/` | • `tasks.py`：脱离必填 `channel_id` 与 `thread_id`；实现 `assignee` / `eligible` 互斥、`on_activate` 懒建 Task Channel（严格按需拉人）与执行者更新双层策略（责任/唤醒严格替换 + `retain` / `strict_replace`）<br>• `events.py`：**移除 `file` 触发器与 `file_write`**；`task` 触发器改按 `template` / `tag` / `state` / `phase` 过滤；新增 `task_transition`；`world_call` 直接解析 `payload_src` 注入 `params` | 高 |
| **L4 · 装载与观测** | `maslab/scenario/` & `maslab/observability/` | • `scenario/package.py` & `loader.py`：升级 `schema_version: "3.0"`，移除 `public/`/`channels/`/`sources/`/`outputs` 校验，落地 5 条确定性 Desugaring 与跨平面静态检查 Warning（D2.5）<br>• `observability/observer.py` & `report.py`：移除 `thread_id` / `parent_channel_id` 嵌套，统一按 `channel_id` + `bound_task_id` 记录；`resource.service_called` 覆盖 `doc.*` 读写与 `ws.submit` 审计 | 中 |
| **L5 · 主控制器** | `maslab/engine/` | • `controller.py`：**大瘦身**——移除 Thread 发现、移除 `roots`/`non_root` 过滤、移除父频道 `is_claim_check_only` 特判、移除 `_sync_files_safe`；改为平级 `(Agent, Channel)` 调度、轻量队列领单轮与系统消息单一白名单格式化出口（守住 D2.5）<br>• `prompt.py`：从 Core IR 自动生成结构化环境契约（私有/公共文档、表/动作、工作区、任务与频道），`briefing` 回归纯业务背景<br>• `tool_router.py`：移除 Thread 解析，新增受 `adhoc_channels` 门控的 `channel open` 与互不提权校验 | 高 |
| **L6 · CLI & 可视化** | `maslab/cli/` & `trace_viewer/` | • `cli/scenario_cmd.py`：新增 `maslab validate --resolved` 打印展开后的 Core IR 与跨平面 Warning<br>• `trace_viewer/trace-model.js`：向后兼容读取历史 v2 轨迹，同时清晰展示 v3 Task Channel / 协作 Channel / `ws.*` 与 `doc.*` 读写事件 | 低中 |

### 6.2 分阶段实施里程碑（M1 → M5，自底向上可独立验收）

| 里程碑 | 改造范围 | 核心交付物 | 验收门禁（Definition of Done） |
| :--- | :--- | :--- | :--- |
| **M1 · 受控世界与沙盒底座** | `maslab/world/` + `maslab/runtime/` | `ws.*` 5 原语、`world/public` & `private` 自动注册、`database.defaults`、剥离 `self.files`/`self.tasks`、独立沙盒 `cwd` + 工作区投影 | `WorldGateway` 与 `RunEnvironment` 单测全绿；macOS/Linux 权限探针验证沙盒无法访问控制面 `world/` 与他人副本；`ws.submit` 符号链接/越权/乐观锁/不变量测试通过 |
| **M2 · 管道与工作流内核** | `maslab/protocol/` + `maslab/workflow/` + `maslab/raft/` | v3 Core IR、紧凑 `task_machine` + 单向门禁绑定、独立 `Task` + `on_activate` 懒建 Task Channel + 按需拉人与 `retain`/`strict_replace`、纯化后的 `EventEngine` | `protocol` / `tasks` / `events` 单测全绿；覆盖定向激活、多 Agent 队列竞争 `claim` 原子占位、`release → claim` 频道复用与前任静默降级、`task_transition` 与 `payload_src` 注入 |
| **M3 · 展开器与主控制器合拢** | `maslab/scenario/` + `maslab/engine/` + `maslab/cli/` | 5 条 Desugaring、`validate --resolved` 与跨平面 Warning、无 Thread 平级调度、轻量领单轮、`adhoc_channels` 门控、自动契约 Prompt、系统消息最小暴露收口 | `test_layer_boundaries` 6 层无环校验全绿；端到端无头冒烟跑通 0 协作频道单 Agent 与多 Agent（Task Channel + `#general`）两类基础用例 |
| **M4 · 4+1 官方场景迁移与回归** | `scenarios/*` | 按复杂度递增迁移：`scenario_template` → `tau_retail_fulfillment` → `cooperbench` → `openlibrary_sampled` → `science_virtual_lab` | 全部场景通过 `validate --resolved` 与 `validate-handler` 且无未预期 Warning；完成 `tau_retail`、`openlibrary_sampled` / `science_virtual_lab` 无头实跑回归 |
| **M5 · 可观测、文档与图同步** | `observability/` + `trace_viewer/` + `README.md` + `docs/` | 适配 v3 轨迹展示（兼容旧 v2 轨迹）、重写契约文档与平台/场景 SVG | 历史 v2 轨迹可正常回放；新 v3 Run 经 `maslab trace` / `view` / `report` 一次 `ready`；README 与架构图全量同步 |

### 6.3 关键工程风险与针对性防护

1. **Root Helper（`env_admin.py`）跨平台隔离风险**：macOS（`chmod +a`）与 Linux（`setfacl`）权限模型有差异；M1 阶段必须保留并升级反向隔离探针测试，确保只读数据集与独立副本投影下，Agent 既能流畅跑 `git`/`python`，又绝对无法读取控制面 `world/` 或其他 Agent 的沙盒副本。
2. **轻量领单轮防跑偏**：取消父频道 `CLAIM_CHECK` 后，多 Agent 竞争 `claim` 的轻量领单轮只注入待领任务摘要与 `task claim` 工具（不注入 `world` 与业务工具），严格执行 `max_claims_per_turn` 原子占位，抢单成功即切入该任务的 Task Channel。
3. **系统消息最小暴露的硬防护（D2.5）**：在 `engine/` 层建立**唯一系统消息格式化入口**，仅允许传入白名单元数据字段（状态名、角色名、资源 ID/任务 ID），从代码结构上根除控制面无意将受限 `World` 正文拼入多人频道的可能。

### 6.4 Point 4 已拍板决策（D4.1）
- [x] **D4.1 v2 → v3 切换策略**：采用**零旧版干净切换**——内核与场景均仅支持 `schema_version: "3.0"`，不保留任何 v2 兼容代码或 fallback（遇到 `"2.0"` 或已移除的旧字段/目录直接报错退出）；仅 `trace_viewer/` 保留向后读取历史 v2 `runs/` 轨迹文件以便新旧对比评测。

---

## 七、M1–M5 详细工程契约与多 Worker 编排规范（供 Grok Worker 严格遵循）

> **跨 Worker 铁律**：
> 1. **严格遵守 6 层无环 DAG**（以 `tests/test_layer_boundaries.py` 为准）：`protocol`（仅纯 stdlib）→ `raft` / `runtime` → `world` / `workflow` / `observability` → `scenario` → `engine` → `cli`；`world` 内 `store`/`concurrency` ← `l1`/`l2` ← `gateway` ← `tooling`；`world/l2` 内 `types` ← `facades` ← `handler` ← `provider`。
> 2. **零旧版、零 fallback**：删除旧接口/旧字段时直接干净移除，严禁保留 `if v2:` 兜底分支或隐式回退。
> 3. **文件所有权互斥**：并行 Worker 仅允许修改其 Spec 明确授权的文件范围。

### 7.1 M1-A (`maslab/world/` + `maslab/world_sdk.py`) 精确契约
1. **新增 `maslab/world/l1/workspaces.py`**：
   - 配置 `world.workspaces.<ws_id>` 字段白名单：`src`（可选，相对 `world/workspaces/` 路径；省略则为空目录工作区，供外部/自由产出场景如 `cooperbench` 使用）、`mode`（`"readonly" | "isolated_copy"`，必填）、`access_by`（选择器列表，默认 `["*"]`）、`description`（可选）、`artifacts`（可选交付桶：`submit_by`、`read_by`、`allowed_extensions`、`max_bytes` 默认 `4*1024*1024`、`overwrite_policy`: `"owner_only" | "versioned" | "deny"` 默认 `"owner_only"`）。
   - `WorkspaceStore`：控制面独占目录 `runs/<Run>/world/artifacts/` 与元数据 SQLite `runs/<Run>/world/.workspaces.sqlite`（`0700`）；保存每个提交产物的 `workspace_id`、`artifact_id`、`owner`、`rev`、`size_bytes`、`sha256`、`summary`、`created_at`、`updated_at`、`rel_blob_path`。
   - `WorkspaceProvider`（实现 `WorldProvider` 接口），提供 5 个操作：
     - `ws.list`（只读）：返回调用方获权工作区清单（含投影路径、模式、描述及 `artifacts` 策略）；
     - `ws.submit`（可写）：参数 `workspace`, `src_path`, `artifact_id`, `summary?`, `expected_rev?`；从调用方沙盒目录安全打开常规文件（`O_NOFOLLOW` 防符号链接/路径穿越），校验 `submit_by`、扩展名、大小上限、`overwrite_policy`、乐观锁 `expected_rev` 及全局 `@invariant`，原子写入归档并记录 `target_keys` 与 `mutated=True`；
     - `ws.artifacts`（只读）：参数 `workspace?`, `prefix?`；按 `read_by` 过滤返回产物元数据列表；
     - `ws.read`（只读）：参数 `workspace`, `artifact_id`, `offset?`, `limit?`；按 `read_by` 鉴权并分片返回文本产物；
     - `ws.fetch`（只读 `mutated=False`，写调用方自己沙盒）：参数 `workspace`, `artifact_id`, `dst_path`；按 `read_by` 鉴权后将归档产物安全写入调用方私有沙盒内指定相对路径（防穿越与符号链接）。
   - 为运行时提供 `projection_specs(actor_names_by_id, groups_by_agent)`：返回每个 Agent 应挂载的只读工作区列表与独立副本工作区列表，供 `RunEnvironment` 投影（不直接耦合 `maslab/runtime/`）。
2. **目录约定自动注册到 `world.documents`**（`maslab/world/l1/documents.py` & `gateway.py`）：
   - 扫描场景模板 `world/public/**/*` → 自动生成只读 `items`（`doc_id = "public/<rel>"`，`read_by: ["*"]`）；
   - 扫描 `world/private/<owner>/**/*` → `<owner>` 必须为合法 Agent 名或同质池名；自动生成只读 `items`（`doc_id = "private/<owner>/<rel>"`，`read_by: ["agent:<owner>"]` 或 `["group:<owner>"]`）；
   - 若 `world.documents.items` 对同一 `doc_id` 显式配置策略，显式项覆盖自动衍生项；系统调用 `doc.create`（`actor["is_system"]`）允许动态投放新的公共或私有受控文档。
3. **`world.database.defaults`（`maslab/world/gateway.py` & `l1/database.py`）**：
   - `database` 新增可选 `defaults`（仅允许 `read_by` 与 `concurrency`；若出现 `write_by`/`insert_by`/`update_by`/`delete_by` 直接抛 `RegistryError`）；
   - 当配置 `defaults` 时，内省 SQLite Schema 自动展开全部业务表（排除 `sqlite_*`）并按单表覆写合并；移除旧 SQL `database.invariants` 兼容分支。
4. **干净剥离 L2 `WorldHandler` 反向依赖（`maslab/world/l2/*` & `maslab/world_sdk.py`）**：
   - **彻底删除**：`WorkspaceFilesFacade`（`self.files`）、`TasksFacade`（`self.tasks`）、`TaskView`、`read_event_payload`，以及 `WorldGateway` 构造参数中的 `channel_dir_resolver`、`public_dir_resolver`、`task_views_resolver`；
   - **新增**：`WorkspacesFacade`（`self.workspaces`），提供只读 `exists(workspace, artifact_id)`、`meta(workspace, artifact_id)`、`read_text(workspace, artifact_id)`、`list(workspace=None, prefix=None)`；
   - `@guard` 仅接收普通标量参数与 `actor`（若签名标注 `actor`），严禁注入 `TaskView`；`scaffold.py` 与 `validator.py` 同步移除 `TaskStates` 与 `self.files`/`self.tasks`，转为校验 `self.workspaces` 与纯标量 `@guard`。

### 7.2 M1-B (`maslab/runtime/` + `maslab/protocol/tool_protocol.py`) 精确契约
1. **`maslab/runtime/env_admin.py` & `maslab/runtime/environment.py`**：
   - **彻底删除**：`ensure-public`、`ensure-channel`、`sync-shared`、`grant`/`revoke` 频道组、`maslabpub`、`maslabh*`、`prepare_sources`、`check_source_originals`、`place_document`、`EnvPaths`、`sync_files`；
   - **保留并固化 Linux 容器适配**：`dsh` 允许位于 `/Applications/DeepSeek Harness.app` 或 `/opt/deepseek-harness`，`useradd -c` 不含冒号，跨平台 `lsof` 查找；
   - **新增私有沙盒与工作区投影**：
     - `ensure-agent` 为每个 Agent 创建独立沙盒根目录 `runs/<Run>/sandboxes/<agent_id>/`（含 `workspaces/`、`tmp/`、`sessions/`），权限 `0700`（该 Agent 用户可读写 + lab 控制面用户经组/ACL 可读写，其他 Agent 零权限）；
     - `stage-workspace-ro`：将只读工作区目录暂存至 `runs/<Run>/workspaces_ro/<ws_id>/` 并仅对获权 Agent 授予只读遍历权限（`0550`/`0440` 或对应 ACL），不可写；
     - `stage-workspace-copy`：在获权 Agent 私有沙盒下初始化独立可写副本 `runs/<Run>/sandboxes/<agent_id>/workspaces/<ws_id>/`（`src` 存在时安全拷贝且不跟随符号链接，`src` 为空时建空目录）；
     - `AgentRun`：`cwd` 固定为 `sandboxes/<agent_id>/`；`dsh_home` 为 `sandboxes/<agent_id>/sessions/<channel_id>/`；`add_dirs` 仅包含该 Agent 获权的只读工作区目录列表（不再包含任何 `public/`、`sources/`、`channels/`）。
2. **`maslab/protocol/tool_protocol.py` & `maslab/runtime/tools.py`**：
   - `ACTIONS` 更新为：`("channels", "channel-open", "read", "send", "list", "create", "transition", "task-schema", "world")`；
   - `REQUEST_FIELDS` 新增 `members`, `topic`, `tag`, `tags`, `template`；`tools.py` 支持 `channel-open --topic <t> --members <a,b> --request-id <id>`，去掉 `list` / `create` 对 `channel` 的必填要求。

### 7.3 M2 (`maslab/protocol/` + `maslab/raft/` + `maslab/workflow/`) 精确契约
1. **`maslab/protocol/ir.py`（纯 stdlib）**：定义 v3 Core IR 规范结构（`agents`, `groups`, `channels`, `adhoc_channels`, `tasks`, `task_templates`, `task_machine`, `events`, `world`, `briefing`）。
2. **`maslab/protocol/agents.py`**：全局命名空间校验（Agent 名、同质池名、`Group` 名互不冲突）；同质 `count > 1` 自动创建同名逻辑组；`normalize_selector(raw, *, groups, agent_names)` 支持无前缀写法并归一化为 `agent:*` / `group:*` / `*`。
3. **`maslab/protocol/task_machine.py`**：`"from"` 支持单字符串或列表；新增 `member_policy: "retain" | "strict_replace"`（默认 `"retain"`）；`guard` 移除 `file` 类型，仅支持 `world` 谓词及显式标量参数模板（`"$task.id"`, `"$task.title"`, `"$task.status"`, `"$actor"`）与组合逻辑（`all_of` / `any_of`）。
4. **`maslab/raft/client.py`**：移除 `create_thread`、`threads`、`thread_followers`、`sync_native_task` 依赖；仅保留 Server / Agent / Channel / Member / Message 标准接口。
5. **`maslab/workflow/tasks.py`**：
   - Task 字段：`id`, `title`, `instruction`, `status`, `phase`, `assignee_agent_id`, `eligible`, `template`, `tags`, `channel_id`（初始 `None`）, `member_policy`, `historical_members`；
   - `assignee` 与 `eligible` 互斥；
   - 统一 `on_activate(task)`：首次进入 `active` 时懒创建 1:1 Raft Task Channel（写根说明为首条系统消息），按需加入 `assignee` 与当前状态 `wake` 角色；`release` 后频道静默留存，再次 `claim` 直接复用；
   - `assignee` 变更时：责任与默认唤醒严格切给新任；`member_policy == "retain"` 时前任留在成员中降级为仅 `@` 唤醒，`member_policy == "strict_replace"` 时移出频道。
6. **`maslab/workflow/events.py`**：仅支持 `at` / `world` / `task`（按 `template`/`tag`/`state`/`phase`/`count_gte`）3 触发器 × `world_call`（支持 `payload_src` + `payload_param` + `payload_format` 直接解析注入）/ `task_create` / `task_transition` / `channel_send` 4 动作；彻底删除 `file` 触发器与 `file_write` 动作。

### 7.4 M3 (`maslab/scenario/` + `maslab/engine/` + `maslab/cli/`) 精确契约
1. **`maslab/scenario/{package,loader,importer}.py`**：
   - 强制 `schema_version == "3.0"`，硬拒绝 `"2.0"`、顶层 `groups`/`outputs` 字段以及 `public/`/`channels/`/`sources/` 目录；
   - 实现 5 条确定性 Desugaring（含 D3.2 多 Agent 隐式补充 `#general` 并去重、`default_channel: false` 关默认大群）；
   - 实现跨平面一致性静态检查（返回结构化 `warnings: list[dict]`，检测工作流死锁/盲审/私有文档并存提示，不阻断不兜底）；
   - `maslab validate <dir> --resolved` 打印完整展开 Core IR 与 warnings。
2. **`maslab/engine/{controller,prompt,tool_router,lifecycle,repl,batch}.py`**：
   - 平级 `(Agent, Channel)` 调度，彻底删除 Thread、父频道 `CLAIM_CHECK`、`roots`/`non_root`、`_sync_files_safe`；
   - 独立轻量领单轮（仅展示匹配 `eligible` 的未领队列 + `task list`/`transition claim`，不注入 `world` 工具，严格 `max_claims_per_turn` 原子占位）；
   - 单一白名单系统消息格式化函数（严禁将受限 `World` 正文拼入频道消息）；
   - `tool_router.py` 实现受 `adhoc_channels`（`off` | `shared_peers` | `any`）门控的 `channel-open`，强制「互不提权」；
   - `prompt.py` 从 Core IR 自动生成结构化环境契约（角色、公共/私有文档、DB、工作区与 `ws.*`、任务动作、频道）+ Header 全局状态摘要。

### 7.5 M4–M5（场景迁移、可观测与远端实跑对比）
- **M4**：按 `scenario_template` → `tau_retail_fulfillment` → `cooperbench` → `openlibrary_sampled` → `science_virtual_lab` 全部干净迁至 `3.0`（无旧目录、无旧兼容）；
- **M5**：升级 `observability/` 与 `trace_viewer/`（保持向后兼容读取历史 v2 `runs/` 以便对比），全量同步 `README.md`、`docs/` 与架构 SVG；
- **Phase 6（远端实跑与对比）**：同步至 `root@10.26.6.88 -p 31830` 容器实跑各场景，并与 `/Users/rbnzzz/Documents/project/Context-server/runs/` 历史实验（`OLSampledRun1–4`、`TauRetailRun1–2`）输出定量与定性对比报告。

---

## 八、Implementation & Acceptance Status（M1–M5）

> 记录截至集成点 `v3-refactor` `34c0561` 的实施与验收。M5-B（本文、README、用户输入契约、场景目录说明、三张平台 SVG）在该集成点之上提交。数字来自各里程碑合并时的验收，不是本文档改动重新跑出来的。

| 里程碑 | 已合入提交 | 交付 |
| :--- | :--- | :--- |
| **M1 · 世界与沙盒** | `cb2ffeb`（world）、`ceba5af`（runtime） | 统一 `WorldGateway`、`ws.*`、`world/public` 与 `world/private` 自动注册、`database.defaults`、剥离 L2 对频道和任务的反向依赖；每 Agent 私有沙盒与工作区投影 |
| **M2 · 管道与工作流** | `606fa1c`（protocol、raft）、`dbb233c`（workflow） | v3 Core IR、无前缀选择器、紧凑 `task_machine`、懒建 Task Channel、`silent_members`、纯化后的 3×4 `EventEngine` |
| **M3 · 展开器与控制器** | `30a091a`（scenario）、`69b1021`（engine、cli） | 五条确定性展开、`validate --resolved`、跨平面 Warning、平级 `(Agent, Channel)` 调度、`__claim_queue__`、`adhoc_channels` |
| **M4 · 官方场景** | `73a6656`（template、tau、cooperbench）、`4a55059`（openlibrary、science） | 五个官方包与 `minimal_db_scenario.json` 迁到 `schema_version: "3.0"` |
| **M5-A · 可观测** | `e37d8fd` | 轨迹按扁平 Channel 记录；`trace_viewer` 能读 v3 轨迹，并保留读取历史 v2 `runs/` 的能力 |
| **M5-B · 文档与图** | 本变更 | README、用户输入契约、场景目录、三张平台 SVG 与本节状态 |

**验收门禁（合并时已通过）：**

- 内核测试 247 项，场景测试 13 项。
- 5 个场景目录加 1 个双文件示例全部 `validate --resolved`：`scenario_template`、`tau_retail_fulfillment`、`cooperbench`、`openlibrary_sampled`、`science_virtual_lab`，以及 `scenarios/scenario_template/examples/minimal_db_scenario.json --db scenarios/scenario_template/world/seed.sql`。
- 4 个带处理器的包通过 `validate-handler`：`scenario_template`、`tau_retail_fulfillment`、`openlibrary_sampled`、`science_virtual_lab`。`cooperbench` 没有 `world/handler.py`。
- `trace_viewer/check.py` 通过。
- 远端 Linux 容器已备好，供 Phase 6 实跑：`root@10.26.6.88`，SSH 端口 `31830`，仓库目录 `/root/Context-server`（Raft `13055`，解释器在该容器的虚拟环境中）。Phase 6 的现场对比运行尚未开始。

后续修复也已在 `34c0561` 的历史上：`fdac728`（scaffold 对接 v3 Agent 展开）、`b3d10a6`（guard 参数支持嵌套 JSON）、`af1edbe`（场景包允许 `examples/` 与 `scripts/`、`reports/`、`tests/` 并列）。
