"""DeepSeek harness adapter.

The adapter runs dsh. It receives the API key for this process and never
reads a credential file or calls the model HTTP API itself.
"""
from __future__ import annotations

from contextlib import nullcontext
import json
import os
import re
import signal
import shutil
import subprocess
import threading
import time
from pathlib import Path

from trulab.runtime.environment import AgentRun, kill_privileged, session_admin
from trulab.runtime.catalog import DSH_MODELS
from trulab.protocol.models import HarnessResult
from trulab.protocol.runtime_config import DEFAULT_DISABLED_PLUGINS, RuntimeConfig

DSH_BIN = (
    "/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"
)
PLUGIN_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def render_cordis_patch(disabled_plugins: tuple[str, ...] | list[str], model: str | None = None) -> str:
    """Render a Cordis profile patch disabling specified dsh plugins."""
    lines = ["# Managed by trulab: disable external web access and built-in dsh subagent tools."]
    for plugin_id in disabled_plugins:
        if not isinstance(plugin_id, str) or not PLUGIN_ID.fullmatch(plugin_id):
            raise ValueError(f"invalid dsh plugin id: {plugin_id!r}")
        lines.append(f"- id: {plugin_id}")
        lines.append("  disabled: true")
    if model:
        if model not in DSH_MODELS:
            raise ValueError("Unsupported dsh model.")
        lines.extend(["- id: agent-default-model", "  config:", "    provider: deepseek-official", f"    model: {model}"])
    return "\n".join(lines) + "\n"


def write_cordis_patch(dsh_home: Path, disabled_plugins: tuple[str, ...] | list[str], model: str | None = None) -> Path | None:
    """Write profiles/headless/cordis.patch.yml inside a non-privileged dsh_home."""
    if not disabled_plugins and not model:
        return None
    content = render_cordis_patch(disabled_plugins, model)
    profiles = dsh_home / "profiles"
    headless = profiles / "headless"
    patch = headless / "cordis.patch.yml"
    for candidate in (dsh_home, profiles, headless, patch):
        if candidate.is_symlink():
            raise HarnessError(f"dsh profile path cannot be a symlink: {candidate}")
    headless.mkdir(parents=True, exist_ok=True)
    patch.write_text(content, encoding="utf-8")
    return patch


class HarnessError(RuntimeError):
    def __init__(self, message: str, session_id: str | None = None, *, reason="failed", returncode=None, stream_complete=None) -> None:
        super().__init__(message)
        self.session_id = session_id
        self.reason = reason
        self.returncode = returncode
        self.stream_complete = stream_complete


class HarnessUnavailable(HarnessError):
    pass


class HarnessStopped(HarnessError):
    pass


