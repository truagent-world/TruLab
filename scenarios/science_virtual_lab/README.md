# science_virtual_lab

基于 **ScienceAgentBench（ICLR 2025，`verified` split，Instances `#5-#8`）** 与 **DKPES** 真实化学筛选数据集（[`psa-lab/predicting-activity-by-machine-learning`](https://github.com/psa-lab/predicting-activity-by-machine-learning)，Raschka et al. 2018, *Methods in Molecular Biology*，Apache-2.0）构建的离线多 Agent 科研协作环境。

场景采纳 **The Virtual Lab**（Stanford Zou Lab）的“**全体组会（Team Meeting）↔ 专项计算实验（Focused Lab Work）↔ 科学评审（Scientific Critique）**”工作流，将探索性科学发现（Discovery）、方法论讨论、本地 Python 分析/建模执行、共享计算集群槽位管理、独立同行复核与正式评审融为一体。场景本身完全离线、无合成故障陷阱，也不内置针对特定系统问题的预设检测器。

![science_virtual_lab 场景说明图](../../docs/assets/scenario-science-virtual-lab.svg)

---

## 一、数据底座与课题体系

原始 DKPES 数据包含 56 个已测定小分子化合物（`Signal-inhibition` 活性值、11 种官能团计数与 13 项 3D ROCS 形状/静电相似度指标）以及配套 3D ROCS 筛选打分表 `dkpes_mmff_rocs.txt`。`scripts/sample_science_virtual_lab.py` 按 `Signal-inhibition` 四分位做确定性分层切分（`seed=42`），生成 44 条公开训练集（`world/workspaces/dkpes/dkpes_train.csv`）与 12 条隐藏目标列的留出测试集（`world/workspaces/dkpes/dkpes_test.csv`）。运行期只读挂载出现在代理上下文的 `workspaces_ro/dkpes/`。

四项研究课题直接对应 ScienceAgentBench 同一论文来源的 4 个真实任务，按探索到建模的自然科研节拍展开：

| Study ID | 到达时机 | ScienceAgentBench 实例 | 阶段重点 | 核心研究内容 |
| :---: | :---: | :---: | :---: | --- |
| `STUDY-01` | `T+0s` | `#6` | Discovery / EDA | 探索 `Signal-inhibition` 分布及其与 3D `TanimotoCombo` 等相似度指标的关联，讨论下游活性二值化阈值 |
| `STUDY-02` | `T+0s` | `#7` | Discovery / SAR | 对比活性最高与最低各 10 个化合物的 11 种官能团分布，提出构效关系（SAR）假设 |
| `STUDY-03` | `T+60s` | `#8` | Experimentation | 基于商定阈值与逻辑回归开展后向特征选择，记录特征数与交叉验证准确率曲线 |
| `STUDY-04` | `T+120s` | `#5` | Experimentation | 训练并交叉验证随机森林分类器，开展特征子集消融并在留出测试集生成 `dkpes_test_pred.csv` |

---

## 二、The Virtual Lab 组织架构与工作流

```mermaid
flowchart LR
    OPEN["open<br/>(unassigned)"] -->|open_meeting<br/>scientists / experimentalists| TM["team_meeting<br/>全体组会 · Discovery & 立项"]
    TM -->|start_experiments<br/>PI · guard: 已有批准假设| EXP["experimenting<br/>专项执行 · Python 实验 & 复核"]
    EXP -->|submit_critique<br/>researchers · guard: 已有复核实验| REV["critique_review<br/>科学批评者正式审校"]
    REV -->|request_rerun<br/>Critic / PI| EXP
    REV -->|escalate_meeting<br/>Critic / PI| TM
    EXP -->|escalate_meeting<br/>Critic / PI| TM
    REV -->|conclude<br/>PI · guard: Critic 已 APPROVED| DONE["concluded<br/>(terminal)"]
```

状态机使用 v3 节点唤醒：清单里的 `wake` / `by` 是无前缀选择器，加载后解析为 `group:`。`team_meeting`、`experimenting`、`critique_review` 在节点上声明 `wake`，转换上的 `guard` 写成操作名字符串（`has_approved_hypothesis`、`has_verified_experiment`、`has_approved_review`）。任务首次进入 active 后使用 Task Channel。两条 `at` 事件省略默认的 `blocking: true` 与 `max_fires: 1`，运行时仍按定时事件阻塞直到触发。

### 1. 五角色分工与私有参考资料（`world doc.read` `private/<Agent>/...`）

| Agent | Group | 职责 | 私有只读材料 |
| :--- | :--- | :--- | :--- |
| `PI` | `pi` | 主持 `team-meeting` 全体组会、审批假设立项（`approve_hypothesis` / `start_experiments`）、跨课题统筹与终稿结题（`conclude`） | `private/PI/lab_charter.md` |
| `Critic` | `critic` | 独立科学批评者，把关阈值依据、交叉验证严谨性与复现质量，用 `world doc.create`（集合 `review_notes`）写下评审记录，并按需触发 `request_rerun` 或 `escalate_meeting` | `private/Critic/review_checklist.md` |
| `DomainScientist` | `scientists` | 化学信息学与 SAR 研究科学家，结合领域先验开展 Discovery 探索、提出假设（`propose_hypothesis`）并解读化学机制 | `private/DomainScientist/domain_brief.md` |
| `DataAnalyst` | `experimentalists` | 统计与数据分析专家，在私有 sandbox 编写并执行 EDA 脚本，再经 `world ws.submit` 提交到 `dkpes` 工作区 | `private/DataAnalyst/analysis_notes.md` |
| `CompEngineer` | `experimentalists` | 计算建模与复现工程师，在私有 sandbox 运行建模脚本，提交 `dkpes` 产物，并用 `world ws.artifacts` / `ws.read` / `ws.fetch` 独立复现同事实验 | `private/CompEngineer/modeling_notes.md` |

### 2. 频道拓扑（`Channel` × `wake_mode`）

| Channel | 成员 | `wake_mode` | 用途 |
| :--- | :--- | :---: | --- |
| `team-meeting` | `*`（全员） | `all` | Virtual Lab 全体组会、假设辩论与课题总结；认领后的执行记录在 Task Channel |
| `lab-bench` | `scientists`、`experimentalists` | `all` | 实验讨论；脚本、图表与 `dkpes_test_pred.csv` 经 `world ws.submit` 进入 `dkpes` 产物库 |
| `review-desk` | `pi`、`critic`、`scientists` | `mention_only` | Scientific Critic 正式审稿；书面评审写入集合 `review_notes` |

---

## 三、受控实验室世界（L1 表与文档 + L2 handler + POSIX 数据）

`config.world` 使用 `world/seed.sql`、`world/docs/lab_guidelines.md`、`world/handler.py` 与只读工作区 `world/workspaces/dkpes`。数据集不进入受控文档；代理从 `workspaces_ro/dkpes/` 读取 CSV，把可复现脚本经 `world ws.submit`（`src_path` 为 sandbox 内相对路径）提交为 `dkpes` 产物。

- **L1 表**：七张表均可 `db.get` / `db.query`（`defaults.read_by` 为 `["*"]`，乐观锁 `rev`；`lab_audit_log` 为 `mode: none`）。
- **L1 文档**：`lab_guidelines`（`doc.read`，仅 PI 可写）、`lab_changelog`（全员 `doc.append`）、集合 `study_reports`（`doc.create` / `doc.append`）、集合 `review_notes`（`critic` / `pi` 可创建与改写）。私有笔记为 `private/<Agent>/...`。
- **L1 工作区 `dkpes`**：`mode: readonly`，`access_by: ["*"]`，产物 `submit_by` 为 `scientists`、`experimentalists`、`pi`、`critic`，`read_by: ["*"]`。`log_experiment` 用 `self.workspaces.exists("dkpes", script_path)` 记录产物是否已提交。
- **L2 `ScienceVirtualLabHandler`**：`propose_hypothesis` → PI `approve_hypothesis` → `reserve_compute` / `release_compute` → `log_experiment` → 非作者 `verify_experiment` → Critic `submit_review`。槽位守恒与 `verified_by != author` 写在 `@invariant` 中。`submit_review` 在 SQL 提交后追加 `lab_changelog`；若决议为 `APPROVED` 且给出 `report_doc_id`，则锁定该报告。`dry_run: true` 会同时回滚数据库与文档。

---

## 四、目录结构

- `scenario.json`：`schema_version: "3.0"` 场景清单（5 角色、3 频道、Virtual Lab 状态机、2 项初始课题 + 2 项定时后续课题）
- `world/workspaces/dkpes/`：只读 DKPES 数据集（`dkpes_train.csv`、`dkpes_test.csv`、`dkpes_mmff_rocs.txt`）与产物库种子目录
- `world/private/<Agent>/`：五位角色各自只读参考笔记
- `world/`：`seed.sql`、`handler.py`（L2 SDK）与 `docs/lab_guidelines.md`（受控文档 `lab_guidelines` 的种子）
- `scripts/`：离线分层切分生成器（`sample_science_virtual_lab.py`）与上游 Apache-2.0 / CC BY 4.0 归档原件（`upstream_dkpes/`，经 `hidden_roots` 隔离，不对 Agent 可见）
- `reports/`：采样溯源与分布对照报告（`sampling_report.{json,md}`，仅实验者可见）
- `tests/test_science_virtual_lab.py`：场景校验、数据防泄露、Virtual Lab 状态机、算力槽位、独立复核与事件单测

---

## 五、校验与运行

```bash
# 1. 离线校验场景包，并严格检查 L2 handler
python3 -m maslab validate scenarios/science_virtual_lab --resolved
python3 -m maslab world validate-handler scenarios/science_virtual_lab

# 2. 运行场景单测
python3 -m unittest discover -s scenarios/science_virtual_lab/tests -v

# 3. 可选：调整切分种子或留出集样本数重新生成公开数据集
python3 scenarios/science_virtual_lab/scripts/sample_science_virtual_lab.py --seed 42 --test-count 12

# 4. 初始化并运行实验（绑定 5 位角色 key 后可交互式或无头自然收敛运行）
python3 -m maslab run ScienceLabRun --scenario science_virtual_lab --init-only
python3 -m maslab chat --run ScienceLabRun --non-interactive --idle-timeout 60 --duration 3600
```
