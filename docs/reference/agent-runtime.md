# Agent Runtime Integration

TruLab owns the controlled world, access isolation, task scheduling, and interaction traces. The **Agent Runtime** (labeled **Harness** in Quick Start) executes each agent turn and manages model calls, tool loops, and session memory.

You can mix different runtimes across roles within a single Scenario, or launch multiple Runs from the same Scenario to compare runtimes side by side. Each Run persists its secret-free binding map to `runtime-bindings.json` and reuses it automatically on resume.

## Supported Runtime Kinds

| `kind` | Execution Model | Credential Source | Best For |
| --- | --- | --- | --- |
| `dsh` | Headless DeepSeek harness, invoked per turn and resumed via session ID | Interactive `key`, Web DeepSeek key, or `--key-from` | Lightweight default path with minimal setup |
| `pi` | Pi CLI JSON mode; Pi owns model calls, tool loops, and sessions | Web selection or binding `provider` / `model` / `key_env` | Multi-provider models and full coding-agent capabilities |
| `command` | Any executable speaking the stdin/stdout JSONL protocol | Optional `credential_env` (injected as `TRULAB_API_KEY` by default) | Custom agent frameworks, local models, or remote wrappers |

> `--key-from` applies to `dsh` agents only.

---

## Configuring Runtime Bindings

### Web Quick Selection

In Quick Start's **Run** step, choose one runtime and model for all agents in the Run:

| Harness | Supported Built-In Providers | Injected Env Var | Notes |
| --- | --- | --- | --- |
| `Pi` | DeepSeek, Kimi (China), Google Gemini, OpenAI | `DEEPSEEK_API_KEY`, `MOONSHOT_API_KEY`, `GEMINI_API_KEY`, `OPENAI_API_KEY` | Available models follow the server's curated Pi catalog |
| `dsh` | DeepSeek (`deepseek-flash`, `deepseek-v4-pro`) | DeepSeek API key | Selected model writes only to this Run's headless profile (existing hosts must refresh the sandbox helper for `--dsh-model`) |

- All agents in a Web-configured Run share the selected runtime, model, and API key while maintaining independent sessions and memory.
- Switching providers clears the API key input; **Run History** records the runtime and model used for each Run.

#### Pi & Temporary Admin Session Setup

Install the pinned Pi version globally (requires Node `>= 22.19`, and isolated sandbox accounts must be able to access both `node` and `pi`):

```bash
npm install -g @earendil-works/pi-coding-agent@1.8.0
```

On Python 3.11+, launch the Web server in temporary admin session mode:

```bash
python3 -m trulab.web --session-admin --port 8766
```

- Complete the `sudo` prompt in the terminal; TruLab installs or refreshes the sandbox helper without saving your password to disk.
- Keep the terminal open while running Web experiments. Press **Return** in the same terminal to renew an expired grant, or `Ctrl+C` to stop both server and grant.
- Legacy `--setup` wrote the admin password in plaintext to `state/admin-password`; `--session-admin` never reads that file.

### CLI Per-Role Bindings

Pass `--agent-runtimes <file.json>` to bind distinct runtimes per agent name.

#### Example Binding File (`mixed.json`)

