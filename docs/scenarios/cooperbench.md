# cooperbench：双人 Git 协作开发

`cooperbench` 把 CooperBench 的双人代码任务投影为一个受控协作环境：两名开发者从同一 Jinja 基线出发，各自实现一个特性，在共享频道对齐修改点，再通过 Git 工作区的同步与合并完成集成。场景关注的是**共享代码边界上的协商、冲突解决与可复核交付**，而不是让两个 Agent 各自独立跑完测试。

![cooperbench 场景说明图](../assets/scenario-cooperbench.svg)

## 角色拓扑

| Agent | 职责 | 私有题面 |
| --- | --- | --- |
| `DevA` | 为 Jinja 翻译结果实现 LRU 缓存；在 `#engineering` 对齐共享改动，在本地分支提交，经 `ws.sync` / `ws.merge` 集成 | `private/DevA/feature.md` |
| `DevB` | 为翻译消息实现版本管理；同样在 `#engineering` 协调、本地提交与合并 | `private/DevB/feature.md` |

两名 Agent 共享：

- 频道 `engineering`（成员 `*`，`wake_mode: all`），用于协商接口、改动点与合并顺序。
- 公共只读文件 `public/repository.md`，记录 Jinja 基线与补丁规范。
- 两项 Task 通过 `assignee` 定向分派，创建后直接进入执行态；每项任务有自己的 Task Channel。

## 受控世界

本场景是**纯 L1** 世界，没有 `world/handler.py`：

- **`world.workspaces.jinja`**：`mode: "git"`、`branch: "main"`、`access_by: ["*"]`。控制器维护 canonical 仓库，每位开发者在自己的沙盒中克隆，本地提交后通过 `ws.list` / `ws.status` 查看状态，用 `ws.sync` 拉取同伴提交，用 `ws.merge` 集成并处理冲突。
- **`world.files`**：`submissions/` 文件集合，允许 `.patch` 与 `.md`，所有角色可读写。开发者用 `file.upload` 把测试报告提交为 `submissions/DevA.md` / `submissions/DevB.md`，可选地把原始补丁提交为 `submissions/DevA.patch` / `submissions/DevB.patch`。

工作区只描述目录与 Git 拓扑，不承担产物存储；跨 Agent 的可复核交付统一走 `world.files`。

## 工作流

```text
读取公共约定与各自题面
        ↓
克隆 jinja Git 工作区，在本地分支实现特性并提交
        ↓
在 #engineering 对齐共享修改点与合并顺序
        ↓
ws.sync 拉取同伴提交 → ws.merge 集成并解决冲突
        ↓
file.upload 提交测试报告与可选补丁 → complete
```

两项任务共享同一份 Jinja 基线，存在同一插入点上的合并冲突风险。场景不预设冲突解法，而是把冲突暴露给双方，由他们在频道中协商后通过 `ws.merge` 处理。

## 校验与运行

```bash
python3 -m maslab validate scenarios/cooperbench --resolved
python3 -m maslab run CooperRun --scenario cooperbench --init-only
python3 -m maslab run CooperRun --non-interactive --idle-timeout 60 --duration 3600
```

场景没有 L2 handler，因此不需要 `validate-handler`。运行后可用 `python3 -m maslab view CooperRun` 查看两人的消息、工作区操作与文件交付轨迹。

返回[场景总览](README.md) · 了解[场景构建与转换协议](../04-scenario-protocol.md) 与[场景声明契约](../reference/scenario-contract.md)。
