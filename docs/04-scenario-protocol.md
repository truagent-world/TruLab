# 04 场景构建与转换协议

Quick Start、本地文件编辑和 CLI 共用同一份场景包。加载器把声明和初始资源确定性地展开为 **Core IR**，运行时再根据各个 Agent 的身份、权限与当前状态提供接口。可以从仓库根目录查看一个完整示例。

```bash
trulab validate scenarios/scenario_template --resolved
trulab world validate-handler scenarios/scenario_template
```

## 声明模型与确定性编译

`scenario.json` 的 `config` 围绕[内核的三类正交原语](03-kernel-design.md)组织。下表中的字段路径均相对于 `config`。具体字段、类型和默认值见[场景声明契约速查](reference/scenario-contract.md)。

| 内核抽象 | 声明方式 | 业务示例 |
| --- | --- | --- |
| `Agent` 与 `Group` | `agents` 声明身份、职责、数量和分组。`count` 可展开同质角色池 | 业务岗位、客服团队 |
| `World` 的受控文件 | `world.files` 声明具名文件和可动态创建文件的集合 | 公共规范、私有材料与交付物 |
| 结构化数据库 | `world.database` 声明表、行、列权限，字段约束与并发策略 | 订单库、审批台账 |
| 受控工作区 | `world.workspaces` 选择 `readonly`、`shared`、`isolated` 或 `git` | 参考数据集、共享目录、代码仓库 |
| 只读外部挂载 | `world.mounts` 限定域名与工具 | 公开网页文档与只读 MCP 服务 |
| `Task` 与任务状态机 | `tasks`、`task_templates` 和 `task_machine` 描述任务、可执行动作与状态转换条件 | 工单流转、交接和审批 |
| 事件 | `events` 以时间、任务或世界状态触发动作 | 分批注入数据、创建工单或启停 Agent |
| L2 领域处理器 | `world.handler` 引用实现 `WorldHandler` 的模块 | 跨表原子事务、审批条件与业务约束 |

### 从三类正交原语到两条对称管道

**频道（`Channel`）**

加载器收集分组并展开成员选择器。单 Agent 场景默认没有协作频道。多 Agent 场景默认派生全员频道 `general`，已有同名频道、已有覆盖全员的频道或设置 `default_channel: false` 时跳过。协作频道可以设置 `wake_mode` 为 `all`、`mention_only` 或 `none`。任务频道在任务首次进入 `active` 时按需建立。

**世界网关（`WorldGateway`）**

加载器展开资源和授权规则。运行时，网关根据身份、分组和已配置资源提供工具，并在调用时校验访问权限。协作频道的成员关系不会授予额外的世界权限。

**跨平面静态校验**

`trulab validate` 检查任务流转条件、审阅者的读取权限与私有材料的可见范围。结构错误会阻止加载。[风险警告](reference/scenario-contract.md#跨平面静态一致性)供作者核对，允许保留刻意设计的实验条件。

## 五类场景输入

| 输入 | 来源及处理方式 |
| --- | --- |
| 显式声明 | `scenario.json` 提供 Agent、World、Task 的配置，以及工作流、频道与事件规则。 |
| 目录约定 | `world/public/` 中的文件自动注册为全员只读，`world/private/<Owner>/` 中的文件默认仅对应 Agent、Group 或同质池可读。同名显式文件策略优先。 |
| 数据库结构 | 配置 `world.database.defaults` 后，加载器读取 SQLite 业务表结构，继承默认读权限与并发策略。写权限需逐表声明，或由 L2 领域处理器实施。 |
| 事件载荷 | `payload_src` 可引用 `events/` 中的文件。控制面在事件触发时读取和传入载荷，Agent 的初始沙盒不包含未来事件的载荷。 |
| 代码扩展 | Quick Start 静态解析 `scenario_custom_code.py`，提取 L1 覆写与 L2 领域处理器摘要。解析上传文件时不执行处理器。CLI 的 `validate-handler` 默认会在子进程中试加载处理器。 |

这五类输入描述场景材料从哪里来。[五条确定性展开规则](reference/scenario-contract.md#五条确定性展开规则)说明加载器如何处理分组、频道、选择器、目录与数据库。

### 场景提示写在哪里

领取偏好、协作顺序、复核习惯和冲突处理方法由场景作者决定。留空时平台不会补写默认策略。

| 字段 | 可见范围 | 适合的内容 |
| --- | --- | --- |
| `config.briefing` | 所有 Agent 的领取轮与频道轮 | 业务背景、全员约定、跨角色的实验条件 |
| `config.agents[].role` | 本人及与其同频道的成员。本人的领取轮也能看到 | 岗位职责、该角色的领取偏好 |
| `config.tasks[].instruction` | 任务详情及任务频道的初始消息。领取目录只展示摘要，`list` 可查询详情 | 单项任务的具体要求与交付标准 |

例如，想观察团队会不会自发分配复核工作时，可以只配置角色、可用动作和权限。想对照一组明确约定了交接顺序的实验时，可以仅在该组的 `briefing` 中加入“提交后由另一名成员复核”。这句话会影响 Agent 收到的指示，平台仍按同一套权限与状态机规则处理请求。

角色说明对同频道成员可见。只供某个 Agent 阅读的材料可以放在 `world/private/<Agent>/` 目录中。

## 多个入口共用场景包

### 表单与 Custom Code 的单源同步

1. 下载 `scenario_custom_code.py`。文件包含当前表单未直接展示的 L1 规则和已有的 L2 领域处理器。
2. 本地修改后上传。没有冲突时，Quick Start 直接合并。若出现冲突，请核对字段后选择 **Apply & Merge**，或点 **Cancel** 保留原草稿。
3. 可编辑的 L1 规则回填到表单，其他规则可在 **Defined in Code** 和 **Rules** 中查看。继续修改表单时，编辑的是同一份配置。
4. 保存或导出场景包时，L1 规则写入 `scenario.json`，可选的 L2 领域处理器保存为 `world/handler.py`。

### 从 Scenario 或 Case 启动 Run

保存为 **Scenario** 会生成独立的场景包。保存为 **Case** 会在父场景的 `scenarios/<scenario>/cases/<case>/` 下创建独立变体。两者使用相同的文件结构、校验与运行流程。有效运行配置重复时会显示提示，场景作者仍可以保留对照组。

本地编辑场景包后，可以用 `trulab validate` 校验，用 `trulab scenario` 管理目录，再用 `trulab run` 或 `trulab batch` 启动实验。`--scenario` 接受 `<scenario>` 或 `<scenario>/<case>`，无需先把 Case 转成新的 Scenario。

无论从 Quick Start 还是 CLI 发起，新建 Run 的产物都保存在 `runs/<run_id>/`。导出后可离线打开 `artifacts/chat.html` 和 `artifacts/trace.html`。查看[运行结束条件](03-kernel-design.md#run-如何结束)时，请分别核对退出原因与任务结果。

---

[上一章 · 03 内核设计](03-kernel-design.md) · [返回用户手册](README.md) · [下一章 · 05 场景示例与模板](scenarios/README.md)
