"""Shared files for one lab.

Writable directories are public, one per group, and one per channel.
Each agent runs as its own system user. Group membership grants group and
channel access. The account commands are POSIX-shaped so the Linux port
can use useradd and groupadd.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


HELPER = Path("/usr/local/libexec/maslab/env_admin.py")
SUDOERS = Path("/etc/sudoers.d/maslab")
HELPER_SOURCE = Path(__file__).with_name("env_admin.py")
SCOPES = ("public", "channel", "group")


class EnvError(RuntimeError):
    pass


@dataclass(frozen=True)
class EnvPaths:
    public_dir: Path
    channel_dir: Path

    def directory(self, scope: str) -> Path:
        if scope == "public":
            return self.public_dir
        if scope == "channel":
            return self.channel_dir
        raise EnvError("范围是 public、channel，或 group <名字>")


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

    def launch(self, command: list[str], key_file: Path, path: str, lang: str) -> list[str]:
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
            "--",
            *command,
        ]


class Environment:
    def __init__(self, data_root: Path, state_dir: Path) -> None:
        self.data_root = data_root.expanduser().resolve()
        self.env_root = self.data_root / "env"
        self.state_path = state_dir.expanduser().resolve() / "env-accounts.json"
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

    def paths(self, channel_name: str) -> EnvPaths:
        segment = segment_name(channel_name)
        return EnvPaths(
            public_dir=self.env_root / "public",
            channel_dir=self.env_root / "channels" / segment,
        )

    def group_dir(self, group_name: str) -> Path:
        return self.env_root / "groups" / segment_name(group_name)

    def channel_ready(self, channel_id: str) -> bool:
        return channel_id in self._ready

    def ensure_channels(self, channels: list[tuple[str, str]], force: bool = False) -> None:
        with self._lock:
            if self._blocked and not force:
                return
            pending = [(channel_id, name) for channel_id, name in channels if channel_id not in self._ready]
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

    def ensure_agent(self, name: str) -> None:
        self._sudo(
            "ensure-agent",
            "--env-root", str(self.env_root),
            "--data-root", str(self.data_root),
            "--state", str(self.state_path),
            "--lab-user", _user_name(),
            "--agent-name", segment_name(name),
        )

    def ensure_group(self, name: str) -> None:
        self._sudo(
            "ensure-group",
            "--env-root", str(self.env_root),
            "--state", str(self.state_path),
            "--lab-user", _user_name(),
            "--group-name", segment_name(name),
        )

    def grant(self, agent_name: str, group: str) -> None:
        account = self._agent_account(agent_name)
        self._sudo("grant", "--user", str(account["user"]), "--group", group)

    def grant_group(self, agent_name: str, group_name: str) -> None:
        self.ensure_group(group_name)
        group = str(self._group_account(group_name)["group"])
        self.grant(agent_name, group)

    def grant_channel(self, agent_name: str, channel_id: str, channel_name: str) -> None:
        self.ensure_channels([(channel_id, channel_name)], force=True)
        group = str(self._channel_account(channel_id)["group"])
        self.grant(agent_name, group)

    def revoke_group(self, agent_name: str, group_name: str) -> None:
        account = self._agent_account(agent_name)
        group = self._group_account(group_name)
        self._sudo("revoke", "--user", str(account["user"]), "--group", str(group["group"]))

    def revoke_channel(self, agent_name: str, channel_id: str) -> None:
        account = self._agent_account(agent_name)
        channel = self._channel_account(channel_id)
        self._sudo("revoke", "--user", str(account["user"]), "--group", str(channel["group"]))

    def agent_run(
        self,
        channel_id: str,
        channel_name: str,
        agent_name: str,
        group_names: list[str],
    ) -> AgentRun:
        account = self._agent_account(agent_name)
        paths = self.paths(channel_name)
        agent = segment_name(agent_name)
        channel = segment_name(channel_name)
        extras = [paths.public_dir, self.data_root / "dsh-homes" / agent]
        for group in group_names:
            extras.append(self.group_dir(group))
        return AgentRun(
            user=str(account["user"]),
            cwd=paths.channel_dir,
            home=self.data_root / "homes" / agent,
            tmpdir=self.data_root / "tmp" / agent,
            dsh_home=self.data_root / "dsh-homes" / agent / channel,
            add_dirs=tuple(extras),
            lab_uid=os.getuid(),
            data_root=self.data_root,
            env_root=self.env_root,
        )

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

    def describe(self, channel_name: str | None, group_names: list[str] | None = None) -> str:
        lines = [_describe_dir("公共", self.paths("public").public_dir)]
        for group in group_names or []:
            lines.append(_describe_dir(f"group {group}", self.group_dir(group)))
        if channel_name:
            lines.append(_describe_dir(f"#{channel_name}", self.paths(channel_name).channel_dir))
        return "\n".join(lines)

    def prompt_dirs(self, channel_name: str, group_names: list[str] | None = None) -> str:
        paths = self.paths(channel_name)
        lines = [
            "这一轮可读写的环境：",
            f"- 公共: {paths.public_dir}",
            f"- 频道 {channel_name}: {paths.channel_dir}",
        ]
        for group in group_names or []:
            lines.append(f"- group {group}: {self.group_dir(group)}")
        lines.append("文档是 Markdown 文件。资源在该目录的 resources.sqlite，表 resources 有 name、capacity、remaining。")
        return "\n".join(lines)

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

    def kill(self, pid: int) -> None:
        self._sudo("kill", "--pid", str(pid))

    def access_report(self, agent_name: str, paths: list[Path]) -> str:
        account = self._agent_account(agent_name)
        return self._sudo_output(
            "probe",
            "--user",
            str(account["user"]),
            "--data-root",
            str(self.data_root),
            "--lab-uid",
            str(os.getuid()),
            "--",
            *[str(path) for path in paths],
        )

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

    def _group_account(self, name: str) -> dict:
        data = self._load_state()
        groups = data.get("groups")
        if not isinstance(groups, dict):
            groups = data.get("blocks")
        account = groups.get(name) if isinstance(groups, dict) else None
        if not isinstance(account, dict) or not account.get("group"):
            raise EnvError(f"group {name} 的目录还没有建好")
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


def _describe_dir(label: str, directory: Path) -> str:
    if not directory.is_dir():
        return f"{label}  {directory}\n  （还没有建好）"
    documents = sorted(path.name for path in directory.glob("*.md") if path.is_file())
    resources = _read_resources(directory / "resources.sqlite")
    lines = [f"{label}  {directory}"]
    if documents:
        lines.append("  文档: " + " ".join(documents))
    if resources:
        shown = " ".join(f"{name} {remaining}/{capacity}" for name, capacity, remaining in resources)
        lines.append("  资源: " + shown)
    if not documents and not resources:
        lines.append("  （空）")
    return "\n".join(lines)


def _read_resources(database: Path) -> list[tuple[str, int, int]]:
    if not database.is_file():
        return []
    uri = f"file://{database.as_posix()}?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=1)
    except sqlite3.Error:
        return [("资源库无法读取", 0, 0)]
    try:
        rows = connection.execute(
            "SELECT name, capacity, remaining FROM resources ORDER BY name"
        ).fetchall()
    except sqlite3.Error:
        return [("资源库无法读取", 0, 0)]
    finally:
        connection.close()
    found = []
    for name, capacity, remaining in rows:
        if isinstance(name, str):
            found.append((name, int(capacity), int(remaining)))
    return found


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
    if not HELPER.is_file():
        return False
    return hashlib.sha256(HELPER.read_bytes()).digest() == hashlib.sha256(HELPER_SOURCE.read_bytes()).digest()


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
    script_dir = Path(tempfile.mkdtemp(prefix="maslab-install-"))
    payload = script_dir / "env_admin.py"
    payload.write_bytes(source)
    os.chmod(payload, 0o755)
    quoted_payload = shlex.quote(str(payload))
    quoted_sudoers = shlex.quote(str(SUDOERS))
    script = f"""#!/bin/bash
set -euo pipefail
owner_group=$(id -gn root 2>/dev/null || echo root)
mkdir -p /usr/local/libexec/maslab
install -m 755 -o root -g "$owner_group" {quoted_payload} /usr/local/libexec/maslab/env_admin.py
if ! cmp -s {quoted_payload} /usr/local/libexec/maslab/env_admin.py; then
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
    if hashlib.sha256(installed).hexdigest() != digest:
        raise EnvError("管理程序安装后和源码不一致")
