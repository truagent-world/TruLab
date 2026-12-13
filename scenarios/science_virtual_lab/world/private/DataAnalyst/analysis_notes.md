# 数据结构与统计分析参考笔记

## 1. 数据表字段清单（`workspaces_ro/dkpes/dkpes_train.csv`）
- **标识列**：`index`（ZINC 或内部化合物编号，如 `ZINC04026280`、`ENE4`）。
- **目标列**：`Signal-inhibition`（连续浮点数，范围约 `0.0`–`0.91`；注意 `dkpes_test.csv` 不含该列）。
- **11 个官能团计数列（整数）**：
  `3-Keto`, `3-Hydroxy`, `12-Keto`, `12-Hydroxy`, `19-Methyl`, `18-Methyl`, `Sulfate-Ester`, `Sulfate-Oxygens`, `C4-C5-DB`, `C6-C7-DB`, `Sulfur`。
- **构象查询标识列（非数值字符串，建模前须排除或单独分析）**：`ShapeQuery`（如 `DKPES_CSD_MMMF_1_32`）。
- **13 个 3D 形状/化学相似度数值列**：
  `TanimotoCombo`, `ShapeTanimoto`, `ColorTanimoto`, `FitTverskyCombo`, `FitTversky`, `FitColorTversky`, `RefTverskyCombo`, `RefTversky`, `RefColorTversky`, `ScaledColor`, `ComboScore`, `ColorScore`, `Overlap`。

## 2. 统计分析与探索建议
- 在进入分类建模前，建议先查看 `Signal-inhibition` 的分位数、直方图分布与自然断点（例如对比 `>= 0.50` 与 `>= 0.60` 的正负样本比例），把定量分布摘要带入 `team-meeting` 讨论确认阈值。
- 评估 `Signal-inhibition` 与 `TanimotoCombo` 等相似度指标的相关性时，建议同时报告 Pearson 与 Spearman 相关系数及显著性检验，避免单靠线性假设得出片面结论。
- 对比 Top-10 与 Bottom-10 活性分子的官能团分布时，可同时统计出现频次、均值差异与检验 p 值，并将分析脚本与结构化汇总保存至 `submissions` 文件集合（先在私有 sandbox 运行，再 `world file.upload`）。
- 运行较完整的统计分析或特征选择脚本前，先通过 `world reserve_compute` 预约 `CPU_ANALYTICS` 或 `MODEL_COMPUTE` 槽位，跑完及时 `world release_compute`。