class DshHarness:
    kind = 'dsh'
    supports_events = True
    def __init__(
        self,
        binary: str | None = None,
        timeout: float | None = None,
        *,
        disabled_plugins: tuple[str, ...] | None = None,
        runtime: RuntimeConfig | None = None,
        default_model: str | None = None,
    ) -> None:
        self.default_model = default_model
        self.binary = binary or (DSH_BIN if os.path.isfile(DSH_BIN) else "dsh")
        if timeout is None and runtime is not None:
            timeout = runtime.harness_timeout_seconds
        if disabled_plugins is None:
            disabled_plugins = runtime.disabled_plugins if runtime is not None else DEFAULT_DISABLED_PLUGINS
        self.timeout = timeout
        self.disabled_plugins = tuple(disabled_plugins)
        for plugin_id in self.disabled_plugins:
            if not isinstance(plugin_id, str) or not PLUGIN_ID.fullmatch(plugin_id):
                raise ValueError(f"invalid dsh plugin id: {plugin_id!r}")
        self.api_keys: dict[str, str] = {}
        self._procs: list[subprocess.Popen[str]] = []
        self._proc_lock = threading.Lock()
        self._stop = False

    def set_api_key(self, agent_id: str, api_key: str) -> None:
        self.api_keys[agent_id] = api_key

    def cancel_all(self) -> None:
        with self._proc_lock:
            self._stop = True
            running = list(self._procs)
        for proc in running:
            _kill_process_group(proc)

    def allow_runs(self) -> None:
        with self._proc_lock:
            self._stop = False

    def turn(
        self,
        agent_id: str,
        prompt: str,
        workspace: Path,
        model: str | None = None,
        dsh_home: Path | None = None,
        run: AgentRun | None = None,
        key_file: Path | None = None,
        session_id: str | None = None,
        event_sink=None,
    ) -> HarnessResult:
        _require_executable(self.binary, "DeepSeek harness (dsh)")
        model = model or self.default_model
        if model and model not in DSH_MODELS:
            raise HarnessError("Unsupported dsh model.")
        api_key = self.api_keys.get(agent_id)
        if run is None:
            workspace.mkdir(parents=True, exist_ok=True)
            command = [
                self.binary,
                "--profile",
                "headless",
                "--json",
            ]
            if session_id:
                command.extend(["--session-id", session_id])
            command.append("-")
            home = (dsh_home if dsh_home is not None else workspace / ".dsh").resolve()
            workspace = workspace.resolve()
            home.mkdir(parents=True, exist_ok=True)
            write_cordis_patch(home, self.disabled_plugins, model)
            extra_env = {"DSH_HOME": str(home)}
            full = command
            expose_key = True
        else:
            if key_file is None:
                raise HarnessError("Missing API key file for this turn")
            command = [
                self.binary,
                "--profile",
                "headless",
                "--json",
                "--permission-mode",
                "workspace-write",
            ]
            extra_dirs = list(run.add_dirs)
            tmpdir = getattr(run, "tmpdir", None)
            if tmpdir is not None and tmpdir != run.cwd and tmpdir not in extra_dirs:
                extra_dirs.append(tmpdir)
            for extra in extra_dirs:
                command.extend(["--add-dir", str(extra)])
            if session_id:
                command.extend(["--session-id", session_id])
            command.append("-")
            home = run.dsh_home
            workspace = run.cwd
            askpass = os.environ.get("SUDO_ASKPASS")
            extra_env = {"SUDO_ASKPASS": askpass} if askpass else None
            launch_kwargs = {"disabled_plugins": self.disabled_plugins} if self.disabled_plugins else {}
            if model:
                launch_kwargs["dsh_model"] = model
            full = run.launch(
                command,
                key_file,
                os.environ.get("PATH", "/usr/bin:/bin"),
                os.environ.get("LANG", ""),
                **launch_kwargs,
            )
            expose_key = False
        try:
            completed = _run(
                full,
                prompt,
                workspace,
                self.timeout,
                extra_env=extra_env,
                api_key=api_key,
                harness=self,
                expose_key=expose_key,
                event_sink=event_sink,
            )
        finally:
            if key_file is not None:
                key_file.unlink(missing_ok=True)
        found_session = extract_dsh_session_id(completed.stdout) or session_id
        for event in reversed(_json_lines(completed.stdout)):
            if event.get("type") == "final":
                reason = event.get("reason")
                if isinstance(reason, dict) and reason.get("kind") not in {None, "completed"}:
                    raise HarnessError(
                        f"dsh run did not complete: {reason['kind']}",
                        session_id=found_session,
                    )
                break
        text = extract_dsh_text(completed.stdout)
        if not text:
            raise HarnessError(
                "dsh exited without an assistant message.\n"
                f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}",
                session_id=found_session,
            )
        steps = extract_dsh_steps(completed.stdout) or _steps_from_session(home, workspace)
        return HarnessResult(text=text, raw=completed.stdout, steps=tuple(steps), session_id=found_session)


