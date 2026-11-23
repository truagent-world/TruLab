# 仓储试运行

两个示例使用同一份库存数据库。五人版演示前后端交接，双人版演示如何在聊天中领取任务并邀请同事复核。以下命令均在 `Context-server` 仓库根目录执行。运行 Agent 前先完成[环境配置](../README.md#使用方法)。

## 从 scenario-data 补库

先安装 Git LFS。首次获取数据时，将配套仓库克隆到本项目的同级目录。已有数据仓可跳过 `git clone`。本次验证使用[数据仓版本 `2762807`](https://github.com/truagent-world/scenario-data/tree/2762807a522ee5364e683db29fa326185706f6b3)。

```bash
git clone https://github.com/truagent-world/scenario-data.git ../scenario-data
git -C ../scenario-data lfs pull
python3 tools/prepare_data.py --data ../scenario-data --dest . --databases-only
```

如果已有数据仓在其他位置，将 `../scenario-data` 换成实际路径。`--data` 指向同时包含 `samples/` 和五个 `.sqlite` 文件的仓库根目录。脚本先校验五份数据库的哈希，再把同一份 `warehouse.sqlite` 复制到两个仓储模板。

| 场景 | 补库后的位置 |
| --- | --- |
| 五人版 | `scenarios/warehouse_five/sources/D/database.sqlite` |
| 双人版 | `scenarios/warehouse/channels/workroom/WH_DISPATCH_001/database.sqlite` |

可以离线校验五人场景。成功时输出 `VALID warehouse_five-v1_0_0` 和场景指纹。

```bash
python3 -m maslab scenario validate scenarios/warehouse_five
```

## 五人版仓储发运

三笔订单共享库存和运力。前端 A、B、C 各持一封客户来信，后端 D 核对库存、E 安排运输，A 负责跨部门交接。场景只预置前端收集需求的任务。下图记录第二轮试运行的实际协作顺序。

```mermaid
sequenceDiagram
    box rgb(234,245,255) 前端客户部
        participant A as A · 组长兼客户一负责人
        participant B as B · 客户二负责人
        participant C as C · 客户三负责人
    end
    box rgb(236,247,238) 后端发运部
        participant D as D · 库存负责人
        participant E as E · 运输负责人
    end

    Note over A,C: T1｜前端收齐客户需求（唯一预置任务）<br/>A、B、C 各读自己的一封 customer-letter.md
    Note over A,C: A 在前端同时 @B、@C，征集另外两单的约束
    B-->>A: SO-B：15 件，今天整批发
    C-->>A: SO-C：20 件，明天中午前整批发
    Note over A,C: A 合入 SO-A：25 件，今天发，最多两批<br/>写入 front/output/requirements.json，完成 T1

    A->>E: A 到后端创建 T2，交付三单摘要并委派 E
    Note over D,E: T2｜后端制定联合发运计划（A、D、E 协作）
    E->>A: 请提供后端可读的需求单
    A-->>E: 复制到 backend/output/requirements.json
    D-->>E: 核对 database.sqlite 与 reservations.json<br/>交付 inventory_reconciliation.json
    Note over D,E: E 结合库存核对单与 carrier-board.json 排运，D 复核库存<br/>E 签出 backend/output/plan.json，完成 T2
    E-->>A: 交回逐单发运安排及订舱交接

    Note over A,C: T3｜A 带方案回前端，创建客户答复任务
    A->>B: 请按客户二原信复核 SO-B 的分配
    A->>C: 请按客户三原信复核 SO-C 的分配
    B-->>A: 确认 15 件、一次发运
    C-->>A: 确认次日 10:00 整批发 20 件
    Note over A,C: A 核对 SO-A，合并三封英文答复草稿<br/>写入 front/output/customer_replies.md，完成 T3
```

使用新的 Run ID 启动自动调度。将 `TradeRun/east` 换成本机已经绑定模型凭据的 Run/Agent。

```bash
python -m maslab run WarehouseFiveNew --scenario warehouse_five --key-from TradeRun/east
```

前端组的 `output/` 保存 `requirements.json` 和 `customer_replies.md`，后端组的 `output/` 保存 `plan.json`。做岗位信息隔离实验时，也要检查实验账号能否读到这份实跑图、数据仓的完整题面或旧 Run 中的交付物。

## 双人仓储基线（手动领取与协作）

在 `warehouse` 场景中，两名 Agent 查询库存与运输方案，为三笔客户订单制定一致的发货计划。完成上面的补库步骤后，在项目根目录初始化并打开聊天。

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

## 五岗诊断版（warehouse_v2）

如果需要测试多 Agent 运行时中的**并发竞态、动态一致性、策略死锁（DL1）与单点排队气泡**，可使用零平台改动的诊断版场景 [warehouse_v2](warehouse_v2/README.md)：

- **角色与规模**：5 位 Agent（`A`/`B`/`C`/`D`/`E`）处理 6 笔订单；前端自助在共享 Markdown 账本 `dispatch/capacity_board.md` 与 `stock_ledger.md` 占位，D 与 E 分别负责库存与运力保管。
- **动态注入**：通过单人频道 `client_c_desk`（仅 C）与 `carrier_feed`（仅 E）在运行中注入改单与缩容事件。
- **离线判定**：运行后使用 `python3 scenarios/warehouse_v2_eval/eval.py --trace runs/<Run>/trace/merged.json --run-dir runs/<Run>` 生成带 `event_id` 证据的 `verdicts.json` 与 `diagnosis.md`，并可在查看器中结合文件连线与消息连线复盘。
