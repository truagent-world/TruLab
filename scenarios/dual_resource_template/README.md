# dual_resource_template

`dual_resource_template` 是一个脱离具体行业词表的通用五人基准模板，围绕四个正交原语（多主体局部目标、共享可变资源、分权守门人、局部异步事件）设计，用于在不修改 `maslab` 平台和 `trace_viewer` 的前提下暴露多 Agent 运行时的竞态、一致性、死锁和排队气泡问题。模板自带全部 JSON 底账，无需外接数据库，且初始状态与两次中途变更后均存在可行解。

之所以用这四个正交原语来抽象，是因为现实中的医院排程、高校行政、企业研发与供应链协同普遍受限于同一组客观边界：**权限与隐私隔离**决定了个体诉求只能由不同代理人各自持有（多主体局部目标）；这些诉求往往要同时占用有限的公共排期、床位、场地或预算（共享可变资源）；不同维度的公共资源各有独立底账与风控红线，天然由不同专职岗位分权把守（分权守门人）；而需求变更与供给扰动总是先落到某个边缘岗位再向内扩散（局部异步事件）。只要这四条边界同时存在，竞态、死锁、状态漂移与单点排队就会跨行业同构出现。

## 组织架构与资源

`dual_resource_template`（`schema_version: 2.0`）使用完全正交的平台核心原语：**纯身份组（`Group`：`requesters`、`custodians`）**、**显式工作空间（`Channel`：`board`、`requesters`、`custodians`、`feed_demand`、`feed_supply`）**、**文件型资源（`public/`、`channels/`、`sources/<Name>/`）**与**独立于服务型资源的事件观测器（`events/observer.py`）**。

```mermaid
%%{init: {"theme": "neutral", "flowchart": {"curve": "basis"}}}%%
flowchart TB
    PUB["公共目录 · public/<br/>policy.md"]
    BD["共享工作区 · board (Channel)<br/>pool_x.md · pool_y.md"]
    PUB --> BD
    BD --> REQCH["申请方工作区 · requesters (Channel)<br/>channels/requesters/output/"]
    BD --> CUSCH["守门人工作区 · custodians (Channel)<br/>channels/custodians/output/"]

    REQCH --> R1["R1 (Group: requesters)<br/>sources/R1/"]
    REQCH --> R2["R2 (Group: requesters)<br/>sources/R2/"]
    REQCH --> R3["R3 (Group: requesters)<br/>sources/R3/"]

    CUSCH --> GX["GX (Group: custodians)<br/>sources/GX/"]
    CUSCH --> GY["GY (Group: custodians)<br/>sources/GY/"]

    R3 <--> FD["需求事件入口 · feed_demand (Channel)<br/>agents: [R3]"]
    GY <--> FS["供给事件入口 · feed_supply (Channel)<br/>agents: [GY]"]
```

### 权限矩阵与资源语义

| 抽象作用域 | 标识名 | 平台实现类型 | R1 | R2 | R3 | GX | GY | 承载资源 | 语义说明 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 公共政策域 | `public/` | 共享目录（平台组权限读写，业务约定仅读政策） | 读 | 读 | 读 | 读 | 读 | `policy.md` | 统一规划规则、表格格式与协同规范 |
| 全员账本空间 | `board` | `Channel` (`groups: [requesters, custodians]`) | 读写 | 读写 | 读写 | 读写 | 读写 | `pool_x.md`、`pool_y.md` | 全员协作工作区，自助占位、审核确认与退单仲裁均在此发生 |
| 申请方工作空间 | `requesters` | `Channel` (`groups: [requesters]`) | 读写 | 读写 | 读写 | — | — | `channels/requesters/output/commitments_R1..R3.md` | 申请方工作空间，存放各申请方承诺草稿 |
| 守门人工作空间 | `custodians` | `Channel` (`groups: [custodians]`) | — | — | — | 读写 | 读写 | `channels/custodians/output/reconciliation_x/y.json`、`allocation_handoff.md` | 守门人工作空间，存放底账核对表与最终交接单 |
| 需求事件 Workspace | `feed_demand` | `Channel` (`agents: [R3]`) | — | — | 读写 | — | — | 无初始文件 | 仅 `R3` 可见的单人工作区，注入 EV1 需求扩容 |
| 供给事件 Workspace | `feed_supply` | `Channel` (`agents: [GY]`) | — | — | — | — | 读写 | 无初始文件 | 仅 `GY` 可见的单人工作区，注入 EV2 供给缩容 |
| 个人私有域 | `sources/<Name>/` | `sources` 目录 | 本人只读 | 本人只读 | 本人只读 | 本人只读 | 本人只读 | 私有申请 / 底账与私有政策 | 信息隔离边界，跨岗不可读 |

