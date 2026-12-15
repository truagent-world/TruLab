# Computational modeling, script reproduction, and cluster job guidelines

## 1. Reproducible experiment script guidelines
- Save all formal analysis, feature selection, modeling, and prediction scripts in the `submissions` file collection (run in the private sandbox first, then `world file.upload`) (for example `study01_eda.py`, `study02_sar.py`, `study03_backward_fs.py`, `study04_rf_model.py`), and keep them **fully runnable offline** (input paths point to `workspaces_ro/dkpes/`, outputs are written to the `submissions` file collection (run in the private sandbox first, then `world file.upload`)).
- At the top of scripts, check locally installed Python scientific computing libraries (prefer `pandas`/`numpy`/`scipy`/`scikit-learn`/`matplotlib`; if optional libraries such as `mlxtend` or `matplotlib` are not installed, use equivalent `scikit-learn` / standard-library implementations and output structured JSON/CSV/Markdown result tables, ensuring the script actually runs and can be reproduced directly by colleagues).
- Fix `random_state` for all stochastic processes (such as stratified cross-validation and Random Forest training), and record hyperparameters and cross-fold means/standard deviations in the output summary and the `metrics` field of `world log_experiment`.

## 2. Feature preprocessing and leakage prevention tips
- The modeling feature matrix should explicitly exclude `index`, `Signal-inhibition`, and the string column `ShapeQuery`.
- Scale-sensitive models such as logistic regression must standardize features inside the cross-validation folds (e.g. `Pipeline([StandardScaler, LogisticRegression])`); tree models such as random forests should run comparative ablation experiments with different feature subsets (all features vs. only the 11 functional groups vs. `STUDY-03` selected features).
- Output the `STUDY-04` held-out test set predictions as the file `dkpes_test_pred.csv` (submitted to `submissions` via `world file.upload`), including `index` and the predicted activity class/probability columns.

## 3. Compute cluster usage and cross-verification
- For feature selection, grid search, and multi-model cross-validation, reserve slots from `MODEL_COMPUTE` (typically 2 slots per run); for lightweight statistics and verification runs, reserve 1–2 slots from `CPU_ANALYTICS`.
- After a run completes and `world log_experiment` is logged, immediately call `world release_compute` to release slots; when receiving a colleague's verification request, independently re-run their script, confirm the metrics match, and call `world verify_experiment`.
