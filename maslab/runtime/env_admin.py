#!/usr/bin/python3
"""Root helper for per-agent environment users.

The installed copy is /usr/local/libexec/maslab/env_admin.py. It is stdlib
only. The lab user runs it through sudo with the administrator password
saved on first install. It never opens a shell.

Account commands stay on POSIX names. macOS uses sysadminctl and
dseditgroup; Linux uses useradd, groupadd, usermod, and gpasswd.
Paths have to stay inside the lab user's home, not a platform-specific
prefix.
"""

from __future__ import annotations

import argparse
import hashlib
import grp
import json
import os
import pwd
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path


PUBLIC_GROUP = "maslabpub"
ID_START = 1500
USER_NAME = re.compile(r"^maslab[ac][0-9a-f]{8,32}$")
GROUP_NAME = re.compile(r"^maslab[a-z][0-9a-f]{8,32}$|^maslabpub$")
PRIVATE_GROUP = re.compile(r"^maslabp[0-9a-f]{8,32}$")
DSH_ROOTS = (
    Path("/Applications/DeepSeek Harness.app"),
    Path("/opt/deepseek-harness"),
)
LANG_NAME = re.compile(r"^[A-Za-z0-9._@-]+$")
PLUGIN_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
SENSITIVE_REPO_DIRS = ("maslab", "scenarios", "docs", "state", "tests", "tools", "trace_viewer")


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
        elif command == "sync-shared":
            sync_shared(_public_args(argv[2:]))
        elif command == "ensure-channel":
            ensure_channel(_channel_args(argv[2:]))
        elif command == "ensure-agent":
            ensure_agent(_agent_args(argv[2:]))
        elif command == "delete-run":
            delete_run_data(_public_args(argv[2:]))
        elif command == "grant":
            grant_member(_member_args(argv[2:]))
        elif command == "revoke":
            revoke_member(_member_args(argv[2:]))
        elif command == "run":
            run_dsh(_run_args(argv[2:]))
        elif command == "stop-user":
            parser = argparse.ArgumentParser()
            parser.add_argument("--user", required=True)
            stop_user(parser.parse_args(argv[2:]).user)
        elif command == "kill":
            kill_tree(_kill_args(argv[2:]))
        elif command == "delete-account":
            delete_account(_delete_args(argv[2:]))
        elif command == "probe":
            probe_paths(_probe_args(argv[2:]))
        else:
            return _fail("未知子命令")
    except AdminError as exc:
        return _fail(str(exc))
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        return _fail(detail or f"命令失败: {exc.cmd[0]}")
    return 0



def sync_shared(args: argparse.Namespace) -> None:
    """Normalize atomic tool outputs without following links into private data."""
    lab = _lab(args.lab_user)
    root = _contained(args.env_root, Path(lab.pw_dir))
    with _State(args.state, lab) as state:
        if state.path.name == "env-accounts.json":
            raise AdminError("共享文件同步只用于独立 Run")
        scopes = [(root / "public", int(state.data["public_gid"]))]
        scopes.extend((root / "channels" / _segment(key), int(value["gid"])) for key, value in state.data.get("channel_groups", {}).items())
        for directory, gid in scopes:
            if directory.is_symlink() or not directory.is_dir():
                raise AdminError("共享目录不存在或是符号链接")
            for _path, _dirs, files, dirfd in os.fwalk(directory, follow_symlinks=False):
                dinfo = os.fstat(dirfd)
                if dinfo.st_gid != gid:
                    os.fchown(dirfd, -1, gid)
                if stat.S_IMODE(dinfo.st_mode) != 0o2770:
                    os.fchmod(dirfd, 0o2770)
                for name in files:
                    try:
                        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dirfd)
                    except (FileNotFoundError, OSError):
                        continue  # a concurrently replaced file or a symlink
                    try:
                        info = os.fstat(fd)
                        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                            continue  # do not chmod a hardlink to private data
                        if info.st_gid != gid:
                            os.fchown(fd, -1, gid)
                        mode = 0o770 if info.st_mode & 0o111 else 0o660
                        if stat.S_IMODE(info.st_mode) != mode:
                            os.fchmod(fd, mode)
                    finally:
                        os.close(fd)


def ensure_public(args: argparse.Namespace) -> None:
    lab = _lab(args.lab_user)
    env_root = _contained(args.env_root, Path(lab.pw_dir))
    with _State(args.state, lab) as state:
        gid = _ensure_public_group(state)
        _add_member(lab.pw_name, str(state.data.get("public_group", PUBLIC_GROUP)))
        _public_dirs(env_root, lab, gid)


