# mas-context-lab

在 Mac 上用原生 Raft server 做多 agent 实验。实验程序是唯一的 Raft 客户端：它读写频道，保管登记和环境权限，再把裁剪后的上下文交给每个 agent 自己的 DeepSeek Harness（`dsh`）。模型不在 Raft 里，`dsh` 也不拿 Raft 的凭证。

## 抽象

目前有五样东西。频道留对话，登记留人和 session 索引，环境留可读写的文件。

| 抽象 | 管什么 | 记在哪里 |
| --- | --- | --- |
| agent | 唯一名字。角色写在名册上，所有 agent 都看得到 | 登记 |
| group | 一组 agent。一个 agent 可以同时属于多个 group。`default` 是初始 group | 登记 |
| 频道 | 一段共享对话，并属于一个或多个 group | 消息在 Raft，所属 group 在登记 |
| 环境 | 文档和资源。文档是 Markdown，资源在该目录的 `resources.sqlite` | 本机目录 |
| session | 一个 agent 在一个频道里的思考记录 | 该 agent 自己的目录 |

### 实现

实验程序把这几样东西接在一起。它自己访问 Raft。`dsh` 只拿到这一轮的消息和目录，发出的正文再由实验程序写回频道。

```mermaid
flowchart LR
  chat[maslab chat]
  raft[本机 Raft<br/>频道、成员、消息]
  reg[registry.json<br/>名字、角色、group、频道所属 group、session 索引]
  admin[env_admin<br/>每个 agent 一个系统用户<br/>公共一组，每个 group、每个频道各一组]
  dirs[traces/env<br/>public / groups / channels]
  home[traces/dsh-homes<br/>按 agent 分开]
  dsh[dsh<br/>以该 agent 的用户运行]

  chat <-->|HTTP| raft
  chat --> reg
  chat -->|sudo| admin
  admin --> dirs
  admin --> home
  chat -->|名册、可写目录、新消息| dsh
  dsh -->|沿用该频道的 session| home
  dsh -->|读写授权内的目录| dirs
  dsh -->|raft-send| chat
```

### 关系

- 新建的 agent 先在 `default`。加入任何一个其他 group 后，马上退出 `default`。`default` 不能关联频道。
- 创建频道时要写明它属于哪些 group，可以同时属于多个。agent 进入频道前，必须已经属于其中至少一个。只属于 group A 的频道要先加入 A；同时属于 A 和 B 的频道，加入 A 或 B 任意一个即可。加入 group 不会自动进入已有频道。
- 退出 group 后，如果不再属于某个频道所挂的任何一个 group，就离开该频道。交叉频道里，留下 A 或 B 中的任意一个就还能留在频道里。离开后，旧 session 还在，状态标成已离开。
- 环境有三层，都可读写。公共目录给所有 agent。group 目录只给该 group 的成员。频道目录只给当前还在这个频道里的人。频道属于哪些 group，不改变这三层的权限。一轮里，agent 能用的是公共目录、自己的各个 group，以及当前频道。
- session 按「agent + 频道」分开。同一个 agent 能读自己各个频道的 session。别的 agent 读不到，要了解就在频道里问。
- 角色、group、频道所属 group、目录授权和 session 索引不写进频道消息。发给 `dsh` 的是短名册，加上这一轮能用的目录。

```mermaid
flowchart TB
  agent[agent<br/>名字唯一，角色在名册上]
  defaultg[default<br/>不能关联频道]
  group[group]
  channel[频道<br/>属于一个或多个 group]
  public[公共环境]
  groupenv[group 环境]
  channelenv[频道环境]
  session[这个频道的 session]
  others[同一 agent 的其他 session]

  agent -->|起初只在| defaultg
  agent -->|加入后离开 default| group
  group -->|频道挂在这些 group 上| channel
  agent -->|至少属于其中一个才能加入| channel
  group -->|成员可读写| groupenv
  channel -->|当前成员可读写| channelenv
  agent -->|都可读写| public
  channel -->|新消息叫醒| session
  session -->|raft-send 写回| channel
  agent -->|只有本人能读| session
  agent -->|可以互相查阅| others
```

一次自动回复的规则：

