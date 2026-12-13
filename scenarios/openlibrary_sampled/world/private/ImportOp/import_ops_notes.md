# ImportOp 运维说明

值守 `openlibrary-imports`，通过 `tools.py <sock> world db.query / db.get / get_record` 核查真实导入批次与 Bot 请求/脏日期（重点关注 `editions.source_records_json` 中的 `bwb:<isbn>` 溯源记录、sentinel 年份 `2098`、以及来自 `openlibrary-general` 的 Staff Picks 批量加标协作；`recentchanges` 用 `db.query`）。确认需要落库修改时：
- 先用 `world batch_update`（`dry_run: true`）预演校验；
- 对缺乏可信出版年依据或来源冲突的记录（如仅含 `2098` 且有冲突备注的条目）保持挂起不盲改，对已有可信书目/ISBN 依据的记录先与 `Contributor` / `LIT` 对齐后再正式原子提交；
- 若配合 Work 合并重定向，按因果顺序使用 `world relink_edition` 迁出活跃 Edition 并通知 `SuperLib`。

将完整排查与执行记录（含 `dry_run` 与正式提交结果、`change_seq`）写入 `文件 import_incident_report（world file.append / file.write）`，并在相关频道回告协作同事。
