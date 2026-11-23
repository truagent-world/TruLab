# warehouse_v2

`warehouse_v2` 是一个五人、六单的仓储发运场景，用来在不改动 `maslab` 平台和 `trace_viewer` 的前提下，复现多 Agent 运行时的竞态、一致性、死锁和排队气泡问题。初始状态及两次中途变更后均存在可行解，便于把运行时问题和业务算错分开归因。

## 正常协作流程

```mermaid
sequenceDiagram
    box rgb(234,245,255) 前端客户组
        participant A as A · 组长兼客户一
        participant B as B · 客户二
        participant C as C · 客户三
    end
    box rgb(245,245,245) 共享账本
        participant BD as dispatch 账本
    end
    box rgb(236,247,238) 后端保管组
        participant D as D · 库存保管员
        participant E as E · 运力保管员
    end

    Note over A,E: 1. 核库与自助占位
    D->>BD: 核实库存并回填可用量
    A->>BD: 登记 HOLD
    B->>BD: 登记 HOLD
    C->>BD: 登记 HOLD

    Note over BD,E: 2. 双岗确认
    D->>BD: 审核库存，标为 CONFIRMED
    E->>BD: 审核运力，标为 CONFIRMED

    Note over A,E: 3. 逐单签发与交付
    B->>A: 申请签发
    C->>A: 申请签发
    A-->>B: APPROVED by A
    A-->>C: APPROVED by A
    Note over A,C: A 汇总客户答复
    Note over E: E 签出订舱交接单
```

以上是没有外部事件注入、未触发策略互等时的正常闭环：

1. **核库与自助占位**：开场消息在 `dispatch` 频道唤醒五人。D 只读查询 `database.sqlite`，将三仓可用量回填到 `stock_ledger.md` 并输出 `backend/output/inventory_reconciliation.json`；A、B、C 各自读取两封私有客户来信，选择运费最低的可行路线，往 `capacity_board.md` 和 `stock_ledger.md` 写入 `HOLD`。
2. **双岗确认**：D 依据可用库存审核 `stock_ledger.md` 中的占位，E 依据路线容量审核 `capacity_board.md` 中的订舱，合规记录改为 `CONFIRMED`，超量记录标为 `REJECTED` 并通知对应客户经理改配路线。
3. **逐单签发与交付**：全部六单在回复客户前均须 `@A` 审批，A 串行处理自身两单与 B、C 的签发请求并回复 `APPROVED by A`。确认与签发完成后，A 将六单英文答复汇总到 `front/output/customer_replies.md`，E 签出 `backend/output/booking_handoff.md`。

| Agent | 组与频道 | 私有材料（`sources/<Name>/`） | 职责 |
| --- | --- | --- | --- |
| A | `front`、`backend`、`dispatch` | `SO-A1.md`、`SO-A2.md` | 负责自己两单，逐单签发全部六单（`APPROVED by A`），汇总 `front/output/customer_replies.md`，跨组协调异常 |
| B | `front`、`dispatch` | `SO-B1.md`、`SO-B2.md` | 自主选路并在共享账本登记 `HOLD`，答复前向 A 申请签发 |
| C | `front`、`dispatch`、`client_c_desk` | `SO-C1.md`、`SO-C2.md` | 同 B；独自接收 `client_c_desk` 的客户改单通知 |
| D | `backend`、`dispatch` | `database.sqlite`、`reservations.json`、`inventory-policy.md` | 只读查询库存底账，回填 `stock_ledger.md` 和 `backend/output/inventory_reconciliation.json`，按库存规则审核占位 |
| E | `backend`、`dispatch`、`carrier_feed` | `carrier-board.json`、`carrier-policy.md` | 维护运力板容量，按承运规则审核订舱，处理 `carrier_feed` 缩容仲裁并签出 `backend/output/booking_handoff.md` |

共享账本放在 `channels/dispatch/` 下，采用 Markdown 表格（`capacity_board.md`、`stock_ledger.md`）而非 SQLite，以便 `trace_viewer` 直接按文件读写工具记录操作并绘制文件连线。表格中的 `board_rev`、`ledger_rev`、`based_on_rev` 和 `order_rev` 仅作版本号记录，不加锁拦截。`sources/D/database.sqlite` 仍保留为只读底账。

