# Context-server v3 用户输入契约

本文是 `schema_version: "3.0"` 场景包的输入契约。场景作者提交可复用场景包；实验操作者选择本轮任务、提供模型凭据，并管理实验依赖的外部系统。命令都从仓库根目录运行。

加载器在校验期做完五条确定性展开，得到唯一的 **Core IR**。`python3 -m maslab validate <场景> --resolved` 打印这份 IR 和跨平面警告。引擎运行期不再猜测简写。

| 要素 | 用户提供 | 平台负责 |
| --- | --- | --- |
| 主体 | `config.agents`（可选 `groups`、`count`、`role`、`enabled`）。不写顶层群组表 | 展开同质池，收集隐式 Group，创建 Raft 空间、账号与成员关系 |
| 频道 | 可选 `config.channels`、`default_channel`、`adhoc_channels` | 按规则衍生 `general`，运行期懒建 Task Channel，并按 `adhoc_channels` 受理 `channel-open` |
| 世界 | `world/` 下的文档、数据库、工作区、`handler.py`，以及 `config.world` | `WorldGateway` 经 `tools.sock` 识别 UID，分发 `db.*` / `doc.*` / `ws.*` / mounts / L2，并把调用记入 `events.jsonl` |
| 流程 | `tasks`、`task_templates`、`task_machine`、`events`，以及可选的包外任务文件 | 校验引用与文本大小，创建任务，执行转移，保存每个 Run 的状态与产物 |

## 目录布局

```text
scenarios/<name>/
├── scenario.json                 # schema_version "3.0"
├── README.md                     # 可选
├── LICENSE*                      # 可选
├── world/                        # 全部可交互资源
│   ├── public/                   # 自动注册为全员只读 doc（可选）
│   ├── private/<Agent>/          # 自动注册为该主体只读 doc（可选）
│   ├── docs/                     # 显式 documents 的种子文件（可选）
│   ├── workspaces/<ws_id>/       # 工作区种子（可选；src 可省略为空目录）
│   ├── seed.sql 或 *.sqlite      # 数据库（.sqlite / .db / .sqlite3 亦可）
│   └── handler.py                # 唯一的 WorldHandler（可选）
├── events/                       # 仅 EventEngine 读取的载荷
├── scripts/  reports/  tests/    # 实验者材料，不进入 Agent 沙盒
└── examples/                     # 可随包保存的附加示例（如最小双文件 JSON）
```

清单必填 `schema_version`、`id`、`version`、`title`、`description`、`license`、`config`。`id` 为 1–40 位小写字母、数字、下划线或短横线。`version` 为 `major.minor.patch`，每段 0–999。`config` 只允许：`briefing`、`agents`、`channels`、`default_channel`、`adhoc_channels`、`tasks`、`task_templates`、`task_machine`、`events`、`world`。

包内路径是相对 POSIX 路径。禁止符号链接、绝对路径、`..` 和隐藏文件。清单不超过 1 MiB。目录、ZIP 与「单个 `scenario.json` + `--db`」都走同一套检查。

### v3 已移除（迁移备注）

下列输入会直接报错，没有兼容回退：

- `schema_version: "2.0"`。
- 顶层目录 `public/`、`sources/`、`channels/`。私有材料改放 `world/private/<Agent>/`，共享规范改放 `world/public/`，跨 Agent 产物改经 `ws.submit` 或 `doc.*`。
- 顶层字段 `outputs`。
- `config.groups` 与 `config.workflow`（含 `workflow.preset`）。Group 由 Agent 声明衍生；流程只写 `task_machine`。
- `world.database.invariants`。库级不变量改写 L2 `@invariant`。
- 任务或模板上的 `channel` 字段（原先的 `task.channel`）。任务不再隶属于协作频道。
- 更新文档使用 `world_call`。原 `channel_send` 任务通知改为 `task_update`，目标填写任务的 `ref`。
- 事件触发器 `file`，以及任务门禁里的 `file` guard。存在性改问 `doc.exists`、`db.exists`、`ws.exists` 或 L2 `@guard`。
- L2 上的 `self.files`、`self.tasks` 和 `TaskView`。处理器使用 `self.tx`、`self.docs`、`self.workspaces`，门禁只接收标量参数。
- 第二套对话对象 Thread。任务讨论就是 Task Channel。