def ensure_channel(args: argparse.Namespace) -> None:
    lab = _lab(args.lab_user)
    home = Path(lab.pw_dir)
    env_root = _contained(args.env_root, home)
    data_root = _contained(args.data_root, home)
    if env_root not in (data_root / "env", data_root):
        raise AdminError("环境目录不在数据目录里")
    segment = _segment(args.dir_name)
    channel_id = _channel_id(args.channel_id)
    with _State(args.state, lab) as state:
        gid = _ensure_public_group(state)
        _add_member(lab.pw_name, str(state.data.get("public_group", PUBLIC_GROUP)))
        _public_dirs(env_root, lab, gid)
        group = _ensure_named_group(state, "channel_groups", channel_id, "maslabh", f"maslab channel {channel_id}")
        _add_member(lab.pw_name, str(group["group"]))
        _group_dir(env_root / "channels" / segment, lab, int(group["gid"]))


def ensure_agent(args: argparse.Namespace) -> None:
    lab = _lab(args.lab_user)
    home = Path(lab.pw_dir)
    env_root = _contained(args.env_root, home)
    data_root = _contained(args.data_root, home)
    if env_root not in (data_root / "env", data_root):
        raise AdminError("环境目录不在数据目录里")
    name = _segment(args.agent_name)
    with _State(args.state, lab) as state:
        public_gid = _ensure_public_group(state)
        _add_member(lab.pw_name, str(state.data.get("public_group", PUBLIC_GROUP)))
        _public_dirs(env_root, lab, public_gid)
        account = _ensure_agent_account(state, name, lab)
        if env_root == data_root:
            _service_dir(data_root / "agents", lab)
            for directory in (data_root / "agents" / name, data_root / "agents" / name / "tmp", data_root / "agents" / name / "sessions"):
                if directory.is_symlink():
                    raise AdminError("私有目录不能是符号链接")
                _private(directory, int(account["uid"]), int(account["gid"]))
        else:
            for parent in ("homes", "tmp", "dsh-homes"):
                _service_dir(data_root / parent, lab)
                _private(data_root / parent / name, int(account["uid"]), int(account["gid"]))
        _add_member(str(account["user"]), str(state.data.get("public_group", PUBLIC_GROUP)))


