# 05 Agent Runtime 接入

Agent Runtime 是平台唯一允许“可替换”的部件。平台负责环境、权限、任务、调度与环境轨迹；Runtime 负责执行一轮 Agent，并保留自己的会话与记忆。这条分工让同一个场景可以在 `dsh`、`Pi` 与自定义 Agent 之间自由切换，甚至在同一场景内按角色混编。

## 解耦设计：Runtime 是可变执行器

场景描述的是“谁在什么环境里做什么”，不描述“用哪个模型、以何种方式推理”。因此：

- **同一场景可自由切换 Runtime**：角色、资源、任务与事件保持不变，只替换执行器。
- **同一场景可按角色混编**：不同岗位可以绑定不同 Runtime，用于比较不同模型或不同 Agent 实现在同一协作拓扑下的表现。
- **绑定在 Run 内保持稳定**：每次新建 Run 会保存一份不含密钥的 `runtime-bindings.json`，恢复运行自动沿用。跨 Runtime 的对照实验通过新建 Run 完成，确保每次都从干净的初始状态出发。

## 选择 Runtime

### Web 快速选择

启动 `python3 -m maslab.web --port 8766`，在 Quick Start 的 Run 步骤中：

1. 选择 harness：**Pi** 或 **dsh**。
2. 选择模型：Pi 支持 DeepSeek、Kimi、Google Gemini、OpenAI，模型名称由服务端维护的下拉菜单提供，切换服务商时自动选择默认模型；dsh 支持 DeepSeek 的 `deepseek-flash` 和 `deepseek-v4-pro`，所选模型只写入本次实验的 headless profile。已有环境需要更新 sandbox helper 才能接收 `--dsh-model` 参数。
3. 填入所选服务商的 API Key，检查环境后启动。

本次运行的所有 Agent 共用所选 harness、模型与 Key，各自保留独立会话。切换服务商会清空已填 Key，避免把凭据发送到错误的服务商。历史记录会保存该次运行的 harness 与模型。平台仅接入内置服务商的官方 API，自定义 API 地址不开放。

Pi 由本机操作者安装并固定版本：

```bash
npm install -g @earendil-works/pi-coding-agent@1.8.0
```

Pi 需要 Node >= 22.19，且隔离用户必须能够访问 `pi` 与 Node。使用 Python 3.11+ 时，在项目根目录开启临时授权会话。

```bash
python3 -m maslab.web --session-admin --port 8766
```

