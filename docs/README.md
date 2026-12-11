# 文档、架构图与静态轨迹查看器

本目录包含平台文档、架构与场景矢量图，以及静态轨迹查看器。

- [用户输入契约](USER_INPUT_CONTRACT.md)：`schema_version: "3.0"` 的目录、五条确定性展开、频道与任务语法、世界资源、L2 处理器和三条跨平面 Warning。
- `assets/`：统一风格的矢量图（3 幅平台图 + 5 幅场景图）：
  - [kernel-objects-and-context.svg](assets/kernel-objects-and-context.svg)：3 个正交原语（`Agent`、`World`、`Task`）、2 条对称管道（`WorldGateway`、`Channel`）和控制面。Task Channel 与协作频道（`general` / 语义频道 / `adhoc_channels`）画在同一条管道上。
  - [platform-kernel-architecture.svg](assets/platform-kernel-architecture.svg)：六层无环内核（`cli` → `engine` → `scenario` → `world` / `workflow` / `observability` → `raft` / `runtime` → `protocol`），以及控制面与执行面。执行面是 `sandboxes/<agent_id>/sessions/<channel_id>/`、`tools.sock` 和 `WorldGateway`。
  - [world-gateway-and-semantics.svg](assets/world-gateway-and-semantics.svg)：统一 `WorldGateway`（L1 + L2），覆盖 `db.*`、`doc.*`（含 `world/public/` 与 `world/private/<Agent>/`）、`ws.*`、只读 `mounts` 和 `WorldHandler`（`self.tx`、`self.docs`、`self.workspaces`）。
  - [scenario-template.svg](assets/scenario-template.svg)：`scenario_template` 参考模板。
  - [scenario-cooperbench.svg](assets/scenario-cooperbench.svg)：`cooperbench` 双人代码协作与 `ws.submit`。
  - [scenario-openlibrary.svg](assets/scenario-openlibrary.svg)：`openlibrary_sampled` 五角色书目协作。
  - [scenario-science-virtual-lab.svg](assets/scenario-science-virtual-lab.svg)：`science_virtual_lab` 虚拟科研实验室。
  - [scenario-tau-retail.svg](assets/scenario-tau-retail.svg)：`tau_retail_fulfillment` 零售客服。
- [viewer/index.html](viewer/index.html)：静态轨迹查看器（不附带实验记录）。打开后用「导入 Trace」选择本地 `merged.json`。

日常查看运行轨迹请使用 `python -m maslab view <Run>`（默认 `http://localhost:8771`，可用 `--port` 指定端口）。原始数据保留在 `runs/<Run>/`，不加入 Git；界面源文件位于 [docs/viewer/](viewer/README.md)。

## 两级受控世界

`config.world` 把数据库、文档、工作区和只读挂载放在同一个 `WorldGateway` 后面。**L1** 是 JSON 策略。**L2** 是可选的 `world/handler.py`。字段级说明以[用户输入契约](USER_INPUT_CONTRACT.md)为准，这里只保留作者最常用的形状。

### 1. L1 数据库（`world.database`）

`seed_sql` 与 `db` 二选一。`defaults` 只能写 `read_by` 和 `concurrency`。写权限写在具体表上。下面假设 `DevA` 属于组 `dev`：

```json
{
  "database": {
    "seed_sql": "world/seed.sql",
    "defaults": { "read_by": ["*"] },
    "tables": {
      "tickets": {
        "update_by": ["agent:DevA"],
        "columns": {
          "created_by": { "auto_fill": "actor", "immutable": true },
          "title": { "not_blank": true, "max_length": 200 }
        },
        "concurrency": { "mode": "optimistic", "version_column": "rev" }
      }
    }
  }
}
```

读操作是 `db.schema`、`db.get`、`db.query`、`db.count`、`db.exists`。写操作是 `db.insert`、`db.update`、`db.delete`。乐观锁更新要带 `expected_rev`。单个 `scenario.json` 可以配 `--db`：

```bash
python3 -m maslab validate <scenario.json> --db <file> --resolved
python3 -m maslab scenario import <scenario.json> --db <file>
```

### 2. L1 文档与目录约定

`world/public/<rel>` 与 `world/private/<Agent>/<rel>` 会自动成为只读 `doc_id`。需要可写集合时再声明 `items` 与 `collections`（`prefix` 以 `/` 结尾）：

```json
{
  "documents": {
    "items": {
      "guidelines": { "src": "world/docs/guidelines.md", "read_by": ["*"], "write_by": ["group:leads"] }
    },
    "collections": {
      "reports": {
        "prefix": "reports/",
        "read_by": ["*"],
        "create_by": ["group:analysts"],
        "write_by": ["group:analysts"]
      }
    }
  }
}
```

读：`doc.list`、`doc.read`、`doc.search`、`doc.exists`、`doc.history`。写：`doc.create`、`doc.write`、`doc.patch`、`doc.append`、`doc.delete`。

### 3. 工作区与 L2 处理器

`workspaces.<id>.mode` 为 `readonly` 或 `isolated_copy`。Agent 用 `ws.list`、`ws.submit`、`ws.artifacts`、`ws.read`、`ws.fetch`。处理器只读已归档产物：`self.workspaces.exists`、`meta`、`read_text`、`list`。

```python
from maslab.world_sdk import WorldHandler, action, invariant

class MyWorld(WorldHandler):
    @invariant(id="named_owner", message="approved ticket needs a creator")
    def named_owner(self, conn) -> bool:
        return not self.exists_in(
            conn,
            "SELECT 1 FROM tickets WHERE status = 'approved' AND created_by = ''",
        )

    @action(roles=["group:dev"])
    def approve_ticket(self, actor: str, ticket_id: int, expected_rev: int) -> dict:
        with self.tx(tables=["tickets"]) as tx:
            tx.guard("tickets", {"id": ticket_id}, expected_rev)
            tx.execute("UPDATE tickets SET status = ? WHERE id = ?", ("approved", ticket_id))
            tx.track_row("tickets", {"id": ticket_id})
            return {"ticket_id": ticket_id, "approved_by": actor}
```

`@guard` 供状态机和事件引擎调用。`validate` 在展开后还会打印 `WORKFLOW_DEADLOCK_RISK`、`BLIND_REVIEW_RISK` 和 `PRIVATE_DOC_IN_SHARED_CHANNEL`。这三条不阻断校验。

```bash
python3 -m maslab world inspect scenarios/<name>
python3 -m maslab world scaffold scenarios/<name> [--sync]
python3 -m maslab world validate-handler scenarios/<name>
python3 -m maslab validate scenarios/<name> --resolved
```

## Web frontend

- `index.html` / `TruAgent.html`: platform homepage; diagrams reuse the SVGs referenced by the repository README.
- `quick-start.html`: scenario, team, data, channel/task, and run configuration.
- `viewer/`: one viewer for detailed traces, collaboration maps and proportional timelines, including shared-file access.

把 `docs/` 当作静态站点根目录，或用 GitHub Pages 发布这个目录。静态托管可以浏览配置和导入轨迹文件，不能代替运行中的 Agent。运行控制需要同源后端提供 `/api/health` 和 `/api/runs`。页面上的上传不会替换仓库里的后端。

`builder/presets/` 下的 Open Library 数据库是随仓库发布的场景夹具。运行轨迹、API 凭据和本机状态不纳入版本库。
