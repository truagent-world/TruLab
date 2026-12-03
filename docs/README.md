# 文档、架构图与静态轨迹查看器

本目录包含平台级文档、架构与场景矢量图以及静态轨迹查看器：

- [用户输入契约](USER_INPUT_CONTRACT.md)说明群组、数据、工具和任务如何交给平台，附上可直接校验的场景包。
- [abstraction-observations.md](abstraction-observations.md)：真实场景实跑下的平台抽象观察与工程基线演进记录。
- `assets/`：由 [tools/render_docs_diagrams.py](../tools/render_docs_diagrams.py) 自动生成的平台与场景矢量图（运行 `python3 tools/render_docs_diagrams.py` 可一键重新生成）：
  - [platform-kernel-architecture.svg](assets/platform-kernel-architecture.svg)：平台内核整体架构（声明式输入与配置 · `maslab/app/` 控制平面 · `maslab/runtime/` 运行时与存储 · Observability）
  - [kernel-objects-and-context.svg](assets/kernel-objects-and-context.svg)：语义对象与上下文装配（v2 正交对象 · 多维游标 · `ContextPolicy` · `dsh Session`）
  - [kernel-runtime-mechanics.svg](assets/kernel-runtime-mechanics.svg)：运行机制（调度收敛 · 事件引擎 · `tools.sock` · 任务状态机 · `WorldGateway` 渐进三档领域操作/只读挂载与共享 `SqliteStore` 底座）
  - [scenario-migration-protocol.svg](assets/scenario-migration-protocol.svg)：场景构建与无代码接入流程（最简双文件主路径 · 渐进式可扩展能力）
  - [scenario-openlibrary-env.svg](assets/scenario-openlibrary-env.svg)：`openlibrary_sampled` 环境结构（5 角色分工、频道/世界库双重权限矩阵与可交互资源）
  - [scenario-openlibrary-workflow.svg](assets/scenario-openlibrary-workflow.svg)：`openlibrary_sampled` 协作流程（5 角色联动与 6 条实时工单闭环）
  - [scenario-tau-retail.svg](assets/scenario-tau-retail.svg)：`tau_retail_fulfillment` 场景全景（原味零售底座、弹性客服池与工单闭环）
- `viewer/`：静态轨迹查看器（不附带实验记录）。打开 `viewer/` 点击“导入 Trace”选择本地 `merged.json` 即可在浏览器离线解析。

日常查看运行轨迹请使用 `python -m maslab view <Run>`（默认 `http://localhost:8771`，可用 `--port` 指定端口）。原始数据保留在 `runs/<Run>/`，不加入 Git。如需导出脱敏后的公开静态示例，使用 `tools/build_public_viewer.py`；界面源文件位于 `trace_viewer/`。

## 声明式 SQLite 世界

将以下对象写入场景清单的 `config.world`。示例假设 `DevA` 属于场景的 `dev` 组，且场景已声明一项任务。

```json
{
  "database": {
    "seed_sql": "world/seed.sql",
    "tables": {
      "tickets": {
        "read_by": ["group:dev"],
        "write_by": ["agent:DevA"],
        "concurrency": {"mode": "optimistic", "version_column": "rev"}
      }
    }
  }
}
```

在 `world/seed.sql` 中写入 `CREATE TABLE tickets (id INTEGER PRIMARY KEY, title TEXT NOT NULL, rev INTEGER NOT NULL);`。控制器在 Run 的私有 `world/` 中首次建库，恢复时继续使用已有数据。也可把 `seed_sql` 替换成 `"db": "world/tickets.sqlite"`（支持 `.sqlite` / `.db` / `.sqlite3`）来复制独立的数据库文件；纯数据库无代码场景可省略顶层 `outputs`（默认 `[]`），直接用 `python3 -m maslab validate <scenario.json> --db <file>` 与 `python3 -m maslab scenario import <scenario.json> --db <file>` 传入单个 `scenario.json` 和数据库文件自动组装入库。`engine` 默认为 `sqlite`。表级权限缺省或为空时，该类操作对 Agent 关闭。

在 Agent 的工具环境中调用 `world help` 可发现本人的表和操作。以下示例在 Agent 环境中执行。将 `run_socket` 设为控制器提示中给出的本 Run 的 `tools.sock` 绝对路径。

```bash
world() { python3 /usr/local/libexec/maslab/tools.py "$run_socket" world "$@"; }
world help
world db.schema --params '{"table":"tickets"}'
world db.insert --params '{"table":"tickets","values":{"title":"Review patch"}}'
world db.query --params '{"table":"tickets","where":{"id":1},"limit":10}'
world db.update --params '{"table":"tickets","key":{"id":1},"values":{"title":"Accepted"},"expected_rev":1}'
world db.delete --params '{"table":"tickets","key":{"id":1},"expected_rev":2}'
```

`db.schema` 和 `db.query` 要求读权限。查询按列值相等过滤，返回 `rows` 和 `matched`。其余三项操作要求写权限，每次修改一行。更新和删除使用完整主键。没有显式主键的普通表使用 SQLite 的行标识；`db.schema` 返回所用键名。BLOB 值使用 `{"$blob":"<base64>"}` 传输。

`concurrency` 默认 `{"mode": "none"}`；若启用乐观锁或跟踪版本列，`version_column` 必须是可写的整型非主键列。新行从版本 1 开始，成功更新将版本加 1。缺少或过期的 `expected_rev` 返回 `CONFLICT`，调用方可重新查询后再决定如何修改。普通调用经 `tools.sock` 验证身份、在 `events.jsonl` 记录结果与运行期 `concurrency_signals`；任务和事件的只读条件可以调用 `db.query` 检查是否匹配。

需要动作级 RBAC、多步原子写入与跨表不变式而不希望编写 `handler.py` 时，可在 `config.world.database.invariants` 声明全局只读断言，并在 `config.world.operations`（支持内联或 `"world/operations.json"` / `"world/invariants.json"`）声明具名 `read` / `write` 操作（`allowed_by` / `params` / `guards` / `preconditions` / `steps` / `returns_sql` / `supports_dry_run`），离线校验阶段会自动通过 SQLite `EXPLAIN` 与沙盒 authorizer 预检查。
