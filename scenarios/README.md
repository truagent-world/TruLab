# 场景目录说明

仓库外层只保留平台代码。场景模板、世界处理器、采样脚本、采样偏差报告和场景单测都在 `scenarios/` 下。命令在仓库根目录执行。运行 Agent 前先完成[平台环境配置](../README.md#快速开始)。

每个场景包的 `schema_version` 为 `"3.0"`。加载器把它展开成 Core IR：三个原语（`Agent`、`World`、`Task`）和两条管道（`WorldGateway`、`Channel`）。`Group` 只是从 `agents[].groups` 或 `count > 1` 衍生的标签。协作频道与任务频道是同一种 Channel 的两种形态。完整字段见[用户输入契约](../docs/USER_INPUT_CONTRACT.md)。

---

## 场景总览

官方目录是 **4 个场景**加 **1 个参考模板**。模板另附纯 L1 双文件示例 `examples/minimal_db_scenario.json`。这 5 个目录和 1 个双文件示例都要用 `validate --resolved` 审阅展开结果。带 `world/handler.py` 的 4 个包再跑 `validate-handler`。`cooperbench` 没有处理器。

| 分类 | 场景 | 角色与频道 | 数据底座 | 核心特点 | 文档与说明图 |
| --- | --- | --- | --- | --- | --- |
| **参考模板** | `scenario_template` | `Operator` 池（`count: 2`）+ `Reviewer`；3 条协作频道（`workspace` 已覆盖全员，因此不再追加 `general`） | L1 DB + 文档 + L2 handler | 紧凑 `task_machine`（`from` 可写字符串）、`world` 门禁、`payload_src` 文本注入。另附纯 L1 双文件示例 | [README](scenario_template/README.md) · [说明图](../docs/assets/scenario-template.svg) |
| **代码协作** | `cooperbench` | 2 个 Agent，0 个 Group；1 条协作频道 `engineering` | 私有题面文档 + `isolated_copy` 工作区 | 定向 `assignee`。各自在独立副本里改 Jinja，用 `ws.submit` 提交 `.patch` 与测试报告。没有 `handler.py` | [README](cooperbench/README.md) · [说明图](../docs/assets/scenario-cooperbench.svg) |
| **零售客服** | `tau_retail_fulfillment` | 默认 1 个 Agent（`Support`，`count: 1`）；0 条协作频道 | 可写 SQLite + L2 handler | 任务模板直接写 `assignee`。15 个官方工具网关。`--num-agents N` 展开同质池后改为 `eligible` 竞争领单，人数不少于 2 时才衍生 `general` | [README](tau_retail_fulfillment/README.md) · [说明图](../docs/assets/scenario-tau-retail.svg) |
| **书目采样** | `openlibrary_sampled` | 5 个 Agent；6 条协作频道 | 可写 SQLite + L2 handler | `openlibrary-general` 覆盖全员。定时事件用 `payload_src` 把 JSONL 直接注入 `ingest_entities` / `ingest_recentchanges` | [README](openlibrary_sampled/README.md) · [说明图](../docs/assets/scenario-openlibrary.svg) |
| **科研协作** | `science_virtual_lab` | 5 个 Agent；3 条协作频道 | L1 表与文档 + 只读 `dkpes` 工作区 + L2 handler | `team-meeting` 覆盖全员。DKPES CSV 以 `readonly` 投影。处理器用 `self.workspaces.exists` 核验已提交脚本 | [README](science_virtual_lab/README.md) · [说明图](../docs/assets/scenario-science-virtual-lab.svg) |

---

## 包布局与隔离

```text
scenarios/<name>/
├── scenario.json              # schema_version "3.0"
├── world/
│   ├── public/                # 全员只读文档
│   ├── private/<Agent>/       # 该主体只读文档
│   ├── docs/                  # 显式文档种子
│   ├── workspaces/<ws_id>/    # 只读数据集或独立副本种子
│   ├── seed.sql / *.sqlite
│   └── handler.py             # 可选
├── events/                    # 控制面载荷，由 payload_src 注入
└── scripts/ reports/ tests/ examples/
```

Agent 的可写目录只有本人的 `sandboxes/<agent_id>/`。跨 Agent 交付走 `doc.*` 或 `ws.submit`。

```bash
python3 -m maslab validate scenarios/<name> --resolved
python3 -m maslab validate scenarios/scenario_template/examples/minimal_db_scenario.json \
  --db scenarios/scenario_template/world/seed.sql --resolved
python3 -m maslab world validate-handler scenarios/<name>
```

### 只读 Web 挂载

在 `config.world.mounts` 里声明 `preset: "web_readonly"` 后，Agent 用 `<挂载名>.fetch` 读取公开网页。预设禁止私网，超时 15 秒，单次响应上限 64,000 字节。可覆盖 `description`、`allowed_by`、`allowed_domains`、`blocked_domains`。字段说明见[用户输入契约](../docs/USER_INPUT_CONTRACT.md#world)。

### L2 领域处理器

`config.world.handler` 指向 `world/handler.py`，其中只有一个 `maslab.world_sdk.WorldHandler` 子类。用 `@action` / `@query` / `@guard` / `@invariant` 声明操作和写前不变量。处理器通过 `self.tx`、`self.docs`、`self.workspaces` 访问世界内部状态。`self.workspaces` 提供 `exists`、`meta`、`read_text`、`list`，只查已经归档的产物。`@guard` 只接收标量和可选的 `actor`，不出现在非系统 `help` 里。

没有库、文档、工作区和挂载，且只有 `@guard` 或 `roles=["system"]` 的动作时，Agent 看不到 `world` 工具。`maslab world scaffold <场景目录> [--sync]` 生成或刷新上下文块。`maslab world validate-handler <场景目录>` 做四阶段校验。

4 个带处理器的包都是严格的 `WorldHandler` 子类：[scenario_template](scenario_template/world/handler.py)、[science_virtual_lab](science_virtual_lab/world/handler.py)、[openlibrary_sampled](openlibrary_sampled/world/handler.py)、[tau_retail_fulfillment](tau_retail_fulfillment/world/handler.py)。`cooperbench` 只有工作区投影和显式任务，不带处理器。外部只读服务仍由实验侧管理进程、凭据和清理。

## 真实场景采样方法论

两个拟真场景代表两种互补的离线采样，都保留可复现生成过程，并把偏差报告放在 Agent 读不到的 `reports/` 里：

| 维度 | 范式 A：社区子图富集 + 历史回滚（`openlibrary_sampled`） | 范式 B：基准全量底座 + 原味工单采样（`tau_retail_fulfillment`） |
| --- | --- | --- |
| **原始数据源** | 线上 Open Library API + `internetarchive/openlibrary` 的真实 `open` GitHub Issues + `recentchanges` | 官方开源 `sierra-research/tau-bench` 零售域数据包（MIT License） |
| **数据底座构建** | 围绕目标 Issues / `merge-authors` Changeset 做 1-hop 展开并混入背景池（`T=0` 共 76 实体，0 悬空引用）。`T+180s` 经 `world_call` 注入第二波 43 实体与 12 条变更流 | 全量加载原始库（500 Users · 50 Products / 591 Variants · 1,000 Orders），不捏造订单、不人为注噪 |
| **真实度保真** | 对事件发生后已被线上修改的 6 个实体按 `?v=rev-1` 回滚到事件前版本 | 保留原始英文工单、原始 `wiki.md` 政策和 15 个官方工具语义 |
| **时间映射** | 约 65 小时的真实事件线性压缩（约 `1733x`）到 `T+45s / 90s / 135s / 180s` | `--mode random --seed 158` 或 `--mode slice` 抽取 6 条工单，错峰排在 `T+0s ~ T+220s` |
| **团队与频道** | 5 个异质 Agent，6 条协作频道（`openlibrary-general`、`openlibrary-imports`、`openlibrary-dev`、`librarians`、`super_librarians` 为 `mention_only`、`data_eng`）。JSONL 载荷经 `payload_src` 直接进入 `world_call` | 提交版是 1 名客服、0 条协作频道、模板 `assignee: "Support"`。`--num-agents N` 展开为 `Support_1..N` 后改为池内 `eligible` 领单 |
| **溯源报告** | `reports/openlibrary_sampled_sampling_report.{md,json}`：实体问题占比 60.5%、变更流 23.8%、时间压缩倍率、Issue 漏斗与回滚清单 | `reports/sampling_report.{md,json}`：对照原始 1,000 单的状态分布、抽样覆盖和上游参考动作 |

---

## 各场景快速校验

### 1. 参考模板（`scenario_template`）

L1 `db.*` 与 `doc.*`，L2 `world/handler.py`，`task_templates`，以及 `world` / `at` 事件。纯 L1 路径使用 `examples/minimal_db_scenario.json` 与 `world/seed.sql`。详见 [scenario_template/README.md](scenario_template/README.md)。

```bash
python3 -m maslab validate scenarios/scenario_template --resolved
python3 -m maslab world validate-handler scenarios/scenario_template
python3 -m maslab validate scenarios/scenario_template/examples/minimal_db_scenario.json \
  --db scenarios/scenario_template/world/seed.sql --resolved
python3 -m unittest discover -s scenarios/scenario_template/tests -v
python3 -m maslab trace <RunID>
python3 -m maslab view <RunID>
```

### 2. 双人代码协作（`cooperbench`）

两名开发者在 `engineering` 对齐接口，在各自的 `jinja` 独立副本里实现特性，并用 `ws.submit` 提交补丁。没有 `world/handler.py`。详见 [cooperbench/README.md](cooperbench/README.md)。

```bash
python3 -m maslab validate scenarios/cooperbench --resolved
python3 -m maslab run CooperRun --scenario cooperbench --init-only
```

### 3. Open Library 采样（`openlibrary_sampled`）

自带可写 SQLite（`T=0`：30 Authors · 19 Works · 27 Editions；`T+180s` 注入 43 实体 + 12 条 `recentchanges`）和 4 条定时事件：

```bash
python3 -m maslab validate scenarios/openlibrary_sampled --resolved
python3 -m maslab world validate-handler scenarios/openlibrary_sampled
python3 -m unittest discover -s scenarios/openlibrary_sampled/tests -v

python3 -m maslab run OLSampledRun --scenario openlibrary_sampled --init-only
python3 -m maslab chat --run OLSampledRun --non-interactive --idle-timeout 60 --duration 3600
```

角色、权限和协作流程见 [openlibrary_sampled/README.md](openlibrary_sampled/README.md)。

### 4. τ-retail 客服（`tau_retail_fulfillment`）

自带官方零售 SQLite 与 15 个工具网关。提交版是 1 名客服加 `seed=158` 的 6 条工单，任务已定向指派，不经过领单：

```bash
python3 -m maslab validate scenarios/tau_retail_fulfillment --resolved
python3 -m maslab world validate-handler scenarios/tau_retail_fulfillment
python3 -m unittest discover -s scenarios/tau_retail_fulfillment/tests -v
python3 -m maslab run TauRetailRun --scenario tau_retail_fulfillment --init-only
python3 -m maslab chat --run TauRetailRun --non-interactive --idle-timeout 60 --duration 3600

python3 scenarios/tau_retail_fulfillment/scripts/sample_tau_retail.py --num-agents 3
python3 scenarios/tau_retail_fulfillment/scripts/sample_tau_retail.py --mode slice --slice-start 18 --num-tasks 6
```

全景、工具和工单到达表见 [tau_retail_fulfillment/README.md](tau_retail_fulfillment/README.md)。

### 5. Virtual Lab（`science_virtual_lab`）

基于 ScienceAgentBench（ICLR 2025，Instances `#5-#8`）与 Apache-2.0 DKPES。世界是 L1 表和文档、L2 `world/handler.py`，算力池为 `CPU_ANALYTICS` 与 `MODEL_COMPUTE`。数据集在只读工作区 `dkpes`（场景目录 `world/workspaces/dkpes/`，运行期投影为 `workspaces_ro/dkpes/`）。脚本和预测文件用 `ws.submit` 归档，处理器用 `self.workspaces.exists` 检查脚本是否已提交。完全离线。详见 [science_virtual_lab/README.md](science_virtual_lab/README.md)。

```bash
python3 -m maslab validate scenarios/science_virtual_lab --resolved
python3 -m maslab world validate-handler scenarios/science_virtual_lab
python3 -m unittest discover -s scenarios/science_virtual_lab/tests -v
python3 -m maslab run ScienceLabRun --scenario science_virtual_lab --init-only
```
