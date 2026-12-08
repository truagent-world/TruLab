# openlibrary_sampled

本场景由 `scripts/sample_openlibrary.py` 从真实 **Open Library API** 与 **`internetarchive/openlibrary` GitHub Issues** 配套采样构建，将真实开源书目社区的多角色运营、分级权限与实时写库协作投影为 `Context-server` 内的封闭可交互**环境（Environment）**。

---

## 一、背景：现实中的 Open Library 人工社区场景

[**Open Library**](https://openlibrary.org) 是由 Internet Archive 运营的全球开放书目库（类似“维基百科版的图书馆总目录”），核心维护三层实体图谱——**作者（`Author`）→ 作品（`Work`）→ 版本（`Edition`）**，并持续产生全站变更审计流（`/recentchanges`）与开源仓库工单（`internetarchive/openlibrary` GitHub Issues）。

### 现实社区日常在做什么
1. **社区编目与读者纠错**：整理主页书单（如把历史 `archive.org` 标签迁入“Books we love / Staff Picks”）、根据读者手里实体书的版权页核对完整书名/出版年/ISBN、补全残缺字段。
2. **书目图谱去重与治理**：甄别重复创建的 `Author` 或 `Work`（同时严防同名不同人误合），将散落的 `Edition` 改挂到规范主 `Work` 下，再执行正式合并重定向（`redirect`）或删除（`delete`）。
3. **合作源批量导入与 Bot 运维**：图书馆 MARC、Better World Books（`bwb`）等外部数据源经 `ImportBot` 批量入库，常出现哨兵占位年份（如 `2098`）、来源字段冲突或重复记录，需要溯源 `source_records`、预演校验、分流批改并对争议项保持挂起。
4. **平台缺陷与 Schema 防护**：排查破坏性编辑导致记录页面无法打开（如空/纯标点占位标题）等平台级缺陷，推动校验规则与代码修复。
5. **实时变更流巡检**：馆员团队持续巡检 `/recentchanges`，在大量正常编辑与 Bot 导入中及时识别异常修改或重复入库。

### 现实中的 5 类核心角色与协作方式

| 现实社区角色 | 场景对应 Agent | 核心职责 | 为什么必须跨角色协作 |
| --- | :---: | --- | --- |
| **普通社区贡献者**（Community Contributor） | `Contributor` | 一线分诊社区工单与读者反馈，凭借实体书/一线线索做常规字段修订与改后验收 | 持有最贴近读者的实体书线索，但**无权**改挂 `Edition`、跑批或合并重定向，必须升级协作 |
| **实习馆员**（Librarian-in-Training） | `LIT` | 查重取证、核验共同作者与反向引用、执行 `Edition` 改挂、巡检变更流并撰写合并提案 | 负责一线编目调查与前置整理，但**无权**直接签发不可逆的 `redirect / delete` |
| **超级馆员**（Super Librarian） | `SuperLib` | 审核编目提案，唯一拥有正式 `redirect / delete` 签发权，并在变更生效后回告社区 | 高危操作受引用完整性硬门禁约束：合并 `Work` 前须先由 `LIT / ImportOp` 迁出活跃 `Edition` |
| **数据导入 / Bot 运维**（Import Operator） | `ImportOp` | 排查 `bwb` 等导入批次脏数据，使用 `dry_run` 预演并执行受控原子批量更新 | 掌握导入批次溯源，但缺少实体书核实线索，需跨空间向 `Contributor` 求证后再决定改库或挂起 |
| **开源平台维护者**（Maintainer） | `Maintainer` | 排查页面无法打开、数据损坏与 Schema 校验缺陷，沉淀工程与防护修复方案 | 定位系统边界问题后需与 `ImportOp`、`SuperLib` 对齐写入路径与防护口径 |

---

## 二、环境结构：角色分工、权限范围与可交互资源

`openlibrary_sampled`（`schema_version: 2.0`）将上述真实运营体系映射为正交的平台核心抽象：**5 个纯身份标签（`Group`：`contributors / librarians / super_librarians / import_ops / data_eng`）**、**6 个独立协作空间（`Channel`：`openlibrary-general / openlibrary-imports / openlibrary-dev / librarians / super_librarians (wake_mode: mention_only) / data_eng`）**、**5 位异质 `Agent`**、**4 态 v2 任务状态机（`open -> claimed -> in_review -> done`；`in_review` 唤醒 `group:super_librarians` 与 `group:librarians`；每轮认领上限沿用内核默认 1）**以及控制器独占的**两层书目世界（L1 只读表 + L2 `WorldHandler`）**：

![openlibrary_sampled 场景说明图](../../docs/assets/scenario-openlibrary.svg)

### 采样规模与数据保真
- **T=0 初始书目图谱**：`30` Authors · `19` Works · `27` Editions · `8` Initial RecentChanges（`0` 悬空引用，混入正常背景书目池以检验零误伤精度）。
- **历史状态回滚（Pre-Event Rewind）**：`6` 个关键实体按 `?v=rev-1` 回滚至 Issue/合并发生前版本（含 `#14670` BWB `2098`、`#14666` 损坏前版本及 `merge-authors` 合并前 `v=1`）。
- **T+180s 动态增量注入**：通过事件规则 `world_call` 动作向实时库原子注入 `+43` 条关联实体与 `+12` 条 `recentchanges`（全量累计 `20` 条）。

### 两层书目世界与硬护栏（L1 `world.database.tables` + L2 `WorldHandler` + `@invariant`）
书目库 `world/openlibrary.sqlite` 运行期暂存于 `runs/<Run>/world/`（`0700` 控制器独占），包含 `authors`、`works`、`editions`（含 `source_records_json`）、`redirects`、`recentchanges` 五张单一真相表。读取走 L1 只读表（`world.database.tables` 对五个组开放 `read_by`，经 `world db.schema` / `db.get` / `db.query` / `db.count` / `db.exists`；`recentchanges` 用 `db.query`）。写入走 L2 `maslab.world_sdk.WorldHandler`，不变式由 handler 上的 `@invariant` 守卫。全员通过 `tools.sock` 调用 `tools.py <sock> world <op>`（内核 `SO_PEERCRED` UID 鉴权）：
- **L1 只读（全员）**：`world db.schema`、`db.get`、`db.query`、`db.count`、`db.exists`，以及 L2 `world get_record`。`authors` / `works` / `editions` 声明乐观锁 `revision`。L1 写操作（`db.insert` / `db.update` / `db.delete`）对全员关闭。
- **L2 动作级 RBAC**：`edit_record`（全员组）、`relink_edition`（`librarians / super_librarians / import_ops`）、`batch_update`（`import_ops / super_librarians`，支持 `dry_run`）、`redirect_record / delete_record`（仅 `super_librarians` 独占）；越权调用直接返回 `FORBIDDEN`。
- **并发、不变式与引用护栏**：写操作强制 `expected_rev`（并发漂移返回 `CONFLICT` 并在轨迹记录 `concurrency_signals`）；`@invariant` 强制 `positive_revisions` 与 `no_self_redirects`（违规回滚并报 `INVARIANT_VIOLATION`）；领域层拦截空/纯标点占位标题（防 `#14666`）、非法 `2098` 年份（防 `#14670`）及活跃引用未迁移时的 `redirect_record`（返回 `PRECONDITION_FAILED`）。

---

## 三、协作流程：6 条实时工单与跨角色闭环

`T+0s ~ T+180s` 事件按等距节拍（`45s` 步进）触发，驱动 5 位 Agent 在各自的 `Task Thread`（独立 `dsh Session`）与共享 `Channel` 间异步协同：

| 时刻 | 事件 / 工单 | 入口 Channel | 主导与联动链路 |
| :---: | --- | --- | --- |
| `T+0s` | 初始工单 #1 · Issue `#14381` | `openlibrary-general` | `eligible: group:contributors` → `Contributor` 认领核查并常规 `edit_record` → 批量 `@ImportOp` → 验收写 `channels/openlibrary-general/output/community_triage_log.md` |
| `T+0s` | 初始工单 #2 · 重复作者合并 | `librarians` | `eligible: group:librarians` → `LIT` 写提案 `channels/librarians/output/curation_notes.md` 并 `submit_review` 唤醒 `SuperLib` → `redirect_record` 签发写 `channels/super_librarians/output/catalog_changelog.md` |
| `T+45s` | `ev_issue_14666` | `openlibrary-dev` | `eligible: group:data_eng` → `Maintainer` 复现 `OL62720972M` 拦截边界 → 输出 `channels/data_eng/output/schema_fix_proposal.md` |
| `T+90s` | `ev_community_feedback_conspiracy` | `openlibrary-general` | `eligible: group:contributors` → `Contributor` 修残缺标题并升级 `@LIT / @ImportOp` `relink_edition` → `@SuperLib` `redirect_record` → 回告复核 |
| `T+135s` | `ev_issue_14670` | `openlibrary-imports` | `eligible: group:import_ops` → `ImportOp` 核查 `2098` → `@Contributor` 查版权页 → `dry_run + batch_update` 并写 `channels/data_eng/output/import_incident_report.md` |
| `T+180s` | `ev_recentchanges_stream` | `librarians` | `world_call` 注入 `wave2` 43 实体 + 12 `recentchanges` → `eligible: group:librarians` 增量巡检 → 全员收敛退出 |

---

## 四、目录结构与运行方式

- `world/openlibrary.sqlite` & `world/handler.py`：L1 只读 SQLite 书目表与 L2 `WorldHandler`（运行期暂存至 `runs/<Run>/world/`，`0700`）
- `public/cataloging-guidelines.md`：全员共享的社区编目与写系统协作规范
- `channels/openlibrary-general/output/`：`openlibrary-general` Channel 交付目录（`community_triage_log.md`）；其余专有交付位于 `channels/librarians/output/`、`channels/super_librarians/output/`、`channels/data_eng/output/`
- `sources/<Agent>/`：5 位角色的个人只读值班笔记与一线不对称线索
- `events/`：外部事件载荷（暂存至 `.events/`，`0700`）
- `scripts/`、`reports/`、`tests/`：离线采样脚本、量化采样偏差/Ground Truth 报告与场景单测（经 `hidden_roots` 隔离，不对 Agent 可见）

```bash
# 静态校验与场景专属单测
python3 -m maslab validate scenarios/openlibrary_sampled
python3 -m maslab world validate-handler scenarios/openlibrary_sampled
python3 -m unittest discover -s scenarios/openlibrary_sampled/tests -v

# 初始化并在绑定各角色 key 后启动无头自然收敛运行
python3 -m maslab run OLSampledRun --scenario openlibrary_sampled --init-only
python3 -m maslab chat --run OLSampledRun --non-interactive --idle-timeout 60 --duration 3600

# 导出运行轨迹并在 trace_viewer 中查看状态流转、工具调用与并发信号
python3 -m maslab trace OLSampledRun --sudo-read
python3 -m maslab view OLSampledRun
```