Replace `/absolute/path/to/agent.py` with an absolute path readable by isolated sandbox accounts (see [Custom Agent Protocol](#custom-agent-protocol)):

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

#### Binding Schema

| Field | Scope | Description |
| --- | --- | --- |
| `default` | Top-level | Default binding for any agent not explicitly listed under `agents` |
| `agents.<AgentName>` | Top-level | Per-agent override keyed by the scenario's declared **Agent name** |
| `kind` | Binding | Required: `dsh`, `pi`, or `command` |
| `command` | Binding | Executable + argv list; `command` runtimes require an absolute path accessible to sandbox accounts |
| `provider` / `model` | Binding | Provider ID and model ID (required for `pi`) |
| `credential_env` | Binding | Host environment variable holding the API key (**must end in `_API_KEY`**; never put secrets in JSON) |
| `key_env` | Binding | Target environment variable name injected into the subprocess (e.g., `DEEPSEEK_API_KEY`, `GEMINI_API_KEY`) |
| `timeout` | Binding | Per-turn timeout in seconds |

#### Launch & Security Boundary

```bash
# 1. Provide secrets via the host process environment, never inside JSON
export MAINTAINER_API_KEY="..."

# 2. Run from the CLI using the binding file
trulab run RuntimeDemo --scenario openlibrary_sampled \
  --agent-runtimes /path/to/mixed.json --init-only
trulab chat --run RuntimeDemo

# 3. Reuse the same bindings in Web mode (UI displays bindings read-only and hides pickers)
python3 -m trulab.web --port 8766 --agent-runtimes /path/to/mixed.json
```

Bindings are strictly operator-owned. The browser cannot submit arbitrary commands or environment variables, and TruLab does not pass through arbitrary env vars.

---

## Custom Agent Protocol

Protocol identifier: `trulab-runtime-v1`. Save this minimal adapter (`agent.py`) to verify framing, session continuation, and output parsing, then replace `answer()` with your own agent call:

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
print(json.dumps({
    'type': 'result',
    'status': 'completed',
    'text': answer(request),
    'session_id': request.get('session_id') or uuid4().hex,
}), flush=True)
```

### Standard Input / Output Contract

Each turn spawns a fresh subprocess inside the agent's authorized workspace.

#### stdin (single JSON object, followed by EOF)

```json
{
  "protocol": "trulab-runtime-v1",
  "type": "turn",
  "agent_id": "Contributor",
  "session_id": null,
  "prompt": "...",
  "workspace": "/path/to/sandbox",
  "session_dir": "/path/to/session_dir",
  "environment": {
    "tools_socket": ".../tools.sock",
    "authorized_directories": ["..."]
  }
}
```

| Field | Meaning |
| --- | --- |
| `protocol` / `type` | Fixed `"trulab-runtime-v1"` and `"turn"` |
| `agent_id` | Name of the acting agent |
| `session_id` | Session ID returned by the previous turn, or `null` on first/stateless turn |
| `prompt` | Complete assembled prompt for this turn |
| `workspace` | Agent's sandbox working directory |
| `session_dir` | Persistent directory for storing conversation history and local memory |
| `environment.tools_socket` | Unix domain socket path for `WorldGateway` and collaboration tools |
| `environment.authorized_directories` | List of directories authorized for this turn |

#### stdout (line-delimited JSONL)

Every line must be a valid JSON object. Emit zero or more internal events (including optional `usage` events), ending with **exactly one `result` object**:

```jsonl
{"type": "thinking", "message": "optional internal event"}
{"type": "usage", "provider": "example", "model": "my-model", "usage": {"input": 120, "cacheRead": 30, "cacheWrite": 0, "output": 20}}
{"type": "result", "status": "completed", "text": "Final reply or NO_REPLY", "session_id": "my-session-1"}
```

- **Failure conditions**: Non-zero exit code, missing `result`, multiple `result` lines, trailing events after `result`, or malformed JSON all mark the turn as failed.
- **Diagnostics**: Write debug logs to `stderr` only and never print credentials.
- **Token reporting**: See [Custom Runtime (`command`) Reporting Contract](usage.md#custom-runtime-command-reporting-contract).

### Session Continuation & Timeouts

- Omitting `session_id` runs statelessly; returning one echoes it back on the next turn.
- `session_id` format: 1–128 characters (`[A-Za-z0-9][A-Za-z0-9_.-]{0,127}`).
- Persist session memory inside `session_dir` rather than relying on a resident process.
- On cancellation or timeout, world tool side effects already committed during the turn are **not** rolled back automatically.

### Credential Isolation

Secrets are never written to binding files, CLI arguments, or scenario packages. TruLab delivers keys to subprocesses through a protected temporary key file via the isolated helper and registers them for trace redaction. `command` runtimes without model keys may omit `credential_env`; when configured, keys inject as `TRULAB_API_KEY` unless overridden by `key_env`.

### Trace Boundaries & Cross-Runtime Comparability

Environment traces record **observed platform interactions**; runtime-emitted internal events are tagged separately by source:

- `pi` model outputs and tool lifecycles map to internal events tagged `source=pi`.
- `command` events are stored as `runtime.event` tagged with their `source`.
- Internal events never masquerade as environment facts, and unreported internal reasoning is never fabricated.
- Because token and step accounting can differ across runtimes, compare cross-runtime experiments primarily by world state and task acceptance outcomes.

---

## Mixed Binding Verification

In `mixed.json` above, `Maintainer` runs on Pi, `Contributor` runs a custom `command` adapter, and all remaining roles default to `dsh`. TruLab routes per agent name, isolates credentials per role, and tags trace events by `source`.

Automated tests cover framing, session resume, credential isolation, timeouts/cancellation, mixed routing, and event provenance. Supplying a local `pi` binary runs integration tests against a local mock model at zero API cost:

```bash
PI_TEST_BINARY="$(command -v pi)" python3 -m unittest discover -s tests -p test_runtimes.py -v
```

---

[Back to Reference Index](README.md) · [Scenario Contract Reference](scenario-contract.md) · [Token Usage Specification](usage.md)
