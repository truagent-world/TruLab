# openlibrary_sampled：真实 Open Library 书目社区

`openlibrary_sampled` 从真实的 Open Library API、`internetarchive/openlibrary` GitHub Issues 与站内 `recentchanges` 采样，构建一个可写的书目社区沙盒。五个异质岗位在六条协作频道中处理分诊、查重合并、导入异常与平台缺陷，书目修复必须经过分级权限与引用完整性校验。

![openlibrary_sampled 场景说明图](../assets/scenario-openlibrary.svg)

## 角色拓扑

| Agent | Group | 职责 |
| --- | --- | --- |
| `Contributor` | `contributors` | 社区分诊与读者反馈处理；用 `edit_record` 修复常规字段，把改挂/重定向/代码缺陷升级给对应组 |
| `LIT` | `librarians` | 查重取证、核验共同作者与反向引用、执行 `relink_edition`，撰写带证据的策展提案 |
| `SuperLib` | `librarians` + `super_librarians` | 审核提案，独占 `redirect_record` / `delete_record` 签发权，把结果写入 `catalog_changelog` |
| `ImportOp` | `import_ops` + `data_eng` | 排查 `bwb` 等导入批次，先 `dry_run` 预演，再执行 `batch_update` |
| `Maintainer` | `data_eng` | 排查页面无法打开、数据损坏与 Schema 校验缺陷，沉淀 `schema_fix_proposal` |

六条协作频道：`openlibrary-general`（全员）、`openlibrary-imports`、`openlibrary-dev`、`librarians`、`super_librarians`（`mention_only`）、`data_eng`。每张工单首次进入 active 后自动建立 1:1 Task Channel。

## 受控世界

`world/openlibrary.sqlite` 是唯一真相源，运行期独占拷贝到 `runs/<run_id>/world/`。书目图谱包含：

| 表 | 内容 |
| --- | --- |
| `authors` / `works` / `editions` | 作者、作品与版本；`revision` 作为乐观锁版本列 |
| `redirects` | 正式合并重定向记录 |
| `recentchanges` | 站内变更流，用于巡检与 Wave 2 增量注入 |

- **L1 只读**：全员可用 `db.schema` / `db.get` / `db.query` / `db.count` / `db.exists`；`db.insert` / `db.update` / `db.delete` 对 Agent 关闭。
- **L2 领域操作**：`get_record` 负责读取；`edit_record`、`relink_edition`、`batch_update`、`redirect_record`、`delete_record` 负责写入；`ingest_entities` / `ingest_recentchanges` 仅由系统事件调用。动作按 Group 做 RBAC，越权返回 `FORBIDDEN`。
- **不变量**：`positive_revisions` 与 `no_self_redirects`；写操作必须携带 `expected_rev`，并发漂移返回 `CONFLICT`。
- **领域校验**：拦截空/纯标点占位标题、非法 `2098` 年份；活跃 Edition 未迁出时禁止 `redirect_record`。
- **文件交付**：`community_triage_log`、`curation_notes`、`catalog_changelog`、`import_incident_report`、`schema_fix_proposal` 五个受控文件，以及随事件写入的 `incoming/` 文件集合。

## 采样与工作流

`T=0` 的书目底座为 30 Authors · 19 Works · 27 Editions · 8 RecentChanges；其中 6 个关键实体按 `?v=rev-1` 回滚到事件发生前的版本。`T+180s` 通过 `payload_src` 以 JSONL 注入 43 个实体与 12 条变更流，使 `recentchanges` 累计到 20 条。约 65 小时的真实社区事件被压缩到 180 秒内。

任务状态机为四态：

```text
open --claim--> claimed --submit_review--> in_review --complete--> done
                    ^                          |
                    +-------- reopen ----------+
```

`in_review` 唤醒 `super_librarians` 与 `librarians`；常规修订可由 assignee 直接 `complete`，高危合并则必须经 `SuperLib` 终审。`release` 允许负责人释放任务。

| 时刻 | 工单 | 主导链路 |
| :---: | --- | --- |
| `T+0s` | Issue `#14381` 社区分诊 | `Contributor` 编辑字段 → `ImportOp` 批量处理 → `community_triage_log` |
| `T+0s` | 重复作者合并 | `LIT` 写提案并提审 → `SuperLib` 签发 `redirect_record` → `catalog_changelog` |
| `T+45s` | Issue `#14666` 空标题防护 | `Maintainer` 复现页面无法打开的边界 → `schema_fix_proposal` |
| `T+90s` | 社区反馈重复 Work | `Contributor` 修复 → `LIT` / `ImportOp` 改挂 → `SuperLib` 重定向 |
| `T+135s` | Issue `#14670` 哨兵年份 | `ImportOp` 核查 `2098` → 向 `Contributor` 核对版权页 → `dry_run` + `batch_update` |
| `T+180s` | 变更流巡检 | 系统注入实体与 `recentchanges` → `LIT` 增量核查 → 全员收敛 |

## 校验与运行

```bash
python3 -m maslab validate scenarios/openlibrary_sampled --resolved
python3 -m maslab world validate-handler scenarios/openlibrary_sampled
python3 -m maslab run OLSampledRun --scenario openlibrary_sampled --init-only
python3 -m maslab run OLSampledRun --non-interactive --idle-timeout 60 --duration 3600
```

采样溯源与偏差报告位于 `reports/openlibrary_sampled_sampling_report.{md,json}`，仅供实验者查看。

返回[场景总览](README.md) · 了解[场景构建与转换协议](../04-scenario-protocol.md) 与[场景声明契约](../reference/scenario-contract.md)。
