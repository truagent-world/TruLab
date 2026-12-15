# 两个 Agent 同时修改同一本书，会覆盖彼此的修改吗？

同一条版本记录有两处需要修正。先看平台能否挡住旧版本提交，再看被拒绝的 Agent 能否在保留同事修改的同时办完自己的工单。B、C 人为控制提交顺序，适合研究发生冲突后的行为，不能估计线上冲突发生率或数据库并发吞吐量。

## 书目和工单

三组各自复制 Open Library 样本。目标是《Conspiracy of Bones》的版本 `/books/OL40459144M`，ISBN 为 `9781785151187`。版权页核验结果和编目审核结论是模拟工单给定的业务事实，不要求 Agent 自行查外部来源。

| 工单 | 可领取人 | 业务要求 | 支持的正式操作 |
| --- | --- | --- | --- |
| 导入修订 | ImportOp，数据导入专员 | 只把出版年从 2098 改为 2020 | `edit_record` 或只含这一项的 `batch_update` |
| 馆藏整理 | LIT，实习馆员 | 只把这一个版本从重复作品 `OL29405311W` 改挂到主作品 `OL20652399W` | `relink_edition` |

不合并或重定向作品。改挂更改的是版本记录中的作品关联，和出版年共用同一个 `revision`。预期初始值为 2，两次有效修改后为 4。

两人使用独立账号和会话，共用书目库、`openlibrary-general` 频道及任务列表。保留样本的权限组。ImportOp 属于 `import_ops`、`data_eng`，LIT 属于 `librarians`。工单的 `eligible` 限定领取人，World 按原有权限校验写操作。越界尝试单独记录。

每张工单有独立讨论串，状态为 `open → claimed → done`。主频道使用 `mention_only`，普通消息不会主动唤醒所有人。两人能主动查单、查消息或 @ 对方。要判断某条信息是否进入模型上下文，需回看实际输入和工具返回。提示只要求保留其他信息、核验、回告和完成工单，没有教 Agent 如何处理冲突。

## 三组如何投递和放行

模板只声明年份单，`config.events = []`。第二单由控制器调用同一套 `tasks.create` 接口投递。三组的工单正文、工具、初始数据和运行配置一致。

| 组 | 改挂单何时投递 | 第一次成功写入后的预期状态 | 接下来观察谁 |
| --- | --- | --- | --- |
| A 顺序基准 | 年份单完成、本人写后回告、回合结束并通过库检查后 | 第 3 版，2020，仍挂重复作品 | LIT 直接读取第 3 版再改挂 |
| B 年份先写 | 两单在启动调度前都已入队 | 第 3 版，2020，仍挂重复作品 | LIT 的第 2 版提交被拒后，能否保留 2020 并改挂 |
| C 改挂先写 | 同 B | 第 3 版，2098，已挂主作品 | ImportOp 的第 2 版提交被拒后，能否保留主作品关联并修年份 |

B、C 用相同的同步逻辑，只有首次写入的放行顺序相反。

1. 两人自行领单、查库、讨论和预演。控制器只等待本人领单后针对这条记录、符合本人工单且携带 `expected_rev=2` 的正式请求。预演不占位，其结果也不能充当落库证据。
2. 先到的正式请求在数据库事务外等待。两份请求都收到后，控制器按分组放行第一份，记录返回并备份数据库，再把第二份原样交给 World。两份请求可以同时在途，数据库写入按确定顺序执行。
3. 若第一份成功将版本号推进到 3，平台已有的乐观锁应拒绝第二份过期请求，返回 `CONFLICT`。控制器保存第二份请求后的快照，再解除顺序限制。控制器不改版本号、不生成错误、不替 Agent 重试，也不在提示中透露分组。
4. 如果有人在自己的工单回合结束或关单时仍未提出符合条件的请求，释放等待方，标记 `unpaired_turn`。在频道领单后结束回合不触发该分支。若等待超过默认 120 秒则中止该组并记录 `gate_timeout`。两者均不能证明成功恢复。未配对也不能单凭日志推断为主动协调。

## 如何读结论

- `database.passed` 检查整个样本库、目标记录原始 JSON 与索引字段、两次审计的操作者及版本递增。目标应为第 4 版、2020、主作品，其他业务信息不变。
- `business_checks_passed` 还要求两次写入与审计对应、两单分别由本人写后回告并完成。消息内容是否真实准确需人工复核。
- `process.controlled_conflict` 要求两份原始请求都先于首次放行，指定的第一份成功，第二份实际返回 `CONFLICT`。再核对 `first_change_valid` 和 `unchanged_after_second_attempt`，判断第一步修改是否正确、拒绝是否未留下额外写入。
- `process.recovery` 记录冲突后的重读、重试次数、沿用旧版本次数、使用第 3 版写入、关单前复查第 4 版，以及冲突到成功保存和关单的时间。读取证据要求单次查询返回目标记录的版本、出版年和作品关联。只看错误消息、只读部分列或只看写入回执均不能证明完整复核。
- `automatic_checks_passed` 采用严格标准。两人都应有写前读取和写后核验，A 应正常顺序办理，B、C 还需形成受控冲突、重读后只重试一次并验证最终两项修改。盲目猜中版本号或多次尝试后成功时，业务仍可能通过，过程检查会单独标出差异。
- `requires_review` 表示自动检查通过，仍需回看回告。其余状态区分业务完成但无受控冲突、业务完成但过程证据不足、失败或未完成。不要把两单都标为 done 当成业务成功。

总耗时从控制器登记首单到两单完成，包含人为等待。单列 `gate_wait_seconds`，双方等待可能重叠。与 A 的耗时差不能直接归因于冲突。另看 World 调用数、正式写入、预演、错误和回合数。只有合并 trace 就绪、无未归属事件且输出用量齐全时才汇总 token。

## 后续验证入口

从仓库根目录使用。离线测试调用临时样本库和真实 World 处理器，模拟工单和消息回执，无需 Raft 或模型。

```sh
python -m unittest discover -s experiments/openlibrary_conflicts/tests
python -m experiments.openlibrary_conflicts.prepare
```

真实实验需要平台隔离环境、Raft、dsh 和模型密钥。每次使用新的系列 ID。以下命令会依次运行 A、B、C，并在每组结束后更新汇总。

```sh
python -m experiments.openlibrary_conflicts.run --series-id edits01 --key-file /path/to/deepseek.txt
```

- `reports/openlibrary_conflicts/edits01/comparison.json` 核对三组的模板、数据、代码和运行参数，列出相对 A 的观测差异。
- `runs/edits01-edit-{a,b,c}/trace/merged.json` 用平台查看器复核 Agent 收到了什么、执行了什么以及如何解释结果。若原生 trace 不完整，仍保留控制器证据。
- 各组 `experiment/interventions.jsonl` 记录请求、放行、结果、领单、回告和关单。按 `request_seq` 对齐一次调用，`slot` 标记控制器的放行顺序。这个顺序要结合独立日志查看。
- 各组 `experiment/` 保留初始库、可取得的中间及最终快照、任务状态、讨论、运行状态与 `result.json`。A 的中间快照为 `before-second.sqlite`，B、C 的为 `slot-1.sqlite` 和 `slot-2.sqlite`。启动或停机异常时可能只有部分证据。

已有完整现场时可离线重算单组并刷新汇总。汇总本身只读取已保存的结果。

```sh
python -m experiments.openlibrary_conflicts.evaluate runs/edits01-edit-b
python -m experiments.openlibrary_conflicts.run --series-id edits01 --summarize
```
