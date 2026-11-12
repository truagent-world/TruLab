# mas-context-lab

在 Mac 上用原生 Raft server 做多 agent 实验。实验程序是唯一的 Raft 客户端：它读写频道，保管登记和环境权限，再把裁剪后的上下文交给每个 agent 自己的 DeepSeek Harness（`dsh`）。模型不在 Raft 里，`dsh` 也不拿 Raft 的凭证。

## 抽象

agent 是智能个体，group 是工作组或部门，频道是这个工作组里的一个工作场景。场景里那些带语义、可以操作的对象是环境资源，放在频道自己的目录里。group 只管人和频道，不再单独管理资源。thread 是频道里的一项具体任务，留给后面再做。

| 抽象 | 管什么 | 记在哪里 |
| --- | --- | --- |
| agent | 唯一名字。角色和自我介绍写在名册上，所有 agent 都看得到。自我介绍默认空着 | 登记 |
| group | 一组 agent，以及这些 agent 能进入的频道。一个 agent 可以同时属于多个 group。`default` 是初始 group | 登记 |
| 频道 | 一段共享对话，加上这个场景的环境资源。工作频道属于一个或多个 group | 消息在 Raft，所属 group 在登记，资源在本机目录 |
| 经历 | 一个 agent 的记忆与经历。目前仍按「agent + 频道」各存一份 | 该 agent 自己的目录 |

### 实现

实验程序把这几样东西接在一起。它自己访问 Raft。`dsh` 只拿到这一轮的消息和目录，发出的正文再由实验程序写回频道。

```mermaid
flowchart LR
  chat[maslab chat]
  raft[本机 Raft<br/>频道、成员、消息]
  reg[registry.json<br/>名字、角色、自我介绍、group、频道归属、经历索引]
  admin[env_admin<br/>每个 agent 一个系统用户<br/>每个频道一个用户组]
  dirs[traces/env/channels<br/>每个频道一份环境资源]
  home[traces/dsh-homes<br/>按 agent 分开]
  dsh[dsh<br/>以该 agent 的用户运行]

  chat <-->|HTTP| raft
  chat --> reg
  chat -->|sudo| admin
  admin --> dirs
  admin --> home
  chat -->|名册、可写目录、新消息| dsh
  dsh -->|沿用该频道已有的经历| home
  dsh -->|读写授权内的目录| dirs
  dsh -->|raft-send| chat
```

### 关系

- 新建的 agent 先在 `default`。这时还不算活跃，不能进入任何频道。`active` 是 `default` 的补集，所有有工作 group 的 agent 都在里面。加入任何一个工作 group 后，马上退出 `default`，进入 `active`、它的公共频道 `#public`，以及那个工作 group 的组内公共频道。`default` 没有频道。`active` 和 `#public` 都不能当作工作 group。
- `#public` 属于 `active`，里面的环境资源是公共资源，只给 `active` 里的 agent 读写。每个工作 group 创建时带一个同名的组内公共频道，里面的环境资源归这个 group 的成员共用。`active` 以后还可以再挂别的频道，例如两个没有共同工作 group 的 agent 单独说话；这版先只做 `#public`。
- 工作频道用 `create <频道> <group> [group...]` 建立，可以同时属于多个 group。进入之前必须已经属于其中至少一个。只属于 group A 的频道要先加入 A；同时属于 A 和 B 的频道，加入 A 或 B 任意一个即可。加入 group 会进入它的组内公共频道，不会自动进入其他工作频道。
- 退出工作 group 后，如果不再属于某个频道所挂的任何一个 group，就离开该频道，包括这个 group 的组内公共频道。交叉频道里，留下 A 或 B 中的任意一个就还能留在里面，`active` 和 `#public` 也留着。最后一个工作 group 也退出后，agent 回到 `default`，并离开 `active` 和 `#public`。离开后，这段经历还在，状态标成已离开。
- 一轮里，agent 能写的是当前频道、`#public`，以及自己每个 group 的组内公共频道。频道目录只给当前还在这个频道里的人。
- 经历按「agent + 频道」分开，目前每一份仍由一个 `dsh` session 保存。同一个 agent 能读自己各个频道的经历。别的 agent 读不到，要了解就在频道里问。
- 角色、自我介绍、group、频道归属、目录授权和经历索引不写进频道消息。发给 `dsh` 的是短名册，加上这一轮能用的目录。

```mermaid
flowchart TB
  agent[agent<br/>名字、角色、自我介绍]

  subgraph defaultBox ["default · 未活跃"]
    noChannel[没有频道]
  end

  subgraph activeBox ["active · 包含所有工作 group 的 agent"]
    public["#public<br/>公共环境资源"]

    subgraph groupA ["工作 group A"]
      homeA[组内公共频道<br/>A 共用的环境资源]
      sceneA[只属于 A 的工作频道]
    end

    subgraph groupB ["工作 group B"]
      homeB[组内公共频道<br/>B 共用的环境资源]
      sceneB[只属于 B 的工作频道]
    end

    subgraph both ["A 和 B 共同拥有"]
      cross[交叉工作频道<br/>进入 A 或 B 任一即可]
    end
  end

  experience[经历<br/>按所在频道各存一份]

  agent -->|起初只在| defaultBox
  agent -->|加入 A 后离开 default| groupA
  agent -->|加入 B 后离开 default| groupB
  sceneA --- cross
  sceneB --- cross
  sceneA -->|新消息叫醒| experience
  experience -->|raft-send 写回该频道| sceneA
  agent -->|只有本人能读| experience
```

