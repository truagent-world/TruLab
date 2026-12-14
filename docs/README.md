# TruLab 用户手册

**TruLab** 是 Agentic AI 技术栈中的**环境层（The Environment Layer for the Agentic AI Stack）**。你可以在同一个场景中改变分工、权限或并发策略，运行多组实验，再用对话和操作记录复核协作过程。

首次使用请从[快速开始](../README.md)或[第一次运行实验](guide/GUIDELINE.md)入手。手册按设计理念、整体架构、内核设计、场景协议和示例组织。

## 推荐阅读路径

| 读者 | 建议顺序 | 关注点 |
| --- | --- | --- |
| 研究者 | [01](01-design-philosophy.md) → [02](02-overall-architecture.md) → [03](03-kernel-design.md) → [05](scenarios/README.md) | 改变实验条件，区分平台行为与 Agent 的协作结果 |
| 场景作者 | [01](01-design-philosophy.md) → [04](04-scenario-protocol.md) → [05](scenarios/README.md) → [字段速查](reference/scenario-contract.md) | 构建 Scenario、保存 Case、校验场景包 |
| 平台工程师 | [02](02-overall-architecture.md) → [03](03-kernel-design.md) → [04](04-scenario-protocol.md) → [运行时接入](reference/agent-runtime.md) | 扩展世界规则，接入不同的 Agent 运行时 |

## 目录

| 章节 | 标题 | 说明 |
| --- | --- | --- |
| 01 | [设计理念](01-design-philosophy.md) | 面向仿真与决策的对照实验，以及真实性、可靠性和可扩展性三项原则 |
| 02 | [整体架构](02-overall-architecture.md) | 前端交互层、场景资产层、平台内核层与实验产物层怎样连接 |
| 03 | [内核设计](03-kernel-design.md) | 三类正交原语、两条对称管道、上下文边界与受控世界的两级扩展 |
| 04 | [场景构建与转换协议](04-scenario-protocol.md) | 五类场景输入、确定性编译，以及 Quick Start、Custom Code 与 CLI 如何共用场景包 |
| 05 | [场景示例与模板](scenarios/README.md) | 四个内置场景与一个参考模板的角色分工、世界资源和任务设计 |

## 术语约定

| 术语 | 在 TruLab 中的含义 |
| --- | --- |
| TruLab / `trulab` | 文档与界面使用产品名 TruLab。CLI 命令和 Python 包名均为 `trulab`。 |
| 场景（Scenario） | 一份可复用的场景包，声明角色、资源、任务、事件与初始数据。 |
| 场景变体（Case） | 保存在父场景 `cases/<case>/` 中的独立场景包，用 `<scenario>/<case>` 引用。首页 Exploration 中的演示称为“案例”。 |
| 实验运行（Run） | 从 Scenario 或 Case 启动的一次实验。恢复时沿用原 Run，新建时使用独立的 `runs/<run_id>/`。 |
| 三类正交原语 | `Agent` 是执行主体，`World` 是受控世界，`Task` 是任务。`Group` 是 Agent 的可选分组标签。 |
| 两条对称管道 | 世界网关 `WorldGateway` 负责 Agent 与 World 的交互。频道 `Channel` 承载任务讨论与跨任务协作。 |
| 任务频道 / 协作频道 | 任务频道（Task Channel）在任务首次进入执行阶段时建立。协作频道（Collaboration Channel）可以预设、自动派生或按规则动态创建。 |
| Core IR | 场景包经确定性展开后供内核使用的中间表示，可通过 `trulab validate <场景包> --resolved` 查看。 |
| 世界资源 | 受控文件 `world.files`、结构化数据库 `world.database`、受控工作区 `world.workspaces` 和只读外部挂载 `world.mounts`。 |
| L1 / L2 | L1 是 `scenario.json` 中的声明式规则。L2 是可选的领域处理器 `WorldHandler`。Quick Start 通过 `Custom Code` 编辑两者。 |
| Agent 运行时（Agent Runtime） | 执行 Agent 回合的程序。Quick Start 的 Harness 可选 Pi 或 dsh，也可以通过运行时绑定接入自定义程序。 |
| 自然收敛（Converged） | Run 满足调度器的静默条件。任务是否完成、业务结果是否正确需要分别核对。 |

## 参考资料

- [场景声明契约速查](reference/scenario-contract.md)列出字段、展开规则与校验命令。
- [Agent 运行时接入](reference/agent-runtime.md)介绍模型选择、按角色绑定和自定义程序的输入输出协议。
- [Web 前端接口说明](../frontend/builder/API.md)介绍本机后端接口与 Custom Code 解析。
- [Token 统计口径](guide/usage.md)说明如何核对每个 Run 的用量。
