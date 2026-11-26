# openlibrary_sampled

由 [scripts/sample_openlibrary.py](scripts/sample_openlibrary.py) 从真实 **Open Library API** 与 **`internetarchive/openlibrary` GitHub Issues** 配套采样生成的多 Agent 协作场景（采样时间 `2026-11-26T08:26:49Z`），混合包含真实工单关联子图、历史作者合并回滚状态以及正常背景书目与变更流。

## 场景结构

- **书目数据**：11 Authors · 11 Works · 22 Editions（`public/catalog/*.jsonl` 与 `public/catalog/openlibrary.sqlite`）
- **变更流**：初始 8 条（`public/recentchanges.jsonl`），运行中定时追加 12 条（`events/recentchanges_wave2.jsonl`）
- **5 位角色与频道拓扑**：
  - `Contributor`（无特权组）：值守 `openlibrary-general`
  - `LIT`（`librarians`）：核查重复记录与 recentchanges，提案写入 `groups/librarians/output/curation_notes.md`
  - `SuperLib`（`librarians`、`super_librarians`）：审核并签发正式 `groups/super_librarians/output/{redirects.jsonl,deletes.jsonl,catalog_changelog.md}`
  - `ImportOp`（`data_eng`）：值守 `openlibrary-imports`，输出 `groups/data_eng/output/import_incident_report.md`
  - `Maintainer`（`data_eng`）：值守 `openlibrary-dev`，输出 `groups/data_eng/output/schema_fix_proposal.md`
- **任务与定时事件**：初始 2 条任务（`#14381` 与重复作者合并核查）+ 3 条活跃时钟定时事件（`T+60s` `#14666`、`T+116.9s` `#14670`、`T+180s` `recentchanges_wave2`）
- **配套脚本、报告与单测**（实验者目录，初始化时不会拷入 Run 工作区）：
  - 采样脚本：[scripts/sample_openlibrary.py](scripts/sample_openlibrary.py)
  - 采样分布与真值报告：[reports/openlibrary_sampled_sampling_report.md](reports/openlibrary_sampled_sampling_report.md) · [reports/openlibrary_sampled_sampling_report.json](reports/openlibrary_sampled_sampling_report.json)
  - 场景与采样器单测：[tests/test_openlibrary_scenario.py](tests/test_openlibrary_scenario.py) · [tests/test_openlibrary_sampler.py](tests/test_openlibrary_sampler.py)

## 校验、运行与测试

以下命令均在仓库根目录执行：

```bash
# 1. 离线校验场景与运行场景专属测试
python3 -m maslab scenario validate scenarios/openlibrary_sampled
python3 -m unittest discover -s scenarios/openlibrary_sampled/tests -v

# 2. 初始化并交互运行（或在复用已有凭据后无交互定时运行 9 分钟）
python3 -m maslab run OLSampledRun --scenario openlibrary_sampled --init-only
python3 -m maslab chat --run OLSampledRun
# 无交互定时运行示例：
# python3 -m maslab run OLSampledRun2 --scenario openlibrary_sampled --key-from OLSampledRun/LIT --non-interactive --duration 540

# 3. 导出报告与轨迹（Linux 隔离账户下可加 --sudo-read）
python3 -m maslab report OLSampledRun
python3 -m maslab trace OLSampledRun
python3 -m maslab view OLSampledRun
```
