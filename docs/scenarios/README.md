# 05 场景示例与模板

TruLab 用同一套 `Scenario` / `Case` / `Run` 契约承载不同领域的多 Agent 实验。仓库内置 **4 个场景**和 **1 个参考模板**；场景包包含 `scenario.json` 声明、`world/` 初始资源，以及可选的 `events/` 载荷与 `world/handler.py` 领域处理器。

场景如何确定性编译为 Core IR、`Case` 如何组织，见[场景构建与转换协议](../04-scenario-protocol.md)；字段与校验规则见[场景声明契约](../reference/scenario-contract.md)。准备运行环境请从[快速开始](../../README.md)开始，文档总览见[用户手册](../README.md)。

## 场景总览

Quick Start 目录默认展示 Open Library（`openlibrary_sampled`）、Retail Operations（`tau_retail_fulfillment`）和 Scientific Research（`science_virtual_lab`），也会列出本地保存的场景与 Case。`cooperbench` 和 `scenario_template` 可从 CLI 使用。

| 分类 | 场景 | 角色与频道 | 受控世界 | 核心设计 | 文档 · 说明图 |
| --- | --- | --- | --- | --- | --- |
| **参考模板** | `scenario_template` | `Operator` 池（`count: 2`）+ `Reviewer`；3 条协作频道 | L1 表 + `world.files` + L2 `WorldHandler` | 资源占位、审签门禁与定时补货；另附纯 L1 双文件示例 | [说明](scenario_template.md) · [图](../assets/scenario-template.svg) |
| **代码协作** | `cooperbench` | `DevA` / `DevB`；1 条协作频道 `engineering` | `mode: "git"` 的 `jinja` 工作区 + `submissions` 文件集合 | 同基线双特性开发，本地提交后用 `ws.sync` / `ws.merge` 集成；无 L2 | [说明](cooperbench.md) · [图](../assets/scenario-cooperbench.svg) |
| **书目采样** | `openlibrary_sampled` | 5 个异质岗位；6 条协作频道 | 可写 SQLite 书目库 + `world.files` + L2 `WorldHandler` | 真实社区工单与变更流、revision 回滚、Wave 2 JSONL 注入 | [说明](openlibrary_sampled.md) · [图](../assets/scenario-openlibrary.svg) |
| **零售客服** | `tau_retail_fulfillment` | 默认 `Support` ×1，可用 `--num-agents N` 扩展；0 条协作频道 | 完整零售 SQLite + L2 `WorldHandler`（15 个领域工具） | 身份核验、政策遵从、越界转人工与状态一致性 | [说明](tau_retail_fulfillment.md) · [图](../assets/scenario-tau-retail.svg) |
| **科研协作** | `science_virtual_lab` | 5 个科研角色；3 条协作频道 | L1 表与文件 + 只读 `dkpes` 工作区 + `submissions` + L2 `WorldHandler` | 组会立项、算力配额审批、独立复核与正式审稿 | [说明](science_virtual_lab.md) · [图](../assets/scenario-science-virtual-lab.svg) |

## 场景包布局

```text
scenarios/<scenario>/
├── scenario.json                  # Scenario 清单
├── world/
│   ├── public/                    # 全员只读文件
│   ├── private/<Owner>/           # 指定 Agent、Group 或同质池可读
│   ├── docs/                      # 具名文件种子
│   ├── seed.sql / *.sqlite        # world.database 初始库
│   ├── workspaces/<ws_id>/        # readonly / shared / isolated / git 种子
│   └── handler.py                 # 可选 L2 领域处理器 WorldHandler
├── events/                        # payload_src 引用的定时事件载荷
├── cases/<case>/                  # 可选嵌套 Case
│   ├── scenario.json
│   ├── world/
│   └── events/
└── scripts/ reports/ tests/ examples/
```

场景（Scenario）是自包含的场景包。场景变体（Case）位于 `cases/<case>/`，本身也是一个同构的自包含包，通过 `<scenario>/<case>` 引用，且不再向下嵌套 `cases/`。每次执行把选中的包编译为 Core IR，并生成独立的 `Run`（`runs/<run_id>/`），其中包含 `trace/controller.events.jsonl`、`trace/merged.json` 以及 `artifacts/chat.html`、`artifacts/trace.html`。

