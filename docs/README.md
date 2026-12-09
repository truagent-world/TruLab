# 文档、架构图与静态轨迹查看器

本目录包含平台级文档、架构与场景矢量图以及静态轨迹查看器：

- [用户输入契约](USER_INPUT_CONTRACT.md)：说明群组、频道、资源、工具、状态机与事件如何交给平台，附上可直接校验的场景包。
- `assets/`：统一风格的平台与示例场景矢量说明图（共 8 幅：3 幅平台内核图 + 5 幅场景说明图）：
  - [platform-kernel-architecture.svg](assets/platform-kernel-architecture.svg)：平台架构与运行闭环（声明式输入与 6 层无环依赖 DAG · `RunController` / `TaskEngine` / `EventEngine` 调度主循环 · `dsh` 隔离执行 · `tools.sock` 鉴权路由与底座 · `events.jsonl` 可观测闭环）
  - [kernel-objects-and-context.svg](assets/kernel-objects-and-context.svg)：语义对象与上下文装配（v2 四类正交对象 · 权限即上下文边界 · 按 `Agent × Target` 多维游标、预算切片、`dsh Session` 与归因快照 · 两层配置分离）
  - [world-gateway-and-semantics.svg](assets/world-gateway-and-semantics.svg)：受控世界网关与场景规则注入（`WorldGateway` 核心设计：单一 `tools.sock` 鉴权入口、L1 声明式 × L2 `WorldHandler`、独占 `0700` 存储与正交只读挂载；以及场景如何零改内核注入权限、领域逻辑、状态机门禁与事件规则并完成离线校验接入）
  - [scenario-template.svg](assets/scenario-template.svg)：`scenario_template` 参考模板（Group/Agent、频道与资源权限、4 态审签工作流与 3 类事件）
  - [scenario-cooperbench.svg](assets/scenario-cooperbench.svg)：`cooperbench` 双人代码协作（无 World 工具的频道与文件协作）
  - [scenario-openlibrary.svg](assets/scenario-openlibrary.svg)：`openlibrary_sampled` 社区治理（5 角色、6 频道、书目库权限矩阵、4 态审签流与事件到达）
  - [scenario-science-virtual-lab.svg](assets/scenario-science-virtual-lab.svg)：`science_virtual_lab` 虚拟科研实验室（5 角色、L1 表与受控文档、L2 动作权限、5 态科研门禁流）
  - [scenario-tau-retail.svg](assets/scenario-tau-retail.svg)：`tau_retail_fulfillment` 零售客服（弹性客服池、零售库 15 工具与 6 条工单到达流）
- `viewer/`：静态轨迹查看器（不附带实验记录）。打开 `viewer/` 点击“导入 Trace”选择本地 `merged.json` 即可在浏览器离线解析。

日常查看运行轨迹请使用 `python -m maslab view <Run>`（默认 `http://localhost:8771`，可用 `--port` 指定端口）。原始数据保留在 `runs/<Run>/`，不加入 Git；界面源文件位于 [trace_viewer/](../trace_viewer/README.md)。

## 统一两级受控世界（L1 SQLite / 受控文档 + L2 WorldHandler SDK）

`config.world` 采用统一的两级受控资源架构：**L1 纯 JSON 策略**覆盖表级/行级/列级 SQLite 操作（`db.*`）与脱离频道权限的受控文档操作（`doc.*`）；**L2** 只有严格的 `maslab.world_sdk.WorldHandler` 子类（`world/handler.py`），同时作为领域动作、任务门禁和事件谓词的唯一代码逃生舱，并支持不向 Agent 暴露工具的 Zero-Tool Rule Handler。只读外部数据使用正交的 `world.mounts`。旧版 `world.operations` 已移除，加载器不接受 `create_handler`，也没有 compat 回退。完整字段级契约见 [用户输入契约](USER_INPUT_CONTRACT.md)。

### 1. L1 受控 SQLite（`world.database`）

将以下对象写入场景清单的 `config.world`。示例假设 `DevA` 属于场景的 `dev` 组：

