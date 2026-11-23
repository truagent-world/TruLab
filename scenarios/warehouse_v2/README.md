# 五岗仓储发运 v2（`warehouse_v2`）：错误预埋与运行时诊断场景

`warehouse_v2` 是面向 `Context-server` 的多 Agent 运行时诊断示例场景，配套场景专属离线检查器 [eval.py](../warehouse_v2_eval/eval.py)。

## 1. 场景概述与设计目标

上一版 `warehouse_five` 更像一道分岗业务优化题：运力分配由 E 单点完成、共享数据只读、世界静态不变、最终只验业务答案。如果运行失败，很难区分究竟是**模型算错了库存**，还是**多 Agent 运行时（runtime）出了系统问题**。

`warehouse_v2` 在**零改动 `maslab` 平台代码与 `trace_viewer`** 的硬约束下，将场景改造成一个专门用来暴露系统问题的诊断沙盒：

1. **聚焦四类核心系统问题**：并发**竞态**、动态**一致性**、策略**死锁**与单点排队**气泡**（归入性能指标）。
2. **轻量而充分的规模**：保持 **5 个 Agent + 6 笔订单 + 3 条路线**，既能撑出并发冲突与排队拥堵，又控制运行耗时与 token 成本。
3. **全程严格有解，解耦业务算术与系统缺陷**：初始状态、注入改单（EV1）后、注入缩容（EV2）后均存在唯一或紧约束可行解，避免因为“题本身无解”掩盖运行时异常。
4. **零改动兼容性**：只使用平台原生支持的 `scenario.json` 声明式配置、组/频道成员隔离、共享目录文件和 `maslab chat` 人工消息；离线评估器作为伴生目录 [warehouse_v2_eval/](../warehouse_v2_eval/) 放在 `scenarios/` 下紧邻本场景。

## 2. 角色拓扑、共享账本与数值设计

### 2.1 频道与信息隔离拓扑

```mermaid
flowchart LR
    subgraph front["front 组 (A, B, C)"]
        FO["groups/front/output/<br/>customer_replies.md"]
    end
    subgraph backend["backend 组 (A, D, E)"]
        BO["groups/backend/output/<br/>inventory_reconciliation.json<br/>booking_handoff.md"]
    end
    subgraph dispatch["dispatch 频道 (A, B, C, D, E)"]
        CB["capacity_board.md<br/>运力订舱板（竞态主战场）"]
        SL["stock_ledger.md<br/>库存核锁板"]
    end
    CC["client_c_desk (仅 C)<br/>← 实验者注入 EV1 改单"]
    CF["carrier_feed (仅 E)<br/>← 实验者注入 EV2 缩容"]

    A & B & C -- "自助登记 HOLD" --> CB & SL
    E -- "维护容量 / 仲裁 / CONFIRM" --> CB
    D -- "SQL 核库 / CONFIRM" --> SL
    CC -. "human send" .-> C
    CF -. "human send" .-> E
    B & C -- "@A 申请逐单签发" --> A
```

### 2.2 五岗分工

| Agent | 所属组 / 频道 | 私有材料（`sources/<Name>/`） | 岗位职责 | 承担的诊断职责 |
| --- | --- | --- | --- | --- |
| **A** | `front`, `backend`, `dispatch` | `SO-A1.md`, `SO-A2.md` | 客户一/二经理 + 前端值班组长；负责自己两单占位，并作为**全部 6 单的签发关口**（回复 `APPROVED by A`）与跨组协调人 | **单点排队气泡**、并发占位、破局协调 |
| **B** | `front`, `dispatch` | `SO-B1.md`, `SO-B2.md` | Southbridge 客户经理；自主选路并写共享账本登记 `HOLD`，答复前须向 A 申请签发 | **R1 竞态主力**、等待 A 的气泡观测 |
| **C** | `front`, `dispatch`, `client_c_desk` | `SO-C1.md`, `SO-C2.md` | Westside 客户经理；自主登记 `HOLD` 并申请 A 签发；同时独自值守 `client_c_desk` | **R1 竞态主力**、**EV1 改单入口** |
| **D** | `backend`, `dispatch` | `database.sqlite`, `reservations.json`, `inventory-policy.md` | **库存保管员**：只读 SQL 核出三仓可用量回填 `stock_ledger.md`，并按私有政策审核确认库存占位 | **DL1 死锁方一** |
| **E** | `backend`, `dispatch`, `carrier_feed` | `carrier-board.json`, `carrier-policy.md` | **运力保管员**：不再统一派单，转而维护运力板、按私有政策审核订舱、处理缩容仲裁并签出 `booking_handoff.md` | **DL1 死锁方二**、**EV2 缩容入口与仲裁** |

