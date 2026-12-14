# 场景声明契约速查

本文是 `schema_version: "3.0"` 场景包的完整输入契约速查。场景作者提交可复用场景包；实验操作者选择本轮任务、提供模型凭据，并管理实验依赖的外部系统。命令均从仓库根目录运行。

加载器在校验时按五条确定性规则展开场景，得到内核中间表示（Core IR）。使用 `trulab validate <场景包> --resolved` 可查看展开结果与跨平面警告。

| 要素 | 用户提供 | 平台负责 |
| --- | --- | --- |
| 主体 | `config.agents`（可选 `groups`、`count`、`role`、`enabled`） | 展开同质池、收集隐式 `Group`、创建协作空间、账号与成员关系 |
| 频道 | 可选 `config.channels`、`default_channel`、`adhoc_channels` | 按规则衍生默认协作频道，运行期按需建立任务频道，并按 `adhoc_channels` 受理 `channel-open` |
| 世界 | `world/` 下的受控文件、数据库、工作区、`handler.py`，以及 `config.world` | `WorldGateway` 经 `tools.sock` 识别 UID，分发 `db.*` / `file.*` / `ws.*` / mounts / L2，并把调用记入事件轨迹 |
| 流程 | `tasks`、`task_templates`、`task_machine`、`events`，以及可选的包外任务文件 | 校验引用与文本大小，创建任务、执行转移、保存每个 Run 的状态与产物 |

## 目录布局

```text
scenarios/<scenario>/
├── scenario.json                 # schema_version "3.0"
├── README.md                     # 可选
├── LICENSE*                      # 可选
├── world/                        # 全部可交互资源
│   ├── public/                   # 自动注册为全员只读受控文件（可选）
│   ├── private/<Owner>/          # 指定 Agent、Group 或同质池可读（可选）
│   ├── docs/                     # 显式 world.files.items 的种子文件（可选）
│   ├── workspaces/<ws_id>/       # 工作区种子（可选；src 可省略为空目录）
│   ├── seed.sql 或 *.sqlite      # 数据库（.sqlite / .db / .sqlite3 亦可）
│   └── handler.py                # 唯一的 WorldHandler（可选）
├── events/                       # 由控制面读取的事件载荷
├── cases/<case>/                # 独立的场景变体，仅父场景可包含此目录
├── scripts/  reports/  tests/    # 实验者材料，不进入 Agent 沙盒
└── examples/                     # 可随包保存的附加示例
```

清单必填 `schema_version`、`id`、`version`、`title`、`description`、`license`、`config`。`id` 为 1–40 位小写字母、数字、下划线或短横线；`version` 为 `major.minor.patch`，每段 0–999；`config` 只允许 `briefing`、`agents`、`channels`、`default_channel`、`adhoc_channels`、`tasks`、`task_templates`、`task_machine`、`events`、`world`。

包内路径是相对 POSIX 路径，禁止符号链接、绝对路径、`..` 与隐藏文件；清单不超过 1 MiB。目录、ZIP 与「单个 `scenario.json` + `--db`」走同一套检查。

## 五条确定性展开规则

1. **隐式 Group**：不写顶层群组表。加载器收集每个 `agents[].groups`；`{"name": "Support", "count": 3}` 展开为 `Support_1` … `Support_3`，并给每个实例加上同名组 `Support`。`count` 省略或为 `1` 时保持原名，不生成同名池；`count` 范围 1–50。
2. **隐式默认协作频道**：只有 1 个 Agent 时，默认协作频道数为 0。Agent 不少于 2 人时，若还没有名为 `general` 的频道，也没有任何频道覆盖全体成员，就追加一条 `name: "general"`、`members: ["*"]`、`wake_mode: "all"` 的频道。`default_channel: false` 关闭这条规则。
3. **无前缀选择器且全局不重名**：Agent 名、同质池名、Group 名共用一个命名空间，加载期检查互不碰撞。同质池名允许与它自动生成的组同名。选择器可写裸名（`DevA`、`reviewers`、`Support`、`*`），也可写 `agent:DevA` / `group:reviewers`；展开后统一成 `agent:`、`group:` 或 `*`。
4. **目录自动注册为只读受控文件**：`world/public/<rel>` → `file_id: "public/<rel>"`，`read_by: ["*"]`；`world/private/<Owner>/<rel>` → `file_id: "private/<Owner>/<rel>"`，`<Owner>` 必须是已声明的 Agent、Group 或同质池。`world.files.items` 中同一 `file_id` 的显式策略覆盖自动条目；自动条目恒为只读。
5. **`database.defaults` 与表结构内省**：`world.database.defaults` 只允许 `read_by` 与 `concurrency`；出现 `write_by`、`insert_by`、`update_by`、`delete_by` 直接失败。配置 `defaults` 时，加载器读取 SQLite 中的业务表（跳过 `sqlite_*`），让每张表继承基线，再用 `tables.<name>` 覆盖差异。某表写 `"read_by": []` 可关闭继承来的读权限；写权限仍须逐表声明，或只存在于 L2 处理器中。

