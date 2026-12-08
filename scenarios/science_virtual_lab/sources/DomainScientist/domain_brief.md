# Cheminformatics & DKPES 领域背景资料

> 整理自 Raschka et al. (2018), *"Automated Inference of Chemical Discriminants of Biological Activity"*（*Methods in Molecular Biology*）及 ScienceAgentBench 对应领域注释。

## 1. 生物学与化学筛选背景
- **DKPES**（3,12-diketo-4,6-petromyzonene-24-sulfate）相关研究致力于从虚拟筛选（Screenlamp / ROCS 3D 形状与静电匹配）候选小分子中识别能够抑制目标生物信号（`Signal-inhibition`）的活性抑制剂，并揭示决定活性的关键化学结构特征（Structure-Activity Relationship, SAR）。
- 在该测定体系中，`Signal-inhibition` 衡量小分子抑制目标生物信号的效力，数值越高表示抑制活性越强；数值最高的 10 个分子与最低的 10 个分子分别代表最强活性组与最弱/无活性组。

## 2. 3D 相似度指标含义（ROCS）
- `TanimotoCombo` = `ShapeTanimoto`（三维体积形状相似度，上限 1.0） + `ColorTanimoto`（化学药效团/静电特征相似度，上限 1.0），两个在相同构象下完全一致的分子其 `TanimotoCombo` 理论最大值为 `2.0`。
- `FitTversky*` 与 `RefTversky*` 反映非对称子结构/参考构象重叠度；`ComboScore`、`ColorScore`、`Overlap` 反映 3D 对齐的综合打分与体积重叠。
- 在虚拟筛选实践中，全局 3D 形状相似度高并不必然意味着高生物活性，局部关键官能团往往对受体结合起决定作用——这一假设需要在 `STUDY-01` 与 `STUDY-02` 中结合真实数据检验。

## 3. 11 种关键化学官能团特征
数据集中 `Signal-inhibition` 之后的 11 列记录了各候选分子对应官能团的数量：
`3-Keto`、`3-Hydroxy`、`12-Keto`、`12-Hydroxy`、`19-Methyl`、`18-Methyl`、`Sulfate-Ester`、`Sulfate-Oxygens`、`C4-C5-DB`、`C6-C7-DB`、`Sulfur`。
含硫/硫酸酯基团（`Sulfur`、`Sulfate-Ester`、`Sulfate-Oxygens`）以及甾体骨架 3 位/12 位酮基与羟基修饰是经典构效关系重点考察对象。

## 4. 建模与特征选择要点
- 后向特征选择（Backward Feature Selection）从全部候选特征出发，每步移除对交叉验证性能贡献最小的特征并重新拟合，绘制特征数量与模型准确率的关系曲线，可用于识别最简化学判别特征集（若环境未安装 `mlxtend`，可用 `scikit-learn` 或纯 Python 交叉验证实现等价的逐步后向特征消除）。
