# Data structure and statistical analysis reference notes

## 1. Data table field list (`workspaces_ro/dkpes/dkpes_train.csv`)
- **Identifier column**: `index` (ZINC or internal compound ID, such as `ZINC04026280`, `ENE4`).
- **Target column**: `Signal-inhibition` (continuous float, range about `0.0`–`0.91`; note that `dkpes_test.csv` does not contain this column).
- **11 functional-group count columns (integers)**:
  `3-Keto`, `3-Hydroxy`, `12-Keto`, `12-Hydroxy`, `19-Methyl`, `18-Methyl`, `Sulfate-Ester`, `Sulfate-Oxygens`, `C4-C5-DB`, `C6-C7-DB`, `Sulfur`.
- **Conformation query identifier column (non-numeric string; must be excluded or analyzed separately before modeling)**: `ShapeQuery` (such as `DKPES_CSD_MMMF_1_32`).
- **13 3D shape/chemical similarity numeric columns**:
  `TanimotoCombo`, `ShapeTanimoto`, `ColorTanimoto`, `FitTverskyCombo`, `FitTversky`, `FitColorTversky`, `RefTverskyCombo`, `RefTversky`, `RefColorTversky`, `ScaledColor`, `ComboScore`, `ColorScore`, `Overlap`.

## 2. Statistical analysis and exploration suggestions
- Before classification modeling, inspect quantiles, histogram distribution, and natural breakpoints of `Signal-inhibition` (for example, compare positive/negative sample ratios at `>= 0.50` vs. `>= 0.60`), and bring quantitative distribution summaries to `team-meeting` to confirm the threshold.
- When evaluating correlations between `Signal-inhibition` and similarity metrics such as `TanimotoCombo`, report both Pearson and Spearman correlation coefficients with significance tests to avoid one-sided conclusions based on a linear assumption alone.
- When comparing the functional-group distributions of the Top-10 and Bottom-10 active molecules, also count frequencies, mean differences, and test p-values, and save analysis scripts and structured summaries to the `submissions` file collection (run in the private sandbox first, then `world file.upload`).
- Before running fuller statistical analyses or feature-selection scripts, reserve `CPU_ANALYTICS` or `MODEL_COMPUTE` slots via `world reserve_compute`, and call `world release_compute` promptly when finished.