一次自动回复的规则：

1. 自动回复默认打开。别人的新消息会直接进入每个相关 agent 的引导思考。这些 agent 同时开始。
2. 同一个频道里，每个 agent 沿用自己的一段经历。不同频道的经历互相独立，只有这个 agent 自己能读。思考开始时看到的是当时的新消息。自己刚发出的消息不会把自己再叫醒。人的新消息，以及明确 @到这个 agent 的消息，会在当前这轮还在跑时被记下来，并进入同一段经历的下一步。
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
| `environment.py` | 每个频道一份可读写目录 |
| `registry.py` | agent、group、频道归属、角色、自我介绍和本人经历索引 |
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
group clinic #创建 group，并带上组内公共频道 #clinic
agent mike dsh #填 clinic 后进入 active、#public 和 #clinic；留空则停在 default
create ward clinic #工作频道属于 clinic
allow mike
use ward
doc 病例 #写进当前频道的环境
use public
doc 规章 #写进全局公共频道
quit
```

`agent mike dsh` 会依次要求输入 DeepSeek API key、要加入的 group、角色和自我介绍。API key 不回显。group、角色和自我介绍都可以留空；group 留空就停在 `default`。

常用命令：

| 命令 | 作用 |
| --- | --- |
| `create <频道> <group> [group...]` / `use` | 创建或进入工作频道。创建时写明所属 group，可以有多个 |
| `archive` / `unarchive` | 归档或恢复工作频道。`#public` 和组内公共频道不能归档 |
| `group <名字>` / `groups` | 创建或列出工作 group。创建时带一个同名频道。`default` 是未活跃，`active` 自动包含所有活跃 agent |
| `agent <名字> dsh` | 创建 agent，并填写 API key、group、角色和自我介绍。自我介绍可留空。留在 `default` 时不能进入频道；填了工作 group 才进入 `active`、`#public` 和该组的公共频道 |
| `role` / `intro` / `join` / `leave` | 设置角色或自我介绍，加入或退出工作 group。加入会退出 `default`，进入 `active`、`#public` 和组内公共频道。退出最后一个工作 group 后回到 `default` |
| `remove <名字>` | 归档 agent，并解除 key |
| `allow` / `deny` / `who` | 加入、移出、查看当前工作频道的成员、角色、自我介绍和 group。加入前必须属于该频道的至少一个 group |
| `send <文本>` | 以用户身份发消息 |
| `run` | 立刻检查一遍频道中的消息，各个Agent自行决策是否需要回复（适用于在频道中注入好上下文之后开始实验） |
| `auto on` / `auto off` | 自动回复默认打开。`auto off` 只停止自动开始下一轮 |
| `log` | 打印当前频道 |
| `doc <名字>` | 在当前频道放一份 Markdown |
| `resource <名字> <数量>` | 在当前频道的 `resources.sqlite` 增加一项 |
| `env` | 查看 `#public`、各组公共频道和当前频道。还没有管理员密码时会要求输入 |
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
- 环境资源只放在频道目录 `traces/env/channels/<频道>`。文档是 Markdown，资源在该目录的 `resources.sqlite`。`#public` 属于 `active`，只给活跃 agent。组内公共频道只给该工作 group 的成员。工作频道只给当前还在这个频道里的 agent。只在 `default` 的 agent 不能进入任何频道。agent 可以同时属于多个工作 group。每个 agent 有角色和自我介绍，名册对所有 agent 可见，自我介绍默认空着。经历按 agent 和频道分开，只给这个 agent 自己读；离开频道后记录还在。
- 每个 agent 有自己的系统用户。每个频道用一个用户组授权，所以同一个工作频道里来自不同 group 的 agent，只能进入自己 group 的组内公共频道，不能进入对方 group 的。第一次安装管理程序时，在终端输入这台 Mac 的管理员密码。密码写在本机 `state/admin-password`，权限是 `0600`，不进仓库。之后创建频道和运行 agent 都用这份密码，不再询问。经历记录在 `traces/dsh-homes/<名字>/<频道>/`。同一个 agent 的系统用户能读自己的全部经历，包括已经离开的频道；其他 agent 读不到。这些 agent 是外部 agent，没有挂到 Raft Computer。账号操作在 Mac 上用 sysadminctl，在 Linux 上用 useradd，目录都限制在实验用户的主目录里。
- `auto off` 不杀死当前这次 `dsh`。`quit` 会杀死它以及它拉起的工具进程。
- `traces/` 和 `workspaces/` 是运行记录，已忽略。不要把 `state/` 提交进仓库。