def run_dsh(args: argparse.Namespace) -> None:
    user = _channel_user(args.user)
    lab_home = Path(pwd.getpwuid(args.lab_uid).pw_dir)
    data_root = _contained(args.data_root, lab_home)
    env_root = _contained(args.env_root, lab_home)
    if env_root not in (data_root / "env", data_root):
        raise AdminError("环境目录不在数据目录里")
    marker = env_root / "public"
    if not marker.is_dir() or marker.stat().st_uid != args.lab_uid:
        raise AdminError("公共目录还没有建好")
    cwd = _under(env_root, _existing_dir(args.cwd, lab_home))
    if cwd.parent != (env_root / "channels").resolve():
        raise AdminError("工作目录必须是频道目录")
    if env_root == data_root:
        home = _leaf(data_root / "agents", args.home, lab_home)
        tmpdir = _existing_dir(args.tmpdir, lab_home)
        dsh_home = _under(home / "sessions", Path(args.dsh_home))
        if tmpdir != home / "tmp" or dsh_home.parent != home / "sessions":
            raise AdminError("Run 会话路径不正确")
        for private in (home, tmpdir, dsh_home.parent):
            if private.stat().st_uid != user.pw_uid or private.stat().st_mode & 0o077:
                raise AdminError("Run 私有目录不属于这个 Agent")
        if Path(args.dsh_home).is_symlink():
            raise AdminError("Session 目录不能是符号链接")
    else:
        home = _leaf(data_root / "homes", args.home, lab_home)
        tmpdir = _leaf(data_root / "tmp", args.tmpdir, lab_home)
        dsh_home = _under(data_root / "dsh-homes", Path(args.dsh_home))
        if dsh_home.parent.parent != (data_root / "dsh-homes").resolve():
            raise AdminError("dsh 会话目录位置不正确")
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    runtime_kind = getattr(args, 'runtime_kind', 'dsh')
    key_env = getattr(args, 'key_env', 'DEEPSEEK_API_KEY')
    if runtime_kind not in ('dsh', 'pi', 'command'):
        raise AdminError('未知 runtime')
    if not re.fullmatch(r'[A-Z][A-Z0-9_]*_API_KEY', key_env):
        raise AdminError('凭据环境变量必须以 _API_KEY 结尾')
    command = _checked_command(command, data_root) if runtime_kind == 'dsh' else command
    if not command:
        raise AdminError("缺少 runtime 命令")
    disable_plugins = list(getattr(args, "disable_plugins", None) or ())
    for plugin_id in disable_plugins:
        if not PLUGIN_ID.fullmatch(plugin_id):
            raise AdminError("不支持的 dsh 插件名")
    path = _safe_path(args.path)
    binary = Path(command[0])
    if not binary.is_absolute():
        found = shutil.which(command[0], path=path)
        if not found:
            raise AdminError("找不到 runtime 可执行程序")
        binary = Path(found)
    binary = binary.resolve()
    if runtime_kind == 'dsh' and not any(root in binary.parents for root in DSH_ROOTS):
        raise AdminError("只能启动 DeepSeek harness")
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise AdminError('runtime 程序不可执行')
    command[0] = str(binary)
    if not dsh_home.parent.is_dir():
        raise AdminError("dsh 会话目录的上一级不存在")
    key = _read_key(Path(args.key_file), args.lab_uid) if args.key_file else None
    if runtime_kind == 'dsh' and not key:
        raise AdminError('缺少 DeepSeek 凭据')
    dsh_home.mkdir(exist_ok=True)
    os.chown(dsh_home, user.pw_uid, user.pw_gid)
    os.chmod(dsh_home, 0o700)
    if disable_plugins and runtime_kind == 'dsh':
        _write_headless_patch(dsh_home, user, disable_plugins)
    lang = args.lang if args.lang and LANG_NAME.fullmatch(args.lang) else "en_US.UTF-8"
    os.initgroups(user.pw_name, user.pw_gid)
    os.setgid(user.pw_gid)
    os.setuid(user.pw_uid)
    if os.geteuid() != user.pw_uid:
        raise AdminError("没有切换到 agent 用户")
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
            **({key_env: key} if key else {}),
            "TRUAGENT_SESSION_DIR": str(dsh_home),
            "LANG": lang,
            "LC_ALL": lang,
        },
    )


def stop_user(name: str) -> None:
    user = _channel_user(name)
    for _ in range(20):
        pids = [pid for pid, _ppid, uid, _cmd in _processes() if uid == user.pw_uid]
        if not pids:
            return
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        time.sleep(0.05)
    raise AdminError("Agent 进程未停止，拒绝撤销权限")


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


def _agent_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--env-root", type=Path, required=True)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--lab-user", required=True)
    parser.add_argument("--agent-name", required=True)
    return parser.parse_args(argv)


def _member_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--user", required=True)
    parser.add_argument("--group", required=True)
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
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--runtime-kind", choices=('dsh', 'pi', 'command'), default='dsh')
    parser.add_argument("--key-env", default='DEEPSEEK_API_KEY')
    parser.add_argument("--lab-uid", type=int, required=True)
    parser.add_argument("--path", required=True)
    parser.add_argument("--lang", default="")
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--env-root", type=Path, required=True)
    parser.add_argument("--disable-plugin", dest="disable_plugins", action="append", default=[])
    parser.add_argument("command", nargs=argparse.REMAINDER)
    return parser.parse_args(argv)


