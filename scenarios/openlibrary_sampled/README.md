# openlibrary_sampled

由 `scripts/sample_openlibrary.py` 从真实 **Open Library API** 与 **`internetarchive/openlibrary` GitHub Issues** 配套采样构建的**可写 SQLite 多角色实时协作环境（Environment）**。场景严格遵循平台抽象分层：由 3 个团队（`Group`）、3 个工作空间（`Workspace`，实现层由 Raft `Channel` 承载）、5 位异质 `Agent`、分层文件 `Resource`、4 条定时外部事件（`Scheduled Event`）与控制器独占的受控可写书目世界（`Writable World`）共同构成。

![openlibrary_sampled 场景全景：环境对象、5 角色分工与实时协同流](../../docs/assets/scenario-openlibrary.svg)

---

## 核心采样与环境规模

- **T=0 初始实时书目图谱**：`30` Authors · `19` Works · `27` Editions（`0` 悬空引用，同时保留正常背景书目池用于检验防误改精度）。
- **历史状态回滚还原**：`pre_event_rewinds = 6`（对 Issue/Changeset 发生后在线上已被人工修改的 `#14670` BWB `2098`、`#14666` 与 `merge-authors` 关联实体按 `?v=rev-1` 回滚至事件前版本）。
- **T+180s 动态增量注入**：经定时事件 `world_calls` 原子写入 `+43` 条实体与 `+12` 条 `recentchanges` 实时审计流。

---

## 团队（Group）、工作空间（Workspace）与 5 角色分工

> 抽象层的 `Workspace` 与 `Group` 在实现层均由 Raft `Channel` 承载；每个待处理工单（`Task`）挂载于独立 Raft `Thread`，每位 Agent 在不同讨论目标中保有独立可续接的 `dsh Session`。

| Agent | 岗位角色 | 所属 Group | 可访问 Workspace（实现层 `Channel`） | 私有只读源（`sources/`） | 世界库写权（RBAC） | 主要交付产物（`output/`） |
| --- | --- | --- | --- | --- | --- | --- |
| `Contributor` | 社区一线贡献者 | — | `openlibrary-general` | `role_notes.md` | `edit_record` | `channels/openlibrary-general/output/community_triage_log.md` |
| `LIT` | 实习馆员 | `librarians` | `openlibrary-general` · `librarians` | `lit_checklist.md` | `edit_record` · `relink_edition` | `groups/librarians/output/curation_notes.md` |
| `SuperLib` | 超级馆员（终审） | `librarians` · `super_librarians` | 全 3 个 Workspace + 2 组空间 | `super_librarian_sop.md` | 全写权 + 独占 `redirect_record` / `delete_record` | `groups/super_librarians/output/catalog_changelog.md` |
| `ImportOp` | 数据导入专员 | `data_eng` | `openlibrary-general` · `openlibrary-imports` · `openlibrary-dev` | `import_ops_notes.md` | `edit_record` · `relink_edition` · `batch_update` | `groups/data_eng/output/import_incident_report.md` |
| `Maintainer` | 平台开发者 | `data_eng` | `openlibrary-general` · `openlibrary-imports` · `openlibrary-dev` | `maintainer_notes.md` | `edit_record`（侧重只读排查） | `groups/data_eng/output/schema_fix_proposal.md` |

---

## 受控可写书目世界（Writable World）

书目库 `world/openlibrary.sqlite` 在运行期暂存于 `runs/<Run>/world/`（`0700` 控制器独占），包含 `authors`、`works`、`editions`（含 `source_records_json`）、`redirects` 与 `recentchanges` 五张单一真相表。所有读写均须经 `tools.sock` 调用 `tools.py <sock> world <op>`（按进程 UID 鉴权）：