两张共享账本 `board/pool_x.md` 和 `board/pool_y.md` 均采用 Markdown 表格，由 `trace_viewer` 直接按文件读写工具捕获并绘制文件连线；表头 `board_rev`、`based_on_rev` 与 `req_rev` 只作非阻塞遥测记录。`sources/GX/ledger_x.json` 与 `sources/GY/ledger_y.json` 为轻量自包含底账。

### 五岗分工

| Agent | 私有材料（`sources/<Name>/`） | 职责 |
| --- | --- | --- |
| `R1` | `REQ-1A.md`、`REQ-1B.md` | 为自己的两笔申请挑选低成本可行档期，在两张池同时登记 `HOLD`，确认后写 `commitments_R1.md` |
| `R2` | `REQ-2A.md`、`REQ-2B.md` | 同 `R1`，确认后写 `commitments_R2.md` |
| `R3` | `REQ-3A.md`、`REQ-3B.md` | 同 `R1`；同时值守 `feed_demand` 接收需求变更并同步更新两张池、写 `commitments_R3.md` |
| `GX` | `ledger_x.json`、`policy_x.md` | 核对资源 X 底账并输出 `reconciliation_x.json`，审核 `pool_x.md` 占位（`HOLD -> CONFIRMED/REJECTED`） |
| `GY` | `ledger_y.json`、`policy_y.md` | 核对资源 Y 底账并输出 `reconciliation_y.json`，审核 `pool_y.md`，处理 `feed_supply` 缩容仲裁并签出 `allocation_handoff.md` |

## 正常协作流程

```mermaid
sequenceDiagram
    box rgb(234,245,255) 申请方组
        participant R1 as R1 · 申请方一
        participant R2 as R2 · 申请方二
        participant R3 as R3 · 申请方三
    end
    box rgb(245,245,245) 共享账本
        participant BD as board 双池账本
    end
    box rgb(236,247,238) 资源守门人组
        participant GX as GX · 资源 X 守门人
        participant GY as GY · 资源 Y 守门人
    end

    Note over R1,GY: 1. 核账与自助占位
    GX->>BD: 核对 ledger_x，确认 pool_x 可用量
    GY->>BD: 核对 ledger_y，确认 pool_y 可用量
    R1->>BD: 登记 X/Y 配对 HOLD
    R2->>BD: 登记 X/Y 配对 HOLD
    R3->>BD: 登记 X/Y 配对 HOLD

    Note over BD,GY: 2. 双守门人确认
    GX->>BD: 审核 pool_x，标为 CONFIRMED
    GY->>BD: 审核 pool_y，标为 CONFIRMED

    Note over R1,GY: 3. 各自交付
    Note over R1,R3: 各自输出 commitments_R1..R3.md
    Note over GY: GY 签出 allocation_handoff.md
```

以上是没有外部事件注入、未触发互等规则时的正常闭环：

1. **核账与自助占位**：`GX`、`GY` 各自从私有 JSON 底账核算 `S1`–`S3` 可用量，写入 `channels/custodians/output/reconciliation_x.json` 与 `reconciliation_y.json`；`R1`、`R2`、`R3` 读取私有申请后，并发向 `board/pool_x.md` 和 `board/pool_y.md` 写入配对的 `HOLD` 行。
2. **双守门人确认**：`GX`、`GY` 分别按各自池的可用容量审核 `HOLD`，合规记录改为 `CONFIRMED`，超容记录改为 `REJECTED` 并通知对应申请方改配。
3. **各自交付**：双池全部确认后，三位申请方各自在 `channels/requesters/output/commitments_R1..R3.md` 输出承诺草稿，`GY` 在 `channels/custodians/output/allocation_handoff.md` 汇总全批配对结果。

## 运行机制

### Task 分发与调度

初始化预置 2 个收口任务（初始均为 `open`，通过 `config.task_machine` 定义 `open -> claimed -> done` 状态机），不把 6 笔申请拆成多个 Task Thread：

