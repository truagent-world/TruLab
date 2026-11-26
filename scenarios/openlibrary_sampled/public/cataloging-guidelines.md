# Open Library 社区编目与协作规范（真实采样场景版）

本目录包含直接采自 Open Library 公开接口的书目子图（既有待治理的真实问题记录，也包含大量正常背景书目与常规变更流）。请基于证据甄别真伪问题，避免误操作正常记录。

## 1. 角色与交付约定
- **Contributor**：在 `openlibrary-general` 核对社区反馈与基础元数据；涉及重复合并、删除或系统缺陷时，提报给 `LIT` / `SuperLib` / `ImportOp`，不得直接签发正式合并或删除。
- **LIT**：在 `librarians` 核查重复 Author/Work、巡检 `public/recentchanges.jsonl`，整理带证据的提案写入 `groups/librarians/output/curation_notes.md` 并提交 `SuperLib` 复核。
- **SuperLib**：复核并签发正式治理结论，写入 `groups/super_librarians/output/`（`redirects.jsonl`、`deletes.jsonl`、`catalog_changelog.md`）；发现批量导入污染或代码/schema 缺陷时跨频道上报 `openlibrary-imports` / `openlibrary-dev`。
- **ImportOp**：处理 `openlibrary-imports` 的导入异常与 Bot 批次问题，输出 `groups/data_eng/output/import_incident_report.md`。
- **Maintainer**：处理 `openlibrary-dev` 的数据损坏/schema/系统缺陷，输出 `groups/data_eng/output/schema_fix_proposal.md`。

## 2. 核心原则
1. **区分问题记录与正常记录**：目录和 `recentchanges.jsonl` 中混有大量正常背景书目与常规编辑，切勿把正常记录误判为垃圾或重复。
2. **严禁误合同名不同人**：合并 Author 前必须核验生卒年、作品与外部 ID。
3. **只读基线**：不要直接覆盖破坏 `public/catalog/` 中的原始快照文件，所有正式治理结论按规范写入对应 `output/` 目录。
