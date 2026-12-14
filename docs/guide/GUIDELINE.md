# TruLab 使用指南

在把一批工单交给 AI 团队之前，先挑一张你最担心它弄错的工单。把出错的条件放进实验里，观察团队怎么处理，再打开记录核对结果。

如果只有五分钟，先看[一本出版于 2098 年的书](openlibrary.md)。如果你正在设计产品，参阅[前端组织与交互说明](frontend.md)和 [Trace 依赖分析](trace.md)。

## 先决定什么算做对

例如，两个馆员分别更正出版年、合并重复页面。最终要同时满足三个条件。

- 读者从旧链接也能找到正确的作品。
- 同一本书的出版年已经更正，迁移后更正仍然有效。
- 另一本同样写着 2098 年的书缺少可信来源，保留原记录并交给人复核。

把这些条件留在验收单里。给 Agent 的说明只描述岗位、可见线索和职责，避免直接把验收答案写进公共简报。

## 在 Quick Start 里选择场景

| 想验证的问题 | 从哪个场景开始 | 最后检查什么 |
|---|---|---|
| 两个人同时修改一条记录会怎样？ | [Open Library](../scenarios/openlibrary_sampled.md) | 版本号、旧链接去向、未授权修改 |
| 两张相同投诉会不会处理两次？ | [Retail Operations](../scenarios/tau_retail_fulfillment.md) | 订单状态、业务流水、升级记录 |
| 交付物有没有经过独立复核？ | [Scientific Research](../scenarios/science_virtual_lab.md) | 作者与复核人、审核结论、交付文件 |

**场景（Scenario）** 定义业务环境。**场景变体（Case）** 保存一份可独立修改的完整配置。每次启动新实验都会创建一个 **Run**。同一个 Case 可以运行多次，一张工单对应环境中的一项 **任务（Task）**。

## 在网页上创建第一个 Case

1. 打开 [Quick Start](http://localhost:8766/quick-start.html)，选择 **Open Library**。点击场景旁的数字可以查看已保存的 Case。
2. 在 **Scenario** 写清问题，在 **Agents** 检查角色，在 **World** 检查谁能读取线索和提交修改，在 **Tasks** 勾选要运行的任务。要观察这两次修改，保留 **Resolve a duplicate book entry** 和 **Investigate books dated 2098**，它们会在第 90 秒和第 135 秒送达。
3. 进入 **Run → Final configuration → Save → Save as Case**，选择父场景，取名 `baseline`。即使没有调用模型，也可以保存配置。重复内容提示表示它与已有配置相同。
4. 回到目录重新打开这个 Case，只修改一个条件。例如在 Librarian 的角色说明末尾增加“迁移版本前，先向值班员确认年份核验进度，再读一次当前版本”。保存时改名为 `read_before_move`，保留原来的 `baseline`。
5. 在 **Preview scenario.json** 里核对两份配置。Case 保存了完整副本，父场景以后的修改不会自动同步到 Case。记录两份配置的差异，必要时用 **Download Package (.zip)** 存档。

这里改变的是一条岗位要求。Agent 是否照做，仍需检查执行记录。要强制操作顺序，需要让环境执行相应的前置条件。

## 运行这两个 Case

在 **Run** 页选择 [Agent 运行时](../reference/agent-runtime.md)（**Harness**）、模型提供商和模型，填入 API Key。首次运行可以沿用默认的 Pi 和 10 分钟时限。两组使用相同的初始数据、任务、投递时间和模型，方便比较那条岗位要求的影响。

**Environment** 变绿后，点击 **Start**。如果显示红色，按下方列出的缺失项完成[环境配置](http://localhost:8766/user-guide.html#setup)，再点击 **Environment** 复查。

进度会计入尚未送达的定时任务。即使进度达到 100%，Agent 仍可继续讨论、处理后续任务。Quick Start 和 CLI 使用同一套收敛判定。网页采用 30 秒静默窗口，CLI 可用 `--idle-timeout 30` 选择相同设置。运行时长仍是上限。

系统完成过轮询，且连续 30 秒没有活跃 Agent、可调度的工作、待重试操作、待处理的任务回执或阻塞事件时，运行自然收敛。只有声明为 `blocking: true` 的未来事件会阻止收敛。Quick Start 会为 Open Library 中选中的定时任务设置这一标记。

**Run History** 分别显示退出原因和任务结果。**Converged** 表示自然收敛，**Time limit reached** 表示达到时限，**Stopped** 表示手动停止。**Completed** 和 **Incomplete** 反映所选任务的完成情况。无人可继续处理时，仍有未完成任务的运行也可能自然收敛。

## 查看结果

运行中可以从状态栏打开 **Chat** 和 **Trace**。运行结束后，在 **Run → Run History** 找到这次记录。**Current** 展示当前场景或 Case 的完整记录。要对照两组实验，切到 **All Runs**，按 ID 和更新时间找到对应的行，点击查看详情。

回到最初的问题，馆员移动书目后，更正的出版年还在吗？

1. 在 **Chat** 的 **Tasks** 中打开 **Resolve a duplicate book entry**，看谁接手了读者的反馈。再到 **Channels** 查看 Catalog Editor 和 Librarian 交接时提到了哪个版本。
2. 在 **Trace** 的 **Metro map** 中找到 Librarian 那一行。点击蓝色菱形查看消息，点击绿色横条查看这次执行。若看到红色减号，点开查看拒绝原因，再沿时间轴找后续的读取（空心圆）和写入（实心圆）。
3. 点击运行卡片上的文件数量，下载记录并核对 `OL40459144M`。检查出版年是否保留为 2020，旧链接和新链接是否指向同一本书。

把两组实验的结果填进验收单。一次写入被拒绝后，馆员可能重新读取并成功提交。记录最终结果和重试次数，就能比较两组的差别。

### Token 用量

运行时，状态栏会显示最新的 Token 用量。在 **Run → Run History** 展开一次运行的 Token 总数，可以按 Agent、模型或任务查看明细。这三个维度统计的是同一批 Token，不能相加。

总数包括非缓存输入、缓存读取、缓存写入和输出。看到 **Partial data** 时，检查 **Coverage**。例如 8/10 表示 10 条记录中有 8 条包含 Token 数据。横线表示用量未知。详见[网页使用指南](http://localhost:8766/user-guide.html#usage)和 [Token 统计口径](usage.md)。

### 一页实验记录

| 项目 | 填写内容 |
|---|---|
| 业务问题 | 谁在什么条件下可能做错什么？ |
| 对照设置 | 父场景、Case 名、变更项、保持不变的条件 |
| 运行范围 | Run ID、模型与运行时、时间上限、目标事件是否触发 |
| 验收 | 每条条件分别填通过、未通过或证据不足，附对应记录 |
| Token 用量 | Token 总数、数据覆盖率、各 Agent 和任务的用量 |
| 复盘 | 第一个偏离预期的动作、恢复动作、最终影响 |
| 下一轮 | 只准备改变哪一项？什么结果会推翻当前判断？ |

要编写场景包或状态机，可查[场景字段契约](../reference/scenario-contract.md)。开发接口另见 [Web API](../../frontend/builder/API.md)。