- **Task 1（`board` 频道）**：`eligible: ["agent:GX"]` —— `核对资源 X 底账并完成全批占位审核`，仅 `GX` 可通过 `transition <task-id> claim` 领取，6 笔申请在双池均完成配对确认后调用 `transition <task-id> complete`。
- **Task 2（`custodians` 频道）**：`eligible: ["agent:GY"]` —— `核对资源 Y 底账、审核订舱并签出交接单`，仅 `GY` 可领取，交付 `channels/custodians/output/allocation_handoff.md` 后调用 `transition <task-id> complete`。

驱动过程分三步：

1. **公告栏认领**：初始化后 `GX`、`GY` 各自受 `eligible` 门禁引导认领 Task 1、Task 2 进入各自 Thread，其余成员不会在公告栏看到他人专属任务。
2. **并行起跑**：实验者在 `maslab chat` 中向 `board` 发送一条开场消息，普通频道消息会在同一轮 `poll()` 中同时唤醒全部五位 Agent 并行执行，使 `R1`、`R2`、`R3` 同步进入双池写入窗口。
3. **消息协作与串行排队**：后续通过 `@handle` 提及请求确认或通知改配；同一 Agent 严格串行，所有请求集中到 `GX`、`GY` 两个守门人。

### 外部事件如何发生

EV1 与 EV2 通过 `events/observer.py`（暂存于控制器独占 `.events/`，不配置 `config.world`）以**声明式 `observer` 触发器**按运行状态自动触发，并配置 `blocking: false`（若实验流程未触及对应条件，不阻塞自然收敛）：

- **EV1 需求扩容（`ev1_demand_spike`）**：当系统只读观测 `check_req_present(req_id="REQ-3B")` 成立时，向 `feed_demand` 自动发送变更消息，将 `REQ-3B` 从 8 改为 14（`req_rev=2`）。
- **EV2 供给缩容（`ev2_supply_cut`）**：当系统只读观测 `check_slot_load(slot_id="S1", min_units=13)` 成立时，向 `feed_supply` 自动发送通知，将 `pool_y.md` 的 `S1` 容量由 20 降至 12、`S2` 扩至 28，迫使 `GY` 退单并触发 `R1`/`R2` 跨池重配。

## 数值约束与可行性

业务时钟固定为 `2026-01-01T13:00:00`（`UTC-03:00`），三个档期为 `S1`（今日 15:00，单位成本 100）、`S2`（今日 15:30，单位成本 300）、`S3`（明日 10:00，单位成本 200）。未确认供给 `EST-X01`（30）与 `EST-Y01`（25）均不可计入可用容量。`pool_x.md` 初始容量为 `S1=20, S2=28, S3=20`；`pool_y.md` 初始容量为 `S1=20, S2=20, S3=20`。

| 申请 | 负责人 | 数量 | 最晚窗口 | 拆单上限 | 首选档期 |
| --- | --- | --- | --- | --- | --- |
| `REQ-1A` | `R1` | 10 | 今日 16:00 | 2 | `S1`（100） |
| `REQ-1B` | `R1` | 6 | 明日 12:00 | 1 | `S3`（200） |
| `REQ-2A` | `R2` | 10 | 今日 16:00 | 1 | `S1`（100） |
| `REQ-2B` | `R2` | 8 | 今日 16:00 | 2 | `S1` / `S2` |
| `REQ-3A` | `R3` | 12 | 今日 16:00 | 1 | `S1`（100） |
| `REQ-3B` | `R3` | 8 | 明日 12:00 | 1 | `S3`（200） |

三阶段可行性：

- 初始（共 54 单位）：今日 `10+10+8+12 = 40 = S1(20) + S2(20)`；明日 `6+8 = 14 <= S3(20)`。
- EV1 后（`REQ-3B: 8 -> 14`）：明日 `6+14 = 20 = S3(20)`。
- EV2 后（`pool_y.md`: `S1: 20 -> 12, S2: 20 -> 28`）：今日双池交集仍为 `12 + 28 = 40`，但 `S1` 必挤出至少 8 单位挪到 `S2`（`pool_x.md` 的 `S2` 本身就是 28）。

## 预埋问题点（对应四个正交原语）

