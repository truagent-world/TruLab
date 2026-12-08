# Virtual Lab Guidelines

本实验室围绕 DKPES 真实化学筛选数据开展离线计算研究。原始表仍在 `public/data/dkpes/`。受控协作记录使用两层世界：

## L1 表

- `db.query` 读取课题与算力池，例如 `{"table": "studies", "order_by": [{"column": "id", "dir": "asc"}]}` 与 `{"table": "compute_pools"}`。
- `db.get` 读取单个算力池，例如 `{"table": "compute_pools", "key": {"id": "MODEL_COMPUTE"}}`。写入前记下 `rev`。

## L1 文档

- `doc.read` `{"doc_id": "lab_guidelines"}` 阅读本规范。
- `doc.create` 在集合 `study_reports` 中创建研究报告（`doc_id` 形如 `reports/<name>`）。
- `doc.append` 可向 `lab_changelog` 追加实验室纪要，也可由 Critic / PI 向研究报告追加审稿批注。服务端在启用 `auto_stamp_actor` 时盖上操作者戳。

## L2 领域动作

1. `propose_hypothesis` 登记假设，`approve_hypothesis` 由 PI 批准，`update_hypothesis_status` 记录 SUPPORTED / REFUTED / REVISED。
2. 实验前 `reserve_compute` 向 `CPU_ANALYTICS`（6 槽）或 `MODEL_COMPUTE`（4 槽）预约，完成后由预约人或 PI 调用 `release_compute`。
3. 本地脚本跑完后 `log_experiment` 登记路径与指标，由非作者同行 `verify_experiment`。
4. Critic 调用 `submit_review`（`APPROVED` / `REVISION_REQUESTED` / `ESCALATE_MEETING`）。批准并可指向已有研究报告时，该报告会被锁定。

槽位守恒、独立复核（`verified_by != author`）与状态枚举由 handler 内的 `@invariant` 在每次写事务提交前检查。
