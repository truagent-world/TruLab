# Agent 运行时接入

TruLab 负责环境、权限、任务调度与交互记录。Agent 运行时（Agent Runtime）执行每个回合，并管理自己的会话与记忆。Quick Start 中的 **Harness** 对应运行时选择。

可以在同一个场景中为各个 Agent 指定不同的运行时，也可以新建多个 Run 比较运行时对协作结果的影响。每个 Run 将不含密钥的绑定保存到 `runtime-bindings.json`，恢复时沿用原绑定。

## 选择运行时

### Web 快速选择

在 Quick Start 的 **Run** 步骤中选择运行时和模型。

1. 在 **Harness** 中选择 Pi 或 dsh。
2. Pi 支持 DeepSeek、Kimi、Google Gemini 和 OpenAI。dsh 支持 DeepSeek 的 `deepseek-flash` 和 `deepseek-v4-pro`，所选模型只写入本次 Run 的 headless profile。已有环境需要更新沙盒工具才能接收 `--dsh-model` 参数。
3. 填入所选服务商的 API Key，检查环境后启动。

使用页面选择时，同一 Run 的所有 Agent 共用所选运行时、模型与 API Key，各自保留独立会话。切换服务商会清空已填的 API Key。Run History 保留每次运行使用的运行时与模型。页面仅提供内置服务商的官方 API。

需要 Pi 时，在本机安装项目指定的版本。

```bash
npm install -g @earendil-works/pi-coding-agent@1.8.0
```

Pi 需要 Node >= 22.19，且隔离用户必须能够访问 `pi` 与 Node。使用 Python 3.11+ 时，在项目根目录开启临时授权会话。

```bash
python3 -m trulab.web --session-admin --port 8766
```

