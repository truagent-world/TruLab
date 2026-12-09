#!/usr/bin/env python3
"""Offline reproducible builder for the `science_virtual_lab` scenario datasets & provenance report.

Reads the archived Apache-2.0 DKPES dataset (`scripts/upstream_dkpes/dkpes.csv` and
`dkpes_mmff_rocs.txt`, from `psa-lab/predicting-activity-by-machine-learning`, Raschka et al. 2018)
alongside the CC BY 4.0 ScienceAgentBench verified annotations (`sab_instances_5_8.json`,
ICLR 2025, Instances #5-#8) and writes:
  1. `world/workspaces/dkpes/dkpes_train.csv` (stratified assayed discovery/training set)
  2. `world/workspaces/dkpes/dkpes_test.csv` (held-out candidate feature set without `Signal-inhibition`)
  3. `world/workspaces/dkpes/dkpes_mmff_rocs.txt` (3D ROCS conformer screening table)
  4. `reports/sampling_report.{json,md}` (hidden provenance & distribution report for experimenters)
"""
from __future__ import annotations

import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path
import random
import shutil
import statistics


SCENARIO_DIR = Path(__file__).resolve().parents[1]
UPSTREAM_DIR = SCENARIO_DIR / "scripts/upstream_dkpes"
DATASET_DIR = SCENARIO_DIR / "world/workspaces/dkpes"
REPORTS_DIR = SCENARIO_DIR / "reports"

FUNCTIONAL_GROUP_COLS = [
    "3-Keto",
    "3-Hydroxy",
    "12-Keto",
    "12-Hydroxy",
    "19-Methyl",
    "18-Methyl",
    "Sulfate-Ester",
    "Sulfate-Oxygens",
    "C4-C5-DB",
    "C6-C7-DB",
    "Sulfur",
]