## 五条确定性展开规则

展开结果就是 Core IR。`validate --resolved` 可以整份审阅。

1. **隐式 Group**  
   不写顶层群组表。加载器收集每个 `agents[].groups`。`{"name": "Support", "count": 3}` 展开为 `Support_1` … `Support_3`，并给每个实例加上同名组 `Support`。`count` 省略或为 `1` 时保持原名，不生成同名池。`count` 范围是 1–50。

2. **隐式 `general`**  
   协作频道（`task_id == null`）按人数衍生。只有 1 个 Agent 时，默认协作频道数为 0。Agent 不少于 2 人时，若还没有名为 `general` 的频道，也没有任何频道已经覆盖全体成员，就追加一条 `name: "general"`、`members: ["*"]`、`wake_mode: "all"` 的频道。`default_channel: false` 关闭这条规则。文档里把这条衍生频道称为 `#general`，IR 中的名字是 `general`。

3. **无前缀选择器，且全局不重名**  
   Agent 名、同质池名、Group 名共用一个命名空间，加载期检查互不碰撞。同质池名允许与它自动生成的组同名。选择器可以写裸名（`DevA`、`reviewers`、`Support`、`*`），也可以写 `agent:DevA` / `group:reviewers`。展开后统一成 `agent:`、`group:` 或 `*`。同一个裸名不能同时是 Agent 和 Group。

4. **目录自动注册为只读文档**  
   `world/public/<rel>` → `doc_id: "public/<rel>"`，`read_by: ["*"]`。  
   `world/private/<Owner>/<rel>` → `doc_id: "private/<Owner>/<rel>"`。`<Owner>` 必须是已声明的 Agent 或 Group / 同质池：Agent 展开为 `read_by: ["agent:<Owner>"]`，组或池展开为 `read_by: ["group:<Owner>"]`。  
   `world.documents.items` 里同一 `doc_id` 的显式策略覆盖自动条目。这些自动文档只读。

5. **`database.defaults` 与表结构内省**  
   `world.database.defaults` 只允许 `read_by` 和 `concurrency`。出现 `write_by`、`insert_by`、`update_by`、`delete_by` 直接失败。配置了 `defaults` 时，加载器读取 SQLite 里的业务表（跳过 `sqlite_*`），让每张表继承基线，再用 `tables.<name>` 覆盖差异。某表写 `"read_by": []` 可以关掉继承来的读权限。写权限仍然必须逐表声明，或只存在于 L2 处理器中。

`briefing` 只保留业务背景。控制面在运行期从 Core IR 生成环境契约（身份、文档、表、工作区、任务动作、频道），不需要在简报里复述命令。

## 声明语法

### agents

```json
{ "name": "Support", "count": 1, "role": "在线零售客服", "groups": ["support"] }
```

字段只有 `name`、`role`、`groups`、`count`、`enabled`。`enabled` 默认为 `true`。设置为 `false` 时，账号与权限照常建立，首次调度要等启用事件；同质池里的各实例继承这个初始值。`name` 以字母开头，后接字母、数字、下划线或短横线。

### channels、default_channel、adhoc_channels

作者声明的都是协作频道。Task Channel 不在清单里手写。

```json
{ "name": "review-desk", "members": ["reviewers"], "wake_mode": "mention_only" }
```

- 字段：`name`，以及 `members` / `groups` / `agents` 至少一种（三者会合并再归一化），可选 `wake_mode`。
- `wake_mode`：`all`（默认）、`mention_only`、`none`。它只决定这条协作频道里普通消息叫醒谁。
- `default_channel`：布尔，默认 `true`。
- `adhoc_channels`：`off`（默认）、`shared_peers`、`any`。`off` 拒绝 `channel-open`。`shared_peers` 只能邀请已经和调用者同处某频道的 Agent。`any` 可以邀请任意 Agent。两种开法都不授予 World 权限。临时频道至少 2 人，本 Run 有数量上限。

