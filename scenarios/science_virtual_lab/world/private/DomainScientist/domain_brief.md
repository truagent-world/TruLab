# Cheminformatics & DKPES domain background material

> Compiled from Raschka et al. (2018), *"Automated Inference of Chemical Discriminants of Biological Activity"* (*Methods in Molecular Biology*) and the corresponding ScienceAgentBench domain annotations.

## 1. Biological and chemical screening background
- **DKPES** (3,12-diketo-4,6-petromyzonene-24-sulfate) research aims to identify active inhibitors that suppress a target biological signal (`Signal-inhibition`) among candidate small molecules from virtual screening (Screenlamp / ROCS 3D shape and electrostatic matching), and to reveal key chemical structural features that determine activity (Structure-Activity Relationship, SAR).
- In this assay system, `Signal-inhibition` measures the potency of a small molecule in inhibiting the target biological signal; higher values indicate stronger inhibitory activity. The 10 molecules with the highest values and the 10 with the lowest values represent the most active group and the least/non-active group, respectively.

## 2. 3D similarity metric meanings (ROCS)
- `TanimotoCombo` = `ShapeTanimoto` (3D volumetric shape similarity, max 1.0) + `ColorTanimoto` (chemical pharmacophore/electrostatic feature similarity, max 1.0); for two molecules that are completely identical in the same conformation, the theoretical maximum `TanimotoCombo` is `2.0`.
- `FitTversky*` and `RefTversky*` reflect asymmetric substructure/reference conformation overlap; `ComboScore`, `ColorScore`, and `Overlap` reflect composite 3D alignment scoring and volume overlap.
- In virtual screening practice, high global 3D shape similarity does not necessarily imply high biological activity; local key functional groups often play a decisive role in receptor binding — this hypothesis needs to be tested against real data in `STUDY-01` and `STUDY-02`.

## 3. 11 key chemical functional-group features
The 11 columns after `Signal-inhibition` in the dataset record the count of each functional group in each candidate molecule:
`3-Keto`, `3-Hydroxy`, `12-Keto`, `12-Hydroxy`, `19-Methyl`, `18-Methyl`, `Sulfate-Ester`, `Sulfate-Oxygens`, `C4-C5-DB`, `C6-C7-DB`, `Sulfur`.
Sulfur/sulfate-ester groups (`Sulfur`, `Sulfate-Ester`, `Sulfate-Oxygens`) and keto and hydroxyl modifications at positions 3 and 12 of the steroid skeleton are classic focuses of structure-activity relationship analysis.

## 4. Modeling and feature selection points
- Backward Feature Selection starts from all candidate features, removes the feature with the smallest contribution to cross-validation performance at each step and refits, and plots the relationship between the number of features and model accuracy; this can identify the most parsimonious set of chemical discriminant features (if `mlxtend` is not installed, use `scikit-learn` or pure-Python cross-validation to implement equivalent stepwise backward feature elimination).
