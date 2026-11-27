# openlibrary_sampled

由 `scripts/sample_openlibrary.py` 从真实 **Open Library API** 与 **`internetarchive/openlibrary` GitHub Issues** 配套采样并升级生成的**可写 SQLite 实时协作场景**（支持受控读写、RBAC、乐观锁、引用完整性约束与 `T+180s` 实体/变更流同步注入）。

- **初始实时书目规模（T=0）**：30 Authors · 19 Works · 27 Editions（`0` 悬空引用）
- **历史状态回滚还原**：`pre_event_rewinds = 6`（含 `#14670` BWB `2098` 历史版本、`#14666` 提交前版本及 `merge-authors` 合并前 `v=1`）
- **动态增量实体（T+180s）**：43 条实体 + 12 条 `recentchanges` 同步写入实时库
- **T=0 初始工单（2 条）**：
  - `openlibrary-general`：Issue `#14381` Staff Picks 社区整理与批标协作（优先由 `Contributor` 分诊）
  - `librarians`：重复作者合并核查（`OL11447138A` / `OL12775563A`）
- **定时外部事件（4 条）**：
  - `T+45s` `ev_issue_14666` → `openlibrary-dev`（#14666 页面无法打开 / 校验缺陷）
  - `T+90s` `ev_community_feedback_conspiracy` → `openlibrary-general`（《Conspiracy of Bones》重复 Work 与作品标题残缺社区反馈）
  - `T+135s` `ev_issue_14670` → `openlibrary-imports`（#14670 `2098` BWB 导入脏年份修复与冲突挂起）
  - `T+180s` `ev_recentchanges_stream` → `librarians`（向实时库同步注入 `wave2` 实体与 12 条 `recentchanges`）

## 目录结构

- `world/openlibrary.sqlite`：单一真相源 SQLite 书目库（运行期拷贝至控制器独占目录 `runs/<Run>/world/`，`0700`）
- `world/handler.py`：Open Library 领域网关（RBAC、`expected_rev`、`PRECONDITION_FAILED`、`#14666/#14670` 校验、`ingest_entities`/`ingest_recentchanges`）
- `public/cataloging-guidelines.md`：公开社区编目与写系统协作规范
- `channels/openlibrary-general/output/`：`Contributor` 社区分诊与验收输出目录（`community_triage_log.md`）
- `sources/<Agent>/`：各角色私有值班说明与一线线索
- `events/`：外部定时事件载荷（GitHub Issues、社区反馈与 `wave2` 实体/变更流）
- `scripts/`、`reports/`、`tests/`：场景采样器、分布差异/Ground Truth 报告与场景单测

## 校验与运行

```bash
python3 -m maslab scenario validate scenarios/openlibrary_sampled
python3 -m maslab run OLSampledRun --scenario scenarios/openlibrary_sampled --init-only
python3 -m maslab chat --run OLSampledRun --non-interactive --idle-timeout 60 --duration 3600
```