### task_machine

可以整段省略。省略时为三态，`max_claims_per_turn` 为 `1`，`member_policy` 为 `"retain"`：

| 动作 | from | to | by |
| --- | --- | --- | --- |
| `claim` | `open`（`unassigned`） | `claimed`（`active`） | `eligible` |
| `release` | `claimed` | `open` | `assignee` |
| `complete` | `claimed` | `done`（`terminal`） | `assignee` |

自定义时顶层只有 `states`、`transitions`、`max_claims_per_turn`、`member_policy`。

- `states` 的值是相位字符串，或 `{"phase", "wake?"}`。相位为 `unassigned`、`active`、`terminal`。有且仅有一个 `unassigned`，它就是初始状态；至少一个 `terminal`。`wake` 只能写在 `active` 上，选择器为 `assignee`、组名或 Agent 名，不能写 `*`。
- `transitions.<action>` 含 `from`、`to`，以及可选 `by`、`guard`。`from` 可以是单个状态字符串，也可以是状态列表，例如 `"from": "open"` 与 `"from": ["open"]` 相同。起点不能混用 `unassigned` 和其他相位，也不能从 `unassigned` 再到 `unassigned`。
- 省略 `by` 时，起点全是 `unassigned` 则为 `["eligible"]`，否则为 `["assignee"]`。显式 `by` 可用 `eligible`、`assignee`、组或 Agent。起点为 `unassigned` 时不能包含 `assignee`。
- 负责人由相位推导，不能写在边上：`unassigned → active` 把调用者设为负责人并计为一次认领；回到 `unassigned` 则清空负责人。`max_claims_per_turn` 是正整数或 `null`（不限制）。
- `member_policy`：`"retain"`（默认，前任留在 Task Channel 里并进入 `silent_members`）或 `"strict_replace"`（失去执行者身份且不再被后续状态叫醒时移出频道）。

`guard` 是单向世界谓词或任务谓词，可以组合。字符串 `"has_hold"` 等价于 `{"type": "world", "op": "has_hold", "params": {}}`。对象形式：

```json
{ "type": "world", "op": "doc.exists", "params": { "doc_id": "reports/$task.id" } }
```

```json
{ "type": "task", "template": "support_ticket", "state": "done", "phase": "terminal", "count_gte": 1 }
```

```json
{ "all_of": [ "has_verified_experiment", { "type": "task", "tag": "study", "phase": "terminal", "count_gte": 1 } ] }
```

- `world` 的 `op` 可以是 L1 `db.exists` / `doc.exists` / `ws.exists`，或 L2 `@guard` / `@query` 的名字。`params` 的字符串叶子可以写 `$task.id`、`$task.title`、`$task.status`、`$actor`，也允许嵌套对象和数组。场景必须已经声明 `config.world`。
- `task` 至少要有 `template`、`tag`、`state`、`phase`、`count_gte` 之一。`phase` 取三个内核相位，`count_gte` 为正整数，默认比较语义是「不少于」。
- `all_of` 与 `any_of` 不能出现在同一个对象里，列表不能空，嵌套不超过 4 层。

### task_templates 与 tasks

任务不属于任何频道。`assignee` 与 `eligible` 互斥。`assignee` 必须是具体 Agent 名（可写 `agent:` 前缀），不能是 Group 或同质池。`eligible` 是非空选择器列表。

省略二者时：场景里只有 1 个 Agent，则默认定向指派给该 Agent；有 2 个及以上 Agent，则默认 `eligible: ["*"]`。

```json
"task_templates": {
  "lookup": {
    "assignee": "Reader",
    "title": "核查 {topic}",
    "instruction": "查阅 {topic} 的官方文档，并用 world doc.create 写下结论。",
    "tags": ["reading"]
  }
}
```

模板名匹配 `[A-Za-z_][A-Za-z0-9_-]{0,63}`。占位符只认 `{param_name}`，名称匹配 `[A-Za-z_][A-Za-z0-9_]*`。实例的 `params` 必须恰好提供这些名字，值是 JSON 标量。替换只做一遍，参数值里的花括号原样保留。标题上限 256 字节，说明上限 64 KiB（UTF-8）。

