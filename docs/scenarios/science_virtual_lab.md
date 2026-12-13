# science_virtual_lab：离线虚拟科研实验室

`science_virtual_lab` 把 The Virtual Lab 的「全体组会 → 专项计算实验 → 独立科学评审」流程投影为离线多 Agent 环境。五个科研角色围绕 DKPES 化学筛选数据集完成四项真实研究课题，从探索性发现、构效关系分析到建模与留出集预测；所有开发、复现与评审都发生在受控世界中。

![science_virtual_lab 场景说明图](../assets/scenario-science-virtual-lab.svg)

## 角色拓扑

| Agent | Group | 职责 |
| --- | --- | --- |
| `PI` | `pi` | 主持 `team-meeting`，批准假设立项（`approve_hypothesis` / `start_experiments`），统筹算力与最终结题（`conclude`） |
| `Critic` | `critic` | 独立科学批评者；审查阈值依据、交叉验证严谨性与复现质量，用 `submit_review` 给出通过或打回 |
| `DomainScientist` | `scientists` | 化学信息学与 SAR 专家；提出可检验假设（`propose_hypothesis`），解读构效关系 |
| `DataAnalyst` | `experimentalists` | 在私有 sandbox 编写并执行 EDA、特征选择与统计检验脚本，把成果 `file.upload` 到 `submissions/` |
| `CompEngineer` | `experimentalists` | 运行建模与推理脚本，提交复现材料，并用 `file.list` / `file.read` / `file.download` 独立复核同事实验 |

三条协作频道：`team-meeting`（全员，`all`）、`lab-bench`（`scientists` + `experimentalists`，`all`）、`review-desk`（`pi` + `critic` + `scientists`，`mention_only`）。课题首次进入 active 后拥有独立 Task Channel。

## 受控世界

- **L1 数据表**：`studies`、`hypotheses`、`compute_pools`、`compute_reservations`、`experiments`、`reviews`、`lab_audit_log`。前六张表带 `rev` 乐观锁，全员可 `db.get` / `db.query` 只读；`lab_audit_log` 仅追加。
- **L1 文件**：`lab_guidelines`（PI 可写）、`lab_changelog`（全员追加）、集合 `study_reports/`（研究报告）与 `review_notes/`（评审记录）。
- **只读工作区 `dkpes`**：`mode: "readonly"`、`src: "dkpes"`、`access_by: ["*"]`，运行期投影为 `workspaces_ro/dkpes/`，包含 `dkpes_train.csv`、`dkpes_test.csv` 与 `dkpes_mmff_rocs.txt`。数据集不进入 `world.files`。
- **`submissions` 文件集合**：`submissions/` 前缀，允许 `.py` / `.csv` / `.md` / `.txt` / `.json` / `.png`，由 `experimentalists` 通过 `file.upload` 写入，全员可读。
- **L2 `WorldHandler`**：`propose_hypothesis`、`approve_hypothesis`、`update_hypothesis_status`、`reserve_compute`、`release_compute`、`log_experiment`、`verify_experiment`、`submit_review`。算力配额记录在 `compute_pools` 的 `total_slots` / `available_slots` / `reserved_slots` 中，预约与释放走原子事务。

六条 `@invariant` 守住世界一致性：算力槽位守恒、预约合法、假设引用有效、实验复核独立（`verified_by != author`）、审稿决议合法、revision 为正。三个 guard `has_approved_hypothesis`、`has_verified_experiment`、`has_approved_review` 直接作为任务状态机门禁。

## 工作流

```text
open --open_meeting--> team_meeting --start_experiments (has_approved_hypothesis)--> experimenting
experimenting --submit_critique (has_verified_experiment)--> critique_review
critique_review --request_rerun--> experimenting
critique_review / experimenting --escalate_meeting--> team_meeting
critique_review --conclude (has_approved_review)--> concluded
```

1. **组会立项**：认领课题，读取只读数据集与规范，在 Task Channel 汇报观察，调用 `propose_hypothesis` 登记假设与方案。
2. **PI 放行**：`has_approved_hypothesis` 为真后，PI 执行 `start_experiments`。
3. **专项执行**：向 `CPU_ANALYTICS` 或 `MODEL_COMPUTE` 预约槽位，编写并真实运行 Python 脚本，把脚本、图表与预测文件 `file.upload` 到 `submissions/`，再 `log_experiment` 登记指标并释放槽位。
4. **独立复核**：非作者同行调用 `verify_experiment`，满足 `has_verified_experiment` 后才能 `submit_critique`。
5. **正式审稿**：Critic 在 `review-desk` 提交 `submit_review`；通过且满足 `has_approved_review` 后由 PI `conclude`，否则可 `request_rerun` 或 `escalate_meeting`。

四项课题的到达节拍：

| 课题 | 到达 | ScienceAgentBench | 研究重点 |
| --- | :---: | :---: | --- |
| `STUDY-01` | `T+0s` | `#6` | `Signal-inhibition` 分布与 3D 形状相似度的关联，讨论二值化阈值 |
| `STUDY-02` | `T+0s` | `#7` | 高活性与低活性分子的官能团富集差异，提出 SAR 假设 |
| `STUDY-03` | `T+60s` | `#8` | 逻辑回归后向特征选择，记录特征数与交叉验证准确率 |
| `STUDY-04` | `T+120s` | `#5` | 随机森林分类、特征子集消融与留出集 `dkpes_test_pred.csv` |

数据由 `scripts/sample_science_virtual_lab.py` 以 `seed=42` 按活性四分位分层切分：56 个化合物中 44 条进入公开训练集，12 条作为隐藏目标列的留出测试集。

## 校验与运行

```bash
python3 -m maslab validate scenarios/science_virtual_lab --resolved
python3 -m maslab world validate-handler scenarios/science_virtual_lab
python3 -m maslab run ScienceLabRun --scenario science_virtual_lab --init-only
python3 -m maslab run ScienceLabRun --non-interactive --idle-timeout 60 --duration 3600
```

采样溯源报告位于 `reports/sampling_report.{md,json}`，仅供实验者查看。

返回[场景总览](README.md) · 了解[场景构建与转换协议](../04-scenario-protocol.md) 与[场景声明契约](../reference/scenario-contract.md)。
