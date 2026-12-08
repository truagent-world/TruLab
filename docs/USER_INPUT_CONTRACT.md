# Context-server v2 用户输入契约

场景构建者提交可复用的场景包，实验操作者选择本轮任务、提供模型凭据，并管理实验依赖的外部系统。下列命令从仓库根目录运行。

| 要素 | 用户提供 | 平台负责 |
| --- | --- | --- |
| 群组 | `config.groups`、`config.agents`、`config.channels`，包括角色、组成员和频道唤醒方式 | 为 Run 创建 Raft 空间、账号和频道，按成员关系投递消息和组织协作 |
| 数据 | 全员共享 `public/`、频道共享 `channels/<频道>/`、个人只读 `sources/<Agent>/`、世界初始文件及顶层 `outputs` | 按 OS 账号暂存与隔离。`runs/<Run>/world/` 归控制器独占（0700），场景原件和外部评测材料由操作者保护 |
| 工具 | `config.world` 声明服务型资源：L1 `database`（SQLite 表/行/列策略）与 `documents`（受控文档），L2 `handler`（`WorldHandler` Python SDK），以及正交只读 `mounts`（Web/MCP） | 协作与服务型资源工具经 `tools.sock` 用内核提供的 UID 识别 Agent。`WorldGateway` 分发调用，Observer 将操作与审计信息记入 `events.jsonl`（`resource.service_called`） |
| 任务 | `tasks`、`task_machine`、`task_templates`、`events`（`at` / `task` / `file` / `world`），可选包外任务文件和批次清单 | 校验引用、资格和文本大小，创建任务、执行状态转换与事件，保存每个 Run 的状态和产物 |

## 提交和校验场景包

根目录的 `scenario.json` 包含 `schema_version`（`"2.0"`）、`id`、`version`、`title`、`description`、`license`、`config` 以及可选的 `outputs`（默认 `[]`，纯数据库场景可省略或留空；非空时每项包含 `path`、`description`，路径位于 `public/` 或已声明频道的目录下）。ZIP 以该清单为根；对于纯数据库/单文件场景，也可直接将单个 `scenario.json` 与配套数据库文件（`.sqlite`/`.db`/`.sqlite3`/`.sql`）通过 `--db` 传入 `validate` / `scenario import` 自动组装。目录、ZIP 与散文件均会检查路径穿越、符号链接、隐藏文件和保留文件名。`validate` 离线校验配置与引用，打印摘要，失败时返回非零退出码。

```bash
python -m maslab validate scenarios/scenario_template
# 将 scenario_template 目录的内容打包到 scenario_template.zip 后
python -m maslab validate scenario_template.zip
python -m maslab scenario import scenario_template.zip
# 或直接传入参考模板里的纯 L1 双文件示例
python -m maslab validate scenarios/scenario_template/examples/minimal_db_scenario.json \
  --db scenarios/scenario_template/world/seed.sql
python -m maslab scenario import scenarios/scenario_template/examples/minimal_db_scenario.json \
  --db scenarios/scenario_template/world/seed.sql
# 自带场景同样可以是单个 scenario.json 加配套数据库文件
python -m maslab validate my_scenario.json --db app.db
python -m maslab scenario import my_scenario.json --db app.db
```

## 协作与世界工具

Agent 通过内置工具列出所属频道、读取或发送讨论消息、查看任务模型、创建任务和执行获准的状态转换。群组是身份标签，频道通过 `groups` 和 `agents` 声明成员。各席位共用的文件放在 `public/`，限频道成员共享的文件放在 `channels/<频道>/`，分别发给个人的只读材料放在 `sources/<Agent>/`。