实例字段：`title` + `instruction`，或 `template` + `params`，外加可选的 `assignee`、`eligible`、`tags`、`ref`。可为初始任务或只创建一次的事件任务设置唯一的 `ref`（1–64 位，字符与标签相同）。任务更新用它定位具体任务。实例上的指派覆盖模板。`tags` 每项匹配 `[A-Za-z0-9_.:-]{1,64}`。

运行期统一一条生命周期：先创建 Task。`eligible` 任务停在 `unassigned`，`channel_id` 为空，等领单轮里的 `claim`。`assignee` 任务由控制面完成初始认领并进入 `active`。两种路径都在第一次进入 `active` 时懒建 1:1 Task Channel，只拉入当前执行者和该状态的 `wake` 目标。

### events

每条规则有 `id`、`trigger`、`actions`，可选 `blocking`、`max_fires`（默认 `1`，或 `null` 表示不封顶）、`cooldown_seconds`（默认 `0`）。所有触发器的 `blocking` 默认为 `false`。实验空闲时可以在事件触发前结束。需要等待的规则可显式设置 `blocking: true`。`at` 的 `max_fires` 必须为 `1`。动作以 `system` 身份按序执行：不受 Agent RBAC 拦截，仍受模式、乐观锁和 `@invariant` 约束。回执按 `(event_id, fire_no, step_idx)` 落盘。

触发器只有三种：

| type | 字段 | 约束 |
| --- | --- | --- |
| `at` | `seconds` | 非负数字 |
| `world` | `op`，可选 `params` | 场景已声明 `world`。只读求值 |
| `task` | `state` 与 `phase` 至少其一，可选 `template`、`tag`、`count_gte` | 不按频道过滤 |

事件动作如下。

| type | 字段 |
| --- | --- |
| `agent_wake` | `agent` 为具体 Agent 名称，例如 `Support_1`。启用后由调度器处理符合条件的消息和任务。 |
| `agent_suspend` | `agent` 为具体 Agent 名称。暂停调度，并向该 Agent 的 harness 发送中断。已经发出的消息、已经提交的操作和任务归属保留。 |
| `world_call` | `op`，可选 `params`。若有 `payload_src`（必须位于 `events/` 内），则必须同时给出 `payload_param`。`payload_format` 为 `jsonl`、`json` 或 `text`；省略时按扩展名默认。文件内容注入到该参数，不让处理器自己去读目录。 |
| `task_create` | 与一条任务实例相同的字段（模板或标题说明，外加指派）。 |
| `task_transition` | `transition`，以及 `task_id` 或 `match`（`template` / `tag` / `state` / `phase`）。可选 `note`。 |
| `task_update` | `task` 填任务实例的 `ref`，`body` 填更新正文（非空，默认上限 32,000 字节）。更新发到该任务的频道。若任务尚未创建或领取，平台暂存更新，频道建立后按顺序投递。未建立频道的更新不会阻止实验结束。 |

```json
{
  "id": "wave2",
  "trigger": { "type": "at", "seconds": 180 },
  "actions": [
    {
      "type": "world_call",
      "op": "ingest_entities",
      "params": {},
      "payload_src": "events/wave2_entities.jsonl",
      "payload_param": "entities",
      "payload_format": "jsonl"
    }
  ]
}
```

包外任务文件（`--tasks-file`）是上限 1 MiB 的普通文件。默认追加 `tasks` 与 `events`；`"mode": "replace"` 只替换文件里写出的数组。路径不能含符号链接。恢复 Run 时，显式任务文件必须与已存配置指纹一致。

### world

`config.world` 允许 `handler`、`database`、`documents`、`workspaces`、`mounts`、`description`、`settings`。

