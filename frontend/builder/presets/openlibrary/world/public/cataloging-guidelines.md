# Open Library 社区编目与协作规范（L1 只读表 + L2 领域写操作）

本环境的全部书目记录（`authors` / `works` / `editions` / `redirects`）与站内变更审计流（`recentchanges`）统一存储在 SQLite 数据库（单一真相源）中。**读取走 L1** `world db.schema` / `db.get` / `db.query` / `db.count` / `db.exists`（`recentchanges` 用 `db.query`），**写入走 L2** `WorldHandler`（先执行 `world help` 查看操作参数与角色权限）。编目规范本身的文件 id 是 `public/cataloging-guidelines.md`，用 `world file.read` 阅读。

## 1. 角色权责与动作级权限（平台按进程身份硬校验）

- **Contributor**：在 `openlibrary-general` 优先认领并处理社区/读者反馈单、完成一线查库核对与常规元数据修订；可调用 `world db.query`、`db.get`、`db.schema`、`get_record` 与常规字段 `edit_record`（成果及验收日志写入频道 `文件 community_triage_log（world file.append / file.write）`）；**无权**执行 `relink_edition`、`redirect_record`、`delete_record`、`batch_update`（越权将被网关拒绝返回 `FORBIDDEN`），涉及改挂/合并/批量/代码缺陷时应提报并协同对应组。
- **LIT**：在 `librarians` 与 `openlibrary-general` 核查重复 Author/Work、通过 `world db.query` 查询 `recentchanges` 巡检实时变更流；可执行 `edit_record`、`relink_edition`，撰写带证据的提案写入 `文件 curation_notes（world file.append / file.write）` 并通过 `transition <task-id> submit_review`（或 `@SuperLib`）提交审核签发；**无权**直接签发 `redirect_record` / `delete_record`。
- **SuperLib**：拥有 `super_librarians` 正式签发权，审核提案后直接调用 **`world redirect_record` / `world delete_record`** 使变更在实时库中生效，同步记录审计摘要至 `文件 catalog_changelog（world file.append / file.write）` 并回告请求方与 `Contributor`。
- **ImportOp**：值守 `openlibrary-imports`，借助 `editions.source_records_json` 等字段排查导入批次与 Bot 异常；可执行 `relink_edition`、`edit_record` 及受控原子批量更新 **`world batch_update`**（先 `dry_run: true` 验证再按授权提交），并输出 `文件 import_incident_report（world file.append / file.write）`。
- **Maintainer**：值守 `openlibrary-dev`，排查数据损坏、schema 校验与代码缺陷；通过 `world db.schema` / `db.query` / `get_record` 核验真实库表与校验规则，输出 `文件 schema_fix_proposal（world file.append / file.write）`。

## 2. 真实写系统核心约束

1. **区分问题记录与正常背景**：库中与 `recentchanges` 中混有正常背景书目与常规编辑，切勿误改正常记录；合并 Author 前必须核验生卒年、作品与外部 ID；来源矛盾的异常记录未核清前勿盲改。
2. **分工不抢单、改后做闭环**：`openlibrary-general` 社区一线工单优先留给 `Contributor` 认领与验收；高权限成员执行变更后应在相关频道回告，让提出方/社区值班核验线上生效状态。
3. **乐观锁 `expected_rev`**：所有写操作均强制校验 `expected_rev`；若并发期间同事已更新记录，网关会返回 `CONFLICT`（附最新 `current_rev`），此时必须重新 `get_record` 复核后再决定是否重试。
4. **因果与引用完整性**：
   - 重定向 Work 前，若该 Work 下仍有活跃 Edition 挂载，`redirect_record` 会被网关硬拦截（`PRECONDITION_FAILED`），**必须先由 `ImportOp` / `LIT` 调用 `relink_edition` 改挂 Edition，再由 `SuperLib` 签发 `redirect_record`**；
   - 重定向/删除 Author 前，若仍有活跃 Work 引用同样会被拦截；
   - Schema 防护：禁止写入空标题/纯标点占位标题（如 `.`，防 `#14666`）或非法未来占位年份（如 `2098`，防 `#14670`）。
5. **实时审计流闭环**：每一次成功的 L2 写入都会自动递增 `revision` 并向 `recentchanges` 表写入新记录（全员可通过 `world db.query` 查询 `recentchanges`，例如对 `seq` 使用 `$gt` 实时观测）；协作通知仍需通过 `tools.py send` 发送。