_SKIPPED_TOOLS = {"job_kill", "job_list", "job_output"}
_PURPOSE_LIMIT = 3
_PURPOSE_CHARS = 80
_RAFT_STEPS = re.compile(r"```raft-steps[^\n]*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_PURPOSE_KEYS = ("description", "objective", "task", "title")


def _steps_from_session(home: Path, workspace: Path) -> list[str]:
    candidates: list[Path] = []
    try:
        bases = [home, workspace / "traces" / "dsh-homes" / home.name]
    except OSError:
        return []
    for base in bases:
        try:
            if base.is_dir():
                candidates.extend(base.rglob("session.v4.jsonl.zstd"))
        except OSError:
            continue
    fresh = []
    for path in candidates:
        try:
            if path.stat().st_mtime >= time.time() - 600:
                fresh.append(path)
        except OSError:
            continue
    if not fresh:
        return []
    try:
        latest = max(fresh, key=lambda path: path.stat().st_mtime)
        zstd = shutil.which("zstd") or next(
            (p for p in ("/usr/bin/zstd", "/usr/local/bin/zstd", "/opt/homebrew/bin/zstd") if os.path.isfile(p)),
            "zstd",
        )
        completed = subprocess.run([zstd, "-dcq", str(latest)], capture_output=True, check=False)
    except OSError:
        return []
    if completed.returncode != 0:
        return []
    return extract_dsh_steps(completed.stdout.decode("utf-8", "replace"))


def extract_dsh_steps(stdout: str) -> list[str]:
    texts: list[str] = []
    purposes: list[str] = []
    seen: set[str] = set()
    seen_ids: set[str] = set()
    for event in _json_lines(stdout):
        kind = str(event.get("type") or "")
        data = event.get("data") if isinstance(event.get("data"), dict) else event
        if kind == "assistant/message":
            text = _assistant_text(data)
            if text:
                texts.append(text)
            continue
        if kind in {"text", "final"}:
            text = _text_field(event)
            if text:
                texts.append(text)
            continue
        if kind not in {"tool/call", "tool_call"}:
            continue
        name = str(data.get("name") or data.get("tool") or "").strip()
        if not name or name in _SKIPPED_TOOLS:
            continue
        call_id = data.get("callId")
        if isinstance(call_id, str):
            if call_id in seen_ids:
                continue
            seen_ids.add(call_id)
        arguments = data.get("arguments") if "arguments" in data else data.get("input")
        for line in _purpose_lines(_argument_purpose(arguments)):
            if line not in seen:
                seen.add(line)
                purposes.append(line)
    stated = _stated_steps("\n".join(texts))
    if stated:
        return stated
    return purposes[:_PURPOSE_LIMIT]


def _assistant_text(data: dict) -> str:
    message = data.get("message")
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    parts: list[str] = []
    if isinstance(content, list):
        for item in content:
            if not isinstance(item, dict) or item.get("type") not in {"text", "output"}:
                continue
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                parts.append(text)
    elif isinstance(content, str) and content.strip():
        parts.append(content)
    return "\n".join(parts)


def _argument_purpose(arguments: object) -> str:
    payload: dict = {}
    if isinstance(arguments, dict):
        payload = arguments
    elif isinstance(arguments, str) and arguments.strip().startswith("{"):
        try:
            parsed = json.loads(arguments)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            payload = parsed
    for key in _PURPOSE_KEYS:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _stated_steps(text: str) -> list[str]:
    matches = list(_RAFT_STEPS.finditer(text))
    if not matches:
        return []
    return _purpose_lines(matches[-1].group(1))


def _purpose_lines(text: str) -> list[str]:
    raw = text.strip()
    if not raw:
        return []
    parts = [line.strip() for line in raw.splitlines() if line.strip()]
    if len(parts) == 1:
        parts = [part.strip() for part in re.split(r"[。；;]", parts[0]) if part.strip()] or parts
    lines: list[str] = []
    for part in parts:
        line = re.sub(r"^(?:[-*]|\d+[.)、])\s*", "", part)
        line = " ".join(line.split())
        if not line or line.lower() in _SKIPPED_TOOLS:
            continue
        if len(line) > _PURPOSE_CHARS:
            line = line[: _PURPOSE_CHARS - 1] + "…"
        if line not in lines:
            lines.append(line)
        if len(lines) == _PURPOSE_LIMIT:
            break
    return lines


def extract_dsh_session_id(stdout: str) -> str | None:
    for event in _json_lines(stdout):
        if event.get("type") == "session" and isinstance(event.get("sessionId"), str):
            return event["sessionId"]
        data = event.get("data")
        if isinstance(data, dict) and data.get("type") == "session" and isinstance(data.get("id"), str):
            return data["id"]
        if event.get("type") == "final" and isinstance(event.get("sessionId"), str):
            return event["sessionId"]
    return None


def extract_dsh_text(stdout: str) -> str:
    texts: list[str] = []
    for event in _json_lines(stdout):
        kind = str(event.get("type") or event.get("event") or "")
        if kind == "assistant/message":
            data = event.get("data")
            found = _assistant_text(data) if isinstance(data, dict) else ""
            if found:
                texts.append(found)
        elif kind in {"result", "final", "assistant", "message", "item.completed"}:
            found = _text_field(event)
            if found:
                texts.append(found)
        elif "content" in event or "text" in event or "message" in event:
            found = _text_field(event)
            if found and kind not in {"session", "status", "thinking", "tool_call", "tool_result", "error"}:
                texts.append(found)
    if texts:
        return texts[-1].strip()
    plain = stdout.strip()
    if plain and not plain.startswith("{"):
        return plain
    return ""


def _text_field(event: dict) -> str:
    for key in ("text", "result", "answer", "content", "message"):
        value = event.get(key)
        if isinstance(value, str) and value.strip():
            return value
        if isinstance(value, dict):
            nested = _text_field(value)
            if nested:
                return nested
        if isinstance(value, list):
            parts = []
            for item in value:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict):
                    found = _text_field(item)
                    if found:
                        parts.append(found)
            if parts:
                return "\n".join(parts)
    return ""