- **L1 通用 SQLite（`world.database`）**　二选一提供 `seed_sql`（`.sql`）或 `db`（`.sqlite`/`.db`/`.sqlite3`），包内路径位于 `world/` 下（通过 `maslab validate/scenario import <scenario.json> --db <file>` 导入时，可省略 `db`/`seed_sql` 或仅填文件名，由平台自动归档到 `world/`）。`tables` 逐表声明 `read_by`、`write_by` 或细粒度 `insert_by`/`update_by`/`delete_by`，以及可选 `row_policy`（`owner_column` / `mode` / `bypass_roles`）、`columns`（`auto_fill` 防伪造、`immutable`、`writable_by`、`forbid_owner`、`hidden_from`、`not_blank`/`enum`/`min`/`max`/`pattern`/`max_length`/`nullable`）与 `concurrency`（`{"mode": "none" | "optimistic", "version_column": "..."}`）。可选 `invariants`（内联列表或 `"world/invariants.json"`）在每次写事务提交前用只读断言 SQL 统一强制检查，任一失败即整事务回滚并报 `INVARIANT_VIOLATION`（遗留场景仍可使用；新场景的列规则优先写在 `tables.<t>.columns`，领域不变式优先写在 L2 `@invariant`）。Agent 可用 `world help`（返回 `{actor, description, providers}`）查看自己的操作，通过 5 个读操作（`db.schema`、`db.get`、`db.query`、`db.count`、`db.exists`，支持 `$gt`/`$gte`/`$lt`/`$lte`/`$ne`/`$in`/`$not_in`/`$contains`/`$prefix`/`$is_null` 运算符过滤）读取，通过 3 个写操作（`db.insert`、`db.update`、`db.delete`，均支持 `dry_run` 预演）写入。开启 `mode: "optimistic"` 时须配置 `version_column`，更新和删除须带匹配的 `expected_rev`（冲突统一返回 `CONFLICT`）。数据库可与 `world.documents`、`world.handler` 及只读挂载并用（仅声明 `concurrency` 而未声明读写权限的表仅对 `world.handler` 暴露）。
- **L1 受控文档（`world.documents`）**　脱离频道共享目录，由控制器独占 `.documents.sqlite` 事务化托管，提供 10 个操作：读操作 `doc.list` / `doc.read` / `doc.search` / `doc.exists` / `doc.history` 与写操作 `doc.create` / `doc.write` / `doc.patch` / `doc.append` / `doc.delete`。`items` 声明具名文档（`src` 指向 `world/` 下的种子文件，或 `initial_content`），`collections` 用必须以 `/` 结尾的 `prefix` 接纳运行期新建文档。支持 `read_by` / `write_by` / `append_by` / `create_by` / `delete_by`、`auto_stamp_actor`（自动署名防伪造）、`owner_policy` 与 `concurrency`（`none` 或 `optimistic`）。`doc.exists` 可直接用于 `task_machine.guard` 与 `events.trigger(world)`。
- **L2 WorldHandler（统一逃生舱，严格模式）**　领域动作、任务边门禁和事件谓词都放在 `world.handler` 指向的 `world/handler.py`。文件必须且只能定义一个 `maslab.world_sdk.WorldHandler` 子类，用 `@action` / `@query` / `@guard` / `@invariant` 声明。加载器不接受 `create_handler`，也没有 compat 回退。`world.operations` 已移除。`@guard` 只供状态机和事件引擎调用，非系统身份的 `help` 不列出它。若场景没有 `database`、`documents`、`mounts`，且处理器只有 `@guard` 或 `roles=["system"]` 的动作，网关不向 Agent 暴露任何 `world` 工具（Zero-Tool Rule Handler）。`task_machine` 调用 `@guard` 时按签名注入只读 `task: TaskView`（`id`、`channel`、`title`、`status`、`phase`、`assignee`、`eligible`、`thread_id`）和 `actor`。`self.tasks` 只读，提供 `list` / `count` / `exists` / `get`（`state` 对应 `TaskView.status`）。`self.files` 只读 `public/` 与 `channels/<频道名>/`，运行期把频道名映射到 `channels/<cid>/`。`maslab world scaffold` 初次生成含 `TaskStates` 的上下文块和未实现谓词的桩；`scaffold --sync` 只刷新上下文块。`validate-handler` 核对 `TaskStates`、guard 引用，并做导入白名单与隔离子进程冒烟。处理器与 `db.*` 共享 `SqliteStore` 的乐观锁；Python `@invariant` 与遗留 SQL `database.invariants` 都在写事务提交前执行。
- **只读 Web**　`world.mounts.<名>` 可显式声明 `type: "web"`，或用 `preset: "web_readonly"`。预设禁止私网，超时 15 秒，响应上限 64,000 字节。可覆写 `allowed_by`、`allowed_domains`、`blocked_domains`、`description`。`<名>.fetch` 执行 GET，域名规则覆盖子域名，重定向也受访问限制。
- **只读 MCP**　使用 `type: "mcp"`，按 `transport` 配置 `stdio` 的命令或 `http` 的端点。`allowed_by` 控制可见角色，`allow_tools`、`block_tools` 控制工具范围。显式破坏性或显式非只读工具被拒绝。没有工具白名单时，只接受声明 `readOnlyHint: true` 的工具。对外部服务的信任取决于提供方是否正确实现并标注工具。网关将成功的挂载调用记录为 `mutated: false`。
- **只读挂载与处理器运行时**　`world.mounts` 是与 L1/L2 正交的只读 Web/MCP。实验侧负责启动外部系统并管理其地址、凭据、数据和清理。`world/handler.py` 由 `CustomHandlerProvider` 加载唯一的 `WorldHandler` 子类（顶层 `world.db` 与旧 `tables.<t>.version_column` 已移除）。Agent 发出 `world <op>` 时，控制器通过 `tools.sock` 获取内核提供的对端 UID，将其映射为 `actor` 后经 `WorldGateway` 调用处理器。`dispatch(actor, op, params)` 根据这个身份检查 `roles`，验证参数，返回结果以及 `mutated`、`target_keys`。控制器将服务型资源调用的结果状态、变更标记及运行期并发信号（`concurrency_signals`：`stale_overwrite` / `blind_write` / `optimistic_conflict` / `post_conflict_overwrite`）记入 `events.jsonl`（`resource.service_called`）。`config.world` 也可以只放一个规则处理器（已移除 `expose_to_agents`）。只判断单个工作区文件时，用事件的 `file` 触发器或边上的 `{"type": "file"}` 门禁；跨文件或跨任务的只读判断写成 `@guard`，再用 `type: "world"` 引用。平台在运行时加载处理器，场景作者应审阅其代码后再启动。

