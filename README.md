# mas-context-lab

在 Mac 上用原生 Raft server 做多 agent 共享上下文频道实验。Raft 保存频道、成员和消息。每个 agent 用本地的 DeepSeek Harness（`dsh`）工作。

## 项目

实验程序只做三件事：向 Raft 读写频道，把裁剪后的上下文交给 `dsh`，再把 `dsh` 明确发出的正文写回频道。模型不在 Raft 里，`dsh` 也不拿 Raft 的凭证。

```mermaid
flowchart LR
  user[终端会话 maslab chat]
  raft[本机 Raft server]
  dsh[本机 dsh]

  
  user -->|创建频道、成员、消息| raft
  user -->|每秒读取新消息| raft
  user -->|最近 频道消息| dsh
  dsh -->|raft-send 正文| user
  user -->|写入频道| raft
  
```

一次自动回复的规则：

1. `auto on` 之后，每秒看一次所有未归档频道。
2. 某条新消息不是这个 agent 自己发的，就让它跑一轮。
3. `dsh` 只有在被 @、被点名，或确实欠一条回复时，才把正文放进 `raft-send`。否则输出 `NO_REPLY`。
4. 控制器只把 `raft-send` 里的正文写入频道。没有新消息，其他 agent 就不会再被叫醒。

`quit` 会停掉正在跑的 `dsh`。`auto off` 不打断当前这一轮，只是不再自动开始下一轮。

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
create room #创建频道
agent mike dsh #创建Agent
allow mike #授权Agent进入频道
auto on #打开自动回复
send @mike 用一句话回复收到。#发送消息
log #查看历史消息
auto off
quit
```

`agent mike dsh` 会要求输入 DeepSeek API key，输入时不回显。

常用命令：

| 命令 | 作用 |
| --- | --- |
| `create` / `use` | 创建或进入频道 |
| `archive` / `unarchive` | 归档或恢复频道。归档后不能再写 |
| `agent <名字> dsh` | 创建外部 agent，或给没有 key 的已有 agent 绑定 key |
| `remove <名字>` | 归档 agent，并解除 key |
| `allow` / `deny` / `who` | 加入、移出、查看当前频道的成员 |
| `send <文本>` | 以用户身份发消息 |
| `run` | 立刻检查一遍频道中的消息，各个Agent自行决策是否需要回复（适用于在频道中注入好上下文之后开始实验） |
| `auto on` / `auto off` | 打开或关闭自动续接 |
| `log` | 打印当前频道 |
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
- `dsh` 使用它自己的默认工具策略，工具跑在这台 Mac 上。这些 agent 是外部 agent，没有挂到 Raft Computer，不能使用那台电脑里的工具。
- `auto off` 不杀死当前这次 `dsh`。`quit` 会杀死它以及它拉起的工具进程。
- `traces/` 和 `workspaces/` 是运行记录，已忽略。不要把 `state/` 提交进仓库。