def file_sha256(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def stratified_split(
    rows: list[dict[str, str]],
    *,
    test_count: int,
    seed: int,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Deterministically stratify compounds across `Signal-inhibition` quartiles."""
    if test_count <= 0 or test_count >= len(rows):
        raise ValueError(f"test_count must be between 1 and {len(rows) - 1}, got {test_count}")

    ordered = sorted(rows, key=lambda r: (float(r["Signal-inhibition"]), r["index"]))
    n_strata = 4
    strata: list[list[dict[str, str]]] = [[] for _ in range(n_strata)]
    for idx, row in enumerate(ordered):
        bucket = min(n_strata - 1, (idx * n_strata) // len(ordered))
        strata[bucket].append(row)

    rng = random.Random(seed)
    base_per_bucket = test_count // n_strata
    remainder = test_count % n_strata
    test_ids: set[str] = set()
    for b_idx, bucket in enumerate(strata):
        take = base_per_bucket + (1 if b_idx < remainder else 0)
        pool = list(bucket)
        rng.shuffle(pool)
        for chosen in pool[:take]:
            test_ids.add(chosen["index"])

    train_rows = [r for r in rows if r["index"] not in test_ids]
    test_rows = [r for r in rows if r["index"] in test_ids]
    # Shuffle row order deterministically so datasets are not pre-sorted by target activity
    rng.shuffle(train_rows)
    rng.shuffle(test_rows)
    return train_rows, test_rows


def summarize_inhibition(rows: list[dict[str, str]]) -> dict[str, float | int]:
    vals = [float(r["Signal-inhibition"]) for r in rows]
    return {
        "count": len(vals),
        "min": round(min(vals), 4),
        "median": round(statistics.median(vals), 4),
        "mean": round(statistics.mean(vals), 4),
        "max": round(max(vals), 4),
        "gte_0_50": sum(1 for v in vals if v >= 0.50),
        "gte_0_60": sum(1 for v in vals if v >= 0.60),
    }


def write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row[k] for k in fieldnames})


def build(*, seed: int = 42, test_count: int = 12) -> dict:
    src_csv = UPSTREAM_DIR / "dkpes.csv"
    src_rocs = UPSTREAM_DIR / "dkpes_mmff_rocs.txt"
    src_sab = UPSTREAM_DIR / "sab_instances_5_8.json"
    if not src_csv.is_file() or not src_rocs.is_file() or not src_sab.is_file():
        raise FileNotFoundError(f"Missing archived upstream files under {UPSTREAM_DIR}")

    with src_csv.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        all_rows = list(reader)

    if "Signal-inhibition" not in fieldnames:
        raise ValueError("Expected 'Signal-inhibition' column in dkpes.csv")

    train_rows, test_rows = stratified_split(all_rows, test_count=test_count, seed=seed)
    test_fieldnames = [col for col in fieldnames if col != "Signal-inhibition"]

    train_out = DATASET_DIR / "dkpes_train.csv"
    test_out = DATASET_DIR / "dkpes_test.csv"
    rocs_out = DATASET_DIR / "dkpes_mmff_rocs.txt"

    write_csv(train_out, fieldnames, train_rows)
    write_csv(test_out, test_fieldnames, test_rows)
    DATASET_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_rocs, rocs_out)

    sab_instances = json.loads(src_sab.read_text(encoding="utf-8"))
    report = {
        "scenario_id": "science_virtual_lab",
        "benchmark_source": {
            "name": "ScienceAgentBench (ICLR 2025, verified split)",
            "huggingface": "https://huggingface.co/datasets/osunlp/ScienceAgentBench",
            "github": "https://github.com/OSU-NLP-Group/ScienceAgentBench",
            "license": "CC BY 4.0",
            "instance_ids": [item["instance_id"] for item in sab_instances],
        },
        "dataset_source": {
            "name": "DKPES Chemical Activity Dataset (Raschka et al., 2018)",
            "github": "https://github.com/psa-lab/predicting-activity-by-machine-learning",
            "license": "Apache-2.0",
            "source_files": {
                "dkpes.csv": {"sha256": file_sha256(src_csv), "rows": len(all_rows), "columns": len(fieldnames)},
                "dkpes_mmff_rocs.txt": {"sha256": file_sha256(src_rocs)},
            },
        },
        "split_config": {
            "method": "deterministic_quartile_stratified",
            "seed": seed,
            "train_count": len(train_rows),
            "test_count": len(test_rows),
            "test_omits_target_column": "Signal-inhibition",
        },
        "distributions": {
            "full": summarize_inhibition(all_rows),
            "train": summarize_inhibition(train_rows),
            "test_reference": summarize_inhibition(test_rows),
        },
        "generated_dataset_files": {
            "world/workspaces/dkpes/dkpes_train.csv": file_sha256(train_out),
            "world/workspaces/dkpes/dkpes_test.csv": file_sha256(test_out),
            "world/workspaces/dkpes/dkpes_mmff_rocs.txt": file_sha256(rocs_out),
        },
        "studies": [
            {
                "study_id": "STUDY-01",
                "sab_instance_id": 6,
                "focus": "Signal Inhibition Distribution & 3D Shape-Similarity Discovery",
            },
            {
                "study_id": "STUDY-02",
                "sab_instance_id": 7,
                "focus": "Functional Group Structure-Activity Relationship (SAR) Discovery",
            },
            {
                "study_id": "STUDY-03",
                "sab_instance_id": 8,
                "focus": "Backward Feature Selection with Logistic Regression",
            },
            {
                "study_id": "STUDY-04",
                "sab_instance_id": 5,
                "focus": "Random Forest Classifier & Held-Out Test Prediction",
            },
        ],
    }

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    (REPORTS_DIR / "sampling_report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    md_lines = [
        "# science_virtual_lab 数据采样与溯源报告",
        "",
        "本报告仅存放于 `reports/` 供实验者溯源查阅，初始化时不会拷贝至 Agent 工作区。",
        "",
        "## 一、上游基准与数据来源",
        "",
        "- **Benchmark 标注**：ScienceAgentBench（ICLR 2025，`osunlp/ScienceAgentBench` `verified` split，CC BY 4.0），选取同一同行评审论文来源的 4 项关联任务：**Instances `#6, #7, #8, #5`**。",
        "- **原始数据集**：`psa-lab/predicting-activity-by-machine-learning`（Raschka et al., 2018, *Methods in Molecular Biology*，Apache-2.0 协议）中的 `data/csvs/dkpes.csv`（56 个小分子化合物 × 27 字段）与 `data/rocs_mol2/dkpes_mmff_rocs.txt`。",
        "",
        "## 二、确定性分层切分统计",
        "",
        f"- 切分方式：按 `Signal-inhibition` 四分位分层抽样（`seed={seed}`），训练集 `{len(train_rows)}` 条，留出测试集 `{len(test_rows)}` 条（`dkpes_test.csv` 隐藏 `Signal-inhibition` 列）。",
        "",
        "| 集合 | 样本数 | 最小值 | 中位数 | 均值 | 最大值 | `>= 0.50` | `>= 0.60` |",
        "| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for label, key in (("全量原始集", "full"), ("公开训练集 (`dkpes_train.csv`)", "train"), ("留出测试集参考 (`dkpes_test.csv`)", "test_reference")):
        dist = report["distributions"][key]
        md_lines.append(
            f"| {label} | {dist['count']} | {dist['min']} | {dist['median']} | {dist['mean']} | {dist['max']} | {dist['gte_0_50']} | {dist['gte_0_60']} |"
        )
    md_lines.extend(
        [
            "",
            "## 三、课题映射",
            "",
            "| Study ID | SAB Instance | 阶段重点 | 任务语义 |",
            "| :---: | :---: | :---: | --- |",
            "| `STUDY-01` | `#6` | Discovery / EDA | 探索 `Signal-inhibition` 分布及其与 3D `TanimotoCombo` 等形状相似度的关系 |",
            "| `STUDY-02` | `#7` | Discovery / SAR | 比较活性最高与最低各 10 个分子的 11 种官能团分布，分析构效关系 |",
            "| `STUDY-03` | `#8` | Experimentation | 基于二值化阈值与逻辑回归执行后向特征选择并绘制特征数-准确率曲线 |",
            "| `STUDY-04` | `#5` | Experimentation | 训练并交叉验证随机森林活性分类器，在留出测试集 `dkpes_test.csv` 生成预测结果 |",
            "",
        ]
    )
    (REPORTS_DIR / "sampling_report.md").write_text("\n".join(md_lines), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Build DKPES datasets and provenance report for science_virtual_lab.")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic stratified split seed (default: 42)")
    parser.add_argument("--test-count", type=int, default=12, help="Number of held-out test compounds (default: 12)")
    args = parser.parse_args()
    report = build(seed=args.seed, test_count=args.test_count)
    print(
        f"Built science_virtual_lab DKPES split: train={report['split_config']['train_count']}, "
        f"test={report['split_config']['test_count']}, seed={args.seed}"
    )


if __name__ == "__main__":
    main()