## 独立任务与批跑

静态任务、模板和事件里的 `task_create` 声明 `channel`、`title`、`instruction`，以及可选 `eligible`。省略 `eligible` 时默认为该频道全体成员。这些声明不能写 `assignee`。负责人只在运行期出现：认领由相位推导写入；Agent 对 Agent 交接使用运行期 `create --assignee`。`task_templates` 用 `{param_name}` 填写标题和说明，占位符名称须匹配 `[A-Za-z_][A-Za-z0-9_]*`。实例提供恰好所需的 JSON 标量参数，可覆盖 `channel` 与 `eligible`。替换只做一遍，参数值里的 `/books/{id}` 或 `{{var}}` 原样保留。标题上限 256 字节，说明上限 64 KiB，均按 UTF-8 计算。

`task_machine` 可整段省略。省略时状态为 `open`（`unassigned`）→ `claimed`（`active`）→ `done`（`terminal`），动作为 `claim` / `release` / `complete`，`max_claims_per_turn` 默认为 `1`（正整数或 `null` 表示不限）。自定义时只保留 `states`、`transitions` 和可选的 `max_claims_per_turn`：

- `states` 的值是 `"unassigned"`、`"active"` 或 `"terminal"`，也可以写成 `{"phase": "active", "wake": ["group:reviewers"]}`。有且仅有一个 `unassigned` 状态，它就是初始状态；至少有一个 `terminal`。`wake` 只能写在 `active` 上，选择器为 `assignee`、`group:*` 或 `agent:*`。省略 `wake` 时，进入该 `active` 状态叫醒当前 `assignee`。进入 `unassigned` 更新公告栏；进入 `terminal` 不叫醒。
- `transitions` 含 `from`（非空状态列表）、`to`，以及可选 `by` 与 `guard`。起点不能混用 `unassigned` 与其他相位，也不能从 `unassigned` 再到 `unassigned`。`by` 省略时，起点全是 `unassigned` 则默认 `["eligible"]`，否则默认 `["assignee"]`。显式 `by` 可用 `eligible`、`assignee`、`group:*`、`agent:*`；起点为 `unassigned` 时不能包含 `assignee`。系统调用不受 `by` 限制，但不能走认领边。
- 负责人与是否计为认领由相位推导，不能在边上声明：`unassigned → active` 把调用者设为负责人并计为认领；进入 `unassigned` 则清空负责人；其余保持原负责人。`active` 必须有负责人，`unassigned` 不能有负责人，`terminal` 可保留或为空。
- `guard` 三选一：字符串 `"my_guard"`（等价于 `{"type": "world", "op": "my_guard", "params": {}}`）；`{"type": "world", "op", "params"}`；`{"type": "file", "path", "exists"?, "contains"?, "min_bytes"?}`。`path` 位于 `public/`、`channels/<频道>/` 或 `sources/<Agent>/`。未写 `exists` / `contains` / `min_bytes` 时 `exists` 默认为 `true`。`exists: false` 不能与内容或大小条件同用。`type: "world"` 的 `op` 可以是 L1 `db.exists` / `doc.exists`，或只读的 `@guard` / `@query`。边上的 `@guard` 会收到当前 `TaskView`。

