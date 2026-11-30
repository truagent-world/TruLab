# Context-server v2 用户输入契约

场景构建者提交可复用的场景包，描述谁在什么环境中完成什么任务。实验操作者在运行前准备镜像、业务服务和凭据，选择本轮任务并启动 Run。以下命令从仓库根目录执行。

| 要素 | 用户提供的数据清单 | 平台托管边界 |
| --- | --- | --- |
| 群组 | `config.groups` 中的组名，`agents` 的名称、角色和所属组，`channels` 的成员或组及唤醒方式 | 创建 Run 的 Raft 空间、频道和 Agent 账号，按成员关系授予频道访问权限 |
| 数据 | 全员共享的 `public/`、频道内共享的 `channels/<频道>/`、个人只读的 `sources/<Agent>/`、世界初始文件和顶层 `outputs` | 暂存到各自作用域，使用 OS 账号和权限隔离。控制器独占 `runs/<Run>/world/`（0700） |
| 工具 | `config.world` 中的数据库表、挂载、容器或 API 操作，以及每个角色的授权 | `tools.sock` 依据内核提供的 UID 识别调用者，`WorldGateway` 分发。常规调用写入 `events.jsonl` 与 Observer，系统只读谓词检查静默执行 |
| 任务 | 初始 `tasks`、可选 `task_templates`、`events`、外部任务文件和批次清单 | 校验频道、角色、参数与文本大小，创建任务并执行事件。每个 Run 保有独立状态、产物与回放 |

## 1. 提交场景目录或 ZIP

根目录提供 UTF-8 的 `scenario.json`。顶层字段为 `schema_version`（`"2.0"`）、`id`、`version`、`title`、`description`、`license`、`config`、`outputs`。每项输出声明 `path` 和 `description`，路径位于 `public/` 或已声明的 `channels/<频道>/` 之下。ZIP 直接从 `scenario.json` 开始打包。避免放入隐藏文件、符号链接、运行态文件和凭据。模板原件、Git 对象及私有数据的其他副本也应放在 Agent 无法访问的位置。

```bash
python -m maslab validate scenarios/library_db
python -m maslab validate library_db.zip
python -m maslab scenario import library_db.zip
```

`validate` 离线检查包结构、路径、引用及实际展开的任务，通过时打印摘要，失败返回非零退出码。导入后的目录形如 `scenarios/library_db-v1_0_0/`。使用 `run --scenario` 时传 `scenarios/` 下的目录名。

## 2. 声明世界数据与服务

- **SQLite** 在 `world.database`（位于 `config` 内）指定 `world/` 下的 `seed_sql` 或 `.sqlite` 数据库 `db`。在 `tables` 中按表声明 `read_by`、`write_by`，选择器使用 `agent:<名>` 或 `group:<名>`。通过 `db.schema` 与 `db.query` 读取，获得写权限的角色可执行 `db.insert`、`db.update`、`db.delete`。声明 `version_column` 的表在更新、删除时要求 `expected_rev`。手写领域逻辑可沿用 `world.handler` 配合 `world.db`。
- **仓库容器** 在 `world.services.<名称>` 声明 `type: "docker_exec"`、`image` 及 `role_bindings`。服务的 `workdir` 指镜像中已有的基线仓库，角色的 `workdir` 指该角色的私有检出。通过 `<名称>.exec` 执行命令，用 `<名称>.diff` 导出差异。`network: "none"` 隔离外部网络，`shared_git_remote: true` 提供容器内的共享裸库。绑定的分支是起始分支，团队共同维护已推送的引用。
- **业务 REST API** 在 `world.services.<名称>` 声明 `type: "http_api"`、`base_url` 与 `ops`。每个操作指定名称、HTTP 方法、`path_template`、`mutating`、`allowed_by`。Agent 传 `path`、`query`，写操作按需传 JSON `body`。控制器负责解析角色凭据并注入请求头。带凭证的明文 HTTP 仅用于显式回环地址或 localhost，远端业务服务使用 HTTPS。
- **只读网页** 可在 `world.mounts.<名称>` 声明 `preset: "web_readonly"`。预设禁止私网访问，超时 15 秒，单次响应上限 64,000 字节。可覆写 `allowed_by`、`allowed_domains`、`blocked_domains` 和 `description`。域名规则涵盖其子域名。Git 样板限定 Jinja 文档域，同时屏蔽 GitHub 及原始文件托管域。数据库、服务和挂载可并存，服务名称须避开 `db`、`help` 和已用挂载名。

### Docker 工作区的三个运行约定

1. **提前准备镜像。** 驱动以 `--pull=never` 创建容器。注册表镜像需由操作者提前执行 `docker pull`。例如，令 `JINJA_IMAGE` 指向你们已发布的开发镜像，再执行下列命令使本机标签与样板一致。本地构建的镜像也可直接使用。该镜像需在 `/workspace/repo` 内含指定 Jinja Git 基线、Git daemon、POSIX shell、GNU coreutils 与测试依赖。
2. **命令显式传 `argv`。** 例如 `{"argv":["python","-m","pytest","-q"]}`。管道、重定向和变量展开需要显式使用 shell，例如 `{"argv":["/bin/sh","-c","mktemp \"$TMPDIR/check.XXXXXX\""]}`。
3. **临时文件使用 `TMPDIR`。** 容器根文件系统只读。修改放在绑定的工作区，临时文件、缓存使用该席位的 `TMPDIR`。Python 代码可使用 `tempfile`。评分材料由操作者在容器外保管。

