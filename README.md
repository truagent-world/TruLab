# TruAgent

TruAgent 是一个多智能体实验环境平台。你可以给多个 Agent 分配任务，让它们在同一个环境中协作，再通过对话和操作记录核对结果。

[第一次运行实验](docs/guide/GUIDELINE.md) · [查看示例](docs/guide/openlibrary.md)

> **完整用户手册**：[docs/README.md](docs/README.md) — [01 设计理念](docs/01-design-philosophy.md) · [02 整体架构](docs/02-overall-architecture.md) · [03 内核设计](docs/03-kernel-design.md) · [04 场景构建与转换协议](docs/04-scenario-protocol.md) · [05 Agent Runtime 接入](docs/05-agent-runtime.md) · [06 场景示例与模板](docs/scenarios/README.md)

## 快速开始

### 1. 一键部署与环境检查

**前置条件**

- **Python 3.9+**：内核是纯标准库实现，零第三方 Python 包依赖（含内置 `sqlite3`）。
- **实时实验另需**：本地 Raft 协作服务、Git、Agent Runtime（Pi、dsh 或自定义 Agent）和创建隔离账号所需的本地管理员权限。dsh 还需要 `zstd`。临时授权模式需要 Python 3.11+。

```bash
./setup.sh                  # 创建 .venv、校验依赖并输出就绪报告
./setup.sh --check          # 仅检查环境，不改动 .venv
python3 tools/check_env.py --strict   # 严格检查实时运行条件，未就绪时退出码为 1
```

启动本地 Raft 协作服务（在 raft-source 根目录执行）：

```bash
pnpm install
./raftdev start maslab
./raftdev ports maslab
```

### 2. Web 前端模式（TruAgent）

```bash
python3 -m maslab.web --session-admin --port 8766  # 临时授权，保持终端开启，不保存管理员密码
python3 -m maslab.web --port 8766          # 仅预览时可用，也可运行 ./setup.sh --web
python3 -m maslab.web --port 8766 --allow-custom-handler   # 运行自带 L2 WorldHandler 的自定义场景时追加
```

- **TruAgent 首页**：<http://localhost:8766/>
- **Quick Start 五步构建器**：<http://localhost:8766/quick-start.html>，固定为 `Scenario -> Agents -> World -> Tasks -> Run`

在 Web UI 中你可以：

- 选择 Open Library、Retail Operations、Scientific Research 或本地保存的场景和 Case。
- 以三原语为核心可视化配置场景，并按需展开 Groups、Database Rules、Git Branch、External Mounts、Channels、Timed Events 等高级设置。
- 下载、本地编辑并上传单一 `Custom Code`（`.py`）文件，用 L1 规则与 L2 `WorldHandler` 扩展场景。
- 将当前草稿保存为 Scenario 或 Case。
- 在 **Run** 页启动实验。打开 **Chat** 查看任务讨论，打开 **Trace** 查看消息交接和读写记录。运行结束后，可在 **Run History** 查看结果或下载文件。

接口、Custom Code 端点与安全边界详见 [frontend/builder/API.md](frontend/builder/API.md)。

### 3. CLI 命令行模式（`maslab`）

**场景与 Case 校验管理**

```bash
python3 -m maslab validate scenarios/openlibrary_sampled --resolved
python3 -m maslab world validate-handler scenarios/openlibrary_sampled
python3 -m maslab scenario list
python3 -m maslab scenario save ./my-package --name my_scenario
python3 -m maslab scenario case list my_scenario
python3 -m maslab scenario case clone my_scenario/case_one --out ./case_work
python3 -m maslab scenario case save ./case_work --as my_scenario/case_two
python3 -m maslab scenario case delete my_scenario/case_two --yes
```

**启动、恢复与批跑实验**

```bash
python3 -m maslab run TauRetailRun --scenario tau_retail_fulfillment --init-only
python3 -m maslab chat --run TauRetailRun
python3 -m maslab run OLSampledRun --scenario openlibrary_sampled \
  --non-interactive --idle-timeout 60 --duration 3600
python3 -m maslab batch plans/batch.json
python3 -m maslab delete TauRetailRun --yes
```

**观测报告与产物管理**

Run 页面和 `runs/<id>/usage.json` 按 Agent、服务商与模型、任务分别汇总 Token 用量，包括非缓存输入、缓存读取、缓存写入和输出。详见 [Token 统计口径](docs/guide/usage.md)。

```bash
python3 -m maslab trace OLSampledRun          # 合并原生轨迹与平台事件
python3 -m maslab view OLSampledRun --port 8771
python3 -m maslab report OLSampledRun         # 离线 report.md 摘要
python3 -m maslab runs list --scenario openlibrary_sampled
python3 -m maslab runs show OLSampledRun
python3 -m maslab runs delete OLSampledRun --yes
```

<details>
<summary>展开查看交互式 <code>chat</code> 控制台常用命令</summary>

| 用途 | 命令 |
| --- | --- |
| 查看组织与成员 | `channels` · `groups` · `agents` · `who` |
| 管理成员与绑定密钥 | `group <名字>` · `agent <名字> dsh` · `key <agent>` · `join/leave <agent> <group>` |
| 频道与消息讨论 | `create <频道> [group...]` · `use <频道名或ID>` · `send <文本>` · `log` |
| 任务看板与人工流转 | `tasks` · `task create "标题" "说明"` · `task schema` · `task transition <K-ID> <动作> <agent>` |
| 调度控制与退出 | `auto on` · `auto off` · `run` · `events` · `env` · `help` · `quit` |

</details>

## 常见问题

| 现象 | 处理 |
| --- | --- |
| 端口被占用 | 换端口：`python3 -m maslab.web --port 8790`，或 `./setup.sh --web 8790`。 |
| 自定义场景返回 `CUSTOM_HANDLER_DISABLED` | 以 `--allow-custom-handler` 重启 Web 服务；该开关默认关闭，避免任意场景执行自带代码。 |
| `check_env.py --strict` 退出码为 1 | 按输出补齐 Raft、Agent 运行时或沙盒授权；仅预览与校验场景时可直接忽略实时条件。 |
| 找不到运行产物 | 每次运行写入 `runs/<run_id>/`，其中 `artifacts/chat.html` 与 `artifacts/trace.html` 可离线打开。 |

## 延伸阅读

| 章节 | 内容 |
| --- | --- |
| [01 设计理念](docs/01-design-philosophy.md) | 为什么需要逼真、隔离、可复现的环境层 |
| [02 整体架构](docs/02-overall-architecture.md) | 前端、内核、场景资产与实验产物四大支柱 |
| [03 内核设计](docs/03-kernel-design.md) | 三原语、两条对称管道、受控世界与两级扩展 |
| [04 场景构建与转换协议](docs/04-scenario-protocol.md) | 从真实语义到 Core IR 的声明式转换 |
| [05 Agent Runtime 接入](docs/05-agent-runtime.md) | `dsh`、`Pi` 与自定义 Agent 的接入协议 |
| [06 场景示例与模板](docs/scenarios/README.md) | 内置场景、Case 组织与模板复用 |
| [附录：场景声明契约速查](docs/reference/scenario-contract.md) | `scenario.json` 字段、展开规则与校验命令 |
| [Web 前端接口说明](frontend/builder/API.md) | 本机后端接口、Custom Code 与安全边界 |
