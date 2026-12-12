# 文档、架构图与静态轨迹查看器

本目录包含平台文档、架构与场景矢量图，以及 TruAgent 前端与静态轨迹查看器。

- [用户输入契约](USER_INPUT_CONTRACT.md)：场景目录约定、声明语法、受控世界配置与静态校验规则。
- [Agent runtime 接入](AGENT_RUNTIME.md)：`dsh`、`Pi` 与自定义 Agent 运行时接入说明。
- `assets/`：统一风格的矢量图（3 幅平台架构图 + 5 幅场景图）：
  - [kernel-objects-and-context.svg](assets/kernel-objects-and-context.svg)：三类正交原语（`Agent`、`World`、`Task`）、两条对称管道（`WorldGateway`、`Channel`）与按 `(Agent, Channel)` 隔离的上下文装配。
  - [platform-kernel-architecture.svg](assets/platform-kernel-architecture.svg)：声明式解耦、控制面与执行面运行闭环，以及 6 层无环内核结构。
  - [world-gateway-and-semantics.svg](assets/world-gateway-and-semantics.svg)：统一 `WorldGateway`、四类资源与 L1/L2 扩展机制及场景注入流程。
  - [scenario-template.svg](assets/scenario-template.svg)：`scenario_template` 参考模板。
  - [scenario-cooperbench.svg](assets/scenario-cooperbench.svg)：`cooperbench` 双人代码协作。
  - [scenario-openlibrary.svg](assets/scenario-openlibrary.svg)：`openlibrary_sampled` 五角色书目协作。
  - [scenario-science-virtual-lab.svg](assets/scenario-science-virtual-lab.svg)：`science_virtual_lab` 虚拟科研实验室。
  - [scenario-tau-retail.svg](assets/scenario-tau-retail.svg)：`tau_retail_fulfillment` 零售客服。
- [viewer/index.html](viewer/index.html)：静态轨迹查看器（不附带实验记录）。打开后用「导入 Trace」选择本地 `merged.json`。

日常查看运行轨迹请使用 `python3 -m maslab view <Run>`（默认 `http://localhost:8771`，可用 `--port` 指定端口）。原始数据保留在 `runs/<Run>/`，不纳入 Git；界面源文件位于 [docs/viewer/](viewer/README.md)。

## 两级受控世界

`config.world` 将数据库、文档、工作区与只读外部挂载统一收拢在 `WorldGateway` 之后。**L1** 通过 JSON 声明资源与权限策略，**L2** 通过可选的 `world/handler.py` 扩展领域动作与业务红线。完整字段定义见[用户输入契约](USER_INPUT_CONTRACT.md)，下文展示最常用的配置形态。

### 1. L1 数据库（`world.database`）

`seed_sql` 与 `db` 二选一；`defaults` 用于声明全局读基线与并发策略，写权限按表显式打开：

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

单个 `scenario.json` 可配合 `--db` 直接校验或导入：

```bash
python3 -m maslab validate <scenario.json> --db <file> --resolved
python3 -m maslab scenario import <scenario.json> --db <file>
```

### 2. L1 文档与目录约定

`world/public/` 与 `world/private/<Agent>/` 下的文件会自动注册为只读受控文档；需要可写文档或运行期动态创建时，再通过 `items` 与 `collections` 声明：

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

### 3. 工作区与 L2 处理器

`workspaces` 支持 `readonly`（只读挂载）与 `isolated_copy`（独立副本）两种投影模式，正式产物通过网关提交归档与读取。需要复杂领域逻辑时，在 `world/handler.py` 中继承 `WorldHandler`：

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

常用世界工具命令：

```bash
python3 -m maslab world inspect scenarios/<name>
python3 -m maslab world scaffold scenarios/<name> [--sync]
python3 -m maslab world validate-handler scenarios/<name>
python3 -m maslab validate scenarios/<name> --resolved
```

## Web 前端

- `index.html` / `TruAgent.html`：平台首页，直接复用 `docs/assets/` 中的平台架构图。
- `quick-start.html`：交互式场景构建、成员与资源配置、运行时选择与实验启动入口。
- `viewer/`：统一轨迹查看器，支持事件时间线、协作连线与资源调用分析。

将 `docs/` 作为静态站点根目录即可浏览配置与导入离线轨迹；执行环境检查与启动 Agent 需要由本机 `python3 -m maslab.web` 提供同源后端接口。`builder/presets/` 下内置 Open Library 预设夹具，运行轨迹、API 凭据和本机状态不纳入版本库。