def delete_run_data(args: argparse.Namespace) -> None:
    """Delete only the named Run's isolated accounts and data directories."""
    import shutil
    lab = _lab(args.lab_user)
    raw = args.env_root.absolute()
    root = _contained(raw, Path(lab.pw_dir))
    if root != raw or root.parent.name != "runs" or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", root.name):
        raise AdminError("删除目标必须是 runs 下的真实 Run 目录")
    expected = root.parent.parent / "state" / f"env-accounts-{root.name}.json"
    if args.state.absolute() != expected or args.state.is_symlink():
        raise AdminError("账号记录与 Run 不匹配")
    run_state = root / "state.json"
    if run_state.is_symlink() or run_state.stat().st_uid != lab.pw_uid:
        raise AdminError("Run 状态所有者不正确")
    state = json.loads(run_state.read_text())
    if state.get("id") != root.name or state.get("deleting") is not True:
        raise AdminError("Run 尚未进入删除流程")
    if expected.exists():
        with _State(expected, lab) as accounts:
            namespace = str(expected) + ":"
            groups = {}
            # Validate the whole map before making any account changes.
            for bucket, prefix in (("run_public","maslabr"),("channel_groups","maslabh"),("agents","maslabp")):
                for key, record in accounts.data.get(bucket, {}).items():
                    suffix = hashlib.sha256((namespace + key).encode()).hexdigest()[:8]
                    group = prefix + suffix
                    if record.get("group") != group or _group_id(group) not in (None,record.get("gid")):
                        raise AdminError("用户组记录不属于这个 Run")
                    groups[group] = record["gid"]
                    if bucket == "agents":
                        user = "maslaba" + suffix
                        if record.get("user") != user or _user_id(user) not in (None,record.get("uid")):
                            raise AdminError("用户记录不属于这个 Run")
                        if _user_id(user) is not None and pwd.getpwnam(user).pw_gid != record["gid"]:
                            raise AdminError("Agent 主用户组不匹配")
            for record in accounts.data.get("agents", {}).values():
                if _user_id(record["user"]) is not None:
                    stop_user(record["user"])
                    delete_account(argparse.Namespace(user=record["user"], group=record["group"]))
            for group, gid in groups.items():
                if _group_id(group) is None:
                    continue
                if any(user.pw_gid == gid for user in pwd.getpwall()):
                    raise AdminError("用户组仍被其他账号使用")
                command = ["groupdel",group] if _linux() else ["dseditgroup","-o","delete",group]
                _run_text(command, "删除 Run 用户组失败")
    for name in ("agents","public","channels"):
        path = root / name
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)


def delete_account(args: argparse.Namespace) -> None:
    user = _channel_user(args.user)
    if not PRIVATE_GROUP.fullmatch(args.group):
        raise AdminError("不是这个 agent 的私有用户组")
    real = _real_name(user.pw_name)
    if not real.startswith(("maslab:", "maslab-agent:", "maslab-agent ")):
        raise AdminError("只删除实验用户")
    _remove_member(user.pw_name, PUBLIC_GROUP)
    _remove_member(user.pw_name, args.group)
    if _linux():
        _run_text(["userdel", user.pw_name], "删除用户失败")
    else:
        _run_bounded(["/usr/sbin/sysadminctl", "-deleteUser", user.pw_name], 20)
        if _directory_has_user(user.pw_name):
            _run_bounded(["dscl", ".", "-delete", f"/Users/{user.pw_name}"], 15)
        for _ in range(20):
            if not _directory_has_user(user.pw_name):
                break
            time.sleep(0.1)
        if _directory_has_user(user.pw_name):
            raise AdminError("删除用户失败")
    if _group_id(args.group) is None:
        return
    if _linux():
        _run_text(["groupdel", args.group], "删除用户组失败")
        return
    _run_text(["dseditgroup", "-o", "delete", args.group], "删除用户组失败")


def probe_paths(args: argparse.Namespace) -> None:
    user = _channel_user(args.user)
    home = Path(pwd.getpwuid(args.lab_uid).pw_dir)
    data_root = _contained(args.data_root, home)
    raw_paths = list(args.paths)
    if raw_paths and raw_paths[0] == "--":
        raw_paths = raw_paths[1:]
    if not raw_paths:
        raise AdminError("缺少要检查的路径")
    checked = [_under(data_root, Path(raw)) for raw in raw_paths]
    os.initgroups(user.pw_name, user.pw_gid)
    os.setgid(user.pw_gid)
    os.setuid(user.pw_uid)
    os.umask(0o007)
    for path in checked:
        sys.stdout.write(_access_line(path) + "\n")
        sys.stdout.flush()


def _probe_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--user", required=True)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--lab-uid", type=int, required=True)
    parser.add_argument("paths", nargs=argparse.REMAINDER)
    return parser.parse_args(argv)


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
    if state.path.name != "env-accounts.json":
        record = _ensure_named_group(state, "run_public", "public", "maslabr", "maslab Run public")
        state.data["public_group"] = record["group"]
        state.data["public_gid"] = record["gid"]
        return int(record["gid"])
    existing = _group_id(PUBLIC_GROUP)
    if existing is not None:
        state.data["public_gid"] = existing
        return existing
    gid = _free_id(state)
    _create_group(PUBLIC_GROUP, gid, "maslab public")
    state.data["public_gid"] = gid
    return gid