```json
{
  "database": {
    "seed_sql": "world/seed.sql",
    "tables": {
      "tickets": {
        "read_by": ["group:dev"],
        "insert_by": ["group:dev"],
        "update_by": ["agent:DevA"],
        "delete_by": [],
        "row_policy": {"owner_column": "created_by", "mode": "read_all_write_own", "bypass_roles": ["agent:DevA"]},
        "columns": {
          "created_by": {"auto_fill": "actor", "immutable": true},
          "title": {"not_blank": true, "max_length": 200},
          "internal_note": {"hidden_from": ["group:guest"]}
        },
        "concurrency": {"mode": "optimistic", "version_column": "rev"}
      }
    }
  }
}
```

在 `world/seed.sql` 中写入 `CREATE TABLE tickets (id INTEGER PRIMARY KEY, title TEXT NOT NULL, created_by TEXT NOT NULL, internal_note TEXT, rev INTEGER NOT NULL);`。控制器在 Run 的私有 `world/` 中首次建库，恢复时继续使用已有数据。也可把 `seed_sql` 替换成 `"db": "world/tickets.sqlite"`（支持 `.sqlite` / `.db` / `.sqlite3`）；纯数据库无代码场景可省略顶层 `outputs`（默认 `[]`），直接用 `python3 -m maslab validate <scenario.json> --db <file>` 与 `python3 -m maslab scenario import <scenario.json> --db <file>` 传入单个 `scenario.json` 和数据库文件自动组装入库。表级权限缺省或为空时，对应操作对 Agent 关闭（`insert_by`/`update_by`/`delete_by` 未单独指定时默认回退到 `write_by`）。

L1 SQLite 暴露 8 个标准操作（`world help` 可发现本人有权的资源与操作，`$run_socket` 为本 Run 的 `tools.sock` 绝对路径）：

```bash
world() { python3 /usr/local/libexec/maslab/tools.py "$run_socket" world "$@"; }
world help
world db.schema --params '{"table":"tickets"}'
world db.insert --params '{"table":"tickets","values":{"title":"Review patch"}}'
world db.get    --params '{"table":"tickets","key":{"id":1}}'
world db.query  --params '{"table":"tickets","where":{"rev":{"$gte":1},"title":{"$contains":"patch"}},"limit":10}'
world db.count  --params '{"table":"tickets","where":{"created_by":"DevA"}}'
world db.exists --params '{"table":"tickets","where":{"id":1}}'
world db.update --params '{"table":"tickets","key":{"id":1},"values":{"title":"Accepted"},"expected_rev":1,"dry_run":false}'
world db.delete --params '{"table":"tickets","key":{"id":1},"expected_rev":2}'
```

- **读操作**：`db.schema` / `db.get` / `db.query` / `db.count` / `db.exists` 要求读权限。`where` 支持等值过滤与运算符对象（`$eq`/`$ne`/`$gt`/`$gte`/`$lt`/`$lte`/`$in`/`$not_in`/`$contains`/`$prefix`/`$is_null`），受 `row_policy` 与 `columns.<c>.hidden_from` 约束。
- **写操作**：`db.insert` / `db.update` / `db.delete` 要求对应写权限，每次修改一行，支持 `dry_run: true` 在事务内完整验证后回滚。`auto_fill: "actor"` 由网关以 `tools.sock` 鉴权后的真实身份强制填充（防身份伪造），列约束（`not_blank`/`enum`/`min`/`max`/`pattern`/`max_length`/`nullable`/`immutable`/`writable_by`/`forbid_owner`）触发时返回精确定位到字段与原因的错误。BLOB 值使用 `{"$blob":"<base64>"}` 传输。
- **乐观锁与审计**：启用 `concurrency.mode: "optimistic"` 时，`version_column` 必须是可写的整型非主键列（新行从 1 开始，更新递增 1；缺少或过期的 `expected_rev` 返回 `CONFLICT`）。所有调用结果与运行期 `concurrency_signals` 记入 `events.jsonl`；任务守卫与事件 `world` 触发器可直接调用 `db.query` / `db.exists` / `db.count`。

### 2. L1 受控文档（`world.documents`）

需要独立于频道共享目录的细粒度权限（如全员只读规范、仅追加审计日志、作者写/审稿人读的报告集合）时，可在 `config.world.documents` 中声明具名文档 `items` 与动态前缀集合 `collections`（`prefix` 须以 `/` 结尾），由控制器独占 `runs/<Run>/world/.documents.sqlite` 事务化托管：