**database。** `seed_sql`（`.sql`）与 `db`（`.sqlite` / `.db` / `.sqlite3`）二选一，路径在 `world/` 下。用 `validate` / `scenario import <scenario.json> --db <file>` 时，可以省略库路径，由平台把伴随文件归档进 `world/`。`tables.<name>` 可写 `read_by`、`write_by`，或更细的 `insert_by` / `update_by` / `delete_by`，以及 `row_policy`、`columns`（`auto_fill`、`immutable`、`writable_by`、`hidden_from`、`not_blank`、`enum`、`min`、`max`、`pattern`、`max_length`、`nullable`）和 `concurrency`（`none` 或 `optimistic` 加 `version_column`）。未单独给出的写权限回退到 `write_by`。空的写权限表示 Agent 不能写这张表。乐观锁下更新和删除要带匹配的 `expected_rev`，冲突为 `CONFLICT`。`where` 支持等值与 `$eq` `$ne` `$gt` `$gte` `$lt` `$lte` `$in` `$not_in` `$contains` `$prefix` `$is_null`。

Agent 侧读操作：`db.schema`、`db.get`、`db.query`、`db.count`、`db.exists`。写操作：`db.insert`、`db.update`、`db.delete`。均可 `dry_run: true`。`auto_fill: "actor"` 由网关按 `tools.sock` 上的 UID 填充。

**documents。** `items` 是具名文档（`src` 指向 `world/` 下的文件，或 `initial_content`）。`collections` 用必须以 `/` 结尾的 `prefix` 接受运行期新建文档。权限字段：`read_by`、`write_by`、`append_by`、`create_by`、`delete_by`，另有 `auto_stamp_actor`、`owner_policy`、`concurrency`。读：`doc.list`、`doc.read`、`doc.search`、`doc.exists`、`doc.history`。写：`doc.create`、`doc.write`、`doc.patch`、`doc.append`、`doc.delete`。存储在该 Run 独占的文档库中。

**workspaces。** `world.workspaces.<ws_id>`：

| 字段 | 含义 |
| --- | --- |
| `mode` | 必填。`readonly` 或 `isolated_copy` |
| `src` | 可选，相对 `world/workspaces/`。省略则投影空目录 |
| `access_by` | 选择器列表，默认 `["*"]` |
| `description` | 可选 |
| `artifacts` | 可选交付桶：`submit_by`、`read_by`、`allowed_extensions`、`max_bytes`（默认 4 MiB）、`overwrite_policy`（`owner_only` 默认、`versioned`、`deny`） |

`readonly` 投影到 `workspaces_ro/<ws_id>/`。`isolated_copy` 投影到 `sandboxes/<agent_id>/workspaces/<ws_id>/`。正式跨 Agent 产物只走网关：

| 操作 | 作用 |
| --- | --- |
| `ws.list` | 本人可投影的工作区与交付规则 |
| `ws.submit` | 从调用方沙盒安全读取常规文件，校验权限、扩展名、大小、乐观锁和 `@invariant` 后归档 |
| `ws.artifacts` | 按 `read_by` 列出已提交产物 |
| `ws.read` | 分片读取已提交文本 |
| `ws.fetch` | 把产物写回本人沙盒内的相对路径 |

**mounts。** 与 L1/L2 正交，只读。`preset: "web_readonly"` 禁止私网，超时 15 秒，响应上限 64,000 字节，可用 `allowed_by`、`allowed_domains`、`blocked_domains`、`description` 覆盖。工具名是 `<挂载名>.fetch`。`type: "mcp"` 按 `transport` 配置 stdio 命令或 http 端点，并用 `allow_tools` / `block_tools` 限制工具。没有白名单时只接受标了 `readOnlyHint: true` 的工具。显式破坏性工具会被拒绝。外部进程、地址、凭据和清理由实验侧负责。

**L2 WorldHandler。** `world.handler` 指向 `world/handler.py`。文件里有且仅有一个 `maslab.world_sdk.WorldHandler` 子类。