按终端提示完成 sudo 验证。程序会安装或更新沙盒工具，管理员密码不会写入文件。保持终端开启，进入 [Open Library 运行页](http://localhost:8766/quick-start.html#open-library/run)，填写模型 API Key，检查通过后点击 Start。授权过期时回到同一终端按回车续期，Ctrl+C 结束服务与授权。

旧版 `--setup` 会把管理员密码明文保存到 `state/admin-password`。临时会话不读取该文件。

### CLI 按角色绑定

使用 `--agent-runtimes` 指定绑定文件。将下面的示例保存为 `mixed.json`，并把 `/absolute/path/to/agent.py` 改为沙盒账号可读的[自定义程序](#自定义-agent-接入协议)路径。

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

- `default` 适用于未单独列出的 Agent，`agents` 按场景中的 **Agent 名称**覆盖。
- `kind` 取 `dsh`、`pi` 或 `command`。
- `credential_env` 引用启动进程环境中的密钥。`key_env` 指定传给子进程的变量名（如 Pi 的 `DEEPSEEK_API_KEY`、`GEMINI_API_KEY`）。
- `command` 指定的自定义程序使用绝对路径。隔离账号须能访问程序与对应的 Node 或 Python 依赖。

```bash
# 在启动进程的环境中设置 MAINTAINER_API_KEY，不要写进 JSON
trulab run RuntimeDemo --scenario openlibrary_sampled \
  --agent-runtimes /path/to/mixed.json --init-only
trulab chat --run RuntimeDemo

# Web 服务使用同一份绑定，页面展示绑定并隐藏选择器
python3 -m trulab.web --port 8766 --agent-runtimes /path/to/mixed.json
```

绑定由启动平台的操作者控制，网页不能提交任意命令或环境变量。仅接受以 `_API_KEY` 结尾的凭据变量，不提供任意环境变量透传。

## 运行时类型

| `kind` | 执行方式 | 适用场景 |
| --- | --- | --- |
| `dsh` | DeepSeek 无界面模式，按轮执行并通过会话 ID 续接 | 默认路径，配置最少 |
| `pi` | Pi CLI 的 JSON 模式。Pi 自行管理模型调用、工具循环与会话 | 需要多服务商模型与完整 Agent 能力 |
| `command` | 任意可执行程序，通过 stdin/stdout JSONL 适配 | 接入自有 Agent、本地运行时 或远程封装 |

`dsh` 支持交互式 `key` 绑定、Web 端 DeepSeek Key 或 `--key-from` 复用既有 Run 的凭据。`--key-from` 仅应用于 `dsh` Agent。Pi 通过 `provider`、`model` 与 `key_env` 显式声明凭据来源。

## 自定义 Agent 接入协议

将下面的代码保存为 `agent.py`，可以先用它验证会话续接和输出格式。示例只返回 `NO_REPLY`。接入模型时，将 `answer()` 替换为自己的调用。

```python
"""Minimal JSONL adapter example. Replace answer() with your own agent call."""
import json
import sys
from uuid import uuid4


def answer(request):
    # Call your harness here, passing request['prompt'] and preserving its memory
    # in request['session_dir']. This demonstration does not call a model.
    return 'NO_REPLY'


request = json.load(sys.stdin)
if request.get('protocol') != 'trulab-runtime-v1' or request.get('type') != 'turn':
    raise ValueError('Unsupported runtime protocol')
print(json.dumps({'type': 'result', 'status': 'completed', 'text': answer(request),
                  'session_id': request.get('session_id') or uuid4().hex}), flush=True)
```

### 标准输入 / 输出契约

每轮新启动一个进程，在授权工作区内执行。stdin 传入一个 JSON 对象，随后关闭。

```json
{
  "protocol": "trulab-runtime-v1",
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

stdout 每行必须是一个 JSON 对象。可以先输出内部事件，最后必须且只能有一条结果。

```jsonl
{"type": "thinking", "message": "optional internal event"}
{"type": "result", "status": "completed", "text": "最终回复或 NO_REPLY", "session_id": "my-session-1"}
```

非零退出、无结果、多结果、结果后仍有事件、畸形 JSON 均视为本轮失败。调试日志写 stderr，且不得输出密钥。

`command` 可按请求输出 `usage` 事件，也可在最终 `result` 中附带本轮 Token 用量。参见 [Token 统计口径](../guide/usage.md)。

### 会话恢复

省略 `session_id` 表示无状态。若返回，下一轮会原样传入。允许 1–128 个字母、数字、下划线、点或短横线，首位必须是字母或数字。会话与记忆 应写入 `session_dir`，不要依赖进程常驻。取消或超时后，本轮可能已产生工具副作用，平台不会自动回滚。

### 鉴权凭据隔离

运行时绑定、命令行参数和场景包均不保存密钥。平台通过受保护的临时密钥文件，经隔离 helper 注入子进程，并在轨迹中注册脱敏。`command` 型 Agent 若不需要模型密钥，可以不配置 `credential_env`。若需要，默认注入变量名为 `TRULAB_API_KEY`。

### 轨迹边界

环境轨迹记录**平台观察到的环境交互**。运行时上报的内部事件另行标注来源。

- Pi 的模型输出、工具开始与结束等事件映射为带 `source=pi` 的内部事件。
- 自定义 Agent 的事件保存为 `runtime.event`，通过 `source` 标明来源。
- 内部事件不能冒充环境事实；未上传的内部推理不会被推断补齐。
- 不同运行时的 Token 与模型步骤统计口径可能不同，跨运行时比较时应以环境行为与任务结果为主。

## 组合与验证

上面的示例中，`Maintainer` 使用 Pi，`Contributor` 使用自定义程序，其余 Agent 默认使用 dsh。平台按 Agent 名称路由，密钥按角色隔离，轨迹按 `source` 标注。

自动化测试覆盖协议、会话续接、密钥隔离、超时与取消、混合路由和事件来源。可选的真实 Pi 集成测试只连接本机模拟模型，不产生费用。

```bash
PI_TEST_BINARY="$(command -v pi)" python3 -m unittest discover -s tests -p test_runtimes.py -v
```

---

[返回用户手册](../README.md) · [场景声明契约速查](scenario-contract.md) · [Token 统计口径](../guide/usage.md)