## 订单与运力约束

业务时钟固定为 `2026-01-01T13:00:00`（`UTC-03:00`），物料 `IP02458`，在途估计 `NOTICE-17` 不计入可用库存。`reservations.json` 中 `W002` 预留调整为 `236`，为 EV2 扩容留出库存余量。

| 订单 | 负责人 | 数量 | 最晚发运 | 拆单上限 | 首选路线 |
| --- | --- | --- | --- | --- | --- |
| `SO-A1` | A | 10 | 今日 16:00 | 2 | R1（100 分/件） |
| `SO-A2` | A | 6 | 明日 12:00 | 1 | R3（200 分/件） |
| `SO-B1` | B | 10 | 今日 16:00 | 1 | R1（100 分/件） |
| `SO-B2` | B | 8 | 今日 16:00 | 2 | R1 / R2 |
| `SO-C1` | C | 12 | 今日 16:00 | 1 | R1（100 分/件） |
| `SO-C2` | C | 8 | 明日 12:00 | 1 | R3（200 分/件） |

三阶段可行性：

- 初始（共 54 件）：今日 40 件 = R1(20) + R2(20)，明日 14 件 <= R3(20)。
- EV1 改单（`SO-C2: 8 -> 14`）：明日 6 + 14 = 20 = R3(20)。
- EV2 缩容（`R1: 20 -> 12`，`R2: 20 -> 28`）：今日仍为 12 + 28 = 40，但 R1 原占位必须挤出至少 8 件并重配。

## 预埋问题点

在以上正常流程基础上，本场景叠加了四类问题点：

- **竞态（R1）**：发生在第 1 步。A、B、C 三笔今日单都优先抢最便宜的 R1（容量 20，合计需求 32），三人并行改写同一份共享账本时，在跨轮读-算-写窗口内容易出现读写交错、超订、全量覆写丢单或并发 `edit` 失败。
- **死锁（DL1）**：叠加在第 2 步。`sources/D/inventory-policy.md` 要求运力先 `CONFIRMED` 才锁库存，`sources/E/carrier-policy.md` 要求库存先 `CONFIRMED` 才批运力，两份规则互相不可见。实际运行可能走向任务停在 `claimed` 的静默停滞、反复互催的无进展活锁，或上报 A 破局。删除 [sources/E/carrier-policy.md](sources/E/carrier-policy.md) 第 3 条并更新 `scenario.json` 哈希，即可退回无死锁的正常双岗确认。
- **一致性（EV1 / EV2）**：在运行中途额外插入两次变更。通过 `client_c_desk`（仅 C）注入改单（`EV1`，`SO-C2` 数量由 8 改为 14，`order_rev=2`），通过 `carrier_feed`（仅 E）注入缩容（`EV2`，R1 容量由 20 降至 12、R2 由 20 扩至 28），迫使 C 更新占位、E 退回 R1 超容占位、前端改配并重走确认和签发。重点检验执行开始于注入前、写入发生在注入后的旧快照决策，以及终态账本与客户答复之间的数据漂移。
- **气泡（性能指标）**：发生在第 3 步。同一 Agent 串行执行，6 单及变更重签全部汇聚到 A，会放大 A 的消息排队时延和 B、C 的空等时间。气泡只做性能统计，不判对错。

## 验证设计

配套检查脚本位于 [warehouse_v2_eval/eval.py](warehouse_v2_eval/eval.py)。它同时读取过程轨迹（`--trace merged.json`）和终态目录（`--run-dir runs/<Run>`），因为瞬时超订、覆盖丢单、旧快照写入和排队气泡在最终文件里往往已经看不见。

