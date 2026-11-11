from __future__ import annotations

"""DeepSeek harness adapter.

The adapter runs dsh. It receives the API key for this process and never
reads a credential file or calls the model HTTP API itself.
"""

import json
import os
import signal
import shutil
import subprocess
import threading
from pathlib import Path

from maslab.models import HarnessResult

DSH_BIN = (
    "/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"
)


class HarnessError(RuntimeError):
    pass


class HarnessUnavailable(HarnessError):
    pass


class HarnessStopped(HarnessError):
    pass


class DshHarness:
    def __init__(self, binary: str | None = None, timeout: float | None = None) -> None:
        self.binary = binary or (DSH_BIN if os.path.isfile(DSH_BIN) else "dsh")
        self.timeout = timeout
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

    def turn(self, agent_id: str, prompt: str, workspace: Path, model: str | None = None) -> HarnessResult:
        _require_executable(self.binary, "DeepSeek harness (dsh)")
        if model:
            raise HarnessError("dsh headless 没有模型参数，模型使用这个 harness profile 里的默认模型")
        workspace.mkdir(parents=True, exist_ok=True)
        command = [
            self.binary,
            "--profile",
            "headless",
            "--json",
            "-",
        ]
        home = workspace / ".dsh"
        home.mkdir(parents=True, exist_ok=True)
        completed = _run(
            command,
            prompt,
            workspace,
            self.timeout,
            extra_env={"DSH_HOME": str(home)},
            api_key=self.api_keys.get(agent_id),
            harness=self,
        )
        text = extract_dsh_text(completed.stdout)
        if not text:
            raise HarnessError(
                "dsh exited without an assistant message.\n"
                f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
            )
        return HarnessResult(text=text, raw=completed.stdout)


def extract_dsh_text(stdout: str) -> str:
    texts: list[str] = []
    for event in _json_lines(stdout):
        kind = str(event.get("type") or event.get("event") or "")
        if kind in {"result", "final", "assistant", "message", "item.completed"}:
            found = _text_field(event)
            if found:
                texts.append(found)
        elif "content" in event or "text" in event or "message" in event:
            found = _text_field(event)
            if found and kind not in {"session", "status"}:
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
    if not api_key:
        raise HarnessError("这个 agent 还没有这次会话输入的 API key")
    env = os.environ.copy()
    env["DEEPSEEK_API_KEY"] = api_key
    return env


def _run(
    command: list[str],
    stdin: str | None,
    workspace: Path,
    timeout: float | None,
    extra_env: dict[str, str] | None = None,
    api_key: str | None = None,
    harness: DshHarness | None = None,
) -> subprocess.CompletedProcess[str]:
    if harness is not None and harness._stop:
        raise HarnessStopped("harness stopped")
    env = _deepseek_env(api_key)
    if extra_env:
        env.update(extra_env)
    try:
        proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=workspace,
            env=env,
            text=True,
            start_new_session=True,
        )
    except OSError as exc:
        raise HarnessUnavailable(str(exc)) from exc
    if harness is not None:
        with harness._proc_lock:
            if harness._stop:
                _kill_process_group(proc)
                proc.wait()
                raise HarnessStopped("harness stopped")
            harness._procs.append(proc)
    try:
        try:
            stdout, stderr = proc.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            _kill_process_group(proc)
            proc.communicate()
            raise HarnessError(f"harness timed out after {timeout}s: {command[0]}") from exc
    finally:
        if harness is not None:
            with harness._proc_lock:
                if proc in harness._procs:
                    harness._procs.remove(proc)
    if harness is not None and harness._stop:
        raise HarnessStopped("harness stopped")
    if proc.returncode != 0:
        raise HarnessError(f"{command[0]} exited {proc.returncode}\n{stderr}")
    return subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)


def _kill_process_group(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except OSError:
        proc.kill()
