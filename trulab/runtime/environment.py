from __future__ import annotations

"""Private Agent sandboxes, readonly workspace projections, and permission helper access."""

import getpass
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


HELPER = Path("/usr/local/libexec/trulab/env_admin.py")
TOOLS_HELPER = Path("/usr/local/libexec/trulab/tools.py")
SUDOERS = Path("/etc/sudoers.d/trulab")
HELPER_SOURCE = Path(__file__).with_name("env_admin.py")
TOOLS_SOURCE = Path(__file__).with_name("tools.py")
PROTOCOL_SOURCE = Path(__file__).resolve().parents[1] / "protocol/tool_protocol.py"
PROTOCOL_HELPER = TOOLS_HELPER.with_name("tool_protocol.py")


class EnvError(RuntimeError):
    pass


def session_admin() -> bool:
    return os.environ.get("TRULAB_SESSION_ADMIN") == "1"


def admin_ready(state_dir: Path) -> bool:
    if not session_admin():
        return (state_dir / "admin-password").is_file()
    # A browser health check must never prompt or extend the terminal grant.
    try:
        return subprocess.run(
            ["/usr/bin/sudo", "-n", "-N", "-v"], stdin=subprocess.DEVNULL,
            capture_output=True, timeout=2,
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def authorize_session() -> None:
    """Only sudo, running on the operator's terminal, handles authentication."""
    if SUDOERS.exists():
        raise EnvError("Review the legacy trulab sudoers rule before using session mode.")
    subprocess.run(["/usr/bin/sudo", "-v"], check=True)
    if not _helper_current():
        install = ["/usr/bin/sudo", "-n", "/usr/bin/install", "-o", "root", "-g", "0"]
        subprocess.run([*install, "-d", "-m", "755", str(HELPER.parent)], check=True)
        for src, dst, mode in ((PROTOCOL_SOURCE, PROTOCOL_HELPER, "644"),
                               (TOOLS_SOURCE, TOOLS_HELPER, "755"),
                               (HELPER_SOURCE, HELPER, "755")):
            subprocess.run([*install, "-m", mode, str(src), str(dst)], check=True)
    if not _helper_current():
        raise EnvError("The installed sandbox files do not match the project.")


def _helper_command() -> list[str]:
    flags = ["-n"] if session_admin() else ["-A", "-k", "-p", ""]
    return ["/usr/bin/sudo", *flags, "/usr/bin/python3", str(HELPER)]


@dataclass(frozen=True)
class AgentRun:
    user: str
    cwd: Path
    home: Path
    tmpdir: Path
    dsh_home: Path
    add_dirs: tuple[Path, ...]
    lab_uid: int
    data_root: Path
    env_root: Path

    def launch(
        self,
        command: list[str],
        key_file: Path | None,
        path: str,
        lang: str,
        *,
        disabled_plugins: tuple[str, ...] = (),
        dsh_model: str | None = None,
        runtime_kind: str = 'dsh',
        key_env: str = 'DEEPSEEK_API_KEY',
    ) -> list[str]:
        plugin_flags: list[str] = []
        for plugin_id in disabled_plugins:
            plugin_flags.extend(["--disable-plugin", plugin_id])
        return [
            *_helper_command(),
            "run",
            "--user",
            self.user,
            "--cwd",
            str(self.cwd),
            "--home",
            str(self.home),
            "--tmpdir",
            str(self.tmpdir),
            "--dsh-home",
            str(self.dsh_home),
            *(["--key-file", str(key_file)] if key_file else []),
            "--runtime-kind", runtime_kind,
            "--key-env", key_env,
            "--lab-uid",
            str(self.lab_uid),
            "--path",
            path,
            "--lang",
            lang,
            "--data-root",
            str(self.data_root),
            "--env-root",
            str(self.env_root),
            *plugin_flags,
            *(["--dsh-model", dsh_model] if dsh_model else []),
            "--",
            *command,
        ]


class RunEnvironment:
    """Run directories, per-agent sandboxes, and readonly workspace projections."""

    def __init__(self, data_root: Path, state_dir: Path) -> None:
        self.data_root = data_root.expanduser().resolve()
        self.env_root = self.data_root
        self.state_path = state_dir.expanduser().resolve() / ("env-accounts-%s.json" % segment_name(data_root.name))
        self.key_dir = state_dir.expanduser().resolve() / "run-keys"
        self.password_path = state_dir.expanduser().resolve() / "admin-password"
        self.askpass_path = state_dir.expanduser().resolve() / "askpass"
        self.read_secret: Callable[[str], str] | None = None
        self._helper_ready = False
        self._admin_ready = False
        self._admin_failed = False
        self._blocked = False
        self._lock = threading.RLock()

    def stage_web_sandbox(self) -> None:
        """Keep live agent paths independent of private macOS home directories."""
        root = Path(tempfile.mkdtemp(prefix=f".trulab-{os.getuid()}-", dir="/Users/Shared"))
        root.chmod(0o711)
        self.data_root = self.env_root = root

    def archive_web_sandbox(self, directory: Path) -> None:
        # Stop traversal before returning the private trees to the run archive.
        root = self.data_root
        root.chmod(0o700)
        for name in ("sandboxes", "workspaces_ro", "workspaces_shared"):
            source = root / name
            if source.exists():
                source.rename(directory / name)
        root.rmdir()
        self.data_root = self.env_root = directory.resolve()

    def sandbox_root(self, agent_id: str) -> Path:
        return self.data_root / "sandboxes" / segment_name(agent_id)

    def readonly_workspace_path(self, ws_id: str) -> Path:
        return self.data_root / "workspaces_ro" / segment_name(ws_id)

    def shared_workspace_path(self, ws_id: str) -> Path:
        return self.data_root / "workspaces_shared" / segment_name(ws_id)

    def destroy(self) -> None:
        self._sudo(
            "delete-run",
            "--env-root", str(self.env_root),
            "--state", str(self.state_path),
            "--lab-user", _user_name(),
        )

    def ensure_agent(self, agent_id: str) -> Path:
        self._sudo(
            "ensure-agent",
            "--env-root", str(self.env_root),
            "--data-root", str(self.data_root),
            "--state", str(self.state_path),
            "--lab-user", _user_name(),
            "--agent-name", segment_name(agent_id),
        )
        return self.sandbox_root(agent_id)

    def stage_workspace_ro(self, ws_id: str, src_dir: Path | None, agent_ids: list[str]) -> Path:
        command = [
            "stage-workspace-ro",
            "--env-root", str(self.env_root),
            "--state", str(self.state_path),
            "--lab-user", _user_name(),
            "--ws-id", segment_name(ws_id),
        ]
        if src_dir is not None:
            command.extend(["--src", str(src_dir)])
        for agent_id in agent_ids:
            command.extend(["--agent", segment_name(agent_id)])
        self._sudo(*command)
        return self.readonly_workspace_path(ws_id)

    def stage_workspace_shared(self, ws_id: str, src_dir: Path | None, agent_ids: list[str]) -> Path:
        command = [
            "stage-workspace-shared",
            "--env-root", str(self.env_root),
            "--state", str(self.state_path),
            "--lab-user", _user_name(),
            "--ws-id", segment_name(ws_id),
        ]
        if src_dir is not None:
            command.extend(["--src", str(src_dir)])
        for agent_id in agent_ids:
            command.extend(["--agent", segment_name(agent_id)])
        self._sudo(*command)
        return self.shared_workspace_path(ws_id)

    def stage_workspace_copy(self, ws_id: str, src_dir: Path | None, agent_id: str) -> Path:
        command = [
            "stage-workspace-copy",
            "--env-root", str(self.env_root),
            "--state", str(self.state_path),
            "--lab-user", _user_name(),
            "--ws-id", segment_name(ws_id),
            "--agent-name", segment_name(agent_id),
        ]
        if src_dir is not None:
            command.extend(["--src", str(src_dir)])
        self._sudo(*command)
        return self.sandbox_root(agent_id) / "workspaces" / segment_name(ws_id)

    def tools_cli_path(self) -> Path:
        """Prefer the root-installed read-only tools helper outside the repo tree."""
        return TOOLS_HELPER if TOOLS_HELPER.is_file() else TOOLS_SOURCE

    def check_hidden_roots(
        self,
        agents: dict[str, str],
        hidden_roots: list[Path] | tuple[Path, ...],
    ) -> None:
        """Fail when any agent can read a controller-private file or directory."""
        for name, agent_id in agents.items():
            account = self._agent_account(agent_id)
            user = str(account["user"])
            for hidden in hidden_roots:
                paths, root = _hidden_probe_paths(hidden)
                if not paths:
                    continue
                self._probe_batch(
                    user,
                    root,
                    paths,
                    "%s can directly read sensitive path %s; tighten permissions and retry" % (name, hidden),
                )

    def _probe_batch(self, user: str, root: Path, paths: list[str], error_message: str) -> None:
        for start in range(0, len(paths), 64):
            result = self._sudo_output(
                "probe",
                "--user",
                user,
                "--data-root",
                str(root),
                "--lab-uid",
                str(os.getuid()),
                "--",
                *paths[start:start + 64],
            )
            if any(line.startswith("1 ") for line in result.splitlines()):
                raise EnvError(error_message)

    def write_key(self, api_key: str) -> Path:
        self.key_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.key_dir, 0o700)
        handle, raw = tempfile.mkstemp(prefix="key-", dir=self.key_dir)
        path = Path(raw)
        try:
            os.write(handle, api_key.encode("utf-8"))
        finally:
            os.close(handle)
        os.chmod(path, 0o600)
        return path

    def ensure_admin(self) -> None:
        with self._lock:
            self._ensure_admin(force=True)

    def _load_state(self) -> dict:
        if not self.state_path.is_file():
            raise EnvError("Environment user is not set up yet. Run env to retry.")
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise EnvError("Environment account record is unreadable") from exc
        if not isinstance(data, dict):
            raise EnvError("Environment account record is unreadable")
        return data

    def _agent_account(self, name: str) -> dict:
        key = segment_name(name)
        agents = self._load_state().get("agents")
        account = agents.get(key) if isinstance(agents, dict) else None
        if not isinstance(account, dict) or not account.get("user"):
            raise EnvError("System user for agent %s is not set up yet" % name)
        return account

    def _ensure_admin(self, force: bool) -> None:
        if self._admin_ready:
            return
        if session_admin():
            if not _helper_current() or SUDOERS.exists() or not admin_ready(self.password_path.parent):
                raise EnvError("Renew sandbox access in the Quick Start terminal.")
            self._admin_ready = self._helper_ready = True
            return
        saved = _load_password(self.password_path)
        if saved and not _password_accepted(saved):
            _clear_password(self.password_path)
            saved = ""
        if saved and _helper_current() and not SUDOERS.exists():
            self._publish_askpass()
            self._admin_ready = True
            self._helper_ready = True
            return
        if not force and self._admin_failed:
            raise EnvError("Admin password is not set. Reopen the session and enter it.")
        password = saved or self._prompt_password()
        self._save_password(password)
        self._publish_askpass()
        _install_helper(password)
        if not _helper_current() or SUDOERS.exists():
            raise EnvError("Admin helper did not install successfully")
        self._admin_ready = True
        self._helper_ready = True
        self._admin_failed = False

    def _prompt_password(self) -> str:
        prompt = "Enter the local admin password (only needed the first time to install the helper; hidden): "
        reader = self.read_secret or getpass.getpass
        for _ in range(3):
            typed = reader(prompt)
            typed = typed.strip("\n") if typed else ""
            if typed and _password_accepted(typed):
                return typed
            prompt = "Incorrect password. Enter the local admin password again (hidden): "
        self._admin_failed = True
        raise EnvError("Incorrect admin password")

    def _save_password(self, password: str) -> None:
        self.password_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.password_path.with_suffix(".tmp")
        fd = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, (password + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        os.chmod(temporary, 0o600)
        temporary.replace(self.password_path)
        os.chmod(self.password_path, 0o600)

    def _publish_askpass(self) -> None:
        script = "#!/bin/sh\n/bin/cat %s\n" % shlex.quote(str(self.password_path))
        self.askpass_path.write_text(script, encoding="utf-8")
        os.chmod(self.askpass_path, 0o700)
        os.environ["SUDO_ASKPASS"] = str(self.askpass_path)

    def _sudo(self, *args: str) -> None:
        self._sudo_output(*args)

    def _sudo_output(self, *args: str) -> str:
        self._ensure_admin(force=False)
        completed = _run_helper(args, self.askpass_path)
        if completed.returncode != 0:
            detail = _safe_detail(completed.stderr or completed.stdout)
            raise EnvError(detail or "Environment permission setup failed")
        return completed.stdout

    def stop_agent(self, agent_id: str) -> None:
        account = self._agent_account(agent_id)
        self._sudo("stop-user", "--user", str(account["user"]))

    def uid_to_agent_map(self) -> dict[int, str]:
        """Map recorded agent UIDs to agent ids, or ``{}`` when none are isolated."""
        try:
            data = self._load_state()
        except EnvError:
            return {}
        agents = data.get("agents")
        if not isinstance(agents, dict):
            return {}
        mapping: dict[int, str] = {}
        for key, account in agents.items():
            if not isinstance(account, dict):
                continue
            uid = account.get("uid")
            if isinstance(uid, int):
                mapping[uid] = str(account.get("name") or key)
        return mapping

    def agent_run(
        self,
        agent_id: str,
        channel_id: str,
        *,
        readonly_workspace_dirs: tuple[Path, ...] | list[Path] = (),
        shared_workspace_dirs: tuple[Path, ...] | list[Path] = (),
    ) -> AgentRun:
        account = self._agent_account(agent_id)
        home = self.sandbox_root(agent_id)
        return AgentRun(
            user=str(account["user"]),
            cwd=home,
            home=home,
            tmpdir=home / "tmp",
            dsh_home=home / "sessions" / segment_name(channel_id),
            add_dirs=tuple(dict.fromkeys([*readonly_workspace_dirs, *shared_workspace_dirs])),
            lab_uid=os.getuid(),
            data_root=self.data_root,
            env_root=self.env_root,
        )


def segment_name(name: str) -> str:
    if not name or name in {".", ".."} or "/" in name or "\0" in name or name.startswith("."):
        raise EnvError("Name cannot contain a slash or start with a dot")
    return name


def _hidden_probe_paths(hidden: Path) -> tuple[list[str], Path]:
    if hidden.is_symlink():
        raise EnvError("Sensitive path cannot be a symlink: %s" % hidden)
    if hidden.is_file():
        resolved = hidden.resolve()
        return [str(resolved)], resolved.parent
    if not hidden.is_dir():
        return [], hidden
    resolved = hidden.resolve()
    paths = [str(resolved)]
    for path in resolved.rglob("*"):
        if path.is_symlink():
            raise EnvError("Sensitive path contains a symlink: %s" % path)
        paths.append(str(path))
    return paths, resolved


def _user_name() -> str:
    return getpass.getuser()


def kill_privileged(pid: int) -> None:
    askpass = os.environ.get("SUDO_ASKPASS")
    if not askpass and not session_admin():
        raise OSError("Admin password is not set")
    completed = _run_helper(("kill", "--pid", str(pid)), Path(askpass) if askpass else None)
    if completed.returncode != 0:
        detail = _safe_detail(completed.stderr or completed.stdout)
        raise OSError(detail or "Could not stop this Agent's process")


def _helper_current() -> bool:
    pairs = ((HELPER, HELPER_SOURCE), (TOOLS_HELPER, TOOLS_SOURCE), (PROTOCOL_HELPER, PROTOCOL_SOURCE))
    return all(installed.is_file() and installed.read_bytes() == source.read_bytes()
               for installed, source in pairs)


def _load_password(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    return text.strip("\n")


def _clear_password(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        return


def _password_accepted(password: str) -> bool:
    subprocess.run(["/usr/bin/sudo", "-k"], capture_output=True, text=True)
    try:
        completed = subprocess.run(
            ["/usr/bin/sudo", "-S", "-p", "", "/usr/bin/true"],
            input=password + "\n",
            capture_output=True,
            text=True,
            timeout=20,
        )
    except subprocess.TimeoutExpired:
        return False
    detail = (completed.stderr or "") + (completed.stdout or "")
    if "not in the sudoers" in detail or "not allowed to run" in detail:
        raise EnvError("This account is not allowed to authorize local admin access")
    return completed.returncode == 0


def _run_helper(args: tuple[str, ...], askpass: Path | None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if askpass and not session_admin():
        env["SUDO_ASKPASS"] = str(askpass)
    return subprocess.run(
        [*_helper_command(), *args],
        capture_output=True,
        text=True,
        env=env,
    )


def _safe_detail(text: str) -> str:
    lines = []
    for line in text.splitlines():
        lowered = line.strip().lower()
        if not lowered or lowered.startswith("password:"):
            continue
        lines.append(line.strip())
    return "\n".join(lines).strip()


def _install_helper(password: str) -> None:
    source = HELPER_SOURCE.read_bytes()
    digest = hashlib.sha256(source).hexdigest()
    tools_source = TOOLS_SOURCE.read_bytes()
    tools_digest = hashlib.sha256(tools_source).hexdigest()
    protocol_source = PROTOCOL_SOURCE.read_bytes()
    script_dir = Path(tempfile.mkdtemp(prefix="trulab-install-"))
    payload = script_dir / "env_admin.py"
    payload.write_bytes(source)
    os.chmod(payload, 0o755)
    tools_payload = script_dir / "tools.py"
    tools_payload.write_bytes(tools_source)
    os.chmod(tools_payload, 0o755)
    protocol_payload = script_dir / "tool_protocol.py"
    protocol_payload.write_bytes(protocol_source)
    quoted_protocol = shlex.quote(str(protocol_payload))
    quoted_payload = shlex.quote(str(payload))
    quoted_tools = shlex.quote(str(tools_payload))
    quoted_sudoers = shlex.quote(str(SUDOERS))
    script = """#!/bin/bash
set -euo pipefail
owner_group=$(id -gn root 2>/dev/null || echo root)
install -d -m 755 -o root -g "$owner_group" /usr/local/libexec/trulab
install -m 755 -o root -g "$owner_group" %s /usr/local/libexec/trulab/env_admin.py
install -m 644 -o root -g "$owner_group" %s /usr/local/libexec/trulab/tool_protocol.py
install -m 755 -o root -g "$owner_group" %s /usr/local/libexec/trulab/tools.py
if ! cmp -s %s /usr/local/libexec/trulab/env_admin.py || ! cmp -s %s /usr/local/libexec/trulab/tools.py; then
  echo "Admin helper did not install successfully" >&2
  exit 1
fi
rm -f %s
""" % (quoted_payload, quoted_protocol, quoted_tools, quoted_payload, quoted_tools, quoted_sudoers)
    installer = script_dir / "install.sh"
    installer.write_text(script, encoding="utf-8")
    os.chmod(installer, 0o700)
    try:
        subprocess.run(["/usr/bin/sudo", "-k"], capture_output=True, text=True)
        completed = subprocess.run(
            ["/usr/bin/sudo", "-S", "-p", "", "/bin/bash", str(installer)],
            input=password + "\n",
            capture_output=True,
            text=True,
            timeout=20,
        )
    finally:
        shutil.rmtree(script_dir, ignore_errors=True)
    if completed.returncode != 0:
        detail = _safe_detail(completed.stderr or completed.stdout)
        raise EnvError(detail or "Admin helper did not install successfully")
    installed = HELPER.read_bytes() if HELPER.is_file() else b""
    installed_tools = TOOLS_HELPER.read_bytes() if TOOLS_HELPER.is_file() else b""
    if (hashlib.sha256(installed).hexdigest() != digest or hashlib.sha256(installed_tools).hexdigest() != tools_digest
            or not PROTOCOL_HELPER.is_file() or PROTOCOL_HELPER.read_bytes() != protocol_source):
        raise EnvError("Installed admin helper does not match the source")
