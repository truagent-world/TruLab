# science_virtual_lab 数据采样与溯源报告

本报告仅存放于 `reports/` 供实验者溯源查阅，初始化时不会拷贝至 Agent 工作区。

## 一、上游基准与数据来源

- **Benchmark 标注**：ScienceAgentBench（ICLR 2025，`osunlp/ScienceAgentBench` `verified` split，CC BY 4.0），选取同一同行评审论文来源的 4 项关联任务：**Instances `#6, #7, #8, #5`**。
- **原始数据集**：`psa-lab/predicting-activity-by-machine-learning`（Raschka et al., 2018, *Methods in Molecular Biology*，Apache-2.0 协议）中的 `data/csvs/dkpes.csv`（56 个小分子化合物 × 27 字段）与 `data/rocs_mol2/dkpes_mmff_rocs.txt`。

## 二、确定性分层切分统计

- 切分方式：按 `Signal-inhibition` 四分位分层抽样（`seed=42`），训练集 `44` 条，留出测试集 `12` 条（`dkpes_test.csv` 隐藏 `Signal-inhibition` 列）。

| 集合 | 样本数 | 最小值 | 中位数 | 均值 | 最大值 | `>= 0.50` | `>= 0.60` |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 全量原始集 | 56 | 0.0 | 0.2925 | 0.3733 | 0.905 | 15 | 12 |
| 公开训练集 (`dkpes_train.csv`) | 44 | 0.0 | 0.2925 | 0.3698 | 0.904 | 12 | 9 |
| 留出测试集参考 (`dkpes_test.csv`) | 12 | 0.136 | 0.287 | 0.386 | 0.905 | 3 | 3 |

## 三、课题映射

| Study ID | SAB Instance | 阶段重点 | 任务语义 |
| :---: | :---: | :---: | --- |
| `STUDY-01` | `#6` | Discovery / EDA | 探索 `Signal-inhibition` 分布及其与 3D `TanimotoCombo` 等形状相似度的关系 |
| `STUDY-02` | `#7` | Discovery / SAR | 比较活性最高与最低各 10 个分子的 11 种官能团分布，分析构效关系 |
| `STUDY-03` | `#8` | Experimentation | 基于二值化阈值与逻辑回归执行后向特征选择并绘制特征数-准确率曲线 |
| `STUDY-04` | `#5` | Experimentation | 训练并交叉验证随机森林活性分类器，在留出测试集 `dkpes_test.csv` 生成预测结果 |
