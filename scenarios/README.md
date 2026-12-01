# 场景目录说明

仓库外层仅保留平台代码；所有场景模板、可写世界处理器、采样/补库脚本、采样偏差报告、评测器与场景专属单测统一收拢在 `scenarios/` 下。以下命令均在仓库根目录执行，运行 Agent 前请先完成[平台环境配置](../README.md#快速开始)。

> **术语口径（v2）**：每个场景模板（`schema_version: "2.0"`）定义一个独立的**环境（Environment）**，由正交原语构成：**`Group`**（身份标签，在 `config.groups` 中列出组名，解耦于频道与目录）、**`Channel`**（显式声明 `groups` + `agents` + `wake_mode` 的工作空间与讨论域）、**`Task`**（3 Kernel Phase × 场景自定义 `config.task_machine` 状态机，支持 `task_templates` 展开）、**`Resource`**（统一包含**文件型资源**：`public/`、`channels/<name>/` 与个人只读 `sources/<Agent>/`，以及**服务型资源**：`config.world` 提供的 `database`（`.sqlite`/`.db`/`.sqlite3`/`.sql` + `invariants`） / `operations`（无代码声明式 SQL 操作） / `mounts` / `handler`）、**`EventRule`**（`Trigger (at/task/file/observer/world) × Action[]`）与 **`Agent`**。`outputs` 为可选字段（纯数据库场景可省略或设为 `[]`；非空时目录自动创建于 `public/` 或 `channels/<name>/` 下），支持完整目录/ZIP 包或单个 `scenario.json` + `--db <file>` 双文件直接校验与导入。

---

## 场景总览

首次构建无代码场景可从参考模板 `scenario_template`（及其双文件示例 `examples/minimal_db_scenario.json`）或极简单表场景 `library_db` 开始；真实采样或代码协作可参考 `cooperbench`、`openlibrary_sampled` 与 `tau_retail_fulfillment`。完整契约与校验命令见[用户输入契约](../docs/USER_INPUT_CONTRACT.md)。

| 分类 | 场景 | 角色规模 | 数据底座 | 核心特点 | 详细文档 |
| --- | --- | :---: | --- | --- | --- |
| **参考模板** | `scenario_template` | 3 角色（2+1） | SQL 声明式世界 | v2 规范参考模板：`world.operations` + `invariants` + `task_templates` + 4 态 `task_machine`（`world` guard）+ `world`/`at`/`file` 事件与 `trace_viewer` 观测；另附纯 DB 双文件示例 `examples/minimal_db_scenario.json` | [scenario_template/README.md](scenario_template/README.md) |
| **通用数据库** | `library_db` | 1 角色 | SQL 初始化脚本 | 声明书目表的读写权限、乐观锁版本列与非空书名不变式 | [library_db/README.md](library_db/README.md) |
| **代码协作** | `cooperbench` | 2 角色 | 两份私有题面与公共仓库约定 | 两名开发者通过共享频道协调 Jinja 补丁，显式 `task_machine` | [实验说明](cooperbench/README.md) |
| **真实采样 · 可写世界** | `openlibrary_sampled` | 5 角色 | 自带可写 SQLite | 真实 Open Library API + GitHub Issues 配套采样；动作级 RBAC / 乐观锁 / 引用完整性网关 / 2 条库级不变量；6 实体历史回滚 + 4 条定时事件（含 `T+180s` 增量写库） | [openlibrary_sampled/README.md](openlibrary_sampled/README.md) |
| **真实采样 · 可写世界** | `tau_retail_fulfillment` | 可配（默认 1） | 自带可写 SQLite | 官方 `sierra-research/tau-bench` 完整零售库（500 用户 / 50 商品 / 1000 订单）+ 15 个官方工具网关 + `support_ticket` 任务模板与 3 条库级不变量；随机种子/切片原味工单流；支持 `--num-agents N` 并发客服 | [tau_retail_fulfillment/README.md](tau_retail_fulfillment/README.md) |
| **诊断基准** | `dual_resource_template` | 5 角色 | 自带 JSON 底账 | 领域无关双资源耦合基准（竞态 / 一致性 / 死锁 / 排队气泡），文件型资源 + `events/observer.py` 观测器 + 内置通用评测器 `eval/` 与单测 | [dual_resource_template/README.md](dual_resource_template/README.md) |
| **诊断基准** | `warehouse_v2` | 5 角色 | 需补库 `warehouse.sqlite` | 五岗仓储诊断版（共享账本竞态 / 策略死锁 / 中途改单与缩容），文件型资源 + `events/observer.py` 观测器 + 内置 `warehouse_v2_eval/` 与单测 | [warehouse_v2/README.md](warehouse_v2/README.md) |

---

## 场景设计与隔离规范

声明式场景目录（`scenarios/<name>/`）统一由 `scenario.json` 描述，对于纯数据库无代码场景甚至可仅保留单个 `scenario.json` 与配套数据库文件（配合 `--db` 直接校验或导入），并严格区分**Agent 运行期可见域**与**控制器/实验者隔离域**：

```text
scenarios/<name>/
├── scenario.json        # schema_version "2.0"：声明 groups / agents / channels / task_machine / tasks / events / world / (可选 outputs)
├── public/              # → 全员共享读写（规范、公共资源，可作 outputs 根目录之一）
├── channels/<Channel>/  # → 频道共享目录（实现层由 Raft Channel 承载；`outputs` 产物目录可置于 `channels/<name>/`）
├── sources/<Agent>/     # → 仅本人只读的私有信息源
├── world/               # → 服务型资源后端（.sqlite/.db/.sqlite3/.sql、operations.json、invariants.json、可选 handler.py），暂存至 runs/<Run>/world/ (0700)
├── events/              # → 事件载荷与观测脚本（observer.py），暂存至 runs/<Run>/.events/ (0700)，由 Trigger × Action[] 驱动
└── scripts/ reports/ eval/ tests/   # 仅实验者使用，初始化时不拷贝且由 reverse-whitelist hidden_roots 校验隔离
```

全部包形式均可通过 CLI 完成离线静态校验（含 `2.0` 清单结构、`outputs` 白名单、状态机/事件引用、`world` 声明式 SQL `EXPLAIN` 与防穿越检查）：

```bash
python3 -m maslab validate scenarios/<name>
# 或针对纯数据库双文件直接校验与入库：
python3 -m maslab validate my_scenario.json --db app.db
python3 -m maslab scenario import my_scenario.json --db app.db
```

---

### 只读 Web 挂载

在 `config.world.mounts` 下声明名为 `docs` 的挂载并选择 `web_readonly` 预设，即可通过 `world docs.fetch` 读取公开网页。预设禁止私网访问，超时为 15 秒，单次响应上限为 64,000 字节。场景可覆写 `description`、`allowed_by`、`allowed_domains` 和 `blocked_domains`。带角色限制和域名规则的可校验清单见[用户输入契约](../docs/USER_INPUT_CONTRACT.md#独立任务与批跑)。

### 接入专用世界

实验侧负责启动外部业务系统、管理凭据并在实验结束后清理资源。`config.world.handler` 指定受信任的场景处理器，由处理器根据 `tools.sock` 鉴权后网关传入的 Agent 身份授权具体操作，并通过 `_audit` 返回变更标记和受影响对象。可参考 [Open Library 处理器](openlibrary_sampled/world/handler.py) 和 [用户输入契约](../docs/USER_INPUT_CONTRACT.md)。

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

> **诊断型合成基准设计**：`dual_resource_template` 与 `warehouse_v2` 则采用受控合成方式，围绕**多主体局部目标、共享可变资源、分权守门人、局部异步事件**四个正交原语构造可重复复现的并发竞态、策略死锁、动态一致性与排队气泡测试点，并自带确定性离线评测器。

---

## 各场景快速运行

### 1. Open Library 真实采样场景（`openlibrary_sampled`）

自带可写 SQLite 书目库（`T=0`：30 Authors · 19 Works · 27 Editions；`T+180s` 动态注入 43 实体 + 12 条 `recentchanges`）与 4 条定时外部事件，无需补库即可运行：

```bash
python3 -m maslab scenario validate scenarios/openlibrary_sampled
python3 -m unittest discover -s scenarios/openlibrary_sampled/tests -v

python3 -m maslab run OLSampledRun --scenario openlibrary_sampled --init-only
# 绑定各角色 key 后启动无头自然收敛运行：
python3 -m maslab chat --run OLSampledRun --non-interactive --idle-timeout 60 --duration 3600
```

完整现实社区背景、角色权限矩阵图与 6 条协作流程图见 [openlibrary_sampled/README.md](openlibrary_sampled/README.md)。

---

### 2. τ-retail 原味客服履约场景（`tau_retail_fulfillment`）

自带官方 `τ-retail` 完整 SQLite 底座与 15 工具领域网关，默认配置 1 名客服（`Support_1`）+ `seed=158`（6 条工单），无需补库：

```bash
python3 -m maslab scenario validate scenarios/tau_retail_fulfillment
python3 -m maslab run TauRetailRun --scenario tau_retail_fulfillment --init-only
# 绑定 Support_1 key 后启动无头自然收敛运行：
python3 -m maslab chat --run TauRetailRun --non-interactive --idle-timeout 60 --duration 3600

# 按需调整并发客服人数或切换随机种子 / 连续切片：
python3 scenarios/tau_retail_fulfillment/scripts/sample_tau_retail.py --num-agents 3
python3 scenarios/tau_retail_fulfillment/scripts/sample_tau_retail.py --mode slice --slice-start 18 --num-tasks 6
```

完整场景全景图、15 工具概览与工单到达表见 [tau_retail_fulfillment/README.md](tau_retail_fulfillment/README.md)。

---

### 3. 通用双资源诊断模板（`dual_resource_template`）

自带全部 JSON 底账，无需补库；详见 [dual_resource_template/README.md](dual_resource_template/README.md)：

```bash
python3 -m maslab scenario validate scenarios/dual_resource_template
python3 -m unittest discover -s scenarios/dual_resource_template/tests -v
```

---

### 4. 五岗仓储诊断场景（`warehouse_v2`）

在五人仓储模型上叠加共享账本竞态、守门人策略死锁与中途改单/缩容注入，详见 [warehouse_v2/README.md](warehouse_v2/README.md)。运行前需从配套数据仓 [`scenario-data`](https://github.com/truagent-world/scenario-data/tree/2762807a522ee5364e863db29fa326185706f6b3) 拉取 `warehouse.sqlite`：

```bash
git clone https://github.com/truagent-world/scenario-data.git ../scenario-data
git -C ../scenario-data lfs pull
cp ../scenario-data/warehouse.sqlite scenarios/warehouse_v2/sources/D/database.sqlite

python3 -m maslab scenario validate scenarios/warehouse_v2
python3 -m unittest discover -s scenarios/warehouse_v2/tests -v
python3 scenarios/warehouse_v2/warehouse_v2_eval/eval.py \
  --trace runs/<Run>/trace/merged.json --run-dir runs/<Run> --out-dir runs/<Run>/trace
```

### 5. 标准 v2 参考模板（`scenario_template`）

面向当前 v2 后端内核的纯声明式参考模板（无需手写 `handler.py` 或 `observer.py`），集中展示了 `world.operations`、`world.invariants`、`task_templates`、`task_machine` 的 `world` guard、`world`/`at`/`file` 三类事件触发器以及面向 `trace_viewer` 的结构化观测，详见 [scenario_template/README.md](scenario_template/README.md)：

```bash
python3 -m maslab validate scenarios/scenario_template
python3 -m maslab validate scenarios/scenario_template/examples/minimal_db_scenario.json \
  --db scenarios/scenario_template/world/seed.sql
python3 -m unittest discover -s scenarios/scenario_template/tests -v
python3 -m maslab trace <RunID>
python3 -m maslab view <RunID>
```