**双轨唤醒。** `channel.wake_mode`（`all` / `mention_only` / `none`，默认 `all`）只决定主频道普通聊天叫醒谁。`task_machine` 的 `active.wake` 只决定进入该状态时叫醒谁进任务线程。把频道设成 `mention_only` 或 `none` 不会关掉公告栏领单，也不会关掉状态接棒。任务线程里的后续发言仍叫醒负责人、关注者与被 `@` 的成员。

每条 `events` 规则声明 `id`、`trigger` 和一组 `actions`，可选 `blocking`（`at` 默认 `true`，其余默认 `false`）、`max_fires`（默认 `1`）和 `cooldown_seconds`（默认 `0`）。触发器只有四种：

- `at`：`seconds`（非负数字）。
- `task`：`state` 或 `phase`（至少一个），可选 `channel`，可选 `count_gte`（默认 `1`）。
- `file`：`path`，可选 `exists`、`contains`、`min_bytes`。缺省规则与边上的文件门禁相同。
- `world`：`op` 与可选 `params`。L1 写 `db.exists` / `doc.exists`，L2 写 `@guard` 或 `@query` 的名字。事件调用不注入当前任务，因此被事件引用的 `@guard` 不能把 `task: TaskView` 标成必填；需要看板时用 `self.tasks`，或写成 `task: TaskView | None = None`。

动作是 `message_send`（`channel`、`body`）、`task_create`、`file_write`（`src` 位于 `events/`，`dst` 位于工作区，`mode` 默认 `copy`）或 `world_call`（`op`、可选 `params` 与 `payload_src`）。例如下方任务文件在第 60 秒创建跟进任务。

以下是一个完整的只读网页场景。保存为 `scenarios/reading/scenario.json` 即可校验。