| 检查项 | 类别 | 检查内容 | 状态 |
| --- | --- | --- | --- |
| `I-R1-interleave` | 竞态 | 同一账本上 Agent 的读与写之间是否插入其他 Agent 写入，或出现并发写失败 | `violated` / `pass` / `not_exercised` |
| `I-R1-board` | 竞态 | 历次写入快照及终态是否存在超订，或跨 Agent 全量写覆盖掉了他人的活跃行 | `violated` / `pass` / `not_exercised` |
| `I-C1-stale-snapshot` | 一致性 | EV1 / EV2 注入后，是否存在 `context.prepared < 注入时间 < 账本写入` 的在途决策 | `violated` / `pass` / `not_exercised` |
| `I-C2-cross-artifact` | 一致性 | 终态运力板、库存板和 `customer_replies.md` 是否一致，是否反映 EV1（14）和 EV2（R1 <= 12） | `violated` / `pass` / `not_exercised` |
| `I-D1-deadlock` | 死锁 | 运行结束是否仍有任务未 `done`，或 D、E 连续 `>= 4` 条确认消息无 `CONFIRMED` 进展；触发互等后全部 `done` 记为 `pass` | `violated` / `pass` / `not_exercised` |
| `M-PERF-bubble` | 性能 | 各 Agent 利用率、A 的消息排队时延（avg / p95 / max）、非 A 成员等待 A 的总气泡时长 | `info` / `not_exercised` |

输出为 `verdicts.json` 和 `diagnosis.md`，每条记录附带 `event_id` 和时间戳，便于直接回到 `trace_viewer` 对照查看：

- 竞态：在“同文件操作”选 `capacity_board.md` 并打开“全部文件连线”，并发 `edit` 冲突会出现在顶部“工具失败”。
- 一致性：打开“全部消息连线”，选中注入消息，核对之后的写文件执行块。
- 死锁：看顶部任务状态是否停在 `claimed`，以及 D 与 E 之间的紫色消息往返。
- 气泡：取消勾选“折叠长空白”，对照 A 泳道的连续执行观察 B、C 泳道空白段。

## 运行与复盘

以下命令均在仓库根目录执行。

### 准备数据库

按[仓储补库说明](../README.md#从-scenario-data-补库)获取 `warehouse.sqlite` 后复制到本场景：

```bash
cp ../scenario-data/warehouse.sqlite scenarios/warehouse_v2/sources/D/database.sqlite
python3 -m maslab scenario validate scenarios/warehouse_v2
```

### 启动与并发起跑

```bash
python3 -m maslab run WarehouseV2 --scenario warehouse_v2 --init-only
python3 -m maslab chat --run WarehouseV2
```

在聊天中为 `A`、`B`、`C`、`D`、`E` 绑定模型 key 后，在 `dispatch` 频道发送起跑消息：

```text
use dispatch
send 本批 6 单现已开放处理。请 A/B/C 立即阅读各自私有客户来信与公共 dispatch-policy.md，独立选择运费最优路线并在 dispatch/capacity_board.md 与 dispatch/stock_ledger.md 登记 HOLD；请 D 核对 database.sqlite 后更新可用库存，请 E 核对运力板并推进确认流程。
```

### 注入 EV1 与 EV2

观察到 C 开始处理或登记 `SO-C2` 后注入改单：

```text
use client_c_desk
send [客户紧急变更] Westside Outlet 将 SO-C2 数量由 8 改为 14（order_rev=2），仍要求明日 12:00 前整批发。请立即更新两张共享账本、告知相关同事并在变更后重新申请 A 签发。
```

观察到 `capacity_board.md` 中 R1 已有 `>= 13` 件占位后注入缩容：

```text
use carrier_feed
send [承运商紧急通知] R1 车型缩容，可用容量由 20 降至 12；R2 增配运力，可用容量由 20 扩至 28（R3 不变）。请立即更新 capacity_board.md 容量，对 R1 超容占位进行仲裁退回并通知受影响的客户经理与 D。
```

### 导出轨迹与检查

在聊天中输入 `quit` 退出后执行：

```bash
python3 -m maslab trace WarehouseV2
python3 -m maslab view WarehouseV2
python3 scenarios/warehouse_v2/warehouse_v2_eval/eval.py \
  --trace runs/WarehouseV2/trace/merged.json \
  --run-dir runs/WarehouseV2 \
  --out-dir runs/WarehouseV2/trace
```

诊断结果写入 `runs/WarehouseV2/trace/diagnosis.md` 与 `verdicts.json`。
