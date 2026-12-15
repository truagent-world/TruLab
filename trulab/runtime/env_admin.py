#!/usr/bin/python3
from __future__ import annotations

"""Root helper for per-agent private sandboxes.

The installed copy is /usr/local/libexec/trulab/env_admin.py. It is stdlib
only. The lab user runs it through sudo with the administrator password
saved on first install. It never opens a shell.

Account commands stay on POSIX names. macOS uses sysadminctl and
dseditgroup; Linux uses useradd, groupadd, usermod, and gpasswd.
Controller paths stay in the lab user's home. On macOS only the live
sandbox tree can also use an owner-checked direct child of /Users/Shared.

Each agent gets one OS account, one private group, and one sandbox under
env_root/sandboxes. Readonly workspaces live under env_root/workspaces_ro
and are projected with per-agent read-only ACLs. Shared workspaces live under
env_root/workspaces_shared and are projected with per-agent read+write
inherited ACLs, so no polling repair daemon is needed. Other agent accounts get
no access to these trees.
"""

import argparse
import fcntl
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


ID_START = 1500
USER_NAME = re.compile(r"^trulaba[0-9a-f]{8,32}$")
PRIVATE_GROUP = re.compile(r"^trulabp[0-9a-f]{8,32}$")
DSH_ROOTS = (
    Path("/Applications/DeepSeek Harness.app"),
    Path("/opt/deepseek-harness"),
)
LANG_NAME = re.compile(r"^[A-Za-z0-9._@-]+$")
PLUGIN_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
# trulab stays 0755/0644. Agents execute runtime/tools.py by that known path.
# Locking the package to 0700 makes the helper unreachable after every ensure_agent.
SENSITIVE_REPO_DIRS = ("scenarios", "docs", "state", "tests", "tools", "trace_viewer")
CONTROLLER_PRIVATE = ("world", ".events", "state.json", "artifacts")
SANDBOX_CHILDREN = ("workspaces", "tmp", "sessions")
COMMANDS = (
    "ensure-agent",
    "stage-workspace-ro",
    "stage-workspace-shared",
    "stage-workspace-copy",
    "run",
    "stop-user",
    "kill",
    "delete-account",
    "delete-run",
    "probe",
)


class AdminError(RuntimeError):
    pass


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return _fail("Missing subcommand")
    command = argv[1]
    if command not in COMMANDS:
        return _fail("Unknown subcommand")
    if os.geteuid() != 0:
        return _fail("Environment administration requires root")
    try:
        _dispatch(command, argv[2:])
    except AdminError as exc:
        return _fail(str(exc))
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        return _fail(detail or "Command failed: %s" % (exc.cmd[0],))
    return 0


def _dispatch(command: str, argv: list[str]) -> None:
    if command == "ensure-agent":
        ensure_agent(_agent_args(argv))
    elif command == "stage-workspace-ro":
        stage_workspace_ro(_stage_ro_args(argv))
    elif command == "stage-workspace-shared":
        stage_workspace_shared(_stage_shared_args(argv))
    elif command == "stage-workspace-copy":
        stage_workspace_copy(_stage_copy_args(argv))
    elif command == "run":
        run_dsh(_run_args(argv))
    elif command == "stop-user":
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument("--user", required=True)
        stop_user(parser.parse_args(argv).user)
    elif command == "kill":
        kill_tree(_kill_args(argv))
    elif command == "delete-account":
        delete_account(_delete_args(argv))
    elif command == "delete-run":
        delete_run_data(_scope_args(argv))
    elif command == "probe":
        probe_paths(_probe_args(argv))
    else:
        raise AdminError("Unknown subcommand")


def _runtime_root(path: Path, lab: pwd.struct_passwd) -> Path:
    """Permit only the operator's private web runtime directory outside home."""
    if (sys.platform == "darwin" and path.parent == Path("/Users/Shared")
            and re.fullmatch(rf"\.trulab-{lab.pw_uid}-[a-z0-9_]{{8,32}}", path.name)):
        info = path.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != lab.pw_uid
                or stat.S_IMODE(info.st_mode) != 0o711 or path.resolve() != path):
            raise AdminError("Invalid web sandbox directory")
        return path
    return _contained(path, Path(lab.pw_dir))


def ensure_agent(args: argparse.Namespace) -> None:
    lab = _lab(args.lab_user)
    env_root = _runtime_root(args.env_root, lab)
    data_root = _runtime_root(args.data_root, lab)
    if env_root not in (data_root / "env", data_root):
        raise AdminError("Environment directory is not inside the data directory")
    name = _segment(args.agent_name)
    with _State(args.state, lab) as state:
        account = _ensure_agent_account(state, name, lab)
    _publish_sandbox(env_root, name, lab, str(account["user"]), int(account["gid"]))


def stage_workspace_ro(args: argparse.Namespace) -> None:
    lab = _lab(args.lab_user)
    home = Path(lab.pw_dir)
    env_root = _runtime_root(args.env_root, lab)
    ws_id = _segment(args.ws_id)
    src = _contained(args.src, home) if args.src is not None else None
    with _State(args.state, lab) as state:
        users = [_recorded_user(state, name) for name in _agent_names(args)]
    _publish_readonly(env_root, ws_id, src, users, lab)


def stage_workspace_shared(args: argparse.Namespace) -> None:
    lab = _lab(args.lab_user)
    home = Path(lab.pw_dir)
    env_root = _runtime_root(args.env_root, lab)
    ws_id = _segment(args.ws_id)
    src = _contained(args.src, home) if args.src is not None else None
    with _State(args.state, lab) as state:
        users = [_recorded_user(state, name) for name in _agent_names(args)]
    _publish_shared(env_root, ws_id, src, users, lab)