## 世界资源与两级扩展

| 资源 | 命名空间 | 语义 |
| --- | --- | --- |
| `world.files` | `file.*` | 受控文件与文件集合，可用于跨 Agent 交付 |
| `world.database` | `db.*` | 结构化数据库，支持 L1 声明式读写和 L2 领域操作 |
| `world.workspaces` | `ws.*` | 受控工作区支持四种模式 `readonly` / `shared` / `isolated` / `git` |
| `world.mounts` | — | 只读外部挂载，例如 `web_readonly` |

**L1** 是 `scenario.json` 中的声明式规则。**L2** 是可选的领域处理器 `WorldHandler`，在 `world/handler.py` 中实现。处理器可使用 `self.tx`、`self.files` 和只读的 `self.workspaces`。

## 快速校验与运行

```bash
# 校验场景包并打印确定性展开后的 Core IR
trulab validate scenarios/<scenario> --resolved

# 场景包含 L2 领域处理器时，校验处理器
trulab world validate-handler scenarios/<scenario>

# 新建 Run，使用同一 ID 恢复运行或回放
trulab run <run_id> --scenario <scenario> --init-only
trulab run <run_id> --non-interactive --idle-timeout 60 --duration 3600
```

选择 Case 时使用 `--scenario <scenario>/<case>`。运行 `trulab runs list` 可查看已有 `Run` 产物，`trulab view <run_id>` 打开可视化回放。

示例中的 `--idle-timeout 60` 将静默窗口设为 60 秒。需要等待某个定时事件时，请在场景中为该事件设置 `blocking: true`。详见[Run 如何结束](../03-kernel-design.md#run-如何结束)。

## 真实场景采样方法论

两个拟真场景代表两种互补的离线采样范式。它们都保留可复现的生成脚本，并把采样偏差与溯源报告放在 Agent 不可见的 `reports/` 下。

| 维度 | 范式 A：社区子图富集 + 时间压缩（`openlibrary_sampled`） | 范式 B：基准全量底座 + 原味工单采样（`tau_retail_fulfillment`） |
| --- | --- | --- |
| **原始数据** | 线上 Open Library API、`internetarchive/openlibrary` 的真实 GitHub Issues 与 `recentchanges` | 官方开源 `sierra-research/tau-bench` 零售域数据包（MIT） |
| **底座构建** | 围绕目标 Issue 与 `merge-authors` 变更做 1-hop 展开，混入背景池；`T=0` 共 76 个实体、0 悬空引用。`T+180s` 经 `payload_src` 注入第二波 43 个实体与 12 条变更流 | 全量加载原始库（500 Users · 50 Products / 591 Variants · 1,000 Orders），不捏造订单、不人为注噪 |
| **真实度保真** | 6 个事件后已被线上修改的实体按 `?v=rev-1` 回滚到事件前版本 | 保留原始英文工单、原版 `wiki.md` 政策与 15 个官方工具语义 |
| **时间映射** | 把约 65 小时的真实事件压缩到 `T+45s / 90s / 135s / 180s` 的节拍 | 用 `--mode random --seed 158` 抽取 6 条工单，错峰排在 `T+0s ~ T+220s` |
| **团队拓扑** | 5 个异质 Agent、6 条协作频道；JSONL 载荷直接进入 `world_call` | 默认 1 名客服、0 条协作频道；`--num-agents N` 展开为同质池后竞争领取工单 |
| **适合研究** | 分级权限、跨角色升级、不可逆操作与变更流巡检 | 政策遵从、工具选择、身份核验与串行队列下的状态一致性 |

范式 A 的溯源报告为 `reports/openlibrary_sampled_sampling_report.{md,json}`，范式 B 为 `reports/sampling_report.{md,json}`。

---

[上一章 · 04 场景构建与转换协议](../04-scenario-protocol.md) · [返回用户手册](../README.md) · [场景声明契约速查](../reference/scenario-contract.md)
