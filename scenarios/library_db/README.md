# library_db

最小化单人 SQLite 书目校订示例（`schema_version: "2.0"`），展示无需编写任何 Python 处理代码或外部操作的声明式通用数据库（`GenericDbProvider`：`db.*`）用法。

## 核心配置

- **组织与频道**：1 个身份标签 `catalogers`、1 名 Agent `Editor`（所属 `catalogers`）、1 个协作频道 `catalog`（`wake_mode: "all"`）。
- **任务状态机**：显式声明 `open -> claimed -> done`（`max_claims_per_turn: 1`），任务仅允许 `agent:Editor` 认领。
- **受控 SQLite 世界**：
  - 数据库来源：`world/seed.sql`（初始化表 `books (id, title, rev)`）。
  - 表级策略：`read_by: ["group:catalogers"]`、`write_by: ["agent:Editor"]`、`concurrency: {"mode": "optimistic", "version_column": "rev"}`（写入必须携带 `expected_rev`，版本漂移统一返回 `CONFLICT`）。
  - 全局不变量：`non_blank_book_title`（禁止空标题或纯空白标题，违规自动回滚并返回 `INVARIANT_VIOLATION`）。

## 校验、双文件导入与单测

```bash
# 1. 作为目录校验
python3 -m maslab validate scenarios/library_db

# 2. 作为最简双文件（JSON + SQL）直接校验或导入
python3 -m maslab validate scenarios/library_db/scenario.json --db scenarios/library_db/world/seed.sql

# 3. 运行离线单元测试（覆盖乐观锁冲突、不变量拦截与 trace_viewer 规范事件）
python3 -m unittest discover -s scenarios/library_db/tests -v

# 4. 真实运行后查看轨迹
python3 -m maslab trace <RunID> --sudo-read
python3 -m maslab view <RunID>
```