def stage_workspace_copy(args: argparse.Namespace) -> None:
    lab = _lab(args.lab_user)
    home = Path(lab.pw_dir)
    env_root = _runtime_root(args.env_root, lab)
    ws_id = _segment(args.ws_id)
    agent_name = _segment(args.agent_name)
    src = _contained(args.src, home) if args.src is not None else None
    with _State(args.state, lab) as state:
        record = _recorded_agent(state, agent_name)
    _publish_workspace_copy(
        env_root,
        agent_name,
        ws_id,
        src,
        lab,
        str(record["user"]),
        int(record["gid"]),
    )


def run_dsh(args: argparse.Namespace) -> None:
    user = _require_agent_user(args.user)
    lab = pwd.getpwuid(args.lab_uid)
    data_root = _runtime_root(args.data_root, lab)
    env_root = _runtime_root(args.env_root, lab)
    if env_root not in (data_root / "env", data_root):
        raise AdminError("Environment directory is not inside the data directory")
    sandbox = _leaf(env_root / "sandboxes", args.home, env_root)
    if sandbox.is_symlink():
        raise AdminError("Sandbox cannot be a symlink")
    cwd = _existing_dir(args.cwd, env_root)
    if cwd != sandbox:
        raise AdminError("Working directory must be the Agent sandbox")
    tmpdir = _existing_dir(args.tmpdir, env_root)
    dsh_home = _under(sandbox / "sessions", Path(args.dsh_home))
    if tmpdir != sandbox / "tmp" or dsh_home.parent != (sandbox / "sessions").resolve():
        raise AdminError("Run session path is incorrect")
    if Path(args.dsh_home).is_symlink() or tmpdir.is_symlink() or (sandbox / "sessions").is_symlink():
        raise AdminError("Session directory cannot be a symlink")
    sandbox_gid = _private_tree_gid(sandbox, user, args.lab_uid)
    _private_tree_gid(tmpdir, user, args.lab_uid)
    _private_tree_gid(sandbox / "sessions", user, args.lab_uid)
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    runtime_kind = getattr(args, 'runtime_kind', 'dsh')
    key_env = getattr(args, 'key_env', 'DEEPSEEK_API_KEY')
    if runtime_kind not in ('dsh', 'pi', 'command'):
        raise AdminError('Unknown runtime')
    if not re.fullmatch(r'[A-Z][A-Z0-9_]*_API_KEY', key_env):
        raise AdminError('Credential environment variable must end with _API_KEY')
    command = _checked_command(command, env_root, sandbox) if runtime_kind == 'dsh' else command
    if not command:
        raise AdminError("Missing runtime command")
    disable_plugins = list(getattr(args, "disable_plugins", None) or ())
    for plugin_id in disable_plugins:
        if not PLUGIN_ID.fullmatch(plugin_id):
            raise AdminError("Unsupported dsh plugin name")
    path = _safe_path(args.path)
    binary = Path(command[0])
    if not binary.is_absolute():
        found = shutil.which(command[0], path=path)
        if not found:
            raise AdminError("Runtime executable not found")
        binary = Path(found)
    binary = binary.resolve()
    if runtime_kind == 'dsh' and not any(root in binary.parents for root in DSH_ROOTS):
        raise AdminError("Only the DeepSeek harness can be launched")
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise AdminError('Runtime program is not executable')
    command[0] = str(binary)
    if not dsh_home.parent.is_dir():
        raise AdminError("Parent of the dsh session directory does not exist")
    key = _read_key(Path(args.key_file), args.lab_uid) if args.key_file else None
    if runtime_kind == 'dsh' and not key:
        raise AdminError('Missing DeepSeek credentials')
    previous = os.umask(0o077)
    try:
        dsh_home.mkdir(exist_ok=True)
    finally:
        os.umask(previous)
    _apply_private(dsh_home, lab, user.pw_name, sandbox_gid)
    dsh_model = getattr(args, "dsh_model", None)
    if (disable_plugins or dsh_model) and runtime_kind == 'dsh':
        _write_headless_patch(dsh_home, user, disable_plugins, dsh_model)
    lang = args.lang if args.lang and LANG_NAME.fullmatch(args.lang) else "en_US.UTF-8"
    os.initgroups(user.pw_name, user.pw_gid)
    os.setgid(user.pw_gid)
    os.setuid(user.pw_uid)
    if os.geteuid() != user.pw_uid:
        raise AdminError("Did not switch to the agent user")
    os.umask(0o007)
    os.chdir(cwd)
    os.execve(
        str(binary),
        command,
        {
            "PATH": path,
            "HOME": str(sandbox),
            "TMPDIR": str(tmpdir),
            "DSH_HOME": str(dsh_home),
            **({key_env: key} if key else {}),
            "TRULAB_SESSION_DIR": str(dsh_home),
            "LANG": lang,
            "LC_ALL": lang,
        },
    )


def stop_user(name: str) -> None:
    user = _require_agent_user(name)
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
    raise AdminError("Agent process did not stop; refusing to revoke permissions")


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


