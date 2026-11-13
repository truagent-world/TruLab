# Run SchoolTest

采集时间：2026-11-13T08:21:40.889325+00:00
场景：school

本报告是本地采集快照；状态与事件不是跨文件事务快照。

## Agent

| 名字 / ID | 角色 | Group |
| --- | --- | --- |
| alice (9acf96d9-8265-4c5c-afa3-26c3d0291192) | 整理课程名单 | teachers (G36fb604f741d4db4997c000a12722284) |
| bob (c37b9e40-328c-45c1-b3a2-545cc6d86238) | 核对课程人数 | teachers (G36fb604f741d4db4997c000a12722284) |
| writer (8aa18a4a-6dec-43d8-aa84-87921e9e1eb8) |  |  |
| checker (80b4be02-60da-4242-884d-740a917637a7) |  |  |

## Group

| 名字 / ID | 身份频道 | 保留的旧频道 |
| --- | --- | --- |
| teachers (G36fb604f741d4db4997c000a12722284) | teachers (7724a80b-8f7b-4776-b32c-0f88973e77f6) |  |

## Channel

| 名字 / ID | 所属组 | 成员 |
| --- | --- | --- |
| teachers (7724a80b-8f7b-4776-b32c-0f88973e77f6) | teachers (G36fb604f741d4db4997c000a12722284) | alice (9acf96d9-8265-4c5c-afa3-26c3d0291192), bob (c37b9e40-328c-45c1-b3a2-545cc6d86238) |
| enrollment (a3abf8c9-4ebd-4e7d-9911-7975a2480e86) | — | alice (9acf96d9-8265-4c5c-afa3-26c3d0291192), bob (c37b9e40-328c-45c1-b3a2-545cc6d86238) |
| demo (86032f9f-7b27-4bc5-a1f8-b50388d062f8) | — | writer (8aa18a4a-6dec-43d8-aa84-87921e9e1eb8), checker (80b4be02-60da-4242-884d-740a917637a7) |

任务数量：open 1 · claimed 0 · done 1

## Task

| ID | 标题 | 频道 | 状态 | 负责人 | Thread |
| --- | --- | --- | --- | --- | --- |
| K0abdaadcd918408789b645c5dc64a27f | 整理数学课名单 | teachers (7724a80b-8f7b-4776-b32c-0f88973e77f6) | open | — | a0707e50-c028-47d8-8a21-aa73a5b951ca |
| K514bd97adcd443dbb13e9237e9964314 | 文件交接测试 | demo (86032f9f-7b27-4bc5-a1f8-b50388d062f8) | done | writer (8aa18a4a-6dec-43d8-aa84-87921e9e1eb8) | d938fa5a-ac49-423c-b0db-f992bef0656c |

## Session 关联

| Agent | Target | Session ID | 已处理 seq | 待发送结果 |
| --- | --- | --- | --- | --- |
| writer (8aa18a4a-6dec-43d8-aa84-87921e9e1eb8) | d938fa5a-ac49-423c-b0db-f992bef0656c | session-bb204f92-3069-45f3-ba25-ec652d997977 | 346 | 无 |
| checker (80b4be02-60da-4242-884d-740a917637a7) | d938fa5a-ac49-423c-b0db-f992bef0656c | session-fa82c97e-14bb-439d-bd8c-c7fbfa67b5b7 | 345 | 无 |

## 已记录活动

| 计数含义 | 数量 |
| --- | --- |
| 模型调用尝试（含 Session 重建重试） | 3 |
| 实际任务状态变化 | 2 |
| 已处理结果（按 result_id 去重） | 3 |
| 已确认公开发送（按 result_id 去重） | 3 |
| 无公开回复结果 | 0 |
| 失败事件 | 0 |

## 采集限制

- 统计仅覆盖已落盘事件；不保证完整业务审计或恰好一次统计。
- done 仅表示显式完成操作，不代表业务正确。
- Token、费用、运行时长：未采集。
- 未读取私有 Session 内容；未输出凭证或待发送正文。
