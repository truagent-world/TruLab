# Tru Agent 用户手册

**Tru Agent**（仓库名 `Context-server`，CLI 包名 `maslab`）是 Agentic AI 技术栈中的**环境层（The Environment Layer for the Agentic AI Stack）**。本手册从设计理念、整体架构、内核设计、场景协议到运行时接入，完整说明这一层如何被构建、扩展与使用。

如果你只想尽快跑起来，请先阅读根目录的[快速开始](../README.md)；本手册面向希望理解系统边界、编写场景或扩展内核的读者。

## 推荐阅读路径

| 读者 | 建议顺序 | 关注点 |
| --- | --- | --- |
| **研究者** | [01](01-design-philosophy.md) → [02](02-overall-architecture.md) → [03](03-kernel-design.md) → [04](04-scenario-protocol.md) | 实验环境为何可信、多 Agent 协作如何被忠实暴露 |
| **场景作者** | [01](01-design-philosophy.md) → [04](04-scenario-protocol.md) → [06](scenarios/README.md) → [附录](reference/scenario-contract.md) | 如何把真实业务映射为 `Scenario` / `Case` 并完成校验 |
| **平台工程师** | [02](02-overall-architecture.md) → [03](03-kernel-design.md) → [04](04-scenario-protocol.md) → [05](05-agent-runtime.md) → [附录](reference/scenario-contract.md) | 控制面 / 执行面边界、扩展点与运行闭环 |

## 目录

| 章节 | 标题 | 说明 |
| --- | --- | --- |
| 01 | [设计理念](01-design-philosophy.md) | 为什么真实的环境比更强的单体 Agent 更能揭示协作问题，以及平台坚守的 Realism、Security、Reliability 三原则。 |
| 02 | [整体架构](02-overall-architecture.md) | 前端交互层、平台内核层、场景资产层与实验产物层四大支柱如何解耦并连接成闭环。 |
| 03 | [内核设计](03-kernel-design.md) | 三原语、两条对称管道与受控世界网关如何承载权限、上下文隔离与两级扩展。 |
| 04 | [场景构建与转换协议](04-scenario-protocol.md) | 真实业务语义如何经确定性规则编译为 Core IR，以及 `Scenario`、`Case` 与 `Run` 的组织逻辑。 |
| 05 | [Agent Runtime 接入](05-agent-runtime.md) | `dsh`、`Pi` 与自定义 Agent 如何与场景解耦，并遵循统一的输入输出与鉴权边界。 |
| 06 | [场景示例与模板](scenarios/README.md) | 内置场景的协作拓扑、世界资源与任务设计，可直接复用为模板。 |
| 附录 | [场景声明契约速查](reference/scenario-contract.md) | `scenario.json` 的目录布局、字段、确定性展开规则与校验命令速查。 |

## 术语约定

- **平台**：Tru Agent / Context-server；命令行入口为 `maslab`。
- **三原语**：`Agent`（可选标签 `Group`）、`World`、`Task`。
- **对称管道**：`WorldGateway` 连接 `Agent ↔ World`；`Channel` 连接 `Agent ↔ Task` 与跨任务协作。
- **控制面**：`RunController`、`TaskEngine`、`EventEngine`，以 `Core IR` 为唯一中间表示、以 `RuntimeConfig` 承载工程参数。
- **世界资源**：`world.files`（`file.*`）、`world.database`（`db.*`）、`world.workspaces`（`readonly` / `shared` / `isolated` / `git`，`ws.*`）、`world.mounts`。
- **扩展层级**：**L1** 声明式规则；**L2** `WorldHandler`；两者统一由单个 `Custom Code`（`scenario_custom_code.py`）承载。
- **场景层次**：`Scenario` → 嵌套 `Case`（`<scenario>/<case>`）→ `Run`（`runs/<run_id>/`，含 `artifacts/chat.html` 与 `artifacts/trace.html`）。

## 相关入口

- [快速开始](../README.md)：一键部署、环境检查、Web 前端与 CLI 用法。
- [Web 前端接口说明](../frontend/builder/API.md)：本机后端接口、Custom Code 解析与安全边界。
