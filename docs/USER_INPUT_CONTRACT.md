# Context-server v2 用户输入契约

场景构建者提交可复用的场景包，实验操作者选择本轮任务、提供模型凭据，并管理实验依赖的外部系统。下列命令从仓库根目录运行。

| 要素 | 用户提供 | 平台负责 |
| --- | --- | --- |
| 群组 | `config.groups`、`config.agents`、`config.channels`，包括角色、组成员和频道唤醒方式 | 为 Run 创建 Raft 空间、账号和频道，按成员关系投递消息和组织协作 |
| 数据 | 全员共享 `public/`、频道共享 `channels/<频道>/`、个人只读 `sources/<Agent>/`、世界初始文件及顶层 `outputs` | 按 OS 账号暂存与隔离。`runs/<Run>/world/` 归控制器独占（0700），场景原件和外部评测材料由操作者保护 |
| 工具 | `config.world` 声明服务型资源：`database` 声明数据库和表权限，`mounts` 声明只读外部工具，`handler` 指定受信任的专用适配代码 | 协作与服务型资源工具经 `tools.sock` 用内核提供的 UID 识别 Agent。`WorldGateway` 分发调用，Observer 将操作与审计信息记入 `events.jsonl`（`resource.service_called`） |
| 任务 | `tasks`、`task_machine`、`task_templates`、`events`（支持 `at`/`task`/`file`/`observer`/`world` 触发器），可选包外任务文件和批次清单 | 校验引用、资格和文本大小，创建任务、执行状态转换与事件，保存每个 Run 的状态和产物 |

## 提交和校验场景包

根目录的 `scenario.json` 包含 `schema_version`（`"2.0"`）、`id`、`version`、`title`、`description`、`license`、`config` 以及可选的 `outputs`（默认 `[]`，纯数据库场景可省略或留空；非空时每项包含 `path`、`description`，路径位于 `public/` 或已声明频道的目录下）。ZIP 以该清单为根；对于纯数据库/单文件场景，也可直接将单个 `scenario.json` 与配套数据库文件（`.sqlite`/`.db`/`.sqlite3`/`.sql`）通过 `--db` 传入 `validate` / `scenario import` 自动组装。目录、ZIP 与散文件均会检查路径穿越、符号链接、隐藏文件和保留文件名。`validate` 离线校验配置与引用，打印摘要，失败时返回非零退出码。

```bash
python -m maslab validate scenarios/library_db
# 将 library_db 目录的内容打包到 library_db.zip 后
python -m maslab validate library_db.zip
python -m maslab scenario import library_db.zip
# 或直接传入单个 scenario.json 与配套数据库文件
python -m maslab validate my_scenario.json --db app.db
python -m maslab scenario import my_scenario.json --db app.db
```

## 协作与世界工具

Agent 通过内置工具列出所属频道、读取或发送讨论消息、查看任务模型、创建任务和执行获准的状态转换。群组是身份标签，频道通过 `groups` 和 `agents` 声明成员。各席位共用的文件放在 `public/`，限频道成员共享的文件放在 `channels/<频道>/`，分别发给个人的只读材料放在 `sources/<Agent>/`。