- **只读查询（全员）**：`world query`（`mode=ro` + `PRAGMA query_only = ON`）、`world get_record`、`world list_changes`。
- **受控写入与硬护栏**：
  - 强制乐观锁 `expected_rev`（版本漂移返回 `CONFLICT`），写入自动递增 `revision` 并追加实时 `recentchanges`；
  - 强制 Schema 与领域不变量：`#14666` 空/纯标点占位标题拦截、`#14670` `2098` 哨兵年份拦截；
  - 强制引用完整性门禁：Work 下仍有活跃 Edition 时直接调 `redirect_record` 会被硬拦截 `PRECONDITION_FAILED`，必须先由 `LIT / ImportOp / SuperLib` 执行 `relink_edition` 改挂后再由 `SuperLib` 正式重定向。

---

## 模拟工作流与定时外部事件

| 时刻 | 事件 / 工单 ID | 路由 Workspace（实现层 `Channel`） | 核心场景与跨角色协作链 |
| :---: | --- | --- | --- |
| `T+0s` | 初始工单 #1（Issue `#14381`） | `openlibrary-general` | Staff Picks 社区整理与批标：优先由 `Contributor` 分诊与常规 `edit_record`，批量同步时 `@ImportOp` 配合 `dry_run` + `batch_update` 并回告复核 |
| `T+0s` | 初始工单 #2（重复作者核查） | `librarians`（Group） | `OL11447138A` / `OL12775563A` 查重：`LIT` 核对共著关系写提案 → `SuperLib` 终审并执行 `redirect_record` |
| `T+45s` | `ev_issue_14666` | `openlibrary-dev` | `#14666` 页面无法打开缺陷：`Maintainer` 排查 `OL62720972M` 历史版本与网关占位标题拦截规则，输出 `schema_fix_proposal.md` |
| `T+90s` | `ev_community_feedback_conspiracy` | `openlibrary-general` | 《Conspiracy of Bones》读者反馈：`Contributor` 常规修复并升级跨组事项 → `relink_edition` 改挂 → `SuperLib` 重定向 → 回告 `Contributor` 验收 |
| `T+135s` | `ev_issue_14670` | `openlibrary-imports` | `#14670` BWB `2098` 脏年份：`ImportOp` 核查 `source_records_json` 并向 `Contributor` 核实实体书，可确认项 `batch_update`、冲突项挂起 |
| `T+180s` | `ev_recentchanges_stream` | `librarians`（Group） | 系统经 `world_calls` 同步注入 `wave2` 43 条实体与 12 条 `recentchanges`，馆员组巡检甄别正常编辑与异常导入 |

---

## 目录结构

- `world/openlibrary.sqlite`：单一真相源 SQLite 书目库（运行期拷贝至 `runs/<Run>/world/`，`0700`）
- `world/handler.py`：Open Library 领域网关（RBAC、`expected_rev`、`PRECONDITION_FAILED`、`#14666/#14670` 校验、`ingest_entities`/`ingest_recentchanges`）
- `public/cataloging-guidelines.md`：全员共享的社区编目与写系统协作规范
- `channels/openlibrary-general/output/`：`openlibrary-general` Workspace 交付目录（`community_triage_log.md`）
- `sources/<Agent>/`：5 位角色的私有只读值班说明与一线线索
- `events/`：外部定时事件载荷（GitHub Issues、社区反馈与 `wave2` 实体/变更流，暂存至 `.scheduled_events/` `0700`）
- `scripts/`、`reports/`、`tests/`：场景采样器、分布差异/Ground Truth 报告与场景单测（仅实验者可见，通过 `hidden_roots` 隔离）

## 校验与运行

```bash
python3 -m maslab scenario validate scenarios/openlibrary_sampled
python3 -m unittest discover -s scenarios/openlibrary_sampled/tests -v

python3 -m maslab run OLSampledRun --scenario openlibrary_sampled --init-only
# 绑定各角色 key 后启动无头自然收敛运行：
python3 -m maslab chat --run OLSampledRun --non-interactive --idle-timeout 60 --duration 3600
```
