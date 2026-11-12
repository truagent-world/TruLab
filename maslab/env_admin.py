#!/usr/bin/python3
"""Root helper for per-channel environment users.

The installed copy is /usr/local/libexec/maslab/env_admin.py. It is stdlib
only. The lab user runs it through sudo with the administrator password
saved on first install. It never opens a shell.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pwd
import re
import secrets
import time
import stat
import subprocess
import sys
from pathlib import Path


PUBLIC_GROUP = "maslabpub"
ID_START = 1500
USER_NAME = re.compile(r"^maslabc[0-9a-f]{8,32}$")
DSH_ROOT = Path("/Applications/DeepSeek Harness.app")
LANG_NAME = re.compile(r"^[A-Za-z0-9._@-]+$")


class AdminError(RuntimeError):
    pass


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return _fail("缺少子命令")
    if os.geteuid() != 0:
        return _fail("环境管理需要 root")
    command = argv[1]
    try:
        if command == "ensure-public":
            ensure_public(_public_args(argv[2:]))
        elif command == "ensure-channel":
            ensure_channel(_channel_args(argv[2:]))
        elif command == "run":
            run_dsh(_run_args(argv[2:]))
        elif command == "kill":
            kill_tree(_kill_args(argv[2:]))
        elif command == "delete-account":
            delete_account(_delete_args(argv[2:]))
        else:
            return _fail("未知子命令")
    except AdminError as exc:
        return _fail(str(exc))
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        return _fail(detail or f"命令失败: {exc.cmd[0]}")
    return 0


def ensure_public(args: argparse.Namespace) -> None:
    env_root = _users_dir(args.env_root)
    lab = _lab(args.lab_user)
    with _State(args.state, lab) as state:
        gid = _ensure_public_group(state)
        _public_dirs(env_root, lab, gid)


def ensure_channel(args: argparse.Namespace) -> None:
    env_root = _users_dir(args.env_root)
    data_root = _users_dir(args.data_root)
    if env_root != data_root / "env":
        raise AdminError("环境目录不在数据目录里")
    segment = _segment(args.dir_name)
    channel_id = _channel_id(args.channel_id)
    lab = _lab(args.lab_user)
    with _State(args.state, lab) as state:
        gid = _ensure_public_group(state)
        _public_dirs(env_root, lab, gid)
        account = _ensure_account(state, channel_id, args.channel_name, lab)
        _channel_dirs(env_root, data_root, segment, lab, account, gid)


def run_dsh(args: argparse.Namespace) -> None:
    user = _channel_user(args.user)
    data_root = _users_dir(args.data_root)
    env_root = _users_dir(args.env_root)
    if env_root != data_root / "env":
        raise AdminError("环境目录不在数据目录里")
    marker = env_root / "public" / "operable"
    if not marker.is_dir() or marker.stat().st_uid != args.lab_uid:
        raise AdminError("公共可操作目录还没有建好")
    cwd = _under(env_root / "channels", _existing_dir(args.cwd))
    if cwd.name != "operable":
        raise AdminError("工作目录必须是频道可操作目录")
    home = _leaf(data_root / "homes", args.home)
    tmpdir = _leaf(data_root / "tmp", args.tmpdir)
    dsh_home = _under(data_root / "dsh-homes", Path(args.dsh_home))
    if dsh_home.parent.parent != (data_root / "dsh-homes").resolve():
        raise AdminError("dsh 会话目录位置不正确")
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        raise AdminError("缺少 dsh 命令")
    binary = Path(command[0]).resolve()
    if DSH_ROOT not in binary.parents:
        raise AdminError("只能启动 DeepSeek harness")
    command[0] = str(binary)
    if not dsh_home.parent.is_dir():
        raise AdminError("dsh 会话目录的上一级不存在")
    key = _read_key(Path(args.key_file), args.lab_uid)
    dsh_home.mkdir(exist_ok=True)
    os.chown(dsh_home, user.pw_uid, user.pw_gid)
    os.chmod(dsh_home, 0o700)
    lang = args.lang if args.lang and LANG_NAME.fullmatch(args.lang) else "en_US.UTF-8"
    path = _safe_path(args.path)
    os.initgroups(user.pw_name, user.pw_gid)
    os.setgid(user.pw_gid)
    os.setuid(user.pw_uid)
    if os.geteuid() != user.pw_uid:
        raise AdminError("没有切换到频道用户")
    os.umask(0o007)
    os.chdir(cwd)
    os.execve(
        str(binary),
        command,
        {
            "PATH": path,
            "HOME": str(home),
            "TMPDIR": str(tmpdir),
            "DSH_HOME": str(dsh_home),
            "DEEPSEEK_API_KEY": key,
            "LANG": lang,
            "LC_ALL": lang,
        },
    )


def kill_tree(args: argparse.Namespace) -> None:
    rows = _processes()
    root = next((row for row in rows if row[0] == args.pid), None)
    if root is None:
        return
    children: dict[int, list[tuple[int, int, int, str]]] = {}
    for row in rows:
        children.setdefault(row[1], []).append(row)
    chosen = [root]
    stack = [args.pid]
    seen = {args.pid}
    while stack:
        parent = stack.pop()
        for row in children.get(parent, []):
            if row[0] in seen:
                continue
            seen.add(row[0])
            chosen.append(row)
            stack.append(row[0])
    blob = "\n".join(row[3] for row in chosen)
    if "env_admin.py" not in blob:
        return
    for pid, _ppid, _uid, _command in reversed(chosen):
        try:
            os.kill(pid, 9)
        except OSError:
            continue


def _public_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--env-root", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--lab-user", required=True)
    return parser.parse_args(argv)


def _channel_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--env-root", type=Path, required=True)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--lab-user", required=True)
    parser.add_argument("--channel-id", required=True)
    parser.add_argument("--channel-name", required=True)
    parser.add_argument("--dir-name", required=True)
    return parser.parse_args(argv)


def _run_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--user", required=True)
    parser.add_argument("--cwd", type=Path, required=True)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--tmpdir", type=Path, required=True)
    parser.add_argument("--dsh-home", type=Path, required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--lab-uid", type=int, required=True)
    parser.add_argument("--path", required=True)
    parser.add_argument("--lang", default="")
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--env-root", type=Path, required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    return parser.parse_args(argv)


def delete_account(args: argparse.Namespace) -> None:
    user = _channel_user(args.user)
    if not re.fullmatch(r"maslabg[0-9a-f]{8,32}", args.group):
        raise AdminError("不是频道用户组")
    if not _real_name(user.pw_name).startswith("maslab:"):
        raise AdminError("只删除实验频道用户")
    subprocess.run(
        ["dseditgroup", "-o", "edit", "-d", user.pw_name, "-t", "user", PUBLIC_GROUP],
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["dseditgroup", "-o", "edit", "-d", user.pw_name, "-t", "user", args.group],
        capture_output=True,
        text=True,
    )
    completed = subprocess.run(
        ["sysadminctl", "-deleteUser", user.pw_name],
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        _run_text(["dscl", ".", "-delete", f"/Users/{user.pw_name}"], "删除用户失败")
    group_delete = subprocess.run(
        ["dscl", ".", "-delete", f"/Groups/{args.group}"],
        capture_output=True,
        text=True,
    )
    if group_delete.returncode != 0 and _group_id(args.group) is not None:
        detail = (group_delete.stderr or group_delete.stdout).strip()
        raise AdminError(detail or "删除用户组失败")


def _delete_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--user", required=True)
    parser.add_argument("--group", required=True)
    return parser.parse_args(argv)


def _kill_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--pid", type=int, required=True)
    return parser.parse_args(argv)


def _ensure_public_group(state: _State) -> int:
    existing = _group_id(PUBLIC_GROUP)
    if existing is not None:
        state.data["public_gid"] = existing
        return existing
    gid = _free_id(state)
    _create_group(PUBLIC_GROUP, gid, "maslab public")
    state.data["public_gid"] = gid
    return gid


def _ensure_account(state: _State, channel_id: str, channel_name: str, lab: pwd.struct_passwd) -> dict:
    channels = state.data.setdefault("channels", {})
    saved = channels.get(channel_id)
    if isinstance(saved, dict) and _account_live(saved, channel_id):
        _join(str(saved["user"]), str(saved["group"]), lab.pw_name)
        return saved
    user_name, group_name = _names(channel_id, state)
    group_id = _group_id(group_name)
    if group_id is None:
        group_id = _free_id(state)
        _create_group(group_name, group_id, f"maslab {channel_id}")
    user_id = _user_id(user_name)
    real = f"maslab:{channel_id}"
    if user_id is None:
        user_id = _free_id(state)
        home = "/var/empty"
        _create_user(user_name, user_id, group_id, home, real)
    else:
        current = _real_name(user_name)
        if current and current != real:
            raise AdminError(f"频道用户 {user_name} 已经属于别的频道")
        if current != real:
            _dscl_create(f"/Users/{user_name}", "RealName", real)
    account = {
        "user": user_name,
        "uid": user_id,
        "group": group_name,
        "gid": group_id,
        "name": channel_name,
    }
    channels[channel_id] = account
    _join(user_name, group_name, lab.pw_name)
    return account


def _account_live(saved: dict, channel_id: str) -> bool:
    user_name = saved.get("user")
    group_name = saved.get("group")
    if not isinstance(user_name, str) or not isinstance(group_name, str):
        return False
    if _user_id(user_name) is None or _group_id(group_name) is None:
        return False
    return _real_name(user_name) == f"maslab:{channel_id}"


def _names(channel_id: str, state: _State) -> tuple[str, str]:
    digest = hashlib.sha256(channel_id.encode("utf-8")).hexdigest()
    taken = {
        str(item.get("user"))
        for item in state.data.get("channels", {}).values()
        if isinstance(item, dict)
    }
    for length in (8, 16, 32):
        user_name = f"maslabc{digest[:length]}"
        if user_name in taken and not _owned_by(state, user_name, channel_id):
            continue
        existing = _real_name(user_name)
        if existing and existing != f"maslab:{channel_id}":
            continue
        return user_name, f"maslabg{digest[:length]}"
    raise AdminError("没有可用的频道用户名")


def _owned_by(state: _State, user_name: str, channel_id: str) -> bool:
    for key, item in state.data.get("channels", {}).items():
        if isinstance(item, dict) and item.get("user") == user_name:
            return key == channel_id
    return False


def _join(user_name: str, channel_group: str, lab_user: str) -> None:
    for group, member in (
        (channel_group, user_name),
        (PUBLIC_GROUP, user_name),
        (channel_group, lab_user),
        (PUBLIC_GROUP, lab_user),
    ):
        if _member(group, member):
            continue
        subprocess.run(
            ["dseditgroup", "-o", "edit", "-a", member, "-t", "user", group],
            check=True,
            capture_output=True,
            text=True,
        )


def _public_dirs(env_root: Path, lab: pwd.struct_passwd, public_gid: int) -> None:
    public = env_root / "public"
    public.mkdir(parents=True, exist_ok=True)
    os.chown(env_root, lab.pw_uid, lab.pw_gid)
    os.chmod(env_root, 0o755)
    os.chown(public, lab.pw_uid, lab.pw_gid)
    os.chmod(public, 0o755)
    channels = env_root / "channels"
    channels.mkdir(exist_ok=True)
    os.chown(channels, lab.pw_uid, lab.pw_gid)
    os.chmod(channels, 0o711)
    _shared(public / "operable", lab, public_gid, 0o2770)
    _shared(public / "visible", lab, public_gid, 0o2750)
    _open_ancestors(env_root, lab)


def _channel_dirs(
    env_root: Path,
    data_root: Path,
    segment: str,
    lab: pwd.struct_passwd,
    account: dict,
    public_gid: int,
) -> None:
    del public_gid
    base = env_root / "channels" / segment
    base.mkdir(parents=True, exist_ok=True)
    os.chown(base, lab.pw_uid, lab.pw_gid)
    os.chmod(base, 0o711)
    gid = int(account["gid"])
    uid = int(account["uid"])
    _shared(base / "operable", lab, gid, 0o2770)
    _shared(base / "visible", lab, gid, 0o2750)
    for parent in ("homes", "tmp", "dsh-homes"):
        folder = data_root / parent
        folder.mkdir(parents=True, exist_ok=True)
        os.chown(folder, lab.pw_uid, lab.pw_gid)
        os.chmod(folder, 0o711)
        _private(folder / segment, uid, gid)


def _shared(path: Path, lab: pwd.struct_passwd, gid: int, mode: int) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chown(path, lab.pw_uid, gid)
    os.chmod(path, mode)
    _grant_lab(path, lab.pw_name)


def _private(path: Path, uid: int, gid: int) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chown(path, uid, gid)
    os.chmod(path, 0o700)


def _open_ancestors(start: Path, lab: pwd.struct_passwd) -> None:
    home = Path(lab.pw_dir).resolve()
    current = start.resolve()
    while True:
        mode = current.stat().st_mode
        if current == home or (mode & 0o001) == 0:
            _grant_traverse(current)
        if current == home or current.parent == current:
            break
        current = current.parent


def _grant_traverse(path: Path) -> None:
    listed = subprocess.run(["ls", "-led", str(path)], capture_output=True, text=True, check=True)
    marker = f"group:{PUBLIC_GROUP} allow search"
    if marker in listed.stdout:
        return
    subprocess.run(
        ["chmod", "+a", marker, str(path)],
        check=True,
        capture_output=True,
        text=True,
    )


def _grant_lab(path: Path, lab_user: str) -> None:
    listed = subprocess.run(["ls", "-led", str(path)], capture_output=True, text=True, check=True)
    marker = f"user:{lab_user} allow"
    if marker in listed.stdout and "file_inherit" in listed.stdout:
        return
    subprocess.run(
        [
            "chmod",
            "+a",
            (
                f"user:{lab_user} allow read,write,execute,delete,"
                "add_file,add_subdirectory,file_inherit,directory_inherit"
            ),
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def _create_group(name: str, gid: int, real: str) -> None:
    _run_text(
        ["dseditgroup", "-o", "create", "-i", str(gid), "-r", real, name],
        "创建用户组失败",
    )


def _create_user(name: str, uid: int, gid: int, home: str, real: str) -> None:
    # dscl record creation is killed on this Mac. sysadminctl is the path that works.
    password = secrets.token_urlsafe(18)
    completed = subprocess.run(
        [
            "/usr/sbin/sysadminctl",
            "-addUser",
            name,
            "-fullName",
            real,
            "-UID",
            str(uid),
            "-GID",
            str(gid),
            "-shell",
            "/usr/bin/false",
            "-home",
            home,
            "-password",
            password,
        ],
        capture_output=True,
        text=True,
    )
    del password
    if _user_id(name) is None and completed.returncode != 0:
        detail = _without_secrets(completed.stderr or completed.stdout)
        raise AdminError(detail or "创建用户失败")
    subprocess.run(
        ["dscl", ".", "-create", f"/Users/{name}", "IsHidden", "1"],
        capture_output=True,
        text=True,
    )
    for _ in range(20):
        if _user_id(name) is not None:
            return
        time.sleep(0.1)
    raise AdminError("创建用户后系统还没有认出这个账户")


def _without_secrets(text: str) -> str:
    lines = []
    for line in text.splitlines():
        if "password" in line.lower():
            continue
        stripped = line.strip()
        if stripped:
            lines.append(stripped)
    return "\n".join(lines)


def _dscl_create(record: str, key: str | None = None, value: str | None = None) -> None:
    command = ["dscl", ".", "-create", record]
    if key is not None:
        command.extend([key, "" if value is None else value])
    _run_text(command, "创建用户失败")


def _run_text(command: list[str], label: str) -> None:
    completed = subprocess.run(command, capture_output=True, text=True)
    if completed.returncode == 0:
        return
    detail = "\n".join(part.strip() for part in (completed.stderr, completed.stdout) if part and part.strip())
    raise AdminError(detail or f"{label} ({completed.returncode})")


def _read_key(path: Path, lab_uid: int) -> str:
    resolved = path.expanduser().resolve()
    if (
        len(resolved.parts) < 4
        or resolved.parts[1] != "Users"
        or resolved.parent.name != "run-keys"
        or resolved.parent.parent.name != "state"
    ):
        raise AdminError("API key 文件位置不正确")
    try:
        info = resolved.stat()
    except OSError as exc:
        raise AdminError("读不到这一轮的 API key 文件") from exc
    if not stat.S_ISREG(info.st_mode) or info.st_uid != lab_uid or info.st_mode & 0o077:
        raise AdminError("API key 文件权限不正确")
    text = resolved.read_text(encoding="utf-8").strip()
    resolved.unlink()
    if not text or any(character.isspace() for character in text):
        raise AdminError("API key 文件是空的")
    return text


def _channel_user(name: str) -> pwd.struct_passwd:
    if not USER_NAME.fullmatch(name):
        raise AdminError("不是频道用户")
    try:
        user = pwd.getpwnam(name)
    except KeyError as exc:
        raise AdminError("频道用户不存在") from exc
    if user.pw_uid < ID_START:
        raise AdminError("频道用户编号不在实验范围内")
    return user


def _safe_path(value: str) -> str:
    parts = [part for part in value.split(":") if part]
    if not parts or any(not part.startswith("/") or "\n" in part for part in parts):
        raise AdminError("PATH 不正确")
    return ":".join(parts)


def _processes() -> list[tuple[int, int, int, str]]:
    completed = subprocess.run(
        ["ps", "-axww", "-o", "pid=,ppid=,uid=,command="],
        capture_output=True,
        text=True,
        check=True,
    )
    rows = []
    for line in completed.stdout.splitlines():
        parts = line.strip().split(None, 3)
        if len(parts) < 4:
            continue
        try:
            rows.append((int(parts[0]), int(parts[1]), int(parts[2]), parts[3]))
        except ValueError:
            continue
    return rows


def _group_id(name: str) -> int | None:
    completed = subprocess.run(
        ["dscl", ".", "-read", f"/Groups/{name}", "PrimaryGroupID"],
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        return None
    for line in completed.stdout.splitlines():
        if line.startswith("PrimaryGroupID:"):
            return int(line.split(":", 1)[1].strip())
    return None


def _user_id(name: str) -> int | None:
    try:
        return pwd.getpwnam(name).pw_uid
    except KeyError:
        return None


def _real_name(name: str) -> str:
    completed = subprocess.run(
        ["dscl", ".", "-read", f"/Users/{name}", "RealName"],
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        return ""
    lines = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    if not lines:
        return ""
    if lines[0].startswith("RealName:"):
        inline = lines[0].split(":", 1)[1].strip()
        if inline:
            return inline
        return lines[1] if len(lines) > 1 else ""
    return ""


def _member(group: str, user_name: str) -> bool:
    completed = subprocess.run(
        ["dseditgroup", "-o", "checkmember", "-m", user_name, group],
        capture_output=True,
        text=True,
    )
    return completed.returncode == 0 and "yes" in completed.stdout.lower()


def _free_id(state: _State) -> int:
    used = _used_ids() | state.reserved
    for item in state.data.get("channels", {}).values():
        if isinstance(item, dict):
            for key in ("uid", "gid"):
                value = item.get(key)
                if isinstance(value, int):
                    used.add(value)
    public_gid = state.data.get("public_gid")
    if isinstance(public_gid, int):
        used.add(public_gid)
    candidate = ID_START
    while candidate in used:
        candidate += 1
    state.reserved.add(candidate)
    return candidate


def _used_ids() -> set[int]:
    used: set[int] = set()
    for kind in ("/Users", "/Groups"):
        field = "UniqueID" if kind == "/Users" else "PrimaryGroupID"
        completed = subprocess.run(
            ["dscl", ".", "-list", kind, field],
            capture_output=True,
            text=True,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).strip()
            raise AdminError(detail or "读不到本机用户编号")
        for line in completed.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[-1].isdigit():
                used.add(int(parts[-1]))
    return used


def _users_dir(path: Path) -> Path:
    resolved = path.expanduser().resolve()
    if len(resolved.parts) < 3 or resolved.parts[1] != "Users":
        raise AdminError("环境目录必须在 /Users 下面")
    return resolved


def _under(root: Path, path: Path) -> Path:
    resolved = path.expanduser().resolve()
    base = root.resolve()
    if resolved != base and base not in resolved.parents:
        raise AdminError("路径超出环境目录")
    return resolved


def _leaf(root: Path, path: Path) -> Path:
    resolved = _existing_dir(path)
    if resolved.parent != root.resolve():
        raise AdminError("路径超出环境目录")
    return resolved


def _existing_dir(path: Path) -> Path:
    resolved = _users_dir(path)
    if not resolved.is_dir():
        raise AdminError(f"目录不存在: {resolved}")
    return resolved


def _segment(name: str) -> str:
    if not name or name in {".", ".."} or "/" in name or "\0" in name or name.startswith("."):
        raise AdminError("目录名不能使用")
    return name


def _channel_id(value: str) -> str:
    if not value or "/" in value or "\n" in value or "\0" in value:
        raise AdminError("频道 id 不能使用")
    return value


def _lab(name: str) -> pwd.struct_passwd:
    try:
        return pwd.getpwnam(name)
    except KeyError as exc:
        raise AdminError("实验用户不存在") from exc


def _fail(message: str) -> int:
    sys.stderr.write(message.strip() + "\n")
    return 1


class _State:
    def __init__(self, path: Path, lab: pwd.struct_passwd) -> None:
        self.path = _users_dir(path.parent) / path.name
        if self.path.name != "env-accounts.json" or self.path.parent.name != "state":
            raise AdminError("账号记录路径不正确")
        self.lab = lab
        self.lock_fd: int | None = None
        self.reserved: set[int] = set()
        self.data: dict = {"channels": {}}

    def __enter__(self) -> _State:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.chown(self.path.parent, self.lab.pw_uid, self.lab.pw_gid)
        lock_path = self.path.with_suffix(".lock")
        self.lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        os.chown(lock_path, self.lab.pw_uid, self.lab.pw_gid)
        os.chmod(lock_path, 0o600)
        import fcntl

        fcntl.flock(self.lock_fd, fcntl.LOCK_EX)
        if self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise AdminError("环境账号记录无法读取") from exc
            if not isinstance(loaded, dict):
                raise AdminError("环境账号记录无法读取")
            channels = loaded.get("channels")
            self.data = loaded
            if not isinstance(channels, dict):
                self.data["channels"] = {}
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        try:
            if exc_type is None:
                temporary = self.path.with_suffix(".json.tmp")
                temporary.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
                os.chown(temporary, self.lab.pw_uid, self.lab.pw_gid)
                os.chmod(temporary, 0o600)
                temporary.replace(self.path)
                os.chown(self.path, self.lab.pw_uid, self.lab.pw_gid)
                os.chmod(self.path, 0o600)
        finally:
            if self.lock_fd is not None:
                os.close(self.lock_fd)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