```json
{
  "schema_version": "2.0", "id": "reading", "version": "1.0.0",
  "title": "文档核查", "description": "按任务核对 Python 文档", "license": "CC0-1.0",
  "config": {
    "groups": ["editors"], "agents": [{"name": "Reader", "groups": ["editors"]}],
    "channels": [{"name": "desk", "groups": ["editors"]}],
    "world": {"mounts": {"docs": {"preset": "web_readonly",
      "allowed_by": ["group:editors"], "allowed_domains": ["docs.python.org"],
      "blocked_domains": ["github.com"]}}},
    "task_templates": {"lookup": {"channel": "desk", "title": "核查 {topic}",
      "instruction": "查阅 {topic} 的官方文档，把出处和结论写入频道 output/。"}},
    "tasks": [{"template": "lookup", "params": {"topic": "pathlib"}}]
  },
  "outputs": [{"path": "channels/desk/output", "description": "资料及结论"}]
}
```

将以下任务文件保存为包外的 `plans/lookup.json`。`--tasks-file` 默认追加 `tasks`、`events`，`"mode": "replace"` 仅替换明确提供的数组。文件须为上限 1 MiB 的普通文件，路径中不能有符号链接。请将任务原件放在操作者私有目录。恢复 Run 时，显式提供的任务文件须与已存配置指纹匹配。

```json
{"mode":"replace","tasks":[{"template":"lookup","params":{"topic":"sqlite3"}}],
 "events":[{"id":"followup","trigger":{"type":"at","seconds":60},
            "actions":[{"type":"task_create","template":"lookup","params":{"topic":"pathlib"}}]}]}
```

以下 `plans/batch.json` 允许两个 Run 并行。`tasks_file` 的相对路径以批次文件所在目录为基准。`duration`、`idle_timeout` 以秒计。批跑输出各 Run 的退出状态及路径，实验结果可用任务状态、输出文件和回放复核。

```json
{"max_parallel":2,"runs":[
  {"run_id":"ReadDefault","scenario":"reading","duration":300},
  {"run_id":"ReadFollowup","scenario":"reading","tasks_file":"lookup.json","duration":300,"idle_timeout":90}]}
```

```bash
python -m maslab validate scenarios/reading
python -m maslab run ReadInspect --scenario reading --tasks-file plans/lookup.json --init-only
python -m maslab batch plans/batch.json
```

## 凭据与可校验样例

模型密钥通过本机交互命令 `key <Agent>` 绑定，或在 `run` 时用 `--key-from <已有Run>/<Agent>` 复用。`key_store` 按 Run、Agent 和 Raft 服务 generation 读取控制器本机的 0600 密钥文件。专用系统的密钥由实验侧带外保管，仅供受信任的处理器或服务端使用。场景包、MCP 静态配置、任务、提示、工具响应和审计记录中均不得放置密钥、Cookie 或密码。

仓库中可直接校验的官方目录是 4 个场景加 1 个参考模板：`scenario_template`（含纯 L1 双文件示例 `examples/minimal_db_scenario.json`）、`cooperbench`（文件型工作区，无处理器）、`science_virtual_lab`（L1+L2 科研协作）、`openlibrary_sampled` 与 `tau_retail_fulfillment`（真实采样专用处理器）。CooperBench 保留双人私有需求与共享频道；Open Library 样例使用本地采样快照，离线校验不需要业务端在线。装载在 `maslab/scenario/loader.py`，网关在 `maslab/world/`（`gateway.py`、`l1/`、`l2/`、`tooling/`），任务与事件在 `maslab/workflow/`，调度在 `maslab/engine/controller.py`。

```bash
python -m maslab validate scenarios/scenario_template
python -m maslab world validate-handler scenarios/scenario_template
python -m maslab validate scenarios/scenario_template/examples/minimal_db_scenario.json --db scenarios/scenario_template/world/seed.sql
python -m maslab validate scenarios/cooperbench
python -m maslab validate scenarios/science_virtual_lab
python -m maslab world validate-handler scenarios/science_virtual_lab
python -m maslab validate scenarios/openlibrary_sampled
python -m maslab world validate-handler scenarios/openlibrary_sampled
python -m maslab validate scenarios/tau_retail_fulfillment
python -m maslab world validate-handler scenarios/tau_retail_fulfillment
```
