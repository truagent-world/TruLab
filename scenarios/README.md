# 场景目录说明

仓库外层仅保留平台代码；所有场景模板、可写世界处理器、采样脚本、采样偏差报告与场景专属单测统一收拢在 `scenarios/` 下。以下命令均在仓库根目录执行，运行 Agent 前请先完成[平台环境配置](../README.md#快速开始)。

> **术语口径（v2）**：每个场景模板（`schema_version: "2.0"`）定义一个独立的**环境（Environment）**，由正交原语构成：**`Group`**（身份标签）、**`Channel`**（`groups` + `agents` + `wake_mode`）、**`Task`**（3 Kernel Phase × `config.task_machine`）、**`Resource`**（文件型 `public/`、`channels/<name>/`、`sources/<Agent>/`，以及服务型两层世界：L1 `database` 的 `db.*` 与 `documents` 的 `doc.*`，L2 `handler` 的 `WorldHandler`，外加只读 `mounts`）、**`EventRule`** 与 **`Agent`**。`world.operations` 已移除。`outputs` 可选。支持完整目录/ZIP 或 `scenario.json` + `--db <file>`。

---

## 场景总览

官方目录是 **4 个场景** 加 **1 个参考模板**。无代码或两级世界从 `scenario_template` 及其双文件示例 `examples/minimal_db_scenario.json` 开始；代码协作、书目采样、零售客服与科研协作分别看 `cooperbench`、`openlibrary_sampled`、`tau_retail_fulfillment` 与 `science_virtual_lab`。完整契约与校验命令见[用户输入契约](../docs/USER_INPUT_CONTRACT.md)。

| 分类 | 场景 | 角色规模 | 数据底座 | 核心特点 | 文档与说明图 |
| --- | --- | :---: | --- | --- | --- |
| **参考模板** | `scenario_template` | 3 角色（2+1） | L1 DB + L1 文档 + L2 handler | 两层参考模板：`db.get`/`db.query`、`doc.read`/`doc.create`、`WorldHandler`（`reserve_resource` / `decide_allocation`）、`task_templates`、4 态 `task_machine` 与 `world`/`at`/`file` 事件；另附纯 L1 双文件示例 | [README](scenario_template/README.md) · [说明图](../docs/assets/scenario-template.svg) |
| **代码协作** | `cooperbench` | 2 角色 | 两份私有题面与公共仓库约定 | 两名开发者通过共享频道协调 Jinja 补丁，默认三态任务机，不带 `world/handler.py` | [README](cooperbench/README.md) · [说明图](../docs/assets/scenario-cooperbench.svg) |
| **真实采样 · 可写世界** | `openlibrary_sampled` | 5 角色 | 自带可写 SQLite | 真实 Open Library API + GitHub Issues 配套采样；动作级 RBAC / 乐观锁 / 引用完整性网关 / 2 条库级不变量；6 实体历史回滚 + 4 条定时事件（含 `T+180s` 增量写库） | [README](openlibrary_sampled/README.md) · [说明图](../docs/assets/scenario-openlibrary.svg) |
| **真实采样 · 可写世界** | `tau_retail_fulfillment` | 可配（默认 1） | 自带可写 SQLite | 官方 `sierra-research/tau-bench` 完整零售库（500 用户 / 50 商品 / 1000 订单）+ 15 个官方工具网关 + `support_ticket` 任务模板与 3 条库级不变量；随机种子/切片原味工单流；支持 `--num-agents N` 并发客服 | [README](tau_retail_fulfillment/README.md) · [说明图](../docs/assets/scenario-tau-retail.svg) |
| **真实采样 · 科研协作** | `science_virtual_lab` | 5 角色 | DKPES CSV + L1/L2 世界 | ScienceAgentBench (ICLR 2025, Instances `#5-#8`) 与 The Virtual Lab：L1 表与受控文档、L2 `world/handler.py`（假设、算力槽、独立复核、审稿），POSIX 数据在 `public/data/dkpes/`，完全离线 | [README](science_virtual_lab/README.md) · [说明图](../docs/assets/scenario-science-virtual-lab.svg) |

---

## 场景设计与隔离规范

声明式场景目录（`scenarios/<name>/`）统一由 `scenario.json` 描述，对于纯数据库无代码场景甚至可仅保留单个 `scenario.json` 与配套数据库文件（配合 `--db` 直接校验或导入），并严格区分**Agent 运行期可见域**与**控制器/实验者隔离域**：

```text
scenarios/<name>/
├── scenario.json        # schema_version "2.0"：声明 groups / agents / channels / task_machine / tasks / events / world / (可选 outputs)
├── public/              # → 全员共享读写（规范、公共资源，可作 outputs 根目录之一）
├── channels/<Channel>/  # → 频道共享目录（实现层由 Raft Channel 承载；`outputs` 产物目录可置于 `channels/<name>/`）
├── sources/<Agent>/     # → 仅本人只读的私有信息源
├── world/               # → 服务型资源后端（seed.sql / .sqlite、docs/、handler.py；遗留场景可保留 invariants.json），暂存至 runs/<Run>/world/ (0700)
├── events/              # → 事件载荷（file_write / world_call 的 src），暂存至 runs/<Run>/.events/ (0700)，由 at / task / file / world 驱动
└── scripts/ reports/ eval/ tests/   # 仅实验者使用，初始化时不拷贝且由 reverse-whitelist hidden_roots 校验隔离
```

全部包形式均可通过 CLI 完成离线静态校验（含 `2.0` 清单结构、`outputs` 白名单、状态机/事件引用、L1 表/列/文档策略校验、L2 `handler.py` 静态校验、遗留 SQL 不变量 `EXPLAIN` 与防穿越检查）：

```bash
python3 -m maslab validate scenarios/<name>
# 包含 L2 world/handler.py 时，可执行四阶段严格与隔离子进程冒烟校验：
python3 -m maslab world validate-handler scenarios/<name>
# 或针对纯数据库双文件直接校验与入库：
python3 -m maslab validate my_scenario.json --db app.db
python3 -m maslab scenario import my_scenario.json --db app.db
```

---

### 只读 Web 挂载

在 `config.world.mounts` 下声明名为 `docs` 的挂载并选择 `web_readonly` 预设，即可通过 `world docs.fetch` 读取公开网页。预设禁止私网访问，超时为 15 秒，单次响应上限为 64,000 字节。场景可覆写 `description`、`allowed_by`、`allowed_domains` 和 `blocked_domains`。带角色限制和域名规则的可校验清单见[用户输入契约](../docs/USER_INPUT_CONTRACT.md#独立任务与批跑)。

### 接入 L2 领域处理器（`WorldHandler` SDK）

当场景需要跨表原子事务、跨文档/工作区联动、任务门禁或条件事件时，在 `config.world.handler` 指向 `world/handler.py`，并定义唯一的 `maslab.world_sdk.WorldHandler` 子类。用 `@action` / `@query` / `@guard` / `@invariant` 声明操作与写前不变式，通过 `self.tx(tables=...)`、`self.docs`、只读 `self.files` 与只读 `self.tasks` 访问受控资源。`@guard` 不出现在非系统 `help` 里。没有库、文档和挂载、且只有 `@guard` 或 `roles=["system"]` 动作时，Agent 看不到 `world` 工具。`maslab world scaffold <场景目录> [--sync]` 生成或刷新含 `TaskStates` 的上下文块，`maslab world validate-handler <场景目录>` 做四阶段校验。

4 个带处理器的包都是严格 `WorldHandler` 子类：[scenario_template](scenario_template/world/handler.py)、[science_virtual_lab](science_virtual_lab/world/handler.py)、[openlibrary_sampled](openlibrary_sampled/world/handler.py)、[tau_retail_fulfillment](tau_retail_fulfillment/world/handler.py)。`cooperbench` 只有文件型工作区与显式 `task_machine`，不带处理器。外部只读服务仍由实验侧管理进程、凭据与清理。详见[用户输入契约](../docs/USER_INPUT_CONTRACT.md)。

## 真实场景采样方法论

当前两个拟真场景分别代表了两种互补的真实数据采样范式，均坚持**可复现离线生成**与**显式采样溯源报告（不暴露给 Agent）**：

| 维度 | 范式 A：社区子图富集 + 历史回滚（`openlibrary_sampled`） | 范式 B：基准全量底座 + 原味工单采样（`tau_retail_fulfillment`） |
| --- | --- | --- |
| **原始数据源** | 线上 Open Library API + `internetarchive/openlibrary` 真实 `open` GitHub Issues + `recentchanges` | 官方开源 `sierra-research/tau-bench` 零售域数据包（MIT License） |
| **数据底座构建** | 围绕目标 Issues / `merge-authors` Changeset 做 1-hop 关联展开并混入正常背景池（`T=0` 共 76 实体，0 悬空引用），`T+180s` 经 `world_call` 动作动态注入第二波 43 实体与 12 条变更流 | 直接全量加载原始数据库（500 Users · 50 Products / 591 Variants · 1,000 Orders），**不捏造订单、不人为注噪** |
| **真实度保真手段** | 对 Issue/Changeset 发生后在线上已被人工修改的 6 个实体自动按 `?v=rev-1` **回滚至事件前版本**，还原真实故障现场 | 保留原始英文工单文本、原始 `wiki.md` 政策及全部 15 个官方工具语义，确保与上游 Ground Truth 可直接对照 |
| **外部事件时间映射** | 将跨度 ~65 小时的真实事件按线性时间压缩（约 `1733x`）映射至 `T+45s / 90s / 135s / 180s` | 通过 `--mode random --seed 158` 或 `--mode slice` 抽取 6 条唯一客户工单，按工单工作量自然错峰排布于 `T+0s ~ T+220s` |
| **团队与工作空间建模** | 5 个群组、6 个频道、5 个岗位（`Contributor / LIT / SuperLib / ImportOp / Maintainer`），由 `world/handler.py` 强制动作级 RBAC、乐观锁与引用完整性校验 | 一个共享频道（`support-desk`）+ 可配置 `N` 名同质客服（默认 `Support_1`，`--num-agents N` 一键扩展），测试队列领取、单次限领与多客服并发负载分担 |
| **溯源与偏差披露** | `reports/openlibrary_sampled_sampling_report.{md,json}` 量化披露信噪比富集（实体问题占比 60.5%、变更流 23.8%）、时间压缩倍率、Issue 过滤漏斗与回滚清单 | `reports/sampling_report.{md,json}` 对照原始 1,000 单状态分布、抽样工单用户订单覆盖及上游参考动作（不拷入运行目录） |

---

## 各场景快速校验

### 1. 标准 v2 参考模板（`scenario_template`）

两层参考模板：L1 `db.*` 与 `doc.*`，L2 `world/handler.py`，加上 `task_templates`、`task_machine` 的 `world` guard、`world`/`at`/`file` 事件与 `trace_viewer` 观测。纯 L1 路径使用 `examples/minimal_db_scenario.json` 与 `world/seed.sql`。详见 [scenario_template/README.md](scenario_template/README.md)：

```bash
python3 -m maslab validate scenarios/scenario_template
python3 -m maslab world validate-handler scenarios/scenario_template
python3 -m maslab validate scenarios/scenario_template/examples/minimal_db_scenario.json \
  --db scenarios/scenario_template/world/seed.sql
python3 -m unittest discover -s scenarios/scenario_template/tests -v
python3 -m maslab trace <RunID>
python3 -m maslab view <RunID>
```

---

### 2. 双人代码协作（`cooperbench`）

两名开发者通过共享频道协调 Jinja 补丁，使用显式 `task_machine`，没有 `world/handler.py`。详见 [cooperbench/README.md](cooperbench/README.md)：

```bash
python3 -m maslab validate scenarios/cooperbench
python3 -m maslab run CooperRun --scenario cooperbench --init-only
```

---

### 3. Open Library 真实采样场景（`openlibrary_sampled`）

自带可写 SQLite 书目库（`T=0`：30 Authors · 19 Works · 27 Editions；`T+180s` 动态注入 43 实体 + 12 条 `recentchanges`）与 4 条定时外部事件，无需补库即可运行：

```bash
python3 -m maslab scenario validate scenarios/openlibrary_sampled
python3 -m maslab world validate-handler scenarios/openlibrary_sampled
python3 -m unittest discover -s scenarios/openlibrary_sampled/tests -v

python3 -m maslab run OLSampledRun --scenario openlibrary_sampled --init-only
# 绑定各角色 key 后启动无头自然收敛运行：
python3 -m maslab chat --run OLSampledRun --non-interactive --idle-timeout 60 --duration 3600
```

完整现实社区背景、角色权限矩阵图与 6 条协作流程图见 [openlibrary_sampled/README.md](openlibrary_sampled/README.md)。

---

### 4. τ-retail 原味客服履约场景（`tau_retail_fulfillment`）

自带官方 `τ-retail` 完整 SQLite 底座与 15 工具领域网关，默认配置 1 名客服（`Support_1`）+ `seed=158`（6 条工单），无需补库：

```bash
python3 -m maslab scenario validate scenarios/tau_retail_fulfillment
python3 -m maslab world validate-handler scenarios/tau_retail_fulfillment
python3 -m unittest discover -s scenarios/tau_retail_fulfillment/tests -v
python3 -m maslab run TauRetailRun --scenario tau_retail_fulfillment --init-only
# 绑定 Support_1 key 后启动无头自然收敛运行：
python3 -m maslab chat --run TauRetailRun --non-interactive --idle-timeout 60 --duration 3600

# 按需调整并发客服人数或切换随机种子 / 连续切片：
python3 scenarios/tau_retail_fulfillment/scripts/sample_tau_retail.py --num-agents 3
python3 scenarios/tau_retail_fulfillment/scripts/sample_tau_retail.py --mode slice --slice-start 18 --num-tasks 6
```

完整场景全景图、15 工具概览与工单到达表见 [tau_retail_fulfillment/README.md](tau_retail_fulfillment/README.md)。

---

### 5. Virtual Lab 科研协作场景（`science_virtual_lab`）

基于 ScienceAgentBench（ICLR 2025，Instances `#5-#8`）与 Apache-2.0 DKPES 数据集，采用 The Virtual Lab 工作流。世界为 L1 表/文档 + L2 `world/handler.py`，算力池为 `CPU_ANALYTICS` 与 `MODEL_COMPUTE`，数据集留在 `public/data/dkpes/`，完全离线，详见 [science_virtual_lab/README.md](science_virtual_lab/README.md)：

```bash
python3 -m maslab validate scenarios/science_virtual_lab
python3 -m maslab world validate-handler scenarios/science_virtual_lab
python3 -m unittest discover -s scenarios/science_virtual_lab/tests -v
python3 -m maslab run ScienceLabRun --scenario science_virtual_lab --init-only
```
