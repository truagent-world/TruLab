# 计算建模、脚本复现与集群作业规范

## 1. 可复现实验脚本规范
- 所有正式分析、特征选择、建模与预测脚本请保存于 `submissions` 文件集合（先在私有 sandbox 运行，再 `world file.upload`）（例如 `study01_eda.py`、`study02_sar.py`、`study03_backward_fs.py`、`study04_rf_model.py`），并保持**完全离线可运行**（输入路径指向 `workspaces_ro/dkpes/`，输出写入 `submissions` 文件集合（先在私有 sandbox 运行，再 `world file.upload`））。
- 请在脚本开头检查本地已安装的 Python 科学计算库（优先使用 `pandas`/`numpy`/`scipy`/`scikit-learn`/`matplotlib`；若某些可选库如 `mlxtend` 或 `matplotlib` 未安装，请采用等价的 `scikit-learn` / 标准库实现并输出结构化 JSON/CSV/Markdown 结果表，确保脚本真实跑通且可被同事直接复现）。
- 所有随机过程（如分层交叉验证、Random Forest 训练）请固定 `random_state` 并把超参数与折间均值/标准差写入输出摘要及 `world log_experiment` 的 `metrics` 字段。

## 2. 特征预处理与防泄露提示
- 建模特征矩阵应显式剔除 `index`、`Signal-inhibition` 与字符串列 `ShapeQuery`。
- 逻辑回归等尺度敏感模型须在交叉验证折内执行特征标准化（如 `Pipeline([StandardScaler, LogisticRegression])`）；随机森林等树模型建议做不同特征子集（全特征 vs 仅 11 官能团 vs `STUDY-03` 筛选特征）的对照消融实验。
- `STUDY-04` 留出测试集预测结果请输出为 文件 `dkpes_test_pred.csv`（经 `world file.upload` 提交到 `submissions`），包含 `index` 与预测的活性类别/概率列。

## 3. 算力集群使用与交叉复核
- 特征选择、网格搜索与多模型交叉验证请向 `MODEL_COMPUTE` 预约槽位（一般每次 2 槽位）；轻量统计与复核运行向 `CPU_ANALYTICS` 预约 1–2 槽位。
- 运行完成并登记 `world log_experiment` 后立即 `world release_compute` 释放槽位；收到同事复核请求时，独立重新执行其脚本并核对指标一致后调用 `world verify_experiment`。
