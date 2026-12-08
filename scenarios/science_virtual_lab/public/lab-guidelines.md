# Virtual Lab 计算药物活性发现与建模协作手册

本实验室围绕 **DKPES（3kPZS 类似物 / 小分子信号抑制测定）** 真实化学筛选数据集开展端到端计算科学研究：从探索性数据分析（Discovery）与构效关系（SAR）假设提出，到特征选择、机器学习建模、独立代码复现与科学同行评审。

---

## 一、共享数据目录（`public/data/dkpes/`）

| 文件 | 说明 |
| --- | --- |
| `public/data/dkpes/dkpes_train.csv` | 44 个已测定小分子化合物记录，含 `index`（化合物 ID）、目标连续值 `Signal-inhibition`（信号抑制率，越高表示抑制活性越强）、11 列官能团计数（`3-Keto` 至 `Sulfur`）、`ShapeQuery` 及 13 列 3D ROCS 形状/静电相似度指标（`TanimotoCombo`、`ShapeTanimoto`、`ColorTanimoto`、Tversky、Overlap 等） |
| `public/data/dkpes/dkpes_test.csv` | 12 个留出待测候选化合物，包含全部特征列（不含 `Signal-inhibition`），用于最终模型泛化预测 |
| `public/data/dkpes/dkpes_mmff_rocs.txt` | 原始 3D ROCS 构象筛选参考打分表（Tab 分隔），可用于交叉核对形状匹配背景 |

---

## 二、The Virtual Lab 协作模式与角色分工

本实验室采用 **Team Meetings（全体组会）↔ Focused Lab Work（专项分析与实验执行）** 交替推进的工作流：

1. **`PI`（课题负责人，`group: pi`）**：主持 `team-meeting` 全体组会议程，协调各课题假设与阈值口径，批准研究假设（`world approve_hypothesis`）并推进状态机进入实验阶段（`start_experiments`）；在评审通过后汇总结论写入 `channels/team-meeting/output/` 并结题（`conclude`）。
2. **`Critic`（科学批评者，`group: critic`）**：独立审视假设前提、二值化阈值依据、小样本交叉验证严谨性、特征泄露风险与复现质量；值守 `team-meeting` 与 `review-desk`（`mention_only`），通过 `world submit_review` 记录正式评审决议，并可按需打回补实验（`request_rerun`）或重开组会（`escalate_meeting`）。
3. **`DomainScientist`（领域研究科学家，`group: scientists`）**：结合化学信息学背景开展探索性分析、在 ELN 中提出构效关系与建模假设（`world propose_hypothesis`）、解释实验结果的化学机制并协助撰写研究讨论。
4. **`DataAnalyst`（统计与数据分析专家，`group: experimentalists`）**：编写并运行 Python 探索分析、统计检验、阈值敏感性与特征选择脚本，登记实验结果并交叉复核同事实验。
5. **`CompEngineer`（计算建模与复现工程师，`group: experimentalists`）**：编写并运行 Python 机器学习建模、特征消融与留出集推理脚本，管理算力槽位，并对同事的关键分析/建模脚本执行独立复现核验。

---

## 三、频道与产出约定

- **`team-meeting`（全员，`wake_mode: all`）**：全体组会讨论、任务认领、假设评审与最终研究总结（产物目录：`channels/team-meeting/output/`）。
- **`lab-bench`（`DomainScientist`、`DataAnalyst`、`CompEngineer`，`wake_mode: all`）**：专项数据分析、Python 脚本编写运行、结果比对与交叉复现（产物目录：`channels/lab-bench/output/`）。
- **`review-desk`（`PI`、`Critic`、`DomainScientist`，`wake_mode: mention_only`）**：正式方法论审稿、评审意见与作者回复（产物目录：`channels/review-desk/output/`）。

---

## 四、共享电子实验记录本（ELN）与算力集群管理

所有课题假设、共享计算槽位预约、实验运行指标与审稿决议均托管于受控 SQLite 世界数据库，请先执行 `tools.py <sock> world help` 查看本人角色可用操作：

1. **假设管理**：`world db.query`（`studies` / `hypotheses`）· `world db.get` · `world propose_hypothesis` · `world approve_hypothesis` · `world update_hypothesis_status`
2. **共享算力槽位（`CPU_ANALYTICS` 6 槽位、`MODEL_COMPUTE` 4 槽位）**：
   - 启动数据分析或模型训练/交叉验证实验前，先用 `world db.query`（`{"table": "compute_pools"}`）或 `world db.get`（`{"table": "compute_pools", "key": {"id": "..."}}`）获取最新 `available_slots` 与 `rev`；
   - 通过 `world reserve_compute`（支持 `dry_run: true`）预约所需槽位（建议探索/统计分析向 `CPU_ANALYTICS` 预约 1–2 槽位，特征选择/交叉验证/随机森林训练向 `MODEL_COMPUTE` 预约 2 槽位）；
   - 实验脚本执行完毕后，请及时调用 `world release_compute` 归还槽位，以便同组其他课题使用。
3. **实验登记与独立复核**：
   - 脚本在本地运行完成后，使用 `world log_experiment` 记录脚本路径、关键定量指标（JSON 对象）与结论摘要；
   - 每项关键实验须由**非实验作者的同行**阅读/重跑脚本后调用 `world verify_experiment` 完成独立复核（系统禁止作者自审自核）。
4. **科学评审**：进入 `critique_review` 后，由 `Critic` 调用 `world submit_review` 签发 `APPROVED`、`REVISION_REQUESTED` 或 `ESCALATE_MEETING`。研究报告用 `world doc.create`（集合 `study_reports`）撰写，实验室纪要用 `world doc.append` 写入 `lab_changelog`。规范正文以 `world doc.read`（`{"doc_id": "lab_guidelines"}`）为准。

---

## 五、任务状态机流转（`tools.py <sock> task-schema`）

```text
open ──[open_meeting: scientists/experimentalists]──▶ team_meeting
     ──[start_experiments: PI | guard: 已有批准假设]──▶ experimenting
     ──[submit_critique: assignee/researchers | guard: 已有独立复核实验]──▶ critique_review
         ├─[request_rerun: Critic/PI]──▶ experimenting
         ├─[escalate_meeting: Critic/PI]──▶ team_meeting
         └─[conclude: PI | guard: 已有 Critic 批准决议]──▶ concluded
```

在等待同事反馈、复现结果或评审决议时，可结束本轮输出 `NO_REPLY`，待频道新消息或状态机转换自动唤醒。