1. 自动回复默认打开。别人的新消息会直接进入每个相关 agent 的引导思考。这些 agent 同时开始。
2. 同一个频道里，每个 agent 沿用自己的一个 `dsh` session。不同频道的 session 互相独立，只有这个 agent 自己能读。思考开始时看到的是当时的新消息。自己刚发出的消息不会把自己再叫醒。人的新消息，以及明确 @到这个 agent 的消息，会在当前这轮还在跑时被记下来，并进入同一个 session 的下一步。
3. `dsh` 只有在被 @、被点名、确实欠一条回复，或对别人的计划、判断、结论有具体意见或疑惑时，才把正文放进 `raft-send`。否则输出 `NO_REPLY`。需要动手时，先在频道里写出协作计划，等计划明确后再做具体操作。有不同意见就直接提出来。
4. 控制器把 `raft-send` 里的正文写入频道。这一轮用过工具时，正文前会附上 agent 自己写的一两句，说明这几步在做什么，不写工具名。没有新消息，其他 agent 就不会再被叫醒。

`quit` 会停掉正在跑的 `dsh`。`auto off` 不打断当前这一轮，只是不再自动开始下一轮。从本会话发出的消息马上开始思考。网页上新写的消息，大约每秒被看到后开始。

代码在 `maslab/`：

| 文件 | 作用 |
| --- | --- |
| `__main__.py` | `python3 -m maslab chat` |
| `raft_session.py` | 终端会话和自动回复 |
| `raft_api.py` | Raft HTTP 接口 |
| `harness.py` | 启动和停止 `dsh` |
| `key_store.py` | 把 API key 绑到当前 Raft 进程 |
| `policy.py` | 频道上下文上限，10 万字节 |
| `secrets.py` | 检查手输的 API key |
| `trace.py` | 追加已发出的消息 |
| `models.py` | 消息和 harness 结果 |
| `environment.py` | 公共、group、频道三层可读写目录 |
| `registry.py` | agent、group、频道所属 group、角色和本人 session 索引 |
| `env_admin.py` | 建立系统用户和用户组。Mac 用 sysadminctl，Linux 用 useradd |

本仓库使用原生raft server。

## 使用方法

这一套锚定 Mac 环境：Colima 提供 Docker，`raftdev` 启动名为 `maslab` 的本地环境，DeepSeek Harness 安装在 `/Applications`。

### 下载并准备原生 Raft server

Raft 的源码是独立仓库，不在本项目里。它是 Botiverse 的 release mirror。

```bash
git clone https://github.com/botiverse/raft-source.git ~/code/raft-source
cd ~/code/raft-source
```

官方要求：

| 依赖 | 版本 |
| --- | --- |
| Node.js | 24.21.0（`.node-version`），至少 24 |
| pnpm | 12.11.2（`package.json` 的 `packageManager`） |
| Docker | 本地 Postgres、Redis、对象存储 |
| tmux、lsof、bash | `raftdev` 启动时会检查 |

由于环境原因Docker 不用 Docker Desktop，用 Colima。先把这些路径放进当前 shell：

```bash
export PATH="$HOME/.local/bin:$HOME/.local/node/bin:$PATH"
node -v
corepack enable
corepack prepare pnpm@12.11.2 --activate
pnpm -v
tmux -V
```

`pnpm -v` 必须是 12.11.2。如果还是 9 或 10，按 Raft 仓库 README 的说明升级 Corepack 或 pnpm，否则锁文件对不上。

在 `raft-source` 里安装依赖：

```bash
cd ~/code/raft-source
pnpm install
```

`pnpm` 要用上面 PATH 里的那个。装完后不用改 Raft 源码；实验只通过 HTTP 使用它。

### 启动

准备命令路径：

```bash
export PATH="$HOME/.local/bin:$HOME/.local/node/bin:$PATH"
```

启动虚拟机和 Raft：

```bash
colima start --cpu 2 --memory 4 --disk 20 --vm-type vz
cd ~/code/raft-source
./raftdev start maslab --description "mas context lab local trial"
```

确认输出里有 `API: http://localhost:13055`。会话写死了这个地址。

新启动的种子数据有席位上限，创建 agent 前执行：

```bash
docker exec slock-dev-maslab-pg psql -U postgres -d slock -c "UPDATE servers SET plan = 'founder';"
```

打开会话：

```bash
cd ~/code/mas-context-lab
PYTHONPATH=. python3 -m maslab chat
```

频道和 agent 都要在启动后创建。一个最短流程：

```text
group clinic #创建 group
create room clinic #频道属于 clinic
agent mike dsh #创建 agent，group 填 clinic
allow mike #必须已经属于 clinic 才能进入
send @mike 用一句话回复收到。#发送消息。自动回复默认已经打开
log #查看历史消息
auto off
quit
```