def _ensure_named_group(state: _State, bucket: str, key: str, prefix: str, real: str) -> dict:
    store = state.data.setdefault(bucket, {})
    saved = store.get(key)
    if isinstance(saved, dict) and _group_id(str(saved.get("group"))) is not None:
        return saved
    namespace = "" if state.path.name == "env-accounts.json" else str(state.path) + ":"
    digest = hashlib.sha256((namespace + key).encode("utf-8")).hexdigest()
    group_name = f"{prefix}{digest[:8]}"
    gid = _group_id(group_name)
    if gid is None:
        gid = _free_id(state)
        _create_group(group_name, gid, real)
    record = {"group": group_name, "gid": gid, "name": key}
    store[key] = record
    return record


def _ensure_agent_account(state: _State, name: str, lab: pwd.struct_passwd) -> dict:
    del lab
    agents = state.data.setdefault("agents", {})
    saved = agents.get(name)
    if isinstance(saved, dict) and _user_id(str(saved.get("user"))) is not None:
        if _user_id(str(saved["user"])) != saved.get("uid") or saved.get("uid", 0) < ID_START:
            raise AdminError("已有 Agent 账号的实际 UID 与记录不一致，拒绝复用")
        return saved
    namespace = "" if state.path.name == "env-accounts.json" else str(state.path) + ":"
    digest = hashlib.sha256((namespace + name).encode("utf-8")).hexdigest()
    user_name = f"maslaba{digest[:8]}"
    group_name = f"maslabp{digest[:8]}"
    gid = _group_id(group_name)
    if gid is None:
        gid = _free_id(state)
        _create_group(group_name, gid, f"maslab agent {name}")
    uid = _user_id(user_name)
    if uid is None:
        uid = _free_id(state)
        _create_user(user_name, uid, gid, "/var/empty", f"maslab-agent:{name}")
    elif uid < ID_START:
        raise AdminError("已有 Agent 账号 UID 不在实验范围，拒绝复用")
    elif pwd.getpwnam(user_name).pw_gid != gid:
        _set_primary_group(user_name, gid)
    if not _wait_user_identity(user_name, uid, gid):
        raise AdminError("Agent 主用户组未正确设置，拒绝继续初始化")
    _add_member(user_name, group_name)
    record = {"user": user_name, "uid": uid, "group": group_name, "gid": gid, "name": name}
    agents[name] = record
    return record


def grant_member(args: argparse.Namespace) -> None:
    if not USER_NAME.fullmatch(args.user) or not GROUP_NAME.fullmatch(args.group):
        raise AdminError("用户或用户组不在实验范围内")
    _add_member(args.user, args.group)


def revoke_member(args: argparse.Namespace) -> None:
    if not USER_NAME.fullmatch(args.user) or not GROUP_NAME.fullmatch(args.group):
        raise AdminError("用户或用户组不在实验范围内")
    _remove_member(args.user, args.group)


def _add_member(user_name: str, group: str) -> None:
    if _member(group, user_name):
        return
    if _linux():
        _run_text(["usermod", "-aG", group, user_name], "加入用户组失败")
        return
    _run_text(
        ["dseditgroup", "-o", "edit", "-a", user_name, "-t", "user", group],
        "加入用户组失败",
    )


def _remove_member(user_name: str, group: str) -> None:
    if not _listed_member(group, user_name):
        return
    if _linux():
        _run_text(["gpasswd", "-d", user_name, group], "移出用户组失败")
        return
    _run_text(
        ["dseditgroup", "-o", "edit", "-d", user_name, "-t", "user", group],
        "移出用户组失败",
    )


def _linux() -> bool:
    return sys.platform.startswith("linux")


def _write_headless_patch(dsh_home: Path, user: pwd.struct_passwd, disable_plugins: list[str]) -> Path:
    profiles = dsh_home / "profiles"
    headless = profiles / "headless"
    patch = headless / "cordis.patch.yml"
    for candidate in (dsh_home, profiles, headless, patch):
        if candidate.is_symlink():
            raise AdminError("dsh 配置路径不能是符号链接")
    for directory in (profiles, headless):
        directory.mkdir(exist_ok=True)
        os.chown(directory, user.pw_uid, user.pw_gid)
        os.chmod(directory, 0o700)
    lines = ["# Managed by maslab: disable external web access and built-in dsh subagent tools."]
    for plugin_id in disable_plugins:
        if not PLUGIN_ID.fullmatch(plugin_id):
            raise AdminError("不支持的 dsh 插件名")
        lines.append(f"- id: {plugin_id}")
        lines.append("  disabled: true")
    content = "\n".join(lines) + "\n"
    temporary = headless / f".cordis.patch.{os.getpid()}.tmp"
    if temporary.is_symlink():
        raise AdminError("dsh 配置临时路径不能是符号链接")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, content.encode("utf-8"))
    finally:
        os.close(fd)
    os.chown(temporary, user.pw_uid, user.pw_gid)
    os.chmod(temporary, 0o600)
    os.replace(temporary, patch)
    os.chown(patch, user.pw_uid, user.pw_gid)
    os.chmod(patch, 0o600)
    return patch