- **通用 SQLite**　在 `world.database` 二选一提供 `seed_sql`（`.sql`）或 `db`（`.sqlite`/`.db`/`.sqlite3`），包内路径位于 `world/` 下（通过 `maslab validate/scenario import <scenario.json> --db <file>` 导入时，可省略 `db`/`seed_sql` 或仅填文件名，由平台自动归档到 `world/`）。`tables` 逐表声明 `read_by`、`write_by` 和可选 `concurrency`（`{"mode": "none" | "optimistic", "version_column": "..."}`）；可选 `invariants`（内联列表或 `"world/invariants.json"`）在每次写事务提交前用只读断言 SQL 统一强制检查，无论写入来自 `db.*`、`world.operations` 还是 `world.handler`，任一失败即整事务回滚并报 `INVARIANT_VIOLATION`。Agent 可用 `world help`（返回 `{actor, description, providers}`）查看自己的操作，通过 `db.schema`、`db.query` 读取，通过 `db.insert`、`db.update`、`db.delete` 写入。开启 `mode: "optimistic"` 时须配置 `version_column`，更新和删除必须带匹配的 `expected_rev`（冲突统一返回 `CONFLICT`）。数据库可与 `world.operations`、`world.handler` 及只读挂载并用（仅声明 `concurrency` 而未声明 `read_by`/`write_by` 的表仅对 `operations`/`handler` 暴露）。
- **无代码声明式操作**　在 `world.operations`（内联对象或 `"world/operations.json"`，须配 `world.database`）声明领域具名 `read` / `write` 操作。支持动作级 RBAC（`allowed_by`，可含 `group:*` / `agent:*` / `"system"`）、强类型参数校验（`params`）、并发守卫（`guards` 绑定 `SqliteStore.guard_write`）、只读前置条件（`preconditions`）、事务化多步参数化 SQL（`steps` + `expect_rowcount` / `allowed_write_tables`）、`supports_dry_run` 与返回投影（`returns_sql`）。所有声明 SQL 均仅允许 `:param` 命名参数与单条语句，经 `maslab validate` 离线 `EXPLAIN` 预编译校验与运行期 SQL authorizer 沙盒强制护航，纯声明式场景无需编写 Python 代码即可通过 `ConcurrencyTracker` 追踪 `target_keys` 与并发信号。
- **只读 Web**　`world.mounts.<名>` 可显式声明 `type: "web"`，或用 `preset: "web_readonly"`。预设禁止私网，超时 15 秒，响应上限 64,000 字节。可覆写 `allowed_by`、`allowed_domains`、`blocked_domains`、`description`。`<名>.fetch` 执行 GET，域名规则覆盖子域名，重定向也受访问限制。
- **只读 MCP**　使用 `type: "mcp"`，按 `transport` 配置 `stdio` 的命令或 `http` 的端点。`allowed_by` 控制可见角色，`allow_tools`、`block_tools` 控制工具范围。显式破坏性或显式非只读工具被拒绝。没有工具白名单时，只接受声明 `readOnlyHint: true` 的工具。对外部服务的信任取决于提供方是否正确实现并标注工具。网关将成功的挂载调用记录为 `mutated: false`。
- **专用系统**　实验侧负责启动系统并管理其地址、凭据、数据和清理。在场景中提供受信任的 `world/handler.py`，通过 `world.handler` 指定路径，若需数据库可同时声明 `world.database`（顶层 `world.db` 与旧 `tables.<t>.version_column` 已移除）。模块提供 `create_handler(store=..., run_dir=..., config=...)` 或 `WorldHandler(store=..., run_dir=..., config=...)`。Agent 发出 `world <op>` 时，控制器通过 `tools.sock` 获取内核提供的对端 UID，将其映射为 `actor` 后经 `WorldGateway` 调用处理器。用 `help(actor)` 说明该角色可用的操作，`dispatch(actor, op, params)` 根据这个身份检查权限，验证参数，返回结果以及 `_audit` 中的 `mutated`、`target_keys`。控制器将服务型资源调用的结果状态、变更标记及运行期并发信号（`concurrency_signals`：`stale_overwrite` / `blind_write` / `optimistic_conflict` / `post_conflict_overwrite`）记入 `events.jsonl`（`resource.service_called`）。`config.world` 专用于面向 Agent 的服务型资源（已移除 `expose_to_agents`）；若仅需根据工作区文件或自定义只读逻辑触发事件，请使用下方 `events` 的 `file` 或 `observer` 触发器。平台在运行时加载处理器，场景作者应审阅其代码后再启动。

## 独立任务与批跑

固定任务直接声明 `channel`、`title`、`instruction`，可按需指定 `eligible` 与 `assignee`。`task_machine` 定义状态、转换与角色规则。`task_templates` 为任务起名，定义含 `{param_name}` 的标题和说明，以及可选默认频道和资格。占位符名称须匹配 `[A-Za-z_][A-Za-z0-9_]*`。实例提供恰好所需的 JSON 标量参数，可覆盖 `channel`、`eligible`、`assignee`。替换只做一遍，参数值里的 `/books/{id}` 或 `{{var}}` 原样保留。标题上限 256 字节，说明上限 64 KiB，均按 UTF-8 计算。静态任务与事件的 `task_create` 动作共享这些规则。每条 `events` 规则声明 `id`、`trigger` 和一组 `actions`，触发器支持定时 `at`、任务 `task`、声明式文件检查 `file`（支持 `path`、`exists`、`contains`、`regex`、`regex_flags`、`min_bytes`、`count_gte`）、独立观测脚本 `observer`（指向 `events/` 下的 `.py`，提供 `create_observer` / `EventObserver` / `check(run_dir, op, params)`，暂存至 `.events/`）以及服务型资源谓词 `world`。例如下方任务文件在第 60 秒创建跟进任务。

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

仓库中可直接校验的内置场景分别展示标准 v2 无代码模板（含双文件示例）、通用 SQLite、双人协作和专用处理器。CooperBench 保留双人私有需求与共享频道。Open Library 样例使用本地采样快照，离线校验不需要业务端在线。

```bash
python -m maslab validate scenarios/scenario_template
python -m maslab validate scenarios/scenario_template/examples/minimal_db_scenario.json --db scenarios/scenario_template/world/seed.sql
python -m maslab validate scenarios/library_db
python -m maslab validate scenarios/cooperbench
python -m maslab validate scenarios/openlibrary_sampled
```