```bash
docker pull "$JINJA_IMAGE"
docker tag "$JINJA_IMAGE" jinja-dev:task1559
```

## 3. 传入本轮任务并编排多个 Run

`config.task_templates` 按名称定义模板。每项包含 `title`、`instruction`，可提供默认 `channel`、`eligible`。两段文本只接受 `{param_name}` 形式的命名占位符，名称匹配 `[A-Za-z_][A-Za-z0-9_]*`。实例的 `params` 恰好提供用到的参数，值可以是字符串、有限数值、布尔值或 JSON `null`。替换只执行一次。属性、索引和格式指令无法通过校验。展开后的标题最多 256 字节，说明最多 64 KiB，均按 UTF-8 计。已有固定标题、说明的任务仍然可用。

将下列内容保存为包外的 `plans/lookup.json`，配合文末的 `catalog_api` 场景。任务文件和批次文件各限 1 MiB，路径须指向无符号链接的普通文件。任务原件可能包含后续轮次的信息，应保存在操作者的私有目录；家目录外可将本人持有的原件设为 0600。初始任务查书 84，60 秒的事件以同一模板追加书 85。实例可覆写 `channel`、`eligible`、`assignee`。`assignee` 引用 Agent 名称。

```json
{
  "mode": "replace",
  "tasks": [{"template": "lookup", "params": {"book_id": "84"}}],
  "events": [{
    "id": "followup", "trigger": {"type": "at", "seconds": 60},
    "actions": [{"type": "task_create", "template": "lookup", "params": {"book_id": "85"}}]
  }]
}
```

可先校验、导入只有群组、数据和工具的场景包，再传入任务。外部文件至少提供 `tasks`、`events` 之一。`append` 是默认模式，`replace` 只替换明确传入的数组。省略 `events` 可保留包内的事件，传 `"events": []` 可在替换模式下清空事件。已初始化的 Run 可用原 ID 恢复。恢复时若显式传入任务文件，平台会核对生效配置的指纹。变更编排请使用新的 Run ID。

```bash
python -m maslab run CatalogReview --scenario catalog_api --tasks-file plans/lookup.json --init-only
python -m maslab batch plans/batch.json
```

以下 `plans/batch.json` 允许两个 Run 同时执行。每项对应原生 `run`，`tasks_file` 的相对路径从批次文件所在目录解析。`duration`、`idle_timeout` 均以秒计。无头运行前需准备可用模型凭据，见第 4 节。

```json
{
  "max_parallel": 2,
  "runs": [
    {"run_id": "CatalogDefault", "scenario": "catalog_api", "duration": 300},
    {"run_id": "CatalogFollowup", "scenario": "catalog_api", "tasks_file": "lookup.json",
     "duration": 300, "idle_timeout": 90}
  ]
}
```

批跑的 `max_parallel` 默认为 1。未指定 `duration` 与 `idle_timeout` 的条目使用 60 秒空闲退出。批跑输出每个 Run 的退出状态和目录。任务的业务结果还需核对相应 `outputs`、任务状态和 `events.jsonl`。

## 4. 带外管理凭据

| 用途 | 操作者提供 | 平台读取方式 |
| --- | --- | --- |
| API 请求头 | 给控制器进程设置专用环境变量，或预置 `~/.config/maslab/service-secrets/<名称>`，目录 0700、文件 0600 | 在 `role_credentials` 中按角色写 `env:变量名` 或 `key:名称`，支持 `Authorization`、`Cookie`、`X-API-Key`。内容是完整请求头值 |
| dsh 模型调用 | 使用本机交互命令 `key <Agent>` 绑定模型 key，或用 `run --key-from <已有Run>/<Agent>` 复用已绑定凭据 | 本机 `key_store` 按 Run、Agent ID 和 Raft 服务 generation 读取 `state/agent-keys-<Run>.json`（0600）。批次条目可通过 `key_from` 引用同一来源 |

密钥、密码和 Cookie 的实际值只存放在带外位置。场景清单、ZIP、提示、任务文件、批次清单及提交的产物只写引用。离线校验无需设置凭据。运行 REST 示例时，操作者要先提供 `GET /books/{id}` 业务端点，并将完整授权头值写入控制器专属文件 `library_reader`。

## 三份可直接校验的场景包

| 包 | 复核点 |
| --- | --- |
| [SQLite 书目校订](../scenarios/library_db/scenario.json) | 一名编目员更新版本化书目，初始记录随包提供。[初始化 SQL](../scenarios/library_db/world/seed.sql) |
| [双分支代码协作](../scenarios/cooperbench_git/scenario.json) | 两名开发者在同一 Jinja 基线上各自添加测试，通过本地共享远端集成。此样板使用公开的 Git 练习任务，原始基准场景保留两份个人需求。[CooperBench](../scenarios/cooperbench/README.md) |
| [REST 书目核查](../scenarios/catalog_api/scenario.json) | 只授权编目组查询单本书，HTTP 凭据绑定 Reader，`lookup` 模板按书号实例化 |

```bash
python -m maslab validate scenarios/library_db
python -m maslab validate scenarios/cooperbench_git
python -m maslab validate scenarios/catalog_api
```