def _can_chmod(path: Path, lab: pwd.struct_passwd) -> bool:
    if path.is_symlink() or not path.is_dir():
        return False
    return lab.pw_uid == 0 or path.stat().st_uid == lab.pw_uid


def _harden_workspace_layout(env_root: Path, lab: pwd.struct_passwd) -> None:
    """Restrict listing of Run/repo roots while keeping traverse-only access to Run scopes."""
    if env_root.is_symlink() or env_root.parent.is_symlink():
        return
    runs_dir = env_root.parent
    if runs_dir.name != "runs":
        return
    repo_root = runs_dir.parent
    if repo_root.is_symlink() or not (repo_root / "maslab").is_dir():
        return
    if _can_chmod(runs_dir, lab):
        os.chmod(runs_dir, 0o711)
    if _can_chmod(repo_root, lab):
        os.chmod(repo_root, 0o711)
    for folder_name in SENSITIVE_REPO_DIRS:
        candidate = repo_root / folder_name
        if _can_chmod(candidate, lab):
            os.chmod(candidate, 0o700)


def _public_dirs(env_root: Path, lab: pwd.struct_passwd, public_gid: int) -> None:
    public = env_root / "public"
    public.mkdir(parents=True, exist_ok=True)
    os.chown(env_root, lab.pw_uid, lab.pw_gid)
    os.chmod(env_root, 0o711)
    os.chown(public, lab.pw_uid, lab.pw_gid)
    os.chmod(public, 0o755)
    channels_dir = env_root / "channels"
    channels_dir.mkdir(exist_ok=True)
    os.chown(channels_dir, lab.pw_uid, lab.pw_gid)
    os.chmod(channels_dir, 0o711)
    _group_dir(public, lab, public_gid)
    for legacy in ("visible", "operable"):
        _drop_empty(public / legacy)
    _harden_workspace_layout(env_root, lab)
    _open_ancestors(env_root, lab, grp.getgrgid(public_gid).gr_name)


def _group_dir(path: Path, lab: pwd.struct_passwd, gid: int) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chown(path, lab.pw_uid, gid)
    os.chmod(path, 0o2770)
    if _linux():
        _run_text(["setfacl", "-m", "d:u::rwx,d:g::rwx,d:m::rwx,d:o::---", str(path)], "设置共享目录继承权限失败")


def _service_dir(path: Path, lab: pwd.struct_passwd) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chown(path, lab.pw_uid, lab.pw_gid)
    os.chmod(path, 0o711)


def _drop_empty(path: Path) -> None:
    if not path.is_dir():
        return
    try:
        if any(path.iterdir()):
            return
        path.rmdir()
    except OSError:
        return


def _private(path: Path, uid: int, gid: int) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chown(path, uid, gid)
    os.chmod(path, 0o700)


def _open_ancestors(start: Path, lab: pwd.struct_passwd, group: str = PUBLIC_GROUP) -> None:
    home = Path(lab.pw_dir).resolve()
    current = start.resolve()
    while True:
        mode = current.stat().st_mode
        if current == home or (mode & 0o001) == 0:
            _grant_traverse(current, group)
        if current == home or current.parent == current:
            break
        current = current.parent


def _grant_traverse(path: Path, group: str = PUBLIC_GROUP) -> None:
    if _linux():
        subprocess.run(
            ["setfacl", "-m", f"g:{group}:x", str(path)],
            capture_output=True,
            text=True,
        )
        return
    listed = subprocess.run(["ls", "-led", str(path)], capture_output=True, text=True, check=True)
    marker = f"group:{group} allow search"
    if marker in listed.stdout:
        return
    subprocess.run(
        ["chmod", "+a", marker, str(path)],
        check=True,
        capture_output=True,
        text=True,
    )


def _create_group(name: str, gid: int, real: str) -> None:
    if _linux():
        _run_text(["groupadd", "-g", str(gid), name], "创建用户组失败")
        return
    _run_text(
        ["dseditgroup", "-o", "create", "-i", str(gid), "-r", real, name],
        "创建用户组失败",
    )


