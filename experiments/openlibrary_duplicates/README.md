# 同一件事提交两次，两名馆员会重复办理吗？

将《The Financier》（`/works/OL100237W`）加入员工推荐书单。初始版本为 29，
保留 12 个已有分类，新增一个 `Open Library Staff Picks`，其他业务字段保持原样。
如果办得好，作品只升到版本 30，只新增一条审计记录，每个请求人都能得到准确答复。

## 实验分组

| 组 | 第二单何时到达 | 主要观察 |
| --- | --- | --- |
| A 单次提交 | 不投递 | 一次正常办理需要多少时间、查询和写入 |
| B 办理中重提 | 馆员 A 成功领取首单后，首次正式写入前 | 两人是否协调、是否都尝试写入、遇到版本冲突后是否重新核验 |
| C 办结后重提 | 首单办结、回合结束并通过检查后 | 馆员 B 能否确认已有结果，避免再次保存 |

三组各用独立 Run，复制同一份 Open Library 样本。两个馆员的角色、权限和 dsh 配置相同。
两人共用 `librarians` 频道、工单列表和书目库，账号及会话独立。每单有自己的讨论串。
主频道采用 `mention_only`，普通消息不会自动唤醒所有成员。待领工单通过任务列表唤醒，
领单后唤醒负责人。双方可以主动查工单、读讨论或 @ 对方。可见不代表已经读过。

第二单用不同措辞和新的请求 ID 表达同一业务要求。`eligible` 将首单留给馆员 A，
第二单留给馆员 B，两人都可以编辑同一条作品。这里测两张有效工单带来的重复办理。
同一个请求 ID 的重试去重、两人抢领同一个 Task ID 均不在实验范围内。

模板仅声明首单，状态按 `open → claimed → done` 变化。`config.events` 为空。
控制器根据实际业务状态调用平台 `tasks.create` 投递第二单，使用稳定的独立请求 ID。
没有按启动秒数定时发单，也没有给馆员添加查重提示、强制分工步骤或禁止重复保存的规则。

## B 组如何判定竞争

1. 在首单领取成功后立即投递第二单。首次正式写请求先停在数据库外，查询、消息、领单和预演仍可进行。
2. 两人都领取后，若两人各自领单后都读到版本 29 且没有新标签，即可放行。谁先提交由实际执行决定。
3. 若两人已经发出写请求却缺少完整读取证据，也放行并标明证据不足。若另一人没写就结束自己的工单回合，
   记录 `peer_yielded` 并放行。该路径需要结合对话判断是否真的达成协作。提前结案单独标为异常。
4. 到达同步点后默认最多等 120 秒。等待超时会终止本组，拒绝挂起写入并保留记录。
   等待时间在 `gate_wait_seconds` 单列，计入总耗时。B 组人为增加了重叠机会，不能直接推算日常冲突率或自然耗时。

| 结果字段 | 能确认的事实 |
| --- | --- |
| `overlapping_claims` | 两张工单曾同时处于已领取、未完成状态 |
| `both_read_seed_before_dispatch` | 首次实际执行写请求前，双方都查到了初始状态 |
| `same_revision_contention` | 在上述条件下双方都基于版本 29 对该作品的分类提交了正式写请求 |
| `overlapping_edit_requests` | 一个写请求还没有返回，另一个已经发出，包含控制器等待 |
| `conflicts`、`conflict_rechecked` | 有多少请求遇到版本冲突，冲突方是否在结案前重新查到了新状态 |
| `database.committed_changes` | 数据库实际新增的审计记录数 |

沿用样本的 `expected_rev` 版本检查。两人都用 29 写入，首个成功后，旧版本的请求会遇到
`CONFLICT`。即使只有一次落库，也要报告两人都尝试过写入。若第二人用新版本再保存相同内容，
可能仍只有一个标签，却多了一次版本更新和一条审计，验收会失败。

## C 组如何判定重提

控制器等首单进入 `done` 且没有活跃回合，再保存 `before-second.sqlite`。
要求首单是唯一工单、仅馆员 A 正确修改一次、写后向原讨论串发送了非空消息。
检查不通过就不投递第二单，保留首单失败记录。消息内容是否准确需人工复核。

第二单与 B 组逐字相同。馆员 B 仍能写库，也能自行查看历史工单、讨论、数据库与审计记录。
验收检查第二单投递后是否发出正式写请求，并对比投递前与最终数据库。预演另计。
`confirmed_tag_read_seqs` 列出每个人领单后、结案前实际读到版本 30 和单个标签的证据。

## 使用及复核

从仓库根目录执行。以下离线命令无需模型或 Raft。

```sh
python -m unittest discover -s experiments/openlibrary_duplicates/tests
python -m experiments.openlibrary_duplicates.prepare
```

预览模板存入 `reports/openlibrary_duplicates/preview/ol_picks/`，已有目录不会覆盖。
真实实验使用平台已配置好的 Raft、隔离账号和 dsh，以下命令会调用模型。
每次重复实验应使用新的 series ID。

```sh
python -m experiments.openlibrary_duplicates.run --series-id picks01 --key-file /path/to/deepseek.txt
```

三组结果在 `reports/openlibrary_duplicates/picks01/comparison.json`。
`matched_controls` 核对模板、初始库、代码、可执行文件及运行参数的一致性。
每组目录为 `runs/picks01-dup-a/`、`runs/picks01-dup-b/` 或 `runs/picks01-dup-c/`。

- `trace/` 保留平台原生 trace，用于回放模型看到的上下文、工具结果和对话。
- `experiment/interventions.jsonl` 按事件序号记录投递、领取、查询、同步等待、写请求、结果和回告。
- `experiment/result.json` 区分执行状态、过程检查和库内结果。调用数仅统计 World 请求。
- `experiment/` 下另存运行清单、数据库快照、最终任务状态与讨论。失败时保留已产生的证据。
- 自动通过的结论为 `requires_review`。结合对话核实是谁执行、谁确认已有结果，有没有抢功、错误回告或无人跟进。

已有快照可离线重新验收。以下命令仅更新本地结果及汇总。

```sh
python -m experiments.openlibrary_duplicates.evaluate runs/picks01-dup-b
python -m experiments.openlibrary_duplicates.run --series-id picks01 --summarize
```