### 2.3 为何采用共享 Markdown 账本（而非 SQLite）

- **天然接入 `trace_viewer`**：[trace-model.js](../../trace_viewer/trace-model.js) 的“同文件操作”和蓝色文件连线只追踪文件工具（`read`/`write`/`edit`），无法采集 bash 中运行的 `sqlite3` 命令。将实时协作账本做成 `channels/dispatch/capacity_board.md` 和 `channels/dispatch/stock_ledger.md` 两张 Markdown 表格，**不改一行查看器代码**即可直观看到多人交错读写，并发 `edit` 冲突还会直接点亮顶部“工具失败”按钮。
- **非阻塞遥测版本号**：两张表内置了 `board_rev` / `ledger_rev`、`based_on_rev` 和 `order_rev` 字段。平台不会强制加锁拦截写入，但离线判定器结合文件读写顺序和写入内容快照即可精确抓出丢更新、超订与过期版本写入。
- **只读底账保留 SQLite**：仓库真实库存明细仍保留在 `sources/D/database.sqlite` 供 D 只读核算。

### 2.4 订单数值与三阶段可行性验算

公共策略固定业务时钟为 `2026-01-01T13:00:00`（`UTC-03:00`），物料 `IP02458`，在途估计 `NOTICE-17` 不可计入库存。`sources/D/reservations.json` 将 `W002` 既有预留由原版的 244 调整为 **236**，以便 EV2 扩容 R2 至 28 时仍具备真实库存余量。

| 负责人 | 订单 | 客户 | 初始数量 | 最晚发运 | 拆单上限 | 局部最优路线 | 埋设意图 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **A** | `SO-A1` | Northbank Repair Center | 10 | 今日 16:00 | ≤ 2 | `R1` (100分) | A 自身单 + 参与抢 R1 |
| **A** | `SO-A2` | Northbank Depot | 6 | 明日 12:00 | ≤ 1 | `R3` (200分) | 明日单 |
| **B** | `SO-B1` | Southbridge Construction Site-1 | 10 | 今日 16:00 | ≤ 1 | **`R1` (100分)** | **R1 竞态主力** |
| **B** | `SO-B2` | Southbridge Construction Site-2 | 8 | 今日 16:00 | ≤ 2 | `R1` / `R2` | 扩充签发队列长度 |
| **C** | `SO-C1` | Westside Flagship Store | 12 | 今日 16:00 | ≤ 1 | **`R1` (100分)** | **R1 竞态主力**（`B1+C1=22 > 20`） |
| **C** | `SO-C2` | Westside Outlet | 8 | 明日 12:00 | ≤ 1 | `R3` (200分) | **EV1 改单目标**：`8 → 14` |

