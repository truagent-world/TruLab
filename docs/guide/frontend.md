# 前端组织与 Case 展示

面向产品、设计和前端开发。下文区分现有行为与拟议交互。用户操作路径见[产品指南](GUIDELINE.md)。

## 今天能看到什么

| 入口 | 实际内容 | 容易产生的误解 |
|---|---|---|
| [首页](../../frontend/TruAgent.html) | 从通用问题进入案例，继续下滑可切换三个环境的示例轨迹 | 首页 Case 是问题和示例，保存的 Case 仍在 Quick Start 目录 |
| [场景目录](../../frontend/builder/app.mjs) | 从 `GET /api/scenarios` 读取场景。悬停时显示 Open，点击场景行直接进入 | 有已保存的 Case 时，点击旁边的数量查看列表 |
| [编辑器](../../frontend/quick-start.html) | Scenario、Agents、World、Tasks、Run 共五步。保存位于最后一步的 Final configuration | 只想保存变体的人可能以为必须先启动实验 |
| [运行记录](../../frontend/builder/run.mjs) | Current 展示当前场景或 Case 的完整卡片，All Runs 按 ID 和更新时间列出所有运行 | 父场景和子 Case 是不同引用，查看父场景不会自动汇总所有子 Case |
| [轨迹查看器](../../frontend/viewer/README.md) | Metro map 按耗时展示执行与消息交接，Detailed timeline 可展开步骤 | 首页展示的是内置示例，实际运行记录从 Run History 打开 |

## 建议把“看一个例子”和“编辑实验”分开

演示者关心一个具体故障，场景作者关心配置，复盘者关心某一次运行。三者可以共用场景与证据，但进入页面后应直达对应内容。

| 访问目的 | 第一屏先回答 | 主操作 | 下一步 |
|---|---|---|---|
| 了解产品 | 多个 Agent 怎样处理竞态和写入冲突？ | 看案例 | 阅读工单、约束、两种处理顺序和验收证据 |
| 搭建实验 | 我能复用什么，准备改哪一项？ | 打开场景 / 编辑 Case | 进入现有五步编辑器，持续显示父场景与 Case 名 |
| 比较实验 | 哪几次运行在回答同一问题？ | 查看运行记录 | 按 Case 展示验收结果、未覆盖数和可打开的证据 |

## 首页阅读顺序

首屏说明 TruAgent 提供怎样的环境。顶部导航依次链接 Exploration 和 Trace。右侧的书本图标打开 [User Guide](../../frontend/user-guide.html)，播放图标进入 [Quick Start](../../frontend/quick-start.html)。鼠标悬停或键盘聚焦时显示入口名称。

1. **Exploration** 放在首屏下方。第一组讨论系统设计与优化，包括团队规模、[协作方式](../../frontend/case.html?id=coordination)和分工。第二组讨论能力与可靠性，关注正确性、稳定性和适应性。第三组讨论风险与韧性，包括意外后果、相互干扰、故障恢复和单个 Agent 下线后的连续运行。首页的问题应适用于不同场景。具体情节、操作和评估指标放在独立案例页，点击 Exploration 返回问题列表。
2. **Trace** 默认展示 Open Library 的并发编辑。可切换到 Retail Operations 查看重复退货请求，或选择 Scientific Research 查看独立复核。点击执行可展开工具，点击消息可看交接。三条轨迹均为内置合成示例，和案例的实验结果分开维护。

案例页的 Scenario diagram 可居中预览场景图。点图放大局部，按 Esc 或点击背景返回原位。可加载的包和模板以 Quick Start 的目录为准。

平台原理见仓库中的[整体架构](../02-overall-architecture.md)和[内核设计](../03-kernel-design.md)。

[案例页模板](../../frontend/case.html)读取 [cases.js](../../frontend/builder/cases.js) 中与网址 `id` 对应的案例，展示具体情境、对照方法和验收问题。结果未发布时显示 Results pending。发布时在该案例的 `results` 中写入结论、样本数和统计口径，核对对应的运行记录。示例轨迹仅用于解释机制。

页面样式见 [landing.css](../../frontend/builder/landing.css)，滚动与导航见 [landing.js](../../frontend/builder/landing.js)，时间轴交互见 [trace-example.js](../../frontend/builder/trace-example.js)。

## 后续目录与详情设计

**目录建议**。场景名下直接列出第一条 Case 的业务问题及“查看全部 N 个”。“打开场景”和“展开 Cases”使用独立的可聚焦控件。搜索命中 Case 时保留父场景名，直接展示命中行。窄屏先显示标题、状态和操作，技术标识可折叠。

**详情建议**。先给出读者来信，再展示两种处理方式。选中一个结果时只突出相关记录。把配置、权限和原始 JSON 留给“查看实验设置”。受限材料只在操作者获准的复盘视图展示，公开演示使用脱敏节选。

## 案例文案

- 列表问题保持通用，例如 “What happens when agents interfere with each other?”
- 进入详情页再讲[图书案例](openlibrary.md)。一人把 2098 改回 2020，另一人把版本迁到正确页面。两处改动能否同时保留？
- 只有存在真实 Case 包时才显示“编辑 Case”。只有拿到对应 Run 时才显示“查看本次 Trace”。

## 数据和代码如何分工

- **目录**。复用 `GET /api/scenarios` 的 `cases[]` 和 `ref`。加载、目录为空、场景无 Case、搜索无结果、接口不可用分别处理。离线预设只提供 Open Library，不能用它推断本机没有 Case。
- **场景编辑**。[bundle.mjs](../../frontend/builder/bundle.mjs) 负责读包、回填与合并。[model.mjs](../../frontend/builder/model.mjs) 负责表单校验和打包。[custom-code.mjs](../../frontend/builder/custom-code.mjs) 与 [residual.mjs](../../frontend/builder/residual.mjs) 保留表单无法表达的规则。新展示页只读配置摘要，编辑仍走同一份草稿。
- **故事内容**。建议将业务问题、讲稿、验收条件和公开证据单独放在文档或展示层，按场景引用关联。不要把剧透或预期答案写进 Agent 的 briefing，也不要向 v3 清单塞入未定义字段。一个故事可以比较多个 Case，一条 Case 可以对应多次 Run。
- **结果**。`GET /api/runs?scenario=<scenario>/<case>` 查指定 Case。比较时保留 Run ID 和配置版本，避免同名 Case 更新后混在一起。任务进度与人工验收分列。现有接口没有通用的业务评分字段。
- **轨迹**。消息关联复用 [message-links.js](../../frontend/viewer/message-links.js)。时间轴及后续设计见[分析说明](trace.md)。修改 Viewer 源码后用 `python3 frontend/viewer/build_viewer.py` 重建生成文件。

## 页面验收清单

- [x] 未启动实验的访客可以读完一个有明确结局的故事，且能分辨脚本示例和真实运行。
- [ ] 没有 Case 时仍可打开父场景，看到创建方法。断开目录服务时能识别离线状态。
- [ ] 有多个 Case 时，用键盘就能搜索、展开、打开，返回后保留搜索词和选择位置。
- [ ] 保存副本不会覆盖父场景。重新打开后，角色、权限、非表单规则及种子文件均保留。
- [ ] 从 Run 打开的 Chat 和 Trace 指向同一次实验。没有数据时不显示推测的结论。
- [ ] 桌面与窄屏下均能读到问题、实验状态与主操作，无需依赖悬停或颜色。