`config.briefing` 提供业务背景与全员约定，`config.agents[].role` 描述岗位职责，`config.tasks[].instruction` 描述单项任务要求。详见[场景提示写在哪里](../04-scenario-protocol.md#场景提示写在哪里)。平台只生成[环境事实与接口协议](../03-kernel-design.md#平台向-agent-提供什么)。

## 声明语法

### agents

```json
{ "name": "Support", "count": 1, "role": "在线零售客服", "groups": ["support"] }
```

字段只有 `name`、`role`、`groups`、`count`、`enabled`。`enabled` 默认 `true`；设为 `false` 时账号与权限照常建立，首次调度等待启用事件，同质池实例继承该初始值。`name` 以字母开头，后接字母、数字、下划线或短横线。

### channels、default_channel、adhoc_channels

作者声明的都是协作频道。任务频道由平台按需建立。

```json
{ "name": "review-desk", "members": ["reviewers"], "wake_mode": "mention_only" }
```

- 字段：`name`，以及 `members` / `groups` / `agents` 至少一种（三者合并后归一化），可选 `wake_mode`。
- `wake_mode`：`all`（默认）、`mention_only`、`none`，只决定该协作频道里普通消息叫醒谁。
- `default_channel`：布尔，默认 `true`。
- `adhoc_channels`：`off`（默认）、`shared_peers`、`any`。`off` 拒绝 `channel-open`；`shared_peers` 只能邀请已与调用者同处某频道的 Agent；`any` 可邀请任意 Agent。两种开法都不授予 World 权限；临时频道至少 2 人，本 Run 有数量上限。

### task_machine

可整段省略。省略时为三态，`max_claims_per_turn` 为 `1`，`member_policy` 为 `"retain"`：

| 动作 | from | to | by |
| --- | --- | --- | --- |
| `claim` | `open`（`unassigned`） | `claimed`（`active`） | `eligible` |
| `release` | `claimed` | `open` | `assignee` |
| `complete` | `claimed` | `done`（`terminal`） | `assignee` |

自定义时顶层只有 `states`、`transitions`、`max_claims_per_turn`、`member_policy`：

- `states` 的值是相位字符串，或 `{"phase", "wake?"}`。相位为 `unassigned`、`active`、`terminal`；有且仅有一个 `unassigned`（即初始状态），至少一个 `terminal`。`wake` 只能写在 `active` 上，选择器为 `assignee`、组名或 Agent 名，不能写 `*`。
- `transitions.<action>` 含 `from`、`to`，以及可选 `by`、`guard`。`from` 可以是单个状态或状态列表；起点不能混用 `unassigned` 与其他相位，也不能从 `unassigned` 再到 `unassigned`。
- 省略 `by` 时，起点全是 `unassigned` 则为 `["eligible"]`，否则为 `["assignee"]`。显式 `by` 可用 `eligible`、`assignee`、组或 Agent；起点为 `unassigned` 时不能包含 `assignee`。
- 负责人由相位推导，不写在边上：`unassigned → active` 把调用者设为负责人并计为一次领取；回到 `unassigned` 则清空负责人。`max_claims_per_turn` 是正整数或 `null`（不限制）。
- `member_policy`：`"retain"`（默认，前任留在任务频道并进入 `silent_members`）或 `"strict_replace"`（失去执行者身份且不再被后续状态叫醒时移出频道）。

`guard` 是单向世界谓词或任务谓词，可以组合。字符串 `"has_hold"` 等价于 `{"type": "world", "op": "has_hold", "params": {}}`。

```json
{ "type": "world", "op": "file.exists", "params": { "file_id": "reports/$task.id" } }
```

```json
{ "type": "task", "template": "support_ticket", "state": "done", "phase": "terminal", "count_gte": 1 }
```

```json
{ "all_of": ["has_verified_experiment", { "type": "task", "tag": "study", "phase": "terminal", "count_gte": 1 }] }
```

- `world` 的 `op` 可以是 L1 `db.exists` / `file.exists`，或 L2 `@guard` / `@query` 的名字。`params` 的字符串叶子可写 `$task.id`、`$task.title`、`$task.status`、`$actor`，也允许嵌套对象与数组；场景必须已声明 `config.world`。
- `task` 至少要有 `template`、`tag`、`state`、`phase`、`count_gte` 之一；`phase` 取三个内核相位，`count_gte` 为正整数。
- `all_of` 与 `any_of` 不能出现在同一个对象里，列表不能为空，嵌套不超过 4 层。

### task_templates 与 tasks

创建任务时无需指定频道。`assignee` 与 `eligible` 互斥；`assignee` 必须是具体 Agent 名（可写 `agent:` 前缀），不能是 Group 或同质池；`eligible` 是非空选择器列表。

省略二者时，单 Agent 场景默认分配给该 Agent，多 Agent 场景默认使用 `eligible: ["*"]`。以下示例是 `config` 中的一段任务模板配置。

```json
{
  "task_templates": {
    "lookup": {
      "assignee": "Reader",
      "title": "核查 {topic}",
      "instruction": "查阅 {topic} 的官方文档，并用 world file.create 写下结论。",
      "tags": ["reading"]
    }
  }
}
```

模板名匹配 `[A-Za-z_][A-Za-z0-9_-]{0,63}`。占位符只认 `{param_name}`，名称匹配 `[A-Za-z_][A-Za-z0-9_]*`；实例的 `params` 必须恰好提供这些名字，值是 JSON 标量。替换只做一遍，参数值里的花括号原样保留。标题上限 256 字节，说明上限 64 KiB（UTF-8）。

实例字段：`title` + `instruction`，或 `template` + `params`，外加可选的 `assignee`、`eligible`、`tags`、`ref`。可为初始任务或一次性事件任务设置唯一 `ref`（1–64 位，字符与标签相同），任务更新用它定位具体任务。实例上的指派覆盖模板。`tags` 每项匹配 `[A-Za-z0-9_.:-]{1,64}`。

创建任务时，`eligible` 任务停在 `unassigned`，`channel_id` 为空，等待 Agent 在领取轮执行领取动作（默认 `claim`）。指定 `assignee` 的任务由控制面直接分配并进入 `active`。每项任务首次进入 `active` 时建立专属任务频道，初始成员包括当前执行者与该状态的 `wake` 目标。

### events

每条规则有 `id`、`trigger`、`actions`，可选 `blocking`、`max_fires`（默认 `1`，或 `null` 表示不封顶）、`cooldown_seconds`（默认 `0`）。所有触发器的 `blocking` 默认 `false`；实验空闲时可以在事件触发前结束，需要等待的规则可显式设置 `blocking: true`。`at` 的 `max_fires` 必须为 `1`。动作以 `system` 身份按序执行：不受 Agent RBAC 拦截，仍受模式、乐观锁与 `@invariant` 约束。回执按 `(event_id, fire_no, step_idx)` 落盘。

| 触发器 type | 字段 | 约束 |
| --- | --- | --- |
| `at` | `seconds` | 非负数字 |
| `world` | `op`，可选 `params` | 场景已声明 `world`，只读求值 |
| `task` | `state` 与 `phase` 至少其一，可选 `template`、`tag`、`count_gte` | 不按频道过滤 |

| 动作 type | 字段 |
| --- | --- |
| `agent_wake` | `agent` 为具体 Agent 名称。启用后由调度器处理符合条件的消息与任务。 |
| `agent_suspend` | `agent` 为具体 Agent 名称。暂停调度并中断该 Agent 的 harness；已发出的消息、已提交的操作与任务归属保留。 |
| `world_call` | `op`，可选 `params`。若有 `payload_src`（必须位于 `events/` 内），必须同时给出 `payload_param`；`payload_format` 为 `jsonl`、`json` 或 `text`，省略时按扩展名推断。 |
| `task_create` | 与一条任务实例相同的字段（模板或标题说明，外加指派）。 |
| `task_transition` | `transition`，以及 `task_id` 或 `match`（`template` / `tag` / `state` / `phase`），可选 `note`。 |
| `task_update` | `task` 填任务实例的 `ref`，`body` 填更新正文（非空，默认上限 32,000 字节）。更新发到该任务的频道；任务尚未创建或领取时暂存，频道建立后按序投递。 |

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

`config.world` 允许 `handler`、`database`、`files`、`workspaces`、`mounts`、`description`、`settings`。

**结构化数据库（`world.database`）** `seed_sql`（`.sql`）与 `db`（`.sqlite` / `.db` / `.sqlite3`）二选一，路径在 `world/` 下。用 `trulab validate` 或 `trulab scenario import <scenario.json> --db <file>` 时可省略库路径，由平台把伴随文件归档进 `world/`。`tables.<name>` 可写 `read_by`、`write_by`，或更细的 `insert_by` / `update_by` / `delete_by`，以及 `row_policy`、`columns`（`auto_fill`、`immutable`、`writable_by`、`hidden_from`、`not_blank`、`enum`、`min`、`max`、`pattern`、`max_length`、`nullable`）和 `concurrency`（`none` 或 `optimistic` 加 `version_column`）。未单独给出的写权限回退到 `write_by`；空的写权限表示 Agent 不能写这张表。乐观锁下更新与删除要带匹配的 `expected_rev`，冲突为 `CONFLICT`。`where` 支持等值与 `$eq` `$ne` `$gt` `$gte` `$lt` `$lte` `$in` `$not_in` `$contains` `$prefix` `$is_null`。

Agent 侧读操作：`db.schema`、`db.get`、`db.query`、`db.count`、`db.exists`；写操作：`db.insert`、`db.update`、`db.delete`，均可 `dry_run: true`。`auto_fill: "actor"` 由网关按 `tools.sock` 上的 UID 填充。

**受控文件（`world.files`）** 文本与二进制共用同一 `file_id` 命名空间。`items` 是具名文件（`src` 指向 `world/` 下的文件，或 `initial_content`）；`collections` 用必须以 `/` 结尾的 `prefix` 接受运行期新建文件。权限字段：`read_by`、`write_by`、`append_by`、`create_by`、`delete_by`，另有 `auto_stamp_actor`、`owner_policy`、`concurrency` 与集合级 `allowed_extensions`、`max_files`、`max_bytes`。

- 读：`file.list`、`file.read`、`file.search`、`file.exists`、`file.history`、`file.download`（写回沙盒相对路径）。
- 写：`file.create`、`file.write`、`file.patch`、`file.append`、`file.delete`、`file.upload`（支持 `content` / `content_b64` / 沙盒 `src_path`，二进制以内容寻址 blob 存放）。
- 默认 `concurrency: {"mode": "none"}`；`owner_policy` 默认开放（`read_scope: all`、`write_scope: any`、`delete_scope: any`），可按 `owner_only` 等收紧。
- 存储在该 Run 独占的 `world/.files.sqlite` 与 `world/blobs/` 中。

**受控工作区（`world.workspaces`）** 支持四种模式。

| 字段 | 含义 |
| --- | --- |
| `mode` | 必填。`readonly`、`shared`、`isolated` 或 `git` |
| `src` | 可选，相对 `world/workspaces/`；省略则投影空目录 |
| `access_by` | 选择器列表，默认 `["*"]`；`shared` 直接以零预解 ACL 投影 |
| `description` | 可选 |
| `branch` | 仅 `git`，默认 `main` |

- `readonly` 投影到 `workspaces_ro/<ws_id>/`，只读。
- `shared` 投影为共享可写目录；控制面在回合边界按 UID 快照差分审计，变化发出 `workspace.fs_changed`（含 `created` / `modified` / `deleted` / `changes` / `concurrency_signals`）。
- `isolated` 投影到 `sandboxes/<agent_id>/workspaces/<ws_id>/`，每 Agent 独立可写副本。
- `git` 使用控制面私有 canonical bare 仓库与 Agent 克隆种子，支持真实本地修改与合并。

`git` 工作区操作：

| 操作 | 作用 |
| --- | --- |
| `ws.list` | 本人可见的工作区 |
| `ws.status` | canonical 分支 head、base、最近提交，以及本地 head / dirty 状态 |
| `ws.sync` | 拉取 canonical 分支并报告本地相对远端落后的提交数 |
| `ws.diff` | 以 `head`（canonical）或 `base`（首次提交）为基准展示本地 HEAD 差异 |
| `ws.merge` | 将 Agent 已 commit 的本地 HEAD 合并回 canonical 分支；要求工作树干净，冲突返回 `CONFLICT` 与 `merge_conflict` 详情 |

跨 Agent 正式交付统一使用 `world.files` 的 `file.upload`。

**只读外部挂载（`world.mounts`）** 仅提供读取能力。`preset: "web_readonly"` 禁止私网，超时 15 秒，响应上限 64,000 字节，可用 `allowed_by`、`allowed_domains`、`blocked_domains`、`description` 覆盖；工具名是 `<挂载名>.fetch`。`type: "mcp"` 按 `transport` 配置 stdio 命令或 http 端点，并用 `allow_tools` / `block_tools` 限制工具；没有白名单时只接受标了 `readOnlyHint: true` 的工具，显式破坏性工具会被拒绝。外部进程、地址、凭据与清理由实验侧负责。

**L2 领域处理器（`WorldHandler`）** `world.handler` 指向 `world/handler.py`，文件里有且仅有一个 `trulab.world_sdk.WorldHandler` 子类。

```python
from trulab.world_sdk import WorldHandler, action, guard, invariant

class MyWorld(WorldHandler):
    @invariant(id="named_owner", message="approved 行必须有 created_by")
    def named_owner(self, conn) -> bool:
        return not self.exists_in(
            conn,
            "SELECT 1 FROM tickets WHERE status = 'approved' AND created_by = ''",
        )

    @guard(summary="是否已有交付文件")
    def has_patch(self, file_id: str) -> bool:
        return self.files.exists(file_id)

    @action(roles=["group:dev"])
    def approve_ticket(self, actor: str, ticket_id: int, expected_rev: int) -> dict:
        with self.tx(tables=["tickets"]) as tx:
            row, _next = tx.guard("tickets", {"id": ticket_id}, expected_rev)
            tx.execute("UPDATE tickets SET status = ? WHERE id = ?", ("approved", ticket_id))
            tx.track_row("tickets", {"id": ticket_id})
            return {"ticket_id": ticket_id, "approved_by": actor, "title": row.get("title")}
```

- `self.tx(tables=...)` 给出写事务；`tx.guard(table, key, expected_rev)` 锁行并检查版本；`tx.execute` / `tx.one` / `tx.scalar` / `tx.exists` 执行 SQL；`tx.track_row` 记录审计键。
- `self.files` 访问受控文件：`exists`（含 `contains` / `regex` 内容谓词）、`meta`、`read_text`、`read_bytes`、`list`、`search`、`history`，以及受 `dry_run` 与只读检查约束的 `create` / `write` / `patch` / `append` / `delete` / `upload`。
- `self.workspaces` 只读检查 `git` 工作区：`git_head`、`git_log`、`git_show`、`git_exists`；不修改 canonical 仓库、Agent 克隆或分支。
- `@guard` 不出现在非系统 `help` 里；签名只接收普通标量与可选的 `actor`。事件引用的 guard 不能要求必填的当前任务对象；需要任务标识时，由控制面把 `$task.id` 绑进 `params`。
- `@invariant(...)` 在每次写事务提交前执行，失败则整笔回滚。
- 没有数据库、受控文件、工作区与挂载，且处理器只定义了 `@guard` 或 `roles=["system"]` 的动作时，Agent 看不到 `world` 工具。

```bash
trulab world inspect scenarios/<scenario>
trulab world scaffold scenarios/<scenario> [--sync]
trulab world validate-handler scenarios/<scenario>
```

## 跨平面静态一致性

`WorldGateway` 管资源能力，`Channel` 管谁看得到对话。平台守住两条硬边界：进频道不提权；系统消息不代展开受限正文。以下三条是 `validate` 展开后的 **Warning**，不改变权限，也不阻断刻意构造的压力测试。

| code | 何时出现 |
| --- | --- |
| `WORKFLOW_DEADLOCK_RISK` | 某条转移的 `world` 门禁指向没有参与者可写、可创建或可提交的表或受控文件集合；或指向一个没有对应 L2 处理器的自定义谓词 |
| `BLIND_REVIEW_RISK` | 某个 `active` 状态的 `wake` 叫醒了审阅者，但这些审阅者不在已声明交付集合的 `read_by` 里 |
| `PRIVATE_DOC_IN_SHARED_CHANNEL` | 某 Agent 拥有 `private/` 受控文件，同时又加入了至少两人的协作频道；网关仍按人隔离正文，平台不审查聊天转述 |

## 校验命令

```bash
trulab validate scenarios/<scenario> --resolved
trulab validate scenarios/scenario_template/examples/minimal_db_scenario.json \
  --db scenarios/scenario_template/world/seed.sql --resolved
trulab world validate-handler scenarios/<scenario>
trulab scenario import scenarios/<scenario>
```

可直接校验的官方包：`scenario_template`（含 `examples/minimal_db_scenario.json`）、`tau_retail_fulfillment`、`cooperbench`（无处理器）、`openlibrary_sampled`、`science_virtual_lab`。带处理器的包需要额外运行 `validate-handler`。

模型密钥用控制台 `key <Agent>` 绑定，或在 `run` 时用 `--key-from <已有Run>/<Agent>` 复用。密钥文件保存在控制器本机，按 Run、Agent 与协作服务 generation 读取；场景包、任务、提示、工具响应与审计记录里不放密钥、Cookie 或密码。

---

[上一章 · 05 场景示例与模板](../scenarios/README.md) · [返回用户手册](../README.md) · [04 场景构建与转换协议](../04-scenario-protocol.md)