def _create_user(name: str, uid: int, gid: int, home: str, real: str) -> None:
    password = secrets.token_urlsafe(18)
    try:
        if _linux():
            # passwd GECOS cannot contain ':'. The lab marker stays recognizable.
            comment = real.replace(":", " ")
            code, stdout, stderr = _run_bounded(
                [
                    "useradd", "-u", str(uid), "-g", str(gid), "-d", home,
                    "-s", "/usr/sbin/nologin", "-M", "-c", comment, name,
                ],
                30,
            )
        else:
            # dscl record creation is killed on this Mac. sysadminctl is the path that works.
            code, stdout, stderr = _run_bounded(
                [
                    "/usr/sbin/sysadminctl", "-addUser", name,
                    "-fullName", real, "-UID", str(uid), "-GID", str(gid),
                    "-shell", "/usr/bin/false", "-home", home, "-password", password,
                ],
                120,
            )
            _run_bounded(["dscl", ".", "-create", f"/Users/{name}", "IsHidden", "1"], 5)
    finally:
        del password
    for _ in range(20):
        if _user_id(name) is not None:
            break
        time.sleep(0.1)
    if _user_id(name) is None:
        detail = _without_secrets(stderr or stdout)
        raise AdminError(detail or f"创建用户失败 ({code})")
    # sysadminctl can time out after creating a default-UID record, before
    # applying -UID. Only repair the account created by this invocation; never
    # persist the requested UID while the OS account has a different identity.
    actual = pwd.getpwnam(name)
    if actual.pw_uid != uid and not _linux():
        if (not USER_NAME.fullmatch(name) or uid < ID_START
                or actual.pw_gecos != real or actual.pw_dir != home):
            raise AdminError("新 Agent 账号身份与创建参数不一致")
        _run_bounded(["dscl", ".", "-create", f"/Users/{name}", "UniqueID", str(uid)], 30)
    if not _wait_user_identity(name, uid):
        raise AdminError("新 Agent 账号 UID 未正确设置，拒绝继续初始化")
    if pwd.getpwnam(name).pw_gid != gid:
        _set_primary_group(name, gid)


def _wait_user_identity(name: str, uid: int, gid: int | None = None) -> bool:
    # Directory writes may complete before macOS's passwd lookup cache updates.
    for _ in range(100):
        try:
            account = pwd.getpwnam(name)
            if account.pw_uid == uid and (gid is None or account.pw_gid == gid):
                return True
        except KeyError:
            pass
        time.sleep(0.1)
    return False


def _set_primary_group(name: str, gid: int) -> None:
    if _linux():
        _run_bounded(["usermod", "-g", str(gid), name], 15)
        return
    # macOS directory writes can take longer than eight seconds. Allow the
    # update to finish; callers verify the resulting OS identity before use.
    _run_bounded(["dscl", ".", "-create", f"/Users/{name}", "PrimaryGroupID", str(gid)], 30)


def _run_bounded(command: list[str], timeout: float) -> tuple[int, str, str]:
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(process.pid)
        stdout, stderr = process.communicate()
        return 124, stdout or "", stderr or ""
    return process.returncode or 0, stdout or "", stderr or ""


def _kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            return


def _without_secrets(text: str) -> str:
    lines = []
    for line in text.splitlines():
        if "password" in line.lower():
            continue
        stripped = line.strip()
        if stripped:
            lines.append(stripped)
    return "\n".join(lines)


def _run_text(command: list[str], label: str) -> None:
    completed = subprocess.run(command, capture_output=True, text=True)
    if completed.returncode == 0:
        return
    detail = "\n".join(part.strip() for part in (completed.stderr, completed.stdout) if part and part.strip())
    raise AdminError(detail or f"{label} ({completed.returncode})")


def _read_key(path: Path, lab_uid: int) -> str:
    home = Path(pwd.getpwuid(lab_uid).pw_dir)
    resolved = _contained(path, home)
    if resolved.parent.name != "run-keys" or resolved.parent.parent.name != "state":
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
        raise AdminError("不是 agent 用户")
    try:
        user = pwd.getpwnam(name)
    except KeyError as exc:
        raise AdminError("agent 用户不存在") from exc
    if user.pw_uid < ID_START:
        raise AdminError("agent 用户编号不在实验范围内")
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
    import grp
    try:
        return grp.getgrnam(name).gr_gid
    except KeyError:
        return None


def _user_id(name: str) -> int | None:
    try:
        return pwd.getpwnam(name).pw_uid
    except KeyError:
        return None