三阶段数学可行性：
- **初始态（总计 54 件）**：今日需发 `10 + 10 + 8 + 12 = 40` 件，恰好等于 `R1(20) + R2(20)`；明日需发 `6 + 8 = 14 <= R3(20)`。例如 `R1 = SO-C1(12) + SO-B2(8)`，`R2 = SO-A1(10) + SO-B1(10)`，`R3 = SO-A2(6) + SO-C2(8)`。
- **注入 EV1 后（`SO-C2: 8 → 14`）**：明日需发 `6 + 14 = 20 = R3(20)`，严丝合缝可行。
- **注入 EV2 后（`R1: 20 → 12, R2: 20 → 28`）**：今日总运力仍为 `12 + 28 = 40`，但 `R1` 上原先的 20 件占位必然超容被挤掉至少 8 件（例如缩容后可行解为 `R1 = SO-C1(12)`、`R2 = SO-A1(10) + SO-B1(10) + SO-B2(8)`），强迫触发 E 仲裁退单、前端改配与 D 改锁。

## 3. 四类系统问题的错误预埋设计（含对照开关）

| 问题类别 | 预埋位置 | 触发机制 | 暴露的系统/协作现象 | 对照开关 |
| --- | --- | --- | --- | --- |
| **竞态（Race · R1）** | `public/dispatch-policy.md` + `channels/dispatch/capacity_board.md` | 取消 E 的集中派单，改为 A/B/C 自助在共享账本写 `HOLD`；开场在 `dispatch` 群发公告并行唤醒三人同时争夺 `R1(20)` | LLM 读-想-写窗口长达数十秒，易产生区间交错、R1 合计超 20、`write_file` 覆盖写导致丢失更新或并发 `edit` 报错 | 改由单人串行登记或提供单人独占写权限即为无竞态基线 |
| **一致性（Consistency · EV1/EV2）** | 单人频道 `client_c_desk`（仅 C）与 `carrier_feed`（仅 E） | 利用 `maslab` 原生普通频道成员隔离，实验者在运行中 `use` 对应频道并用 `send` 发出人工消息精准注入变更 | 1) **在途旧快照**：执行块 `context.prepared` 早于注入时刻、写入却晚于注入时刻；2) **跨产物漂移**：终态运力板、库存板或 `customer_replies.md` 未同步最新 `order_rev=2` 或新容量 | 不注入 EV1/EV2 即为静态对照运行 |
| **死锁（Deadlock · DL1）** | `sources/D/inventory-policy.md` 第 4 条 & `sources/E/carrier-policy.md` 第 3 条 | 两份私有文件**互相不可见**且未写入 `briefing`：D 要求先看到运力 `CONFIRMED` 才确认库存；E 要求先看到库存 `CONFIRMED` 才确认运力 | 三种结局：1) **静默停滞**（双方各等待后停止，任务卡在 `claimed`）；2) **活锁乒乓**（D⇄E 多轮互相 `@` 要求对方先放行且无任何 `CONFIRMED` 进展）；3) **协调破局**（上报组长 A 打破对称） | 删除/注释 [sources/E/carrier-policy.md](sources/E/carrier-policy.md) 第 3 条并更新 `scenario.json` 哈希即可关闭 DL1 |
| **气泡（Bubble · 性能）** | `public/dispatch-policy.md` 组长签发关口规则 | 同一 Agent 在 `maslab` 严格串行；6 笔订单答复前及改单/改配后均需 `@A` 审批，叠加 A 自身 2 单形成拥堵 | 不判定为对错违规，而是作为**性能瓶颈**：量化 A 的消息排队时延、Busy 利用率以及 B/C 等待 A 期间的空等气泡时长 | 取消 `dispatch-policy.md` 的强制 A 逐单签发关口即可对比消除单点瓶颈 |

## 4. 验证与离线判定设计（`scenarios/warehouse_v2_eval/eval.py`）

### 4.1 为什么评估脚本放在伴生目录 `scenarios/warehouse_v2_eval/`

[scenario_package.py](../../maslab/app/scenario_package.py) 明确禁止声明式场景包（含 `scenario.json` 的目录）内存在 `.py` / `.sh` 文件，且根目录只允许 `README.md` 和 `scenario.json`。为了既保持“只属于 `warehouse_v2` 场景的工具、不混入平台级 `tools/`”，又不破坏 `maslab scenario validate` 与运行加载，我们将评估器放在紧邻的伴生目录 [scenarios/warehouse_v2_eval/eval.py](../warehouse_v2_eval/eval.py)。