```python
from maslab.world_sdk import WorldHandler, action, guard, invariant

class MyWorld(WorldHandler):
    @invariant(id="named_owner", message="approved 行必须有 created_by")
    def named_owner(self, conn) -> bool:
        return not self.exists_in(conn, "SELECT 1 FROM tickets WHERE status = 'approved' AND created_by = ''")

    @guard(summary="是否已有提交产物")
    def has_patch(self, workspace: str, artifact_id: str) -> bool:
        return self.workspaces.exists(workspace, artifact_id)

    @action(roles=["group:dev"])
    def approve_ticket(self, actor: str, ticket_id: int, expected_rev: int) -> dict:
        with self.tx(tables=["tickets"]) as tx:
            row, _next = tx.guard("tickets", {"id": ticket_id}, expected_rev)
            tx.execute(
                "UPDATE tickets SET status = ? WHERE id = ?",
                ("approved", ticket_id),
            )
            tx.track_row("tickets", {"id": ticket_id})
            return {"ticket_id": ticket_id, "approved_by": actor, "title": row.get("title")}
```

- `self.tx(tables=...)` 给出写事务。`tx.guard(table, key, expected_rev)` 锁行并检查版本；`tx.execute` / `tx.one` / `tx.scalar` / `tx.exists` 跑 SQL；`tx.track_row` 记下审计键。
- `self.docs` 访问受控文档：`list`、`exists`、`read`、`search`、`history`、`create`、`write`、`patch`、`append`、`delete`。
- `self.workspaces` 只读已归档产物：`exists(workspace, artifact_id)`、`meta`、`read_text`、`list`。
- `@guard` 不出现在非系统 `help` 里。签名只接收普通标量和可选的 `actor`。事件引用的 guard 不能要求必填的当前任务对象；需要任务标识时，由控制面把 `$task.id` 绑进 `params`。
- `@invariant(...)` 在每次写事务提交前执行，失败则整笔回滚。
- 没有数据库、文档、工作区和挂载，且处理器只定义了 `@guard` 或 `roles=["system"]` 的动作时，Agent 看不到 `world` 工具。

```bash
python3 -m maslab world inspect scenarios/<name>
python3 -m maslab world scaffold scenarios/<name> [--sync]
python3 -m maslab world validate-handler scenarios/<name>
```

## 跨平面静态一致性

`WorldGateway` 管资源能力，`Channel` 管谁看得到对话。平台守住两条硬边界：进频道不提权；系统消息不代展开受限正文。下面三条是 `validate` 展开后的 **Warning**。它们不改变权限，也不阻断刻意构造的压力测试。

| code | 何时出现 |
| --- | --- |
| `WORKFLOW_DEADLOCK_RISK` | 某条转移的 `world` 门禁指向没有参与者可写、可创建或可提交的表、文档或工作区；或者指向一个不存在 L2 handler 的自定义谓词 |
| `BLIND_REVIEW_RISK` | 某个 `active` 状态的 `wake` 叫醒了审阅者，但这些审阅者不在已声明提交产物或文档集合的 `read_by` 里 |
| `PRIVATE_DOC_IN_SHARED_CHANNEL` | 某 Agent 拥有 `private/` 文档，同时又加入了至少两人的协作频道。网关仍按人隔离正文；平台不审查聊天转述 |

## 校验命令

```bash
python3 -m maslab validate scenarios/<name> --resolved
python3 -m maslab validate scenarios/scenario_template/examples/minimal_db_scenario.json \
  --db scenarios/scenario_template/world/seed.sql --resolved
python3 -m maslab world validate-handler scenarios/<name>
python3 -m maslab scenario import scenarios/<name>
```

可直接校验的官方包：`scenario_template`（含 `examples/minimal_db_scenario.json`）、`tau_retail_fulfillment`、`cooperbench`（无处理器）、`openlibrary_sampled`、`science_virtual_lab`。带处理器的四个包都要再跑 `validate-handler`。

模型密钥用控制台 `key <Agent>` 绑定，或在 `run` 时用 `--key-from <已有Run>/<Agent>` 复用。密钥文件在控制器本机，按 Run、Agent 和 Raft generation 读取。场景包、任务、提示、工具响应和审计记录里不放密钥、Cookie 或密码。

装载在 `maslab/scenario/`，网关在 `maslab/world/`，任务与事件在 `maslab/workflow/`，调度在 `maslab/engine/controller.py`。