def delete_run_data(args: argparse.Namespace) -> None:
    """Delete only the named Run's agent accounts, sandboxes, and readonly projections."""
    lab = _lab(args.lab_user)
    raw = args.env_root.absolute()
    root = _contained(raw, Path(lab.pw_dir))
    if root != raw or root.parent.name != "runs" or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", root.name):
        raise AdminError("Deletion target must be a real Run directory under runs")
    expected = root.parent.parent / "state" / ("env-accounts-%s.json" % root.name)
    if args.state.absolute() != expected or args.state.is_symlink():
        raise AdminError("Account record does not match the Run")
    run_state = root / "state.json"
    try:
        info = run_state.stat()
    except OSError as exc:
        raise AdminError("Run state owner is incorrect") from exc
    if run_state.is_symlink() or info.st_uid != lab.pw_uid:
        raise AdminError("Run state owner is incorrect")
    state = json.loads(run_state.read_text(encoding="utf-8"))
    if state.get("id") != root.name or state.get("deleting") is not True:
        raise AdminError("Run has not entered deletion")
    if expected.exists():
        with _State(expected, lab) as accounts:
            namespace = str(expected) + ":"
            groups = {}
            agents = accounts.data.get("agents", {})
            if not isinstance(agents, dict):
                raise AdminError("User record does not belong to this Run")
            for key, record in agents.items():
                if not isinstance(record, dict):
                    raise AdminError("User record does not belong to this Run")
                suffix = hashlib.sha256((namespace + key).encode()).hexdigest()[:8]
                group = "trulabp" + suffix
                user = "trulaba" + suffix
                if record.get("group") != group or _group_id(group) not in (None, record.get("gid")):
                    raise AdminError("User group record does not belong to this Run")
                groups[group] = record["gid"]
                if record.get("user") != user or _user_id(user) not in (None, record.get("uid")):
                    raise AdminError("User record does not belong to this Run")
                if _user_id(user) is not None and pwd.getpwnam(user).pw_gid != record["gid"]:
                    raise AdminError("Agent primary group does not match")
            for record in agents.values():
                if _user_id(record["user"]) is not None:
                    stop_user(record["user"])
                    delete_account(argparse.Namespace(user=record["user"], group=record["group"]))
            for group, gid in groups.items():
                if _group_id(group) is None:
                    continue
                if any(item.pw_gid == gid for item in pwd.getpwall()):
                    raise AdminError("User group is still used by other accounts")
                command = ["groupdel", group] if _linux() else ["dseditgroup", "-o", "delete", group]
                _run_text(command, "Failed to delete Run user group")
    for name in ("sandboxes", "workspaces_ro", "workspaces_shared"):
        path = root / name
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)


def delete_account(args: argparse.Namespace) -> None:
    user = _require_agent_user(args.user)
    if not PRIVATE_GROUP.fullmatch(args.group):
        raise AdminError("Not this agent's private group")
    real = _real_name(user.pw_name)
    # Historical GECOS used a colon. useradd never receives that form.
    if not real.startswith(("trulab:", "trulab-agent:", "trulab-agent ")):
        raise AdminError("Only experiment users can be deleted")
    _remove_member(user.pw_name, args.group)
    if _linux():
        _run_text(["userdel", user.pw_name], "Failed to delete user")
    else:
        _run_bounded(["/usr/sbin/sysadminctl", "-deleteUser", user.pw_name], 20)
        if _directory_has_user(user.pw_name):
            _run_bounded(["dscl", ".", "-delete", "/Users/%s" % user.pw_name], 15)
        for _ in range(20):
            if not _directory_has_user(user.pw_name):
                break
            time.sleep(0.1)
        if _directory_has_user(user.pw_name):
            raise AdminError("Failed to delete user")
    if _group_id(args.group) is None:
        return
    if _linux():
        _run_text(["groupdel", args.group], "Failed to delete user group")
        return
    _run_text(["dseditgroup", "-o", "delete", args.group], "Failed to delete user group")


def probe_paths(args: argparse.Namespace) -> None:
    user = _require_agent_user(args.user)
    home = Path(pwd.getpwuid(args.lab_uid).pw_dir)
    data_root = _contained(args.data_root, home)
    raw_paths = list(args.paths)
    if raw_paths and raw_paths[0] == "--":
        raw_paths = raw_paths[1:]
    if not raw_paths:
        raise AdminError("Missing paths to check")
    checked = [_under(data_root, Path(raw)) for raw in raw_paths]
    os.initgroups(user.pw_name, user.pw_gid)
    os.setgid(user.pw_gid)
    os.setuid(user.pw_uid)
    os.umask(0o007)
    for path in checked:
        sys.stdout.write(_access_line(path) + "\n")
        sys.stdout.flush()


def _scope_args(argv: list[str]) -> argparse.Namespace:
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


def _stage_ro_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--env-root", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--lab-user", required=True)
    parser.add_argument("--ws-id", required=True)
    parser.add_argument("--src", type=Path)
    parser.add_argument("--agents", default="")
    parser.add_argument("--agent", action="append", default=[])
    return parser.parse_args(argv)


def _stage_shared_args(argv: list[str]) -> argparse.Namespace:
    return _stage_ro_args(argv)


def _stage_copy_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--env-root", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--lab-user", required=True)
    parser.add_argument("--ws-id", required=True)
    parser.add_argument("--agent-name", required=True)
    parser.add_argument("--src", type=Path)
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
    parser.add_argument("--dsh-model", choices=("deepseek-flash", "deepseek-v4-pro"))
    parser.add_argument("--disable-plugin", dest="disable_plugins", action="append", default=[])
    parser.add_argument("command", nargs=argparse.REMAINDER)
    return parser.parse_args(argv)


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


def _agent_names(args: argparse.Namespace) -> list[str]:
    names = []
    raw_agents = getattr(args, "agents", "") or ""
    if raw_agents:
        names.extend(raw_agents.split(","))
    names.extend(getattr(args, "agent", []) or [])
    cleaned = []
    for name in names:
        text = name.strip()
        if text:
            cleaned.append(_segment(text))
    return list(dict.fromkeys(cleaned))


def _recorded_agent(state: "_State", name: str) -> dict:
    agents = state.data.get("agents")
    record = agents.get(name) if isinstance(agents, dict) else None
    if not isinstance(record, dict) or not USER_NAME.fullmatch(str(record.get("user") or "")):
        raise AdminError("System user for agent %s is not set up yet" % name)
    if not isinstance(record.get("gid"), int):
        raise AdminError("System user for agent %s is not set up yet" % name)
    return record


def _recorded_user(state: "_State", name: str) -> str:
    return str(_recorded_agent(state, name)["user"])