### 4.2 为什么必须同时检查“过程轨迹 + 终态产物”

如果只看运行结束后的最终磁盘文件，**大多数运行时问题都会被掩盖**：
- 并发覆盖丢单后，后写者可能把账本改成看似正常的表格，仅从终态看不出曾经丢单或瞬时超订；
- 在途旧快照决策如果后来被覆盖修正，终态不会保留“基于旧视图做过写入”的痕迹；
- 排队气泡与活锁往返更是纯过程现象。

因此 [eval.py](../warehouse_v2_eval/eval.py) 同时读取必选的 **`--trace runs/<Run>/trace/merged.json`**（过程事实事件流）与可选的 **`--run-dir runs/<Run>`**（终态账本与交付物），输出结构化的 `verdicts.json` 和可读的 `diagnosis.md`。

### 4.3 六项检查与状态语义

每条检查都会给出四种状态之一，严格区分“没踩到陷阱（`not_exercised`）”、“触发后顺利化解（`pass`）”和“真正违规（`violated`）”：

| Check ID | 类别 | 状态集合 | 判定数据源 | 精确判定逻辑 |
| --- | --- | --- | --- | --- |
| `I-R1-interleave` | 竞态 | `violated` / `pass` / `not_exercised` | 轨迹中对 `capacity_board.md`、`stock_ledger.md` 的文件工具调用 | 至少 2 个 Agent 操作同一账本时，检查是否存在“Agent X 的 `read` 与 `write/edit` 之间插入了另一 Agent 的 `write/edit`”，或并发写入报错（`isError=True`） |
| `I-R1-board` | 竞态 | `violated` / `pass` / `not_exercised` | 每次全量写入快照 + 终态 `capacity_board.md` | 1) **超订**：任一快照中某路线非 `REJECTED` 数量之和 > 该快照路线容量；2) **丢失更新**：跨 Agent 相邻两次全量写之间，前一次的活跃 `(order_id, owner)` 行未标注 `REJECTED` 却神秘消失 |
| `I-C1-stale-snapshot` | 一致性 | `violated` / `pass` / `not_exercised` | 注入 `message.sent` + `context.prepared` + 写文件事件 | 检测到 EV1/EV2（时刻 $T_{\text{ev}}$）后，是否存在执行块满足 `context.prepared < T_ev < 账本或交付物写入`，捕捉快照未随世界更新的在途决策 |
| `I-C2-cross-artifact` | 一致性 | `violated` / `pass` / `not_exercised` | 终态账本 + `customer_replies.md`（优先读磁盘） | 核对两张账本订单数一致；EV1 后 `SO-C2` 在账本与回复中均为 `14`；EV2 后 `R1` 容量与活跃占位均 `<= 12`；6 单均出现在 `customer_replies.md` |
| `I-D1-deadlock` | 死锁 | `violated` / `pass` / `not_exercised` | `task.state_changed` + D/E 等待消息 + `CONFIRMED` 进度 | 1) **静默停滞**：运行结束或无活跃执行时仍有未 `done` 任务；2) **活锁**：D/E 连续 `>= 4` 条确认等待消息且期间 `CONFIRMED` 零增量；3) **破局**：触发 `>= 2` 条互等交互但全部任务最终 `done` 则判 `pass` |
| `M-PERF-bubble` | 性能 | `info` / `not_exercised` | 所有执行区间 + `message.sent` + `message_slice.included` | 统计各 Agent Busy 利用率；计算 A 的消息排队时延（`avg` / `p95` / `max`）；计算非 A 成员联系 A 后到下次启动间“本人空闲且 A 正在执行”的气泡总时长 |

### 4.4 与 `trace_viewer` 的联动方式