按终端提示完成 sudo 验证。程序会安装或更新沙箱工具，管理员密码不会写入文件。保持终端开启，进入 [Open Library 运行页](http://localhost:8766/quick-start.html#open-library/run)，填写模型 API Key，检查通过后点击 Start。授权过期时回到同一终端按回车续期，Ctrl+C 结束服务与授权。

旧版 `--setup` 会把管理员密码明文保存到 `state/admin-password`。临时会话不读取该文件。

### CLI 按角色绑定

需要更精细的控制时，用 `--agent-runtimes` 指向一份绑定 JSON。参考 [mixed.json](runtime-examples/mixed.json)：

```json
{
  "default": { "kind": "dsh" },
  "agents": {
    "Maintainer": {
      "kind": "pi",
      "command": ["pi"],
      "provider": "deepseek",
      "model": "deepseek-flash",
      "credential_env": "MAINTAINER_API_KEY",
      "key_env": "DEEPSEEK_API_KEY",
      "timeout": 600
    },
    "Contributor": {
      "kind": "command",
      "command": ["/usr/bin/python3", "/absolute/path/to/agent.py"],
      "timeout": 600
    }
  }
}
```

- `default` 适用于未单独列出的 Agent，`agents` 按 scenario 中的 **Agent 名称**覆盖。
- `kind` 取 `dsh`、`pi` 或 `command`。
- `credential_env` 引用启动进程环境中的密钥；`key_env` 指定传给子进程的变量名（如 Pi 的 `DEEPSEEK_API_KEY`、`GEMINI_API_KEY`）。
- `command` 必须是隔离用户可读的绝对路径；其 Node / Python 依赖也必须可访问。

```bash
# 在启动进程的环境中设置 MAINTAINER_API_KEY，不要写进 JSON
python3 -m maslab run RuntimeDemo --scenario openlibrary_sampled \
  --agent-runtimes /path/to/mixed.json --init-only
python3 -m maslab chat --run RuntimeDemo

# Web 服务使用同一份绑定，页面展示绑定并隐藏选择器
python3 -m maslab.web --port 8766 --agent-runtimes /path/to/mixed.json
```

绑定由启动平台的操作者控制，网页不能提交任意命令或环境变量。仅接受以 `_API_KEY` 结尾的凭据变量，不提供任意环境变量透传。

## 内置 Runtime

| Runtime | 执行方式 | 适用场景 |
| --- | --- | --- |
| `dsh` | DeepSeek headless harness，按轮执行并通过会话 ID 续接 | 默认路径，配置最少 |
| `pi` | Pi CLI 的 JSON 模式；Pi 自行管理模型调用、工具循环与会话 | 需要多服务商模型与完整 Agent 能力 |
| `command` | 任意可执行程序，通过 stdin/stdout JSONL 适配 | 接入自有 Agent、本地 harness 或远程封装 |

`dsh` 支持交互式 `key` 绑定、Web 端 DeepSeek Key 或 `--key-from` 复用既有 Run 的凭据。`--key-from` 仅应用于 `dsh` Agent；Pi 通过 `provider`、`model` 与 `key_env` 显式声明凭据来源。

## 自定义 Agent 接入协议

参考可运行的 [agent.py](runtime-examples/agent.py)。该示例只返回 `NO_REPLY`，不是业务 Agent；把其中的 `answer()` 替换为自己的 harness 调用即可。

### 标准输入 / 输出契约

每轮新启动一个进程，在授权工作区内执行。stdin 为一个 JSON 对象，随后 EOF：

```json
{
  "protocol": "truagent-runtime-v1",
  "type": "turn",
  "agent_id": "...",
  "session_id": null,
  "prompt": "...",
  "workspace": "...",
  "session_dir": "...",
  "environment": {
    "tools_socket": ".../tools.sock",
    "authorized_directories": ["..."]
  }
}
```

stdout 每行必须是一个 JSON 对象。可以先输出内部事件，最后必须且只能有一条结果：

```json
{"type": "thinking", "message": "optional internal event"}
{"type": "result", "status": "completed", "text": "最终回复或 NO_REPLY", "session_id": "my-session-1"}
```

非零退出、无结果、多结果、结果后仍有事件、畸形 JSON 均视为本轮失败。调试日志写 stderr，且不得输出密钥。

command 可按请求输出 `usage` 事件，也可在最终 `result` 中附带本轮 Token 用量。参见 [Token 统计口径](guide/usage.md)。

### 会话恢复

`session_id` 可省略表示无状态；若返回，下一轮会原样传入。允许 1–128 个字母、数字、下划线、点或短横线，首位必须是字母或数字。会话与 memory 应写入 `session_dir`，不要依赖进程常驻。取消或超时后，本轮可能已产生工具副作用，平台不会自动回滚。

### 鉴权凭据隔离

密钥永远不写入 Runtime 绑定、不进入 argv、不落盘到场景包。平台通过受保护的临时密钥文件，经隔离 helper 注入子进程，并在轨迹中注册脱敏。`command` 型 Agent 若不需要模型密钥，可以不配置 `credential_env`；若需要，默认注入变量名为 `TRUAGENT_API_KEY`。

### 轨迹边界

环境轨迹是**平台观察到的环境交互**，不是模型内部推理：

- Pi 的模型输出、工具开始与结束等事件映射为带 `source=pi` 的内部事件。
- 自定义 Agent 的事件保存为 `runtime.event`，携带独立 source。
- 内部事件不能冒充环境事实；未上传的内部推理不会被推断补齐。
- 不同 harness 的 token 与模型步骤统计不保证完全一致，跨 Runtime 比较时应以环境行为与任务结果为主。

## 组合与验证

同一 Run 内可以组合多种 Runtime：例如默认使用 `dsh`，让 `Maintainer` 走 `pi`，让 `Contributor` 走自有程序。平台按 Agent 名称路由，密钥按角色隔离，轨迹按 source 标注。

自动化测试覆盖协议、会话续接、密钥隔离、超时与取消、混合路由和事件来源。可选的真实 Pi 集成测试只连接本机模拟模型，不产生费用：

```bash
PI_TEST_BINARY="$(command -v pi)" python3 -m unittest discover -s tests -p test_runtimes.py -v
```

---

上一章：[04 场景构建与转换协议](04-scenario-protocol.md) · 下一章：[06 场景示例与模板](scenarios/README.md)