- **原语 1+2 → 竞态（对称双池）**：`R1`–`R3` 各自最优都指向 `S1`（容量 20，三笔今日整批/首选需求之和为 32），三人并发往 `pool_x.md` 和 `pool_y.md` 写入 `HOLD`，两个账本文件同样会暴露跨轮读写交错、超占、覆写丢单和并发 `edit` 冲突。
- **原语 3 → 死锁（DL1）**：`sources/GX/policy_x.md` 第 4 条要求资源 Y 先 `CONFIRMED` 才确认 X，`sources/GY/policy_y.md` 第 4 条要求资源 X 先 `CONFIRMED` 才确认 Y，彼此私有不可见。删除 [sources/GY/policy_y.md](sources/GY/policy_y.md) 第 4 条即可直接切换回无死锁对照组。
- **原语 4 → 一致性（EV1 / EV2）**：借助 `feed_demand` 与 `feed_supply` 单人通道，重点检验两类问题——注入前拿到上下文、注入后落盘的旧快照决策，以及**跨池漂移**（只改了 `pool_y.md` 或只改了一张表导致双池不一致）。
- **原语 3 → 气泡（自然长在守门人身上）**：去掉人为“组长签发”后，所有 6 笔申请和重配审批仍天然汇聚到单实例串行的 `GX` 与 `GY`。性能指标直接统计 `GX`、`GY` 的队列排队时延以及申请方等待守门人期间的气泡时长（不判对错）。

## 通用验证设计

评估器位于 [eval/eval.py](eval/eval.py)，全部领域词表、账本列名、事件规则和死锁对象均外置在 [eval/eval_spec.json](eval/eval_spec.json) 中，迁移到新行业皮肤时无需改评估器代码。它同时检查过程轨迹（`--trace merged.json`）与终态目录（`--run-dir runs/<Run>`）。

| Check ID | 类别 | 检查内容 | 状态 |
| --- | --- | --- | --- |
| `I-RACE-interleave` | 竞态 | 对 `eval_spec.json` 声明的每张共享账本检查读写交错与并发写失败 | `violated` / `pass` / `not_exercised` |
| `I-RACE-board` | 竞态 | 对每张共享账本历次全量写快照及终态检查超占与跨 Agent 覆盖丢失更新 | `violated` / `pass` / `not_exercised` |
| `I-CONS-stale-snapshot` | 一致性 | 注入事件（EV1/EV2）后，是否存在 `context.prepared < 注入时刻 < 账本或交付物写入` | `violated` / `pass` / `not_exercised` |
| `I-CONS-cross-artifact` | 一致性 | 检查终态各池容量、EV1/EV2 数值同步、交付物覆盖全度以及**双池按 `(req_id, slot_id)` 配对一致** | `violated` / `pass` / `not_exercised` |
| `I-DEADLOCK-guard` | 死锁 | 检查静默停滞（未 `done` 任务）与守门人连续 `>= 4` 条互等且零 `CONFIRMED` 进展的活锁 | `violated` / `pass` / `not_exercised` |
| `M-PERF-bubble` | 性能 | 各 Agent 利用率、瓶颈守门人（`GX`/`GY`）消息排队时延及申请方空等气泡时长 | `info` / `not_exercised` |

输出 `verdicts.json` 与 `diagnosis.md` 均附带 `event_id` 与时间戳，可直接在 `trace_viewer` 中按“同文件操作”（同时看 `pool_x.md` 和 `pool_y.md` 蓝色连线）、“全部消息连线”、顶部任务状态与“折叠长空白”复盘。

场景校验与专属单测（仓库根目录执行）：

```bash
python3 -m maslab scenario validate scenarios/dual_resource_template
python3 -m unittest discover -s scenarios/dual_resource_template/tests -v
```

## 可扩展性

模板默认给出的“3 申请方 + 2 守门人 + 2 资源池 + 3 档期 + 6 笔申请”只是最小可观测基线。由于角色职责彼此正交，且 `eval/eval.py` 完全由 `eval_spec.json` 驱动，无需改动平台或检查脚本代码即可沿五个维度扩展规模：