```json
{
  "documents": {
    "items": {
      "guidelines": {"src": "world/docs/guidelines.md", "read_by": ["*"], "write_by": ["group:leads"]}
    },
    "collections": {
      "reports": {
        "prefix": "reports/",
        "read_by": ["*"],
        "create_by": ["group:analysts"],
        "write_by": ["group:analysts"],
        "append_by": ["group:reviewers"],
        "owner_policy": "read_all_write_own",
        "auto_stamp_actor": true,
        "concurrency": "optimistic"
      }
    }
  }
}
```

L1 受控文档提供 10 个标准操作：读操作 `doc.list` / `doc.read` / `doc.search` / `doc.exists` / `doc.history`，写操作 `doc.create` / `doc.write` / `doc.patch` / `doc.append` / `doc.delete`（均支持乐观锁与 `auto_stamp_actor` 署名防伪造）。`doc.exists` 同样可用于 `task_machine.guard` 与 `events.trigger(world)`。

### 3. L2 Python `WorldHandler` SDK（`world/handler.py`）与 CLI 工具链

跨表原子事务、跨文档联动或只读核验工作区产物时，在 `config.world.handler` 指向单文件 `world/handler.py` 并继承 `maslab.world_sdk.WorldHandler`：

```python
from maslab.world_sdk import WorldHandler, action, query, guard, invariant

class MyWorld(WorldHandler):
    @action(roles=["group:dev"])
    def approve_ticket(self, actor: str, ticket_id: int, expected_rev: int) -> dict:
        with self.tx(tables=["tickets"]) as tx:
            row = tx.get("tickets", {"id": ticket_id}, required=True)
            tx.guard(row["created_by"] != actor, "SELF_APPROVAL_FORBIDDEN", "Cannot approve own ticket")
            tx.update("tickets", {"id": ticket_id}, {"status": "approved"}, expected_rev=expected_rev)
            return {"ticket_id": ticket_id, "approved_by": actor}

    @invariant("no_orphan_approval")
    def check_invariants(self, ro) -> None:
        bad = ro.scalar("SELECT COUNT(*) FROM tickets WHERE status = 'approved' AND created_by = ''")
        if bad:
            raise ValueError("approved ticket missing creator")
```

处理器与 L1 共享 `SqliteStore` 的乐观锁与全局写前不变式检查（Python `@invariant` 与遗留 SQL `database.invariants` 均在提交前执行），并可通过 `self.docs` 访问受控文档、通过只读 `self.files` 核验工作区文件。`self.files` 接受 `channels/<频道名>/`，运行期映射到真实 `channels/<cid>/`。

`@guard` 是内部谓词：非系统 `help` 不列出它。`task_machine` 的边按方法签名注入只读 `task: TaskView` 与 `actor`；处理器还可以通过只读 `self.tasks` 查看看板。事件侧的 `{"type": "world", "op": "..."}` 与边上的 world 门禁使用同一个操作名，既可以是 L1 `db.exists` / `doc.exists`，也可以是 `@guard`。没有数据库、文档和挂载，且只定义了 `@guard` 或 `roles=["system"]` 动作时，Agent 看不到 `world` 工具。`scaffold --sync` 写入的上下文块包含 `TaskStates`；`validate-handler` 会核对这些常量以及 guard / 事件引用。

配套 CLI 工具链：

```bash
python -m maslab world inspect scenarios/<name>            # 内省数据库表、主键、外键、版本列与归属列候选
python -m maslab world scaffold scenarios/<name> [--sync]  # 生成/无损刷新 handler.py 顶部场景上下文常量块
python -m maslab world validate-handler scenarios/<name>   # 四阶段静态与隔离子进程冒烟校验
```


## Web frontend

- `index.html` / `TruAgent.html`: platform homepage; diagrams reuse the SVGs referenced by the repository README.
- `quick-start.html`: scenario, team, data, channel/task, and run configuration.
- `trace-explorer.html`: semantic collaboration graph and timeline.
- `viewer/`: detailed trace inspection, including shared-file access.

Serve `docs/` as the static site root, or publish this directory using GitHub Pages. Static hosting supports configuration and importing trace files; it does not run agents. Run controls require a compatible backend exposing `/api/health` and `/api/runs` on the same origin. The frontend upload does not replace the repository backend.

The Open Library database under `builder/presets/` is a bundled scenario fixture. Runtime traces, API credentials, and local state are excluded.
