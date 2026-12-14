# Trace 事件契约 v1

输入支持单个 canonical 事件、事件数组、`{"events": [...]}`、JSONL，以及旧版 dsh sessions 导出。

```json
{"event_id":"evt-1","run_id":"run-1","type":"agent.state_changed","occurred_at":"2026-01-01T00:00:01.123Z","observed_at":"2026-01-01T00:00:01.130Z","source":"controller","source_seq":42,"agent_id":"stock","channel_id":"demo-channel","session_id":null,"turn_id":null,"invocation_id":"call-1","data":{"from":null,"to":"running"}}
```

`event_id` 在 run 内唯一。`occurred_at` 是来源记录的发生时间，`observed_at` 是观察时间，都需带时区；缺发生时间时标记使用观察时间，不猜时间。缺时间事件保留导出但不画到时间轴。

Controller 的 run 是一次控制器会话，不自动等于业务任务。事件字段使用**实现层**标识：`channel_id` 对应独立 `Channel`（或其下的任务 `Thread`；v2 中 `Group` 已解耦为纯粹主体标签，不再自动创建群组 `Channel` 或目录），`session_id` 对应 `dsh Session`；`invocation_id` 标识一次执行，`attempt_id` 标识重试。dsh 内部 turn 不能用控制器轮次猜配。`source_seq` 仅保证该来源顺序；`monotonic_ns` 只能在同一 `clock_id` 内计算耗时。

消息关联使用同一 experiment/channel 下的消息 ID（缺 experiment 时保持 run 隔离），并要求 context.prepared.data.message_slice.included 明确包含该 ID。校验已记录的正文 SHA-256；正文版本冲突不连线。频道观测记录可关联接收上下文，缺少来源执行时不猜测。保留 partial；排除 dropped、自身 agent、未来消息和歧义来源。关联表示已提交上下文，不证明模型采用或因果影响。

工具通过 session/turn/call ID 配对；后台 job 通过对应 job/call ID 合并。未结束保留未知端点。模型条表示可观察响应区间，不标为纯推理时间。原始事件始终保留。

未来的 block 事件需由实际 CRUD 提交边界产生，包含 block_id/revision；当前 Context-server 的旧 blocks 配置已迁移为 groups，不能据此声称有独立 block 生命周期。

受控服务型资源网关调用记录为 `resource.service_called`（`source: "controller"`，由 Agent 调用 `tools.py world <op>` 或系统事件动作 `world_call` 触发），`data` 包含 `op`、`ok`、`mutated`、`target_keys`，并发冲突或滞后覆盖时附带 `concurrency_signals`（`stale_overwrite` / `blind_write` / `optimistic_conflict` / `post_conflict_overwrite`），失败时附带结构化 `error_code`、`error` 与可选 `details`；事件触发记录为 `scenario.event_fired`（`trigger` 为 `at` / `task` / `file` / `observer` / `world`），仅在条件静默轮询（`check_world` / `file` / `observer`）时不刷新活动时钟也不写 `resource.service_called`。展示层据此区分服务型资源查询、写入、权限拒绝/冲突/并发信号与事件触发。

成功的服务调用可附带 `data.revisions[]`。每一项记录处理器明确报告的资源版本。读取为 `{resource_key, read_rev}`，提交为 `{resource_key, before_rev, after_rev}`。Open Library 在查阅、编辑、迁移、重定向和删除时记录对应对象。预演和失败不报告提交。单击详细时间轴中的工具记录可核对版本。仅有 `target_keys` 或错误详情不能证明版本传递。

## Identity and observation extension

Optional `task_id` and `experiment_id` accompany run/invocation IDs. New controller sessions always generate an experiment UUID when none is supplied; task remains null when unspecified. Viewer filters and detail metadata expose both. Imported old logs remain unknown.

Native live observation separates source `occurred_at` / `clock_id` / `monotonic_ns` / `source_seq` from adapter `observed_at` / `observer_clock_id` / `observed_monotonic_ns` / `record_seq`. Source fields stay null when absent. Offline imports explicitly label export-read observation time. Producer-internal clock metadata cannot be reconstructed by an adapter.

Context records include message body and exact submitted fragment SHA-256, prompt SHA-256 and a bounded available-resource manifest. The manifest is not a read audit, immutable mount, or guarantee of the file version actually consumed later. `harness.stream_ended` concerns stdout transport integrity, not success or completeness of all internal dsh records.

Viewer/import integrity: missing run end = `open_or_interrupted_unknown`; explicitly truncated stream or ended run with open calls = `incomplete`. Only the malformed final unterminated JSONL fragment can be excluded with a warning. Interior corruption is an error. Original files are never repaired or overwritten.

## Readable projection

展示层由原事件派生类型化记录、分层状态和同路径操作列表，不修改原事件。工具退出码只接受结构化字段或已知输出末尾的 `[exit code: N]`；普通文本出现 error 不算失败。

可选的 `recovery_receipts` 封装保留只读补发回执；按 result_id、sender、channel、message_id、正文哈希连接原执行与后续送达，历史 publication_failed 仍保留。文件版本信息未知时不画版本连线。