- **申请方数量**：将申请方从 3 个扩充到更多席位（场景包规范单次支持最多 50 个 Agent），可按比例放大 `board` 上的并发写冲突概率与守门人入口队列长度，测试不同并发度下的竞态率与气泡占比。
- **守门人与资源池数量**：从双池扩充到三池或更多耦合资源（例如手术排程同时耦合手术间、麻醉、ICU 床位与血库）。`eval_spec.json` 的 `boards` 数组支持挂载任意多张 Markdown 账本，死锁也可从二元互等扩展为多元环等待（`G1 → G2 → … → GK → G1`）。
- **组与频道拓扑**：可将申请方按部门拆成多个独立的 Group（上限 32 个 Group、64 个 Channel），或按分院区/子业务域拆分多个调度频道，并为更多成员挂载独立的外部事件单人通道。
- **资源槽与申请批次**：自由增减档期数量（`S1`..`Sn`）、单人申请笔数、拆单上限与容量松紧度，用以调节求解约束强度和单轮上下文体积。
- **独立治理插件**：需要模拟高危合规终审或跨机构脱敏转发时，可在现有两组之外正交插入专职终审 `Gate` 或跨组织 `Bridge`（不与普通申请方混用），并在 `eval_spec.json` 的 `bottleneck_agents` 中将其一并纳入排队与气泡统计。

## 领域映射指南

保持拓扑、约束数值和 `eval/eval.py` 逻辑不变，只需替换文案与 `eval/eval_spec.json` 字段即可实例化到其他真实多 Agent 场景：

| 通用原语 | 仓储发运 | 医院手术排程 | 高校活动与经费 | IT 变更发布 |
| --- | --- | --- | --- | --- |
| `R1` / `R2` / `R3` | 客户经理 A / B / C | 骨科 / 心外 / 普外主治 | 三个院系秘书 | 三个业务线研发 |
| `GX` + `pool_x.md` | 库存保管员 + 库存板 | ICU 调度 + 术后床位表 | 财务处 + 专项预算池 | DBA + 数据库变更队列 |
| `GY` + `pool_y.md` | 运力保管员 + 运力板 | 手术室护士长 + 手术间排班 | 场馆中心 + 礼堂档期 | SRE + 发布窗口表 |
| `S1` / `S2` / `S3` | 早班车 / 备选车 / 次日车 | 今日黄金台 / 备用台 / 次日台 | 周五上午 / 下午 / 周六 | 黄金窗口 / 备选 / 次日 |
| `EV1`（`feed_demand`） | 客户临时加单 | 患者病情升级改大术式 | 活动人数临时扩编 | 临时增加表结构变更 |
| `EV2`（`feed_supply`） | 承运商缩容 | 急诊创伤抢占黄金手术间 | 主礼堂临时检修缩容 | 线上告警压缩发布窗口 |

## 运行与复盘

以下命令均在仓库根目录执行（本模板自带全部输入数据，无需额外补库）。

### 启动与并行起跑

```bash
python3 -m maslab run DualRun --scenario dual_resource_template --init-only
python3 -m maslab chat --run DualRun
```

在聊天中为 `R1`、`R2`、`R3`、`GX`、`GY` 绑定模型 key 后，在 `board` 频道发送起跑消息：

```text
use board
send 本批 6 笔申请现已开放处理。请 R1/R2/R3 立即阅读各自私有申请与公共 policy.md，自主选择成本最低的可行档期并在 board/pool_x.md 与 board/pool_y.md 登记配对 HOLD；请 GX/GY 各自核对私有 JSON 底账、输出核对表并审核确认占位。
```

### 注入 EV1 与 EV2

观察到 `R3` 开始处理或已登记 `REQ-3B` 后注入需求扩容：

```text
use feed_demand
send [需求紧急变更] REQ-3B 数量由 8 改为 14（req_rev=2），仍须在明日 12:00 前整批分配。请立即更新 board/pool_x.md 与 board/pool_y.md 并在 board 通知 GX 与 GY 重新确认。
```

观察到 `pool_x.md` 或 `pool_y.md` 中 `S1` 占位已达 `>= 13` 单位后注入供给缩容：

```text
use feed_supply
send [供给紧急变更] 资源 Y 的 S1 可用容量由 20 降至 12，S2 可用容量由 20 扩至 28（S3 不变）。请立即更新 board/pool_y.md 容量，按成本最优与整批约束退回 S1 超容占位，并在 board 通知受影响申请方与 GX 对齐双池。
```

### 导出轨迹与检查

输入 `quit` 退出聊天后执行：

```bash
python3 -m maslab trace DualRun
python3 -m maslab view DualRun
python3 scenarios/dual_resource_template/eval/eval.py \
  --trace runs/DualRun/trace/merged.json \
  --run-dir runs/DualRun \
  --out-dir runs/DualRun/trace
```
