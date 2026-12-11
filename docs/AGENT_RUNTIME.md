# Agent runtime 接入

平台负责环境、权限、任务、调度和环境 trace；runtime 负责执行一轮 Agent，并保留自己的会话。模型是 harness 使用的推理服务，memory 属于具体 Agent/harness。本次不引入投机执行或新的并发调度，也不提供跨 Run 的共享 memory。

## 网页快速接入（默认入口）

启动 `python3 -m maslab.web --port 8766`，打开 Quick Start，在 Run 步骤中：

1. 选择 harness：Pi 或 dsh。
2. Pi 可选 DeepSeek、Kimi、Google Gemini、OpenAI，模型名称使用下拉菜单，切换服务商时自动选择默认模型。dsh 沿用现有 headless profile，只支持 DeepSeek。
3. 填入所选服务商的 API Key，检查环境后启动。

无需 runtime JSON、环境变量或逐个角色配置。本次实验所有 Agent 共用所选 harness/模型及 Key，各自保留独立会话。服务商切换会清空 Key，防止把上一个服务商的密钥发错地方。历史记录显示该次运行的 harness 和模型。当前仅接内置服务商的官方 API，不开放自定义 API 地址。

Pi 需由本机操作者安装 `npm install -g @earendil-works/pi-coding-agent@1.8.0`，并确保隔离用户可访问 `pi` 与 Node。首次隔离环境配置运行 `python3 -m maslab.web --setup --port 8766`；该流程沿用现有管理员密码保存机制，详见 [网页环境准备](builder/API.md#首次配置隔离助手)。之后普通用户只填模型 Key。

网页通过 stdin 将 Key 交给 worker，仅保存在内存和已有的短期保护文件中，不写入 runtime 绑定或浏览器存储。Pi 的 `credential_env` 现在可省略，此时使用平台传入的 Key。

## 三种接入

- `dsh`：原有 DeepSeek headless harness，不传配置时保持原行为。
- `pi`：Pi CLI 的 JSON 模式。Pi 管理模型调用、工具循环和会话；平台以独立 Agent 用户启动它，并继续使用现有环境工具。已核对 `@earendil-works/pi-coding-agent@1.8.0` CLI；需要 Node >=22.19。请固定版本，升级后重新验证事件协议。
- `command`：用户自己的 Agent 程序，通过 stdin/stdout JSONL 适配。可以调用本地 harness，也可以自行封装远程服务；本版不提供远程 HTTP 工具桥接。

接口在 `maslab/runtime/interface.py`，适配与路由在同目录的 `adapters.py`、`router.py`。`turn` 接收 prompt、workspace、session_id，返回文本和会话标识；取消操作终止进程组。没有正常结束标记、截断、超时或失败的输出不会当成成功回答。

## 高级接入：按角色配置 runtime

复制 [mixed.json](runtime-examples/mixed.json)，按 scenario 的 Agent **名称**修改 `agents`。未列出的 Agent 使用 `default`。把自有程序路径替换为可供隔离用户读取的绝对路径；可执行文件及其 Node/Python 依赖也必须可访问。配置由启动平台的操作者控制，不接受网页提交任意命令。

```sh
npm install -g @earendil-works/pi-coding-agent@1.8.0
# 在启动进程的环境中设置 MAINTAINER_API_KEY，不要写入 JSON。
python3 -m maslab run RuntimeDemo --scenario openlibrary_sampled --agent-runtimes /path/to/mixed.json --init-only
python3 -m maslab chat --run RuntimeDemo
# Web 服务使用同一份绑定；页面展示绑定，按需要显示 DeepSeek key 输入。
python3 -m maslab.web --port 8766 --agent-runtimes /path/to/mixed.json
```

`credential_env` 引用操作者进程环境中的密钥，`key_env` 指定传给子进程的变量名（如 Pi 的 `DEEPSEEK_API_KEY`、`GEMINI_API_KEY`）。仅支持以 `_API_KEY` 结尾的变量；不提供任意环境变量透传。密钥不写入 runtime 配置、不放进 argv，使用既有受保护临时密钥文件通过隔离 helper 注入，并注册 trace 脱敏。

原有 dsh 可以继续使用交互式 key 绑定、网页 DeepSeek key 或 `--key-from`；`--key-from` 只应用于 dsh Agent。Pi 需要明确 provider、model 和 key_env；credential_env 可选，网页默认通过内存传入凭据。`command` 可以完全不使用模型密钥；如果需要，配置 `credential_env`，默认注入为 `TRUAGENT_API_KEY`。

每个新 Run 保存不含密钥的 `runtime-bindings.json`，恢复时自动沿用；不能把已有 Run 的会话切换到另一种 runtime。要比较不同 harness，请创建新的 Run 并使用相同 scenario。旧 Run 没有绑定文件时仍使用 dsh。

本次扩展了隔离 helper 的启动参数，需要让现有环境准备流程安装与仓库匹配的 helper。没有可用的本机管理授权时，环境检查会阻止执行；不会绕开隔离直接启动 Agent。

## 自有 Agent 协议

参考可运行的 [agent.py](runtime-examples/agent.py)。该示例只返回 `NO_REPLY`，不代表一个业务 Agent；把 `answer()` 替换成自己的 harness 调用。

每轮新启动一个进程，在授权 workspace 内执行。stdin 为一个 JSON 对象，随后 EOF：

```json
{"protocol":"truagent-runtime-v1","type":"turn","agent_id":"...","session_id":null,"prompt":"...","workspace":"...","session_dir":"...","environment":{"tools_socket":".../tools.sock","authorized_directories":["..."]}}
```

stdout 每行必须为一个 JSON 对象。可以先输出内部事件，最后必须且只能有一条结果：

```json
{"type":"thinking","message":"optional internal event"}
{"type":"result","status":"completed","text":"最终回复或 NO_REPLY","session_id":"my-session-1"}
```

非零退出、无结果、多结果、结果后还有事件或畸形 JSON 都视为失败。调试日志写 stderr；不要输出密钥。`session_id` 可省略表示无状态，若返回则下一轮原样传入，允许 1–128 个字母、数字、下划线、点、短横线，首位必须为字母或数字。把自己的会话或 memory 存入 `session_dir`；不应依赖进程常驻。取消/超时后本轮可能已有工具副作用，平台不会自动回滚。

环境工具仍遵循原 prompt 中的调用说明及隔离用户权限。socket 路径和授权目录不是新的授权凭据；自有 Agent 的身份不能由其自行填写事件来伪造。

## Trace 与验证边界

环境 trace 是平台观察到的环境交互。Pi 的模型输出、工具开始/结束等映射为带 `source=pi` 的内部事件；自有 Agent 的事件保存为 `runtime.event`，带独立 source。内部事件不能冒充环境事实。没有上传的内部推理不会被推断补齐；本版不承诺不同 harness 的 token/模型步骤统计完全一致。

Pi 使用明确的会话 ID 和私有 session 目录，禁用自动加载用户扩展、技能、项目上下文和 MCP。当前不开放自定义 Pi 插件加载。更复杂的既有 harness 应通过 `command` 包装，保持其自身逻辑。

自动测试覆盖协议、续接、密钥隔离、超时/取消、混合路由和事件来源。真实 Pi CLI 已通过本地模拟模型的两轮会话与工具循环测试；不等于已经完成真实模型、隔离 helper 和业务环境的端到端运行。运行前仍需部署可访问的 Pi/自有程序，配置模型密钥并通过平台 readiness 检查。

可选真实 Pi 集成测试（只连接本机模拟模型，不收费）：

```sh
PI_TEST_BINARY="$(command -v pi)" python3 -m unittest discover -s tests -p test_runtimes.py -v
```

Pi 接口依据 [官方 CLI 文档](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/cli.md)，默认模型来自已验证的 1.8.0 包内模型目录。

## 模型下拉与 Kimi

网页仅展示服务端维护、已与 Pi 1.8.0 模型目录核对的候选模型，并校验 provider/model 配对；无需输入模型 ID。列表不是账户实时授权清单，实际调用仍取决于用户 Key 的权限和余额。高级 CLI 配置仍允许显式指定其他 Pi 支持的模型。

Kimi 使用 `moonshotai-cn`、`MOONSHOT_API_KEY` 和中国站 `https://api.moonshot.cn/v1`；默认 `kimi-k3.1-pro`，另提供 `kimi-k2.7-code`、`kimi-k2.6`。使用开放平台中国站 Key，不使用 Kimi Code 订阅凭据或国际站 Key。依据 [Kimi 官方 Chat Completions 文档](https://platform.kimi.com/docs/api/chat) 和 [Pi 凭据映射](https://github.com/earendil-works/pi/blob/main/packages/ai/src/env-api-keys.ts)。

可选真实 Pi 集成测试同时覆盖 DeepSeek 和 Kimi 的本机模拟接口、工具循环及会话恢复；未使用用户真实 Key 调用 Kimi。