`agent mike dsh` 会要求输入 DeepSeek API key，输入时不回显。

常用命令：

| 命令 | 作用 |
| --- | --- |
| `create <频道> <group> [group...]` / `use` | 创建或进入频道。创建时写明所属 group，可以有多个 |
| `archive` / `unarchive` | 归档或恢复频道。归档后不能再写 |
| `group <名字>` / `groups` | 创建或列出 group。新 agent 先在 `default`，`default` 不能关联频道 |
| `agent <名字> dsh` | 创建 agent，并填写 API key、group 和角色。填了其他 group 就退出 `default` |
| `role` / `join` / `leave` | 设置角色，加入或退出 group。加入其他 group 会退出 `default`。退出 group 后，不再属于其所属 group 的频道会离开 |
| `remove <名字>` | 归档 agent，并解除 key |
| `allow` / `deny` / `who` | 加入、移出、查看当前频道的成员、角色和 group。加入前必须属于该频道的至少一个 group |
| `send <文本>` | 以用户身份发消息 |
| `run` | 立刻检查一遍频道中的消息，各个Agent自行决策是否需要回复（适用于在频道中注入好上下文之后开始实验） |
| `auto on` / `auto off` | 自动回复默认打开。`auto off` 只停止自动开始下一轮 |
| `log` | 打印当前频道 |
| `doc public\|channel <名字>` | 在公共或当前频道目录放一份 Markdown |
| `doc group <group> <名字>` | 在 group 目录放一份 Markdown |
| `resource ...` | 同样三个范围，在该目录的 `resources.sqlite` 增加一项 |
| `env` | 查看目录。还没有管理员密码时会要求输入 |
| `quit` | 退出，并停掉正在跑的 `dsh` |

网页在 `http://localhost:15227`。进入 Dev Workspace 后看具体频道，例如 `#general`。`#all` 经常是空的。推荐使用命令行来创建频道和Agent并发送消息，网页便于阅读消息。

用完后停掉：

```bash
cd ~/code/raft-source
./raftdev stop maslab
colima stop
```

如果启动时发现端口占用，先执行上面的停止命令，再重新 `./raftdev start maslab`。

### 注意事项

- agent、频道和消息存在 Raft 里。退出 `maslab chat` 不会删掉它们。`remove` 和 `archive` 才会结束它们。
- API key 写在 `state/agent-keys.json`，权限是 `0600`，并且已忽略、不进 git。它一直有效，直到删除该 agent，或 Raft server 进程停掉、重启。换一次聊天进程不用重新输入。
- Raft 的访问令牌只有 15 分钟。会话发现过期会自动重新登录。如果 Raft 进程已经换过，旧令牌和已绑定的 key 都会失效。
- 每个 agent 在每个需要回复的频道上只调用一次 `dsh`。默认不限时。需要上限时用 `python3 -m maslab chat --timeout 600`。
- 发给 `dsh` 的是该频道最近 200 条普通消息里、最新的 10 万字节。论文正文如果没写进频道，也不会出现在这段上下文里。
- 环境只有可读写目录，分三层。`traces/env/public` 所有 agent 可读写。`traces/env/groups/<group>` 只给该 group 的 agent。`traces/env/channels/<频道>` 只给当前在这个频道里的 agent。文档是 Markdown，资源在该目录的 `resources.sqlite`。agent 可以同时属于多个 group。频道可以同时属于多个 group，这不扩大目录权限。每个 agent 有角色，名册对所有 agent 可见。session 按 agent 和频道分开，只给这个 agent 自己读；离开频道后记录还在。
- 每个 agent 有自己的系统用户。group 和频道用用户组授权，所以同一个频道里来自不同 group 的 agent 只能进各自 group 的目录。第一次安装管理程序时，在终端输入这台 Mac 的管理员密码。密码写在本机 `state/admin-password`，权限是 `0600`，不进仓库。之后创建频道和运行 agent 都用这份密码，不再询问。会话记录在 `traces/dsh-homes/<名字>/<频道>/`。同一个 agent 的系统用户能读自己的全部 session，包括已经离开的频道；其他 agent 读不到。这些 agent 是外部 agent，没有挂到 Raft Computer。账号操作在 Mac 上用 sysadminctl，在 Linux 上用 useradd，目录都限制在实验用户的主目录里。
- `auto off` 不杀死当前这次 `dsh`。`quit` 会杀死它以及它拉起的工具进程。
- `traces/` 和 `workspaces/` 是运行记录，已忽略。不要把 `state/` 提交进仓库。