def _json_lines(stdout: str) -> list[dict]:
    events: list[dict] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            events.append(payload)
    return events


def _require_executable(binary: str, label: str) -> None:
    if os.path.sep in binary:
        if not os.path.isfile(binary) or not os.access(binary, os.X_OK):
            raise HarnessUnavailable(f"{label} is not executable: {binary}")
        return
    if shutil.which(binary) is None:
        raise HarnessUnavailable(f"{label} is not on PATH: {binary}")


def _deepseek_env(api_key: str | None = None) -> dict[str, str]:
    env = _base_env(api_key)
    if api_key is None:
        raise HarnessError("This agent has not received an API key for this session")
    env["DEEPSEEK_API_KEY"] = api_key
    return env


def _base_env(api_key: str | None = None) -> dict[str, str]:
    if not api_key:
        raise HarnessError("This agent has not received an API key for this session")
    return os.environ.copy()


def _run(
    command: list[str],
    stdin: str | None,
    workspace: Path,
    timeout: float | None,
    extra_env: dict[str, str] | None = None,
    api_key: str | None = None,
    harness: DshHarness | None = None,
    expose_key: bool = True,
    event_sink=None,
    process_env=None,
) -> subprocess.CompletedProcess[str]:
    env = dict(process_env) if process_env is not None else (_deepseek_env(api_key) if expose_key else _base_env(api_key))
    if extra_env:
        env.update(extra_env)
    with harness._proc_lock if harness is not None else nullcontext():
        if harness is not None and harness._stop:
            raise HarnessStopped("harness stopped", reason="cancelled_before_start")
        try:
            proc = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=workspace,
                env=env,
                text=True,
                # Preserve the terminal sudo ticket while keeping group cancellation.
                **({"process_group": 0} if session_admin() else {"start_new_session": True}),
            )
        except OSError as exc:
            raise HarnessUnavailable(str(exc)) from exc
        if harness is not None:
            harness._procs.append(proc)
    stdout_parts, stderr_parts = [], []
    stream = {"json_errors":0, "callback_errors":0, "partial_final_line":False, "read_errors":0}
    def read_output(pipe, parts, observe=False):
        try:
            for line in pipe:
                parts.append(line)
                if observe:
                    if not line.endswith("\n"):
                        stream["partial_final_line"] = True
                    if event_sink and line.strip():
                        try:
                            raw = json.loads(line)
                        except json.JSONDecodeError:
                            stream["json_errors"] += 1
                            continue
                        if isinstance(raw, dict):
                            try:
                                event_sink(raw)
                            except Exception:
                                stream["callback_errors"] += 1
        except Exception:
            stream["read_errors"] += 1
        finally:
            pipe.close()
    readers = [threading.Thread(target=read_output, args=(proc.stdout,stdout_parts,True), daemon=True),
               threading.Thread(target=read_output, args=(proc.stderr,stderr_parts), daemon=True)]
    for reader in readers: reader.start()
    def write_input():
        try:
            if stdin is not None: proc.stdin.write(stdin)
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
    writer = threading.Thread(target=write_input, daemon=True)
    writer.start()
    timed_out = False
    try:
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_process_group(proc)
            proc.wait()
    except BaseException:
        _kill_process_group(proc)
        proc.wait()
        raise
    finally:
        for reader in readers: reader.join(timeout=2)
        writer.join(timeout=2)
        if harness is not None:
            with harness._proc_lock:
                if proc in harness._procs: harness._procs.remove(proc)
    complete = not any(reader.is_alive() for reader in readers) and not any(stream.values())
    stdout, stderr = ''.join(stdout_parts), ''.join(stderr_parts)
    if event_sink:
        try:
            event_sink({"type":"observer/stream_ended", "data": {**stream,
                "complete":complete, "exit_code":proc.returncode, "timed_out":timed_out}})
        except Exception:
            complete = False
    error = dict(session_id=extract_dsh_session_id(stdout), returncode=proc.returncode, stream_complete=complete)
    if timed_out:
        raise HarnessError(f"harness timed out after {timeout}s: {command[0]}", reason="timeout", **error)
    if harness is not None and harness._stop:
        raise HarnessStopped("harness stopped", reason="cancelled", **error)
    if proc.returncode != 0:
        raise HarnessError(f"{command[0]} exited {proc.returncode}\n{stderr}", reason="process_exit", **error)
    return subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)


def _kill_process_group(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    argv = proc.args if isinstance(proc.args, (list, tuple)) else []
    if argv and str(argv[0]).endswith("sudo"):
        try:
            kill_privileged(proc.pid)
            return
        except OSError:
            pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except OSError:
        proc.kill()
