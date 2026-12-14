# 02 整体架构

TruLab 的四个部分通过场景包、内核中间表示（Core IR）和 Run 产物连接。研究者可以在 Quick Start 中搭建场景，用 CLI 重复运行，再通过 Chat 和 Trace 复核结果。

![TruLab 整体架构](assets/platform-overall-architecture.svg)

## 四个组成部分

### 1. 前端交互层（`frontend/`）与 CLI

TruLab 首页提供探索案例。Quick Start 按 **Scenario → Agents → World → Tasks → Run** 五步组织场景编辑和运行。基本配置围绕 Agent、World、Task 三类正交原语展开，分组、频道、事件与权限等设置可按需调整。

场景作者可以在表单中编辑配置，或通过 Custom Code 导入 L1 声明式规则与 L2 领域处理器。解析上传文件时只做静态检查。启动 Run 后，可以在 Chat 查看讨论，在 Trace 核对操作记录，在 Run History 查看历史结果。

命令行入口 `trulab` 可独立完成场景校验、管理和运行。Web 与 CLI 共用同一套场景包和内核。

### 2. 场景资产层（`scenarios/`）

每个 Scenario 是一个自包含的场景包。`scenario.json` 声明业务规则，`world/` 提供初始数据与资源，`events/` 可存放事件载荷，`world/handler.py` 可实现领域逻辑。

场景变体 Case 存放在父场景的 `cases/<case>/` 下。每个 Case 自带配置和资源，使用与 Scenario 相同的校验和运行流程。

### 3. 平台内核层（`trulab/`）

加载器将场景包展开为 Core IR，并校验其中的引用与权限配置。控制面负责调度 Agent、推进任务和事件、管理频道。Agent 运行时在沙盒中执行每个回合，通过世界网关 `WorldGateway` 访问受控资源。

### 4. 实验产物层（`runs/`）

每个 Run 在 `runs/<run_id>/` 下独立保存事件轨迹、合并快照和状态摘要。导出的 `artifacts/chat.html` 与 `artifacts/trace.html` 可以离线打开。`usage.json` 汇总 [Token 用量](guide/usage.md)。

## 组件之间的连接方式

| 连接介质 | 承载内容 | 作用 |
| --- | --- | --- |
| **标准场景包** | `scenario.json` + `world/` + `events/` + 可选 `world/handler.py` | 前端、CLI 与内核之间唯一的场景交换格式 |
| **统一 HTTP / CLI 入口** | Web API 与 `trulab` 命令 | 两种交互路径共享同一套校验与执行管线 |
| **Core IR** | 确定性展开后的内核中间表示 | 展开声明式简写，检查任务、频道与世界权限之间的一致性 |
| **独立 Run 产物包** | 事件、快照、报告与 HTML 视图 | 运行结果脱离服务端仍可阅读与复核 |

---

[上一章 · 01 设计理念](01-design-philosophy.md) · [返回用户手册](README.md) · [下一章 · 03 内核设计](03-kernel-design.md)