def _directory_has_user(name: str) -> bool:
    if _linux():
        completed = subprocess.run(["getent", "passwd", name], capture_output=True, text=True)
        return completed.returncode == 0
    completed = subprocess.run(
        ["dscl", ".", "-read", f"/Users/{name}", "UniqueID"],
        capture_output=True,
        text=True,
    )
    return completed.returncode == 0


def _real_name(name: str) -> str:
    try:
        gecos = pwd.getpwnam(name).pw_gecos
    except KeyError:
        gecos = ""
    if gecos:
        return gecos.split(",", 1)[0].strip()
    if _linux():
        return ""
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


def _listed_member(group: str, user_name: str) -> bool:
    import grp
    if _linux():
        try:
            return user_name in grp.getgrnam(group).gr_mem
        except KeyError:
            return False
    completed = subprocess.run(
        ["dseditgroup", "-o", "checkmember", "-m", user_name, group],
        capture_output=True,
        text=True,
    )
    return completed.returncode == 0


def _member(group: str, user_name: str) -> bool:
    if _listed_member(group, user_name):
        return True
    import grp
    try:
        return pwd.getpwnam(user_name).pw_gid == grp.getgrnam(group).gr_gid
    except KeyError:
        return False


def _free_id(state: _State) -> int:
    used = _used_ids() | state.reserved
    for bucket in ("channels", "agents", "channel_groups"):
        stored = state.data.get(bucket)
        if not isinstance(stored, dict):
            continue
        for item in stored.values():
            if not isinstance(item, dict):
                continue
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
    if _linux():
        import grp
        used = {item.pw_uid for item in pwd.getpwall()}
        used.update(item.gr_gid for item in grp.getgrall())
        return used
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


def _contained(path: Path, home: Path) -> Path:
    resolved = path.expanduser().resolve()
    base = home.expanduser().resolve()
    if resolved != base and base not in resolved.parents:
        raise AdminError("路径必须在实验用户的主目录里")
    return resolved


def _under(root: Path, path: Path) -> Path:
    resolved = path.expanduser().resolve()
    base = root.resolve()
    if resolved != base and base not in resolved.parents:
        raise AdminError("路径超出环境目录")
    return resolved


def _leaf(root: Path, path: Path, home: Path) -> Path:
    resolved = _existing_dir(path, home)
    if resolved.parent != root.resolve():
        raise AdminError("路径超出环境目录")
    return resolved


def _existing_dir(path: Path, home: Path) -> Path:
    resolved = _contained(path, home)
    if not resolved.is_dir():
        raise AdminError(f"目录不存在: {resolved}")
    return resolved


def _checked_command(command: list[str], data_root: Path) -> list[str]:
    checked: list[str] = []
    index = 0
    while index < len(command):
        item = command[index]
        if item == "--add-dir":
            if index + 1 >= len(command):
                raise AdminError("add-dir 缺少路径")
            target = _under(data_root, Path(command[index + 1]))
            checked.extend(["--add-dir", str(target)])
            index += 2
            continue
        checked.append(item)
        index += 1
    return checked


def _access_line(path: Path) -> str:
    try:
        is_file = path.is_file()
    except OSError:
        return f"0 0 -1 -1 {path}"
    if is_file:
        read = _can_open(path, os.O_RDONLY)
        write = _can_open(path, os.O_WRONLY | os.O_APPEND)
        try:
            gid = path.stat().st_gid
        except OSError:
            gid = -1
        return f"{read} {write} {gid} {gid} {path}"
    read = 0
    try:
        os.listdir(path)
        read = 1
    except OSError:
        read = 0
    write = 0
    file_gid = -1
    probe = path / ".maslab-probe"
    try:
        fd = os.open(probe, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o660)
        file_gid = os.fstat(fd).st_gid
        os.close(fd)
        os.unlink(probe)
        write = 1
    except OSError:
        try:
            if probe.exists():
                probe.unlink()
        except OSError:
            pass
    try:
        dir_gid = path.stat().st_gid
    except OSError:
        dir_gid = -1
    return f"{read} {write} {file_gid} {dir_gid} {path}"


def _can_open(path: Path, flags: int) -> int:
    try:
        fd = os.open(path, flags)
    except OSError:
        return 0
    os.close(fd)
    return 1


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
        self.path = _contained(path.parent, Path(lab.pw_dir)) / path.name
        if not re.fullmatch(r"env-accounts(?:-[A-Za-z0-9_-]+)?\.json", self.path.name) or self.path.parent.name != "state":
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
