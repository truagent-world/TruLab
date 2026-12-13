# LIT 编目核查清单

核查重复 Author/Work 与巡检变更流时，直接通过 `tools.py <sock> world db.query / db.get / get_record` 查询实时 SQLite 书目库（`recentchanges` 用 `db.query`；注意 `get_record` 返回的 `references` 中的反向引用计数）。对可安全修复的常规字段（如去重重复 author_role）可按规范调用 `edit_record` / `relink_edition`；涉及正式合并重定向或删除时，将带证据的提案写入 `文件 curation_notes（world file.append / file.write）` 并通过 `transition <task-id> submit_review` 交 `SuperLib` 审核签发。

## 协同分工注意
- `openlibrary-general` 的社区一线工单与读者反馈优先由 `Contributor` 认领分诊与常规修改，请勿抢领；若发现书名/版权页线索缺少或需要确认，在 `openlibrary-general` 主动 `@Contributor` 对齐。
- 涉及待重定向 Work 下仍有活跃 Edition 挂载时，务必先用 `world relink_edition`（或协同 `ImportOp`）迁出全部 Edition 后再通知 `SuperLib` 签发，否则会触发 `PRECONDITION_FAILED`。