def _ensure_agent_account(state: "_State", name: str, lab: pwd.struct_passwd) -> dict:
    del lab
    agents = state.data.setdefault("agents", {})
    saved = agents.get(name)
    if isinstance(saved, dict) and _user_id(str(saved.get("user"))) is not None:
        return saved
    namespace = "" if state.path.name == "env-accounts.json" else str(state.path) + ":"
    digest = hashlib.sha256((namespace + name).encode("utf-8")).hexdigest()
    user_name = "trulaba%s" % digest[:8]
    group_name = "trulabp%s" % digest[:8]
    # UID/GID allocation is host-wide. The state lock only covers one Run.
    with open("/var/run/trulab-accounts.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        gid = _group_id(group_name)
        if gid is None:
            gid = _free_id(state)
            _create_group(group_name, gid, "trulab agent %s" % name)
        uid = _user_id(user_name)
        if uid is None:
            uid = _free_id(state)
            _create_user(user_name, uid, gid, "/var/empty", _agent_comment(name))
        elif pwd.getpwnam(user_name).pw_gid != gid:
            _set_primary_group(user_name, gid)
    _add_member(user_name, group_name)
    record = {"user": user_name, "uid": uid, "group": group_name, "gid": gid, "name": name}
    agents[name] = record
    return record


def _agent_comment(name: str) -> str:
    comment = "trulab-agent %s" % name
    if ":" in comment:
        raise AdminError("useradd comment cannot contain a colon")
    return comment


def _useradd_argv(name: str, uid: int, gid: int, home: str, real: str) -> list[str]:
    comment = real.replace(":", " ")
    if ":" in comment:
        raise AdminError("useradd comment cannot contain a colon")
    return [
        "useradd", "-u", str(uid), "-g", str(gid), "-d", home,
        "-s", "/usr/sbin/nologin", "-M", "-c", comment, name,
    ]


def _publish_sandbox(env_root: Path, agent_name: str, lab: pwd.struct_passwd, agent_user: str, agent_gid: int) -> Path:
    if env_root.is_symlink():
        raise AdminError("Environment directory cannot be a symlink")
    _traverse_only(env_root, lab)
    sandboxes = env_root / "sandboxes"
    _traverse_only(sandboxes, lab)
    sandbox = sandboxes / agent_name
    if sandbox.is_symlink():
        raise AdminError("Sandbox cannot be a symlink")
    sandbox.mkdir(mode=0o770, exist_ok=True)
    children = [sandbox]
    for name in SANDBOX_CHILDREN:
        child = sandbox / name
        if child.is_symlink():
            raise AdminError("Sandbox subdirectory cannot be a symlink")
        child.mkdir(mode=0o770, exist_ok=True)
        children.append(child)
    for path in children:
        _apply_private(path, lab, agent_user, agent_gid)
    _lock_controller_private(env_root, lab)
    _harden_workspace_layout(env_root, lab)
    return sandbox


def _publish_readonly(
    env_root: Path,
    ws_id: str,
    src: Path | None,
    user_names: list[str],
    lab: pwd.struct_passwd,
) -> Path:
    if env_root.is_symlink():
        raise AdminError("Environment directory cannot be a symlink")
    _traverse_only(env_root, lab)
    root = env_root / "workspaces_ro"
    _traverse_only(root, lab)
    dest = root / ws_id

    def fill(staging: Path) -> None:
        _apply_readonly_tree(staging, lab, user_names)

    _replace_with_tree(dest, src, fill)
    _lock_controller_private(env_root, lab)
    _harden_workspace_layout(env_root, lab)
    return dest


def _publish_shared(
    env_root: Path,
    ws_id: str,
    src: Path | None,
    user_names: list[str],
    lab: pwd.struct_passwd,
) -> Path:
    """Materialize a shared writable workspace with zero-polling ACL inheritance."""
    if env_root.is_symlink():
        raise AdminError("Environment directory cannot be a symlink")
    _traverse_only(env_root, lab)
    root = env_root / "workspaces_shared"
    _traverse_only(root, lab)
    dest = root / ws_id

    def fill(staging: Path) -> None:
        _apply_shared_tree(staging, lab, user_names)

    _replace_with_tree(dest, src, fill)
    _lock_controller_private(env_root, lab)
    _harden_workspace_layout(env_root, lab)
    return dest


def _publish_workspace_copy(
    env_root: Path,
    agent_name: str,
    ws_id: str,
    src: Path | None,
    lab: pwd.struct_passwd,
    agent_user: str,
    agent_gid: int,
) -> Path:
    sandbox = env_root / "sandboxes" / agent_name
    workspaces = sandbox / "workspaces"
    if sandbox.is_symlink() or workspaces.is_symlink() or not workspaces.is_dir():
        raise AdminError("Sandbox is not set up yet")
    dest = workspaces / ws_id

    def fill(staging: Path) -> None:
        _apply_private_tree(staging, lab, agent_user, agent_gid)

    _replace_with_tree(dest, src, fill)
    return dest


def _replace_with_tree(dest: Path, src: Path | None, fill) -> None:
    parent = dest.parent
    if parent.is_symlink() or not parent.is_dir():
        raise AdminError("Target parent directory cannot be a symlink")
    staging = parent / (".%s.%s.staging" % (dest.name, os.getpid()))
    _remove_tree(staging)
    try:
        if src is None:
            staging.mkdir(mode=0o700)
            os.chmod(staging, 0o700)
        else:
            _safe_copy_tree(src, staging)
        fill(staging)
        if dest.is_symlink():
            raise AdminError("Target cannot be a symlink")
        if dest.exists():
            _remove_tree(dest)
        staging.rename(dest)
    except Exception:
        _remove_tree(staging)
        raise


def _safe_copy_tree(src: Path, dst: Path) -> None:
    source = _real_dir_without_symlinks(src)
    if dst.exists() or dst.is_symlink():
        raise AdminError("Target already exists")
    dst.mkdir(mode=0o700)
    os.chmod(dst, 0o700)
    for dirpath, dirnames, filenames in os.walk(source, followlinks=False):
        current = Path(dirpath)
        if current.is_symlink():
            raise AdminError("Refusing symlinks")
        relative = current.relative_to(source)
        if any(not _safe_component(part) for part in relative.parts):
            raise AdminError("Path traversal")
        target_dir = dst.joinpath(*relative.parts) if relative.parts else dst
        _assert_under(dst, target_dir)
        kept = []
        for name in dirnames:
            if not _safe_component(name):
                raise AdminError("Path traversal")
            child = current / name
            if child.is_symlink():
                raise AdminError("Refusing symlinks")
            if not child.is_dir():
                raise AdminError("Refusing non-regular directory")
            dest_child = target_dir / name
            _assert_under(dst, dest_child)
            dest_child.mkdir(mode=0o700)
            os.chmod(dest_child, 0o700)
            kept.append(name)
        dirnames[:] = kept
        for name in filenames:
            if not _safe_component(name):
                raise AdminError("Path traversal")
            file_path = current / name
            if file_path.is_symlink() or not stat.S_ISREG(file_path.lstat().st_mode):
                raise AdminError("Refusing symlinks or non-regular files")
            dest_file = target_dir / name
            _assert_under(dst, dest_file)
            _copy_regular_file(file_path, dest_file)


def _real_dir_without_symlinks(src: Path) -> Path:
    """Return the real source directory.

    Ancestor symlinks such as ``/var`` -> ``/private/var`` are resolved.
    ``..`` and a symlink at the source path itself are rejected. Symlinks
    inside the tree are rejected by the copy walk.
    """
    raw = src.expanduser()
    if not raw.is_absolute():
        raw = Path.cwd() / raw
    if any(part == ".." for part in raw.parts):
        raise AdminError("Path traversal")
    if raw.is_symlink():
        raise AdminError("Refusing symlinks")
    resolved = raw.resolve()
    if resolved.is_symlink() or not resolved.is_dir():
        raise AdminError("Source path must be a directory")
    return resolved


def _safe_component(name: str) -> bool:
    return bool(name) and name not in {".", ".."} and "/" not in name and "\0" not in name


def _assert_under(root: Path, path: Path) -> Path:
    base = root.resolve()
    if path.exists() or path.is_symlink():
        resolved = path.resolve()
    else:
        resolved = path.parent.resolve() / path.name
    if resolved != base and base not in resolved.parents:
        raise AdminError("Path escapes target directory")
    return resolved


def _copy_regular_file(src: Path, dst: Path) -> None:
    if dst.exists() or dst.is_symlink():
        raise AdminError("Target already exists")
    try:
        in_fd = os.open(str(src), os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        raise AdminError("Refusing symlinks or non-regular files") from exc
    try:
        info = os.fstat(in_fd)
        if not stat.S_ISREG(info.st_mode):
            raise AdminError("Refusing symlinks or non-regular files")
        try:
            out_fd = os.open(str(dst), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except OSError as exc:
            raise AdminError("Refusing symlinks or non-regular files") from exc
        try:
            while True:
                chunk = os.read(in_fd, 1024 * 1024)
                if not chunk:
                    break
                view = memoryview(chunk)
                while view:
                    written = os.write(out_fd, view)
                    view = view[written:]
        finally:
            os.close(out_fd)
    finally:
        os.close(in_fd)
    os.chmod(dst, 0o600)


def _remove_tree(path: Path) -> None:
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink() or path.is_file():
        path.unlink()
        return
    shutil.rmtree(path)


def _traverse_only(path: Path, lab: pwd.struct_passwd) -> None:
    if path.is_symlink():
        raise AdminError("Directory cannot be a symlink")
    path.mkdir(parents=True, exist_ok=True)
    os.chown(path, lab.pw_uid, lab.pw_gid)
    os.chmod(path, 0o711)


def _private_dir_mode() -> int:
    return 0o2770


def _apply_private(path: Path, lab: pwd.struct_passwd, agent_user: str, agent_gid: int) -> None:
    if path.is_symlink():
        raise AdminError("Refusing symlinks")
    is_dir = path.is_dir()
    os.chown(path, lab.pw_uid, agent_gid)
    os.chmod(path, _private_dir_mode() if is_dir else 0o660)
    _clear_acl(path)
    for command in _private_acl_commands(path, lab.pw_name, agent_user, is_dir):
        _run_text(command, "Failed to set sandbox ACL")


def _apply_private_tree(root: Path, lab: pwd.struct_passwd, agent_user: str, agent_gid: int) -> None:
    for directory, files in _iter_tree(root):
        _apply_private(directory, lab, agent_user, agent_gid)
        for name in files:
            _apply_private(directory / name, lab, agent_user, agent_gid)


def _apply_readonly_tree(root: Path, lab: pwd.struct_passwd, user_names: list[str]) -> None:
    readers = list(dict.fromkeys(user_names))
    for directory, files in _iter_tree(root):
        _own_readonly(directory, lab, True)
        for reader in readers:
            _run_text(_readonly_acl_command(directory, reader, True), "Failed to set read-only ACL")
        for name in files:
            file_path = directory / name
            _own_readonly(file_path, lab, False)
            for reader in readers:
                _run_text(_readonly_acl_command(file_path, reader, False), "Failed to set read-only ACL")


def _own_readonly(path: Path, lab: pwd.struct_passwd, is_dir: bool) -> None:
    if path.is_symlink():
        raise AdminError("Refusing symlinks")
    os.chown(path, lab.pw_uid, lab.pw_gid)
    os.chmod(path, 0o700 if is_dir else 0o600)
    _clear_acl(path)


def _apply_shared_tree(root: Path, lab: pwd.struct_passwd, user_names: list[str]) -> None:
    """Own the tree as ``lab`` and grant every authorized agent read+write ACLs.

    Directories receive inheritable ACLs so files an agent creates later stay
    writable by the other authorized agents without any background repair loop.
    Files receive the same rights without inheritance flags.
    """
    writers = list(dict.fromkeys([lab.pw_name, *user_names]))
    for directory, files in _iter_tree(root):
        _own_shared(directory, lab, True)
        for writer in writers:
            for command in _shared_acl_commands(directory, writer, True):
                _run_text(command, "Failed to set shared workspace ACL")
        for name in files:
            file_path = directory / name
            _own_shared(file_path, lab, False)
            for writer in writers:
                for command in _shared_acl_commands(file_path, writer, False):
                    _run_text(command, "Failed to set shared workspace ACL")


def _own_shared(path: Path, lab: pwd.struct_passwd, is_dir: bool) -> None:
    if path.is_symlink():
        raise AdminError("Refusing symlinks")
    os.chown(path, lab.pw_uid, lab.pw_gid)
    os.chmod(path, 0o700 if is_dir else 0o600)
    _clear_acl(path)


_SHARED_ACL_DIR_RIGHTS = (
    "read,write,delete,append,add_file,add_subdirectory,delete_child,search,list,"
    "readattr,writeattr,readextattr,writeextattr,readsecurity,file_inherit,directory_inherit"
)
_SHARED_ACL_FILE_RIGHTS = (
    "read,write,delete,append,add_file,add_subdirectory,delete_child,search,list,"
    "readattr,writeattr,readextattr,writeextattr,readsecurity"
)


def _shared_acl_commands(path: Path, user_name: str, is_dir: bool) -> list[list[str]]:
    """Return ACL commands granting one writer access to a shared workspace path."""
    if _linux():
        mode = "rwX"
        commands = [["setfacl", "-m", "u:%s:%s" % (user_name, mode), str(path)]]
        if is_dir:
            commands.append(["setfacl", "-d", "-m", "u:%s:%s" % (user_name, mode), str(path)])
        return commands
    rights = _SHARED_ACL_DIR_RIGHTS if is_dir else _SHARED_ACL_FILE_RIGHTS
    return [["chmod", "+a", "user:%s allow %s" % (user_name, rights), str(path)]]


def _readonly_acl_command(path: Path, user_name: str, is_dir: bool) -> list[str]:
    if _linux():
        bits = "r-x" if is_dir else "r--"
        return ["setfacl", "-m", "u:%s:%s" % (user_name, bits), str(path)]
    if is_dir:
        rights = "read,execute,list,search,readattr,readextattr"
    else:
        rights = "read,readattr,readextattr"
    return ["chmod", "+a", "user:%s allow %s" % (user_name, rights), str(path)]


def _private_acl_commands(path: Path, lab_user: str, agent_user: str, is_dir: bool) -> list[list[str]]:
    users = list(dict.fromkeys([lab_user, agent_user]))
    if _linux():
        access = ",".join("u:%s:rwx" % name for name in users)
        commands = [["setfacl", "-m", access, str(path)]]
        if is_dir:
            commands.append(["setfacl", "-d", "-m", access, str(path)])
        return commands
    if is_dir:
        rights = (
            "read,write,execute,delete,append,add_file,add_subdirectory,list,search,"
            "readattr,writeattr,readextattr,writeextattr,file_inherit,directory_inherit"
        )
    else:
        rights = "read,write,append,readattr,writeattr,readextattr,writeextattr"
    return [["chmod", "+a", "user:%s allow %s" % (name, rights), str(path)] for name in users]


def _clear_acl(path: Path) -> None:
    if _linux():
        _run_text(["setfacl", "-b", str(path)], "Failed to clear ACL")
        return
    _run_text(["chmod", "-N", str(path)], "Failed to clear ACL")


def _iter_tree(root: Path):
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        if current.is_symlink():
            raise AdminError("Refusing symlinks")
        kept = []
        for name in dirnames:
            if not _safe_component(name):
                raise AdminError("Path traversal")
            child = current / name
            if child.is_symlink():
                raise AdminError("Refusing symlinks")
            if not child.is_dir():
                raise AdminError("Refusing non-regular directory")
            kept.append(name)
        dirnames[:] = kept
        safe_files = []
        for name in filenames:
            if not _safe_component(name):
                raise AdminError("Path traversal")
            file_path = current / name
            if file_path.is_symlink() or not stat.S_ISREG(file_path.lstat().st_mode):
                raise AdminError("Refusing symlinks or non-regular files")
            safe_files.append(name)
        yield current, safe_files


def _lock_controller_private(env_root: Path, lab: pwd.struct_passwd) -> None:
    for name in CONTROLLER_PRIVATE:
        path = env_root / name
        if not path.exists() and not path.is_symlink():
            continue
        if path.is_symlink():
            raise AdminError("Control-plane directory cannot be a symlink")
        if os.geteuid() != 0 and not _can_chmod(path, lab) and not (path.is_file() and path.stat().st_uid == lab.pw_uid):
            continue
        os.chown(path, lab.pw_uid, lab.pw_gid)
        os.chmod(path, 0o700 if path.is_dir() else 0o600)


def _private_tree_gid(path: Path, user: pwd.struct_passwd, lab_uid: int) -> int:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise AdminError("Sandbox does not belong to this Agent")
    if info.st_uid != lab_uid or stat.S_IMODE(info.st_mode) & 0o007:
        raise AdminError("Sandbox is accessible to other users")
    try:
        group_name = grp.getgrgid(info.st_gid).gr_name
    except KeyError as exc:
        raise AdminError("Sandbox does not belong to this Agent") from exc
    if not PRIVATE_GROUP.fullmatch(group_name) or not _member(group_name, user.pw_name):
        raise AdminError("Sandbox does not belong to this Agent")
    return info.st_gid


def _linux() -> bool:
    return sys.platform.startswith("linux")


def _add_member(user_name: str, group: str) -> None:
    if _member(group, user_name):
        return
    if _linux():
        _run_text(["usermod", "-aG", group, user_name], "Failed to add user to group")
        return
    _run_text(
        ["dseditgroup", "-o", "edit", "-a", user_name, "-t", "user", group],
        "Failed to add user to group",
    )


def _remove_member(user_name: str, group: str) -> None:
    if not _listed_member(group, user_name):
        return
    if _linux():
        _run_text(["gpasswd", "-d", user_name, group], "Failed to remove user from group")
        return
    _run_text(
        ["dseditgroup", "-o", "edit", "-d", user_name, "-t", "user", group],
        "Failed to remove user from group",
    )


def _write_headless_patch(dsh_home: Path, user: pwd.struct_passwd, disable_plugins: list[str], model: str | None = None) -> Path:
    profiles = dsh_home / "profiles"
    headless = profiles / "headless"
    patch = headless / "cordis.patch.yml"
    for candidate in (dsh_home, profiles, headless, patch):
        if candidate.is_symlink():
            raise AdminError("dsh config path cannot be a symlink")
    for directory in (profiles, headless):
        directory.mkdir(exist_ok=True)
        os.chown(directory, user.pw_uid, user.pw_gid)
        os.chmod(directory, 0o700)
    lines = ["# Managed by trulab: disable external web access and built-in dsh subagent tools."]
    for plugin_id in disable_plugins:
        if not PLUGIN_ID.fullmatch(plugin_id):
            raise AdminError("Unsupported dsh plugin name")
        lines.append("- id: %s" % plugin_id)
        lines.append("  disabled: true")
    if model:
        # This standalone helper runs independently of the installed trulab package.
        if model not in ("deepseek-flash", "deepseek-v4-pro"):
            raise AdminError("Unsupported dsh model.")
        lines.extend(["- id: agent-default-model", "  config:", "    provider: deepseek-official", f"    model: {model}"])
    content = "\n".join(lines) + "\n"
    temporary = headless / (".cordis.patch.%s.tmp" % os.getpid())
    if temporary.is_symlink():
        raise AdminError("dsh config temporary path cannot be a symlink")
    fd = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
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
    for name in ("workspaces_ro", "workspaces_shared"):
        workspace_root = env_root / name
        if _can_chmod(workspace_root, lab):
            os.chmod(workspace_root, 0o711)
    runs_dir = env_root.parent
    if runs_dir.name != "runs":
        return
    repo_root = runs_dir.parent
    if repo_root.is_symlink() or not (repo_root / "trulab").is_dir():
        return
    if _can_chmod(runs_dir, lab):
        os.chmod(runs_dir, 0o711)
    if _can_chmod(repo_root, lab):
        os.chmod(repo_root, 0o711)
    for folder_name in SENSITIVE_REPO_DIRS:
        candidate = repo_root / folder_name
        if _can_chmod(candidate, lab):
            os.chmod(candidate, 0o700)
    pkg = repo_root / "trulab"
    if _can_chmod(pkg, lab):
        os.chmod(pkg, 0o711)
        for child in pkg.iterdir():
            if child.is_dir() and child.name not in ("runtime", "protocol", "__pycache__") and _can_chmod(child, lab):
                os.chmod(child, 0o700)


def _create_group(name: str, gid: int, real: str) -> None:
    if _linux():
        _run_text(["groupadd", "-g", str(gid), name], "Failed to create user group")
        return
    _run_text(
        ["dseditgroup", "-o", "create", "-i", str(gid), "-r", real, name],
        "Failed to create user group",
    )


def _create_user(name: str, uid: int, gid: int, home: str, real: str) -> None:
    comment = real.replace(":", " ")
    if ":" in comment:
        raise AdminError("useradd comment cannot contain a colon")
    password = secrets.token_urlsafe(18)
    try:
        if _linux():
            code, stdout, stderr = _run_bounded(_useradd_argv(name, uid, gid, home, comment), 30)
        else:
            code, stdout, stderr = _run_bounded(
                [
                    "/usr/sbin/sysadminctl", "-addUser", name,
                    "-fullName", comment, "-UID", str(uid), "-GID", str(gid),
                    "-shell", "/usr/bin/false", "-home", home, "-password", password,
                ],
                30,
            )
            _run_bounded(["dscl", ".", "-create", "/Users/%s" % name, "IsHidden", "1"], 5)
    finally:
        del password
    for _ in range(20):
        if _user_id(name) is not None:
            break
        time.sleep(0.1)
    if _user_id(name) is None:
        detail = _without_secrets(stderr or stdout)
        raise AdminError(detail or "Failed to create user (%s)" % code)
    if pwd.getpwnam(name).pw_gid != gid:
        _set_primary_group(name, gid)


def _set_primary_group(name: str, gid: int) -> None:
    if _linux():
        _run_bounded(["usermod", "-g", str(gid), name], 15)
        return
    # Directory updates from dscl are often killed on macOS. Supplementary
    # groups and the directory ACL still carry sandbox access.
    _run_bounded(["dscl", ".", "-create", "/Users/%s" % name, "PrimaryGroupID", str(gid)], 8)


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
    raise AdminError(detail or "%s (%s)" % (label, completed.returncode))


def _read_key(path: Path, lab_uid: int) -> str:
    home = Path(pwd.getpwuid(lab_uid).pw_dir)
    resolved = _contained(path, home)
    if resolved.parent.name != "run-keys" or resolved.parent.parent.name != "state":
        raise AdminError("API key file location is incorrect")
    try:
        info = resolved.stat()
    except OSError as exc:
        raise AdminError("Cannot read the API key file for this turn") from exc
    if not stat.S_ISREG(info.st_mode) or info.st_uid != lab_uid or info.st_mode & 0o077:
        raise AdminError("API key file permissions are incorrect")
    text = resolved.read_text(encoding="utf-8").strip()
    resolved.unlink()
    if not text or any(character.isspace() for character in text):
        raise AdminError("API key file is empty")
    return text


def _require_agent_user(name: str) -> pwd.struct_passwd:
    if not USER_NAME.fullmatch(name):
        raise AdminError("Not an agent user")
    try:
        user = pwd.getpwnam(name)
    except KeyError as exc:
        raise AdminError("Agent user does not exist") from exc
    if user.pw_uid < ID_START:
        raise AdminError("Agent user ID is outside the experiment range")
    return user


def _safe_path(value: str) -> str:
    parts = [part for part in value.split(":") if part]
    if not parts or any(not part.startswith("/") or "\n" in part for part in parts):
        raise AdminError("PATH is incorrect")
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
        ["dscl", ".", "-read", "/Users/%s" % name, "UniqueID"],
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
        ["dscl", ".", "-read", "/Users/%s" % name, "RealName"],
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
    try:
        return pwd.getpwnam(user_name).pw_gid == grp.getgrnam(group).gr_gid
    except KeyError:
        return False


def _free_id(state: "_State") -> int:
    used = _used_ids() | state.reserved
    stored = state.data.get("agents")
    if isinstance(stored, dict):
        for item in stored.values():
            if not isinstance(item, dict):
                continue
            for key in ("uid", "gid"):
                value = item.get(key)
                if isinstance(value, int):
                    used.add(value)
    candidate = ID_START
    while candidate in used:
        candidate += 1
    state.reserved.add(candidate)
    return candidate


def _used_ids() -> set[int]:
    if _linux():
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
            raise AdminError(detail or "Cannot read local user IDs")
        for line in completed.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[-1].isdigit():
                used.add(int(parts[-1]))
    return used


def _contained(path: Path, home: Path) -> Path:
    resolved = path.expanduser().resolve()
    base = home.expanduser().resolve()
    if resolved != base and base not in resolved.parents:
        raise AdminError("Path must be inside the experiment user's home directory")
    return resolved


def _under(root: Path, path: Path) -> Path:
    resolved = path.expanduser().resolve()
    base = root.resolve()
    if resolved != base and base not in resolved.parents:
        raise AdminError("Path escapes the environment directory")
    return resolved


def _leaf(root: Path, path: Path, home: Path) -> Path:
    resolved = _existing_dir(path, home)
    if resolved.parent != root.resolve():
        raise AdminError("Path escapes the environment directory")
    return resolved


def _existing_dir(path: Path, home: Path) -> Path:
    resolved = _contained(path, home)
    if not resolved.is_dir():
        raise AdminError("Directory does not exist: %s" % resolved)
    return resolved


def _checked_command(command: list[str], env_root: Path, home: Path) -> list[str]:
    workspace_roots = [
        (env_root / "workspaces_ro").resolve(),
        (env_root / "workspaces_shared").resolve(),
    ]
    sandbox = home.resolve()
    checked: list[str] = []
    index = 0
    while index < len(command):
        item = command[index]
        if item == "--add-dir":
            if index + 1 >= len(command):
                raise AdminError("add-dir is missing a path")
            target = _under(env_root, Path(command[index + 1]))
            in_workspace = any(target == root or root in target.parents for root in workspace_roots)
            in_sandbox = target == sandbox or sandbox in target.parents
            if not in_workspace and not in_sandbox:
                raise AdminError("add-dir must be a workspace or this Agent's sandbox")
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
        return "0 0 -1 -1 %s" % path
    if is_file:
        read = _can_open(path, os.O_RDONLY)
        write = _can_open(path, os.O_WRONLY | os.O_APPEND)
        try:
            gid = path.stat().st_gid
        except OSError:
            gid = -1
        return "%s %s %s %s %s" % (read, write, gid, gid, path)
    read = 0
    try:
        os.listdir(path)
        read = 1
    except OSError:
        read = 0
    write = 0
    file_gid = -1
    probe = path / ".trulab-probe"
    try:
        fd = os.open(str(probe), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o660)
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
    return "%s %s %s %s %s" % (read, write, file_gid, dir_gid, path)


def _can_open(path: Path, flags: int) -> int:
    try:
        fd = os.open(str(path), flags)
    except OSError:
        return 0
    os.close(fd)
    return 1


def _segment(name: str) -> str:
    if not name or name in {".", ".."} or "/" in name or "\0" in name or name.startswith("."):
        raise AdminError("Directory name cannot be used")
    return name


def _lab(name: str) -> pwd.struct_passwd:
    try:
        return pwd.getpwnam(name)
    except KeyError as exc:
        raise AdminError("Experiment user does not exist") from exc


def _fail(message: str) -> int:
    sys.stderr.write(message.strip() + "\n")
    return 1


class _State:
    def __init__(self, path: Path, lab: pwd.struct_passwd) -> None:
        self.path = _contained(path.parent, Path(lab.pw_dir)) / path.name
        if not re.fullmatch(r"env-accounts(?:-[A-Za-z0-9_-]+)?\.json", self.path.name) or self.path.parent.name != "state":
            raise AdminError("Account record path is incorrect")
        self.lab = lab
        self.lock_fd: int | None = None
        self.reserved: set[int] = set()
        self.data: dict = {"agents": {}}

    def __enter__(self) -> "_State":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.chown(self.path.parent, self.lab.pw_uid, self.lab.pw_gid)
        lock_path = self.path.with_suffix(".lock")
        self.lock_fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
        os.chown(lock_path, self.lab.pw_uid, self.lab.pw_gid)
        os.chmod(lock_path, 0o600)
        fcntl.flock(self.lock_fd, fcntl.LOCK_EX)
        if self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise AdminError("Environment account record is unreadable") from exc
            if not isinstance(loaded, dict):
                raise AdminError("Environment account record is unreadable")
            self.data = loaded
            if not isinstance(self.data.get("agents"), dict):
                self.data["agents"] = {}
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