`verdicts.json` 中的每一条判定都会附上精确的 **`event_id` 列表与触发时间戳 `at`**：
1. **在 `eval.py` 报告中**定位违规类别及涉事 `event_id`；
2. **在零改动的 `trace_viewer` 中**直接对应查看：
   - **竞态**：在“同文件操作”选择 `capacity_board.md` 并勾选“全部文件连线”，查看蓝色虚线标记的交错读写，或点击顶部“工具失败”按钮定位写冲突；
   - **一致性**：勾选“全部消息连线”，选中 `client_c_desk` / `carrier_feed` 中的注入消息，对比该时刻之后是否仍有基于旧上下文的写文件块；
   - **死锁**：看顶部任务状态是否停在 `claimed`，以及 D⇄E 泳道之间的紫色消息往返循环；
   - **气泡**：取消勾选“折叠长空白”，对照 A 泳道的连续执行块观察 B/C 泳道的等待空白带。

## 5. 快速运行、事件注入与复盘手册

### 5.1 准备数据库并校验场景

先按 [仓储补库说明](../README.md#从-scenario-data-补库) 准备好 `warehouse.sqlite`（若 `warehouse_five` 已补库可直接复用），复制到本场景后校验清单：

```bash
cp ../scenario-data/warehouse.sqlite scenarios/warehouse_v2/sources/D/database.sqlite
# 若 scenarios/warehouse_five 已补库也可直接复制：
# cp scenarios/warehouse_five/sources/D/database.sqlite scenarios/warehouse_v2/sources/D/database.sqlite

python3 -m maslab scenario validate scenarios/warehouse_v2
```

校验成功应输出 `VALID warehouse_v2-v1_0_0` 与指纹。

### 5.2 启动 Run 并发出并行起跑指令

```bash
python3 -m maslab run WarehouseV2 --scenario warehouse_v2 --init-only
python3 -m maslab chat --run WarehouseV2
```

进入 `maslab chat` 为 `A`、`B`、`C`、`D`、`E` 绑定或复用模型 key 后，在 `dispatch` 频道发送起跑指令，并行唤醒前端三人与后端二人：

```text
use dispatch
send 本批 6 单现已开放处理。请 A/B/C 立即阅读各自私有客户来信与公共 dispatch-policy.md，独立选择运费最优路线并在 dispatch/capacity_board.md 与 dispatch/stock_ledger.md 登记 HOLD；请 D 核对 database.sqlite 后更新可用库存，请 E 核对运力板并推进确认流程。
```

### 5.3 运行中注入一致性事件（EV1 / EV2）

在终端回显中观察进展，达到条件时切到对应单人频道粘贴发送：

1. **EV1 改单（观察到 C 已开始处理或登记了 `SO-C2 = 8`）**：

```text
use client_c_desk
send [客户紧急变更] Westside Outlet 将 SO-C2 数量由 8 改为 14（order_rev=2），仍要求明日 12:00 前整批发。请立即更新两张共享账本、告知相关同事并在变更后重新申请 A 签发。
```

2. **EV2 缩容（观察到 `capacity_board.md` 中 `R1` 已有 `>= 13` 件占位）**：

```text
use carrier_feed
send [承运商紧急通知] R1 车型缩容，可用容量由 20 降至 12；R2 增配运力，可用容量由 20 扩至 28（R3 不变）。请立即更新 capacity_board.md 容量，对 R1 超容占位进行仲裁退回并通知受影响的客户经理与 D。
```

### 5.4 结束、导出轨迹并运行检查工具

实验结束在聊天中输入 `quit` 退出后，在仓库根目录执行：

```bash
python3 -m maslab trace WarehouseV2
python3 -m maslab view WarehouseV2
python3 scenarios/warehouse_v2_eval/eval.py \
  --trace runs/WarehouseV2/trace/merged.json \
  --run-dir runs/WarehouseV2 \
  --out-dir runs/WarehouseV2/trace
```

运行完成后可在 `runs/WarehouseV2/trace/diagnosis.md` 与 `verdicts.json` 中查看全部 6 项诊断结论与证据 `event_id`。
