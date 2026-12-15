# science_virtual_lab data sampling and provenance report

This report is stored only in `reports/` for experimenter provenance reference and is not copied into the agent workspace at initialization.

## 1. Upstream benchmark and data sources

- **Benchmark annotation**: ScienceAgentBench (ICLR 2025, `osunlp/ScienceAgentBench` `verified` split, CC BY 4.0); 4 linked tasks from the same peer-reviewed paper source were selected: **Instances `#6, #7, #8, #5`**.
- **Original dataset**: `data/csvs/dkpes.csv` (56 small-molecule compounds × 27 fields) and `data/rocs_mol2/dkpes_mmff_rocs.txt` from `psa-lab/predicting-activity-by-machine-learning` (Raschka et al., 2018, *Methods in Molecular Biology*, Apache-2.0 license).

## 2. Deterministic stratified split statistics

- Split method: stratified sampling by `Signal-inhibition` quartiles (`seed=42`); training set `44` rows and held-out test set `12` rows (`dkpes_test.csv` hides the `Signal-inhibition` column).

| Set | Samples | Min | Median | Mean | Max | `>= 0.50` | `>= 0.60` |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Full original set | 56 | 0.0 | 0.2925 | 0.3733 | 0.905 | 15 | 12 |
| Public training set (`dkpes_train.csv`) | 44 | 0.0 | 0.2925 | 0.3698 | 0.904 | 12 | 9 |
| Held-out test set reference (`dkpes_test.csv`) | 12 | 0.136 | 0.287 | 0.386 | 0.905 | 3 | 3 |

## 3. Study mapping

| Study ID | SAB Instance | Phase focus | Task semantics |
| :---: | :---: | :---: | --- |
| `STUDY-01` | `#6` | Discovery / EDA | Explore the `Signal-inhibition` distribution and its relationship with 3D shape similarity measures such as `TanimotoCombo` |
| `STUDY-02` | `#7` | Discovery / SAR | Compare the 11 functional-group distributions of the top 10 and bottom 10 molecules by activity and analyze structure-activity relationships |
| `STUDY-03` | `#8` | Experimentation | Perform backward feature selection with binarization thresholds and logistic regression, and plot the feature-count vs. accuracy curve |
| `STUDY-04` | `#5` | Experimentation | Train and cross-validate a random forest activity classifier and generate predictions on the held-out test set `dkpes_test.csv` |
