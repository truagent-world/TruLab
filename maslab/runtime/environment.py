"""Run file scopes, private Agent sessions and permission helper access."""

from __future__ import annotations

import getpass
import hashlib
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


HELPER = Path("/usr/local/libexec/maslab/env_admin.py")
TOOLS_HELPER = Path("/usr/local/libexec/maslab/tools.py")
SUDOERS = Path("/etc/sudoers.d/maslab")
HELPER_SOURCE = Path(__file__).with_name("env_admin.py")
TOOLS_SOURCE = Path(__file__).with_name("tools.py")


class EnvError(RuntimeError):
    pass


@dataclass(frozen=True)
class EnvPaths:
    public_dir: Path
    channel_dir: Path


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
        key_file: Path,
        path: str,
        lang: str,
        *,
        disabled_plugins: tuple[str, ...] = (),
    ) -> list[str]:
        plugin_flags: list[str] = []
        for plugin_id in disabled_plugins:
            plugin_flags.extend(["--disable-plugin", plugin_id])
        return [
            "/usr/bin/sudo",
            "-A",
            "-k",
            "-p",
            "",
            "/usr/bin/python3",
            str(HELPER),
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
            "--key-file",
            str(key_file),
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
            "--",
            *command,
        ]


class RunEnvironment:
    """Run directories, Agent identities and shared-file permissions."""

    def __init__(self, data_root: Path, state_dir: Path) -> None:
        self.data_root = data_root.expanduser().resolve()
        self.env_root = self.data_root
        self.state_path = state_dir.expanduser().resolve() / f"env-accounts-{segment_name(data_root.name)}.json"
        self.key_dir = state_dir.expanduser().resolve() / "run-keys"
        self.password_path = state_dir.expanduser().resolve() / "admin-password"
        self.askpass_path = state_dir.expanduser().resolve() / "askpass"
        self.read_secret: Callable[[str], str] | None = None
        self._ready: set[str] = set()
        self._public_ready = False
        self._helper_ready = False
        self._admin_ready = False
        self._admin_failed = False
        self._blocked = False
        self._lock = threading.RLock()
        self.group_channels = {}

    def paths(self, channel_name):
        gid = self.group_channels.get(channel_name)
        if gid:
            return EnvPaths(self.data_root / 'public', self.group_path(gid))
        return EnvPaths(self.data_root / "public", self.data_root / "channels" / segment_name(channel_name))

    def ensure_channels(self, channels: list[tuple[str, str]], force: bool = False) -> None:
        with self._lock:
            if self._blocked and not force:
                return
            pending = [(channel_id, name) for channel_id, name in channels if channel_id not in self._ready and channel_id not in self.group_channels]
            if self._public_ready and not pending:
                return
            try:
                self._ensure_admin(force)
                if not self._public_ready:
                    self._sudo(
                        "ensure-public",
                        "--env-root",
                        str(self.env_root),
                        "--state",
                        str(self.state_path),
                        "--lab-user",
                        _user_name(),
                    )
                    self._public_ready = True
                errors: list[str] = []
                for channel_id, name in pending:
                    try:
                        segment = segment_name(name)
                        self._sudo(
                            "ensure-channel",
                            "--env-root",
                            str(self.env_root),
                            "--data-root",
                            str(self.data_root),
                            "--state",
                            str(self.state_path),
                            "--lab-user",
                            _user_name(),
                            "--channel-id",
                            channel_id,
                            "--channel-name",
                            name,
                            "--dir-name",
                            segment,
                        )
                    except EnvError as exc:
                        errors.append(str(exc))
                        continue
                    self._ready.add(channel_id)
                if errors:
                    raise EnvError("\n".join(errors))
            except EnvError:
                self._blocked = True
                raise
            self._blocked = False

    def destroy(self) -> None:
        self._sudo("delete-run",
                   "--env-root", str(self.env_root),
                   "--state", str(self.state_path),
                   "--lab-user", _user_name())

    def ensure_agent(self, name: str) -> None:
        self._sudo(
            "ensure-agent",
            "--env-root", str(self.env_root),
            "--data-root", str(self.data_root),
            "--state", str(self.state_path),
            "--lab-user", _user_name(),
            "--agent-name", segment_name(name),
        )

    def grant(self, agent_name: str, group: str) -> None:
        account = self._agent_account(agent_name)
        self._sudo("grant", "--user", str(account["user"]), "--group", group)

    def source_path(self, agent_id: str) -> Path:
        return self.data_root / "sources" / segment_name(agent_id)

    def tools_cli_path(self) -> Path:
        """Prefer the root-installed read-only tools helper outside the repo tree."""
        return TOOLS_HELPER if TOOLS_HELPER.is_file() else TOOLS_SOURCE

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

    def check_source_originals(
        self,
        source_root: Path,
        agents: dict[str, str],
        *,
        extra_hidden_roots: tuple[Path, ...] | list[Path] = (),
    ) -> None:
        """An isolated copy cannot hide an original readable via an absolute path."""
        if source_root.is_dir():
            resolved_root = source_root.resolve()
            originals = [(path.relative_to(resolved_root).parts[0], path)
                         for path in resolved_root.rglob("*") if path.is_file()]
            for name, agent_id in agents.items():
                other_files = [str(path) for owner, path in originals if owner != name]
                if not other_files:
                    continue
                account = self._agent_account(agent_id)
                self._probe_batch(
                    str(account["user"]),
                    resolved_root,
                    other_files,
                    f"{name} 可直接读取其他成员的模板原件；请将 sources 原件置于实验用户的私有目录后重试",
                )
        for hidden_root in extra_hidden_roots:
            if not hidden_root.is_dir():
                continue
            resolved_hidden = hidden_root.resolve()
            hidden_files = [str(path) for path in resolved_hidden.rglob("*") if path.is_file()]
            if not hidden_files:
                continue
            for name, agent_id in agents.items():
                account = self._agent_account(agent_id)
                self._probe_batch(
                    str(account["user"]),
                    resolved_hidden,
                    hidden_files,
                    f"{name} 可直接读取敏感目录 {hidden_root} 中的文件；请收紧目录权限（如 chmod 700）后重试",
                )

    def prepare_sources(self, agent_id: str) -> Path:
        """The controller owns the scope; only this seat can traverse it."""
        scope = self.source_path(agent_id)
        if scope.parent.is_symlink() or scope.is_symlink():
            raise EnvError("个人资料目录不能是符号链接")
        scope.parent.mkdir(mode=0o711, exist_ok=True)
        scope.parent.chmod(0o711)
        scope.mkdir(mode=0o700, exist_ok=True)
        account = self._agent_account(agent_id)
        if sys.platform == "darwin":
            # This controller-owned directory has no user-managed ACLs.
            subprocess.run(["chmod", "-N", str(scope)], check=True)
            scope.chmod(0o700)
            rule = f"group:{account['group']} allow list,search,readattr"
            subprocess.run(["chmod", "+a", rule, str(scope)], check=True)
        else:
            acl = f"u::rwx,g::---,g:{account['gid']}:r-x,m::r-x,o::---"
            subprocess.run(["setfacl", "--set", acl, str(scope)], check=True)
        return scope

    def grant_channel(self, agent_name: str, channel_id: str, channel_name: str) -> None:
        if channel_id in self.group_channels:
            return self.grant_group(agent_name, self.group_channels[channel_id])
        self.ensure_channels([(channel_id, channel_name)], force=True)
        group = str(self._channel_account(channel_id)["group"])
        self.grant(agent_name, group)

    def revoke_channel(self, agent_name: str, channel_id: str) -> None:
        if channel_id in self.group_channels:
            return self.revoke_group(agent_name, self.group_channels[channel_id])
        self.stop_agent(agent_name)
        account = self._agent_account(agent_name)
        channel = self._channel_account(channel_id)
        self._sudo("revoke", "--user", str(account["user"]), "--group", str(channel["group"]))

    def place_document(self, directory: Path, name: str) -> Path:
        filename = document_name(name)
        path = directory / filename
        if path.exists():
            raise EnvError(f"已有文档 {filename}")
        if not directory.is_dir():
            raise EnvError("环境目录还没有准备好")
        title = filename[:-3]
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o660)
        except OSError as exc:
            raise EnvError(f"写不了文档 {filename}") from exc
        try:
            os.write(fd, f"# {title}\n".encode("utf-8"))
        finally:
            os.close(fd)
        os.chmod(path, 0o660)
        return path

    def place_resource(self, directory: Path, name: str, capacity: int) -> None:
        resource = resource_name(name)
        if capacity < 1:
            raise EnvError("数量要是正整数")
        if not directory.is_dir():
            raise EnvError("环境目录还没有准备好")
        database = directory / "resources.sqlite"
        try:
            connection = sqlite3.connect(database, timeout=2)
        except sqlite3.Error as exc:
            raise EnvError("写不了资源库") from exc
        try:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS resources (
                    name TEXT PRIMARY KEY,
                    capacity INTEGER NOT NULL,
                    remaining INTEGER NOT NULL
                )
                """
            )
            try:
                connection.execute(
                    "INSERT INTO resources (name, capacity, remaining) VALUES (?, ?, ?)",
                    (resource, capacity, capacity),
                )
            except sqlite3.IntegrityError as exc:
                raise EnvError(f"已有资源 {resource}") from exc
            connection.commit()
        finally:
            connection.close()
        os.chmod(database, 0o660)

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
            raise EnvError("环境用户还没有建好。执行 env 重试。")
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise EnvError("环境账号记录无法读取") from exc
        if not isinstance(data, dict):
            raise EnvError("环境账号记录无法读取")
        return data

    def _agent_account(self, name: str) -> dict:
        agents = self._load_state().get("agents")
        account = agents.get(name) if isinstance(agents, dict) else None
        if not isinstance(account, dict) or not account.get("user"):
            raise EnvError(f"agent {name} 的系统用户还没有建好")
        return account

    def _channel_account(self, channel_id: str) -> dict:
        groups = self._load_state().get("channel_groups")
        account = groups.get(channel_id) if isinstance(groups, dict) else None
        if not isinstance(account, dict) or not account.get("group"):
            raise EnvError("频道目录还没有建好")
        return account

    def _ensure_admin(self, force: bool) -> None:
        if self._admin_ready:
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
            raise EnvError("管理员密码还没有设置。重新打开会话后输入。")
        password = saved or self._prompt_password()
        self._save_password(password)
        self._publish_askpass()
        _install_helper(password)
        if not _helper_current() or SUDOERS.exists():
            raise EnvError("管理程序没有安装成功")
        self._admin_ready = True
        self._helper_ready = True
        self._admin_failed = False

    def _prompt_password(self) -> str:
        prompt = "请输入这台 Mac 的管理员密码（只在第一次安装管理程序时需要，不会回显）: "
        reader = self.read_secret or getpass.getpass
        for _ in range(3):
            typed = reader(prompt)
            typed = typed.strip("\n") if typed else ""
            if typed and _password_accepted(typed):
                return typed
            prompt = "密码不正确，请重新输入这台 Mac 的管理员密码（不会回显）: "
        self._admin_failed = True
        raise EnvError("管理员密码不正确")

    def _save_password(self, password: str) -> None:
        self.password_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.password_path.with_suffix(".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, (password + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        os.chmod(temporary, 0o600)
        temporary.replace(self.password_path)
        os.chmod(self.password_path, 0o600)

    def _publish_askpass(self) -> None:
        script = f"#!/bin/sh\n/bin/cat {shlex.quote(str(self.password_path))}\n"
        self.askpass_path.write_text(script, encoding="utf-8")
        os.chmod(self.askpass_path, 0o700)
        os.environ["SUDO_ASKPASS"] = str(self.askpass_path)

    def _sudo(self, *args: str) -> None:
        self._sudo_output(*args)

    def _sudo_output(self, *args: str) -> str:
        self._ensure_admin(force=False)
        completed = _sudo_askpass([str(HELPER), *args], self.askpass_path)
        if completed.returncode != 0:
            detail = _safe_detail(completed.stderr or completed.stdout)
            raise EnvError(detail or "环境权限设置失败")
        return completed.stdout

    def ensure_group(self, group_id):
        self.ensure_channels([])
        self._sudo("ensure-group", "--env-root", str(self.env_root), "--state", str(self.state_path),
                   "--lab-user", _user_name(), "--group-name", segment_name(group_id))

    def group_path(self, group_id):
        return self.data_root / "groups" / segment_name(group_id)

    def grant_group(self, agent_id, group_id):
        self.ensure_group(group_id)
        self.grant(agent_id, str(self._load_state()["groups"][group_id]["group"]))

    def revoke_group(self, agent_id, group_id):
        account = self._agent_account(agent_id)
        self._sudo("stop-user", "--user", str(account["user"]))
        self._sudo("revoke", "--user", str(account["user"]), "--group", str(self._load_state()["groups"][group_id]["group"]))

    def stop_agent(self, agent_id):
        account = self._agent_account(agent_id)
        self._sudo("stop-user", "--user", str(account["user"]))

    def agent_run(self, channel_id, target_id, agent_id, channels, groups=()):
        account = self._agent_account(agent_id)
        home = self.data_root / "agents" / segment_name(agent_id)
        directories = [self.data_root / "public"]
        sources = self.source_path(agent_id)
        if sources.is_dir():
            directories.append(sources)
        directories.extend(self.group_path(gid) for gid in groups)
        directories.extend(self.paths(cid).channel_dir for cid in channels if cid != channel_id)
        return AgentRun(user=str(account["user"]), cwd=self.paths(channel_id).channel_dir,
                        home=home, tmpdir=home / "tmp", dsh_home=home / "sessions" / segment_name(target_id),
                        add_dirs=tuple(dict.fromkeys(p for p in directories if p != self.paths(channel_id).channel_dir)), lab_uid=os.getuid(), data_root=self.data_root, env_root=self.env_root)

    def sync_files(self):
        self._sudo("sync-shared", "--env-root", str(self.env_root), "--state", str(self.state_path), "--lab-user", _user_name())


def segment_name(name: str) -> str:
    if not name or name in {".", ".."} or "/" in name or "\0" in name or name.startswith("."):
        raise EnvError("名字不能包含斜杠，也不能以点开头")
    return name


def document_name(name: str) -> str:
    cleaned = segment_name(name.strip())
    if cleaned == "resources.sqlite":
        raise EnvError("这个名字留给资源库")
    if not cleaned.endswith(".md"):
        cleaned += ".md"
    return cleaned


def resource_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned or "/" in cleaned or "\0" in cleaned or cleaned in {".", ".."}:
        raise EnvError("资源名字不能包含斜杠")
    return cleaned


def _user_name() -> str:
    import getpass

    return getpass.getuser()


def kill_privileged(pid: int) -> None:
    askpass = os.environ.get("SUDO_ASKPASS")
    if not askpass:
        raise OSError("管理员密码还没有设置")
    completed = _sudo_askpass([str(HELPER), "kill", "--pid", str(pid)], Path(askpass))
    if completed.returncode != 0:
        detail = _safe_detail(completed.stderr or completed.stdout)
        raise OSError(detail or "停不掉这个频道用户的进程")


def _helper_current() -> bool:
    if not HELPER.is_file() or not TOOLS_HELPER.is_file():
        return False
    return (
        hashlib.sha256(HELPER.read_bytes()).digest() == hashlib.sha256(HELPER_SOURCE.read_bytes()).digest()
        and hashlib.sha256(TOOLS_HELPER.read_bytes()).digest() == hashlib.sha256(TOOLS_SOURCE.read_bytes()).digest()
    )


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
        raise EnvError("这个账户不能做这台 Mac 的管理员授权")
    return completed.returncode == 0


def _sudo_askpass(helper_args: list[str], askpass: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["SUDO_ASKPASS"] = str(askpass)
    return subprocess.run(
        ["/usr/bin/sudo", "-A", "-k", "-p", "", "/usr/bin/python3", *helper_args],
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
    script_dir = Path(tempfile.mkdtemp(prefix="maslab-install-"))
    payload = script_dir / "env_admin.py"
    payload.write_bytes(source)
    os.chmod(payload, 0o755)
    tools_payload = script_dir / "tools.py"
    tools_payload.write_bytes(tools_source)
    os.chmod(tools_payload, 0o755)
    quoted_payload = shlex.quote(str(payload))
    quoted_tools = shlex.quote(str(tools_payload))
    quoted_sudoers = shlex.quote(str(SUDOERS))
    script = f"""#!/bin/bash
set -euo pipefail
owner_group=$(id -gn root 2>/dev/null || echo root)
install -d -m 755 -o root -g "$owner_group" /usr/local/libexec/maslab
install -m 755 -o root -g "$owner_group" {quoted_payload} /usr/local/libexec/maslab/env_admin.py
install -m 755 -o root -g "$owner_group" {quoted_tools} /usr/local/libexec/maslab/tools.py
if ! cmp -s {quoted_payload} /usr/local/libexec/maslab/env_admin.py || ! cmp -s {quoted_tools} /usr/local/libexec/maslab/tools.py; then
  echo "管理程序没有安装成功" >&2
  exit 1
fi
rm -f {quoted_sudoers}
"""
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
        raise EnvError(detail or "管理程序没有安装成功")
    installed = HELPER.read_bytes() if HELPER.is_file() else b""
    installed_tools = TOOLS_HELPER.read_bytes() if TOOLS_HELPER.is_file() else b""
    if hashlib.sha256(installed).hexdigest() != digest or hashlib.sha256(installed_tools).hexdigest() != tools_digest:
        raise EnvError("管理程序安装后和源码不一致")


