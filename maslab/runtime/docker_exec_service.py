"""Run-private Docker Git workspaces. All daemon traffic goes through an injectable CLI runner."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import selectors
import shlex
import stat
import subprocess
import tempfile
import time

from maslab.app.registry import RegistryError
from maslab.app.task_machine import actor_matches_selector
from maslab.app.world_mounts import MOUNT_NAME_RE, WorldError, _validate_allowed_by


_CONTROL = "/maslab-control"
_PATH = "/opt/miniconda3/envs/testbed/bin:/opt/miniconda3/bin:/usr/local/bin:/usr/bin:/bin"
_DAEMON_UID = "29999:29999"
_ID = re.compile(r"[0-9a-f]{64}")
_COMPONENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}")
_IMAGE = re.compile(r"[a-z0-9][a-z0-9._/-]*(?::[0-9]+/[a-z0-9._/-]+)?"
                    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?(?:@sha256:[0-9a-f]{64})?")
_SYSTEM_DIRS = {"bin", "boot", "dev", "etc", "lib", "lib32", "lib64", "maslab-control",
                "nonexistent", "proc", "root", "run", "sbin", "sys", "tmp", "usr", "var"}


def _path(value):
    if not isinstance(value, str) or len(value) > 500 or not value.startswith("/"):
        raise RegistryError("docker_exec workdir must be an absolute container path")
    parts = value[1:].split("/")
    if parts[0] in _SYSTEM_DIRS or not all(_COMPONENT.fullmatch(p) for p in parts):
        raise RegistryError("docker_exec workdir is reserved or invalid")
    return PurePosixPath(value)


def _number(config, key, default, maximum):
    value = config.get(key, default)
    if type(value) is not int or not 1 <= value <= maximum:
        raise RegistryError(f"docker_exec {key} must be an integer from 1 to {maximum}")
    return value


def validate_docker(config, *, groups=None, agent_names=None):
    keys = {"type", "image", "workdir", "network", "shared_git_remote", "role_bindings",
            "timeout_seconds", "max_output_bytes", "description"}
    if not isinstance(config, dict) or config.get("type") != "docker_exec" or set(config) - keys:
        raise RegistryError("invalid docker_exec service fields")
    image = config.get("image")
    if (not isinstance(image, str) or len(image) > 320 or not _IMAGE.fullmatch(image)
            or "//" in image or ".." in image or image.endswith("/")):
        raise RegistryError("invalid docker_exec image reference")
    shared = config.get("shared_git_remote", False)
    if config.get("network", "none") != "none" or type(shared) is not bool:
        raise RegistryError("docker_exec requires network none and a boolean shared_git_remote")
    desc = config.get("description", "")
    if not isinstance(desc, str) or len(desc) > 1000:
        raise RegistryError("invalid docker_exec description")
    base = _path(config.get("workdir", "/testbed"))
    bindings = config.get("role_bindings", {})
    if not isinstance(bindings, dict) or len(bindings) > 100:
        raise RegistryError("docker_exec role_bindings must be an object of at most 100 bindings")
    normalized = {}
    paths, branches = [base], set()
    for selector, binding in bindings.items():
        _validate_allowed_by([selector], groups=groups, agent_names=agent_names, label="docker_exec role_bindings")
        if not isinstance(binding, dict) or set(binding) - {"workdir", "branch", "allowed_commands"}:
            raise RegistryError("invalid docker_exec role binding")
        name = selector.split(":", 1)[1]
        workdir = _path(binding.get("workdir", f"/workspaces/{name}"))
        tools = PurePosixPath("/opt/miniconda3")
        if workdir.is_relative_to(tools) or tools.is_relative_to(workdir):
            raise RegistryError("docker_exec bindings cannot replace the image toolchain")
        if any(workdir.is_relative_to(p) or p.is_relative_to(workdir) for p in paths):
            raise RegistryError("docker_exec workspaces and source repository must be disjoint")
        branch = binding.get("branch", "work-" + name)
        if (not isinstance(branch, str) or len(branch) > 200 or branch == "HEAD"
                or not all(_COMPONENT.fullmatch(p) and not p.endswith((".", ".lock"))
                           for p in branch.split("/")) or ".." in branch or branch in branches):
            raise RegistryError("invalid or duplicate docker_exec branch")
        entry = {"workdir": str(workdir), "branch": branch}
        if "allowed_commands" in binding:
            patterns = binding["allowed_commands"]
            if (not isinstance(patterns, list) or len(patterns) > 100
                    or not all(isinstance(p, str) and p and len(p) <= 1024
                               and all(c.isprintable() for c in p) for p in patterns)):
                raise RegistryError("invalid docker_exec allowed_commands patterns")
            entry["allowed_commands"] = list(patterns)
        normalized[selector] = entry
        paths.append(workdir)
        branches.add(branch)
    return {"type": "docker_exec", "image": image, "description": desc, "workdir": str(base),
            "network": "none", "shared_git_remote": shared, "role_bindings": normalized,
            "timeout_seconds": _number(config, "timeout_seconds", 120, 1800),
            "max_output_bytes": _number(config, "max_output_bytes", 16384, 65536)}


def _run_cli(argv, *, timeout, max_output_bytes):
    """Drain both pipes, retaining at most a single shared byte budget."""
    chunks = [bytearray(), bytearray()]
    remaining = max_output_bytes
    deadline = time.monotonic() + timeout
    truncated = timed_out = False
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        try:
            with selectors.DefaultSelector() as poll:
                poll.register(process.stdout, selectors.EVENT_READ, 0)
                poll.register(process.stderr, selectors.EVENT_READ, 1)
                while poll.get_map():
                    if time.monotonic() >= deadline:
                        raise subprocess.TimeoutExpired(argv[0], timeout)
                    for key, _ in poll.select(max(deadline - time.monotonic(), 0)):
                        data = os.read(key.fd, 8192)
                        if not data:
                            poll.unregister(key.fileobj)
                            continue
                        chunks[key.data].extend(data[:remaining])
                        truncated |= len(data) > remaining
                        remaining = max(0, remaining - len(data))
            process.wait(timeout=max(deadline - time.monotonic(), 0))
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
    return {"exit_code": process.returncode, "stdout": chunks[0].decode(errors="replace"),
            "stderr": chunks[1].decode(errors="replace"), "truncated": truncated, "timed_out": timed_out}


# Only the controller can run this fixed script as root. Each target is a distinct empty
# Docker-managed volume, never a bind mount. Do not follow repository symlinks while chowning.
_BOOTSTRAP = """
set -eu
base=$1
shared=$2
shift 2
ctrl=/maslab-control
test "$(readlink -f -- "$base")" = "$base"
umask 022
chmod 0711 "$ctrl"
git -c safe.directory="$base" clone -q --bare --no-local -- "$base" "$ctrl/base.git"
if [ "$shared" = yes ]; then
    mkdir -m 0700 "$ctrl/shared"
    git clone -q --bare --no-local -- "$ctrl/base.git" "$ctrl/shared/origin.git"
    git --git-dir="$ctrl/shared/origin.git" config core.hooksPath /dev/null
    git --git-dir="$ctrl/shared/origin.git" config receive.denyNonFastForwards true
    chown -hR 29999:29999 "$ctrl/shared"
fi
while [ "$#" -gt 0 ]; do
    wd=$1
    branch=$2
    uid=$3
    shift 3
    test "$(readlink -f -- "$wd")" = "$wd"
    chmod 0700 "$wd"
    git clone -q --no-local -- "$ctrl/base.git" "$wd"
    git -C "$wd" checkout -q -B "$branch"
    git -C "$wd" config user.name "$branch"
    git -C "$wd" config user.email "$uid@agents.invalid"
    if [ "$shared" = yes ]; then
        git -C "$wd" remote set-url origin git://127.0.0.1/origin.git
        git -C "$wd" config push.default current
    else
        git -C "$wd" remote remove origin
    fi
    mkdir -p "$wd/.git/maslab-home/tmp"
    chown -hR "$uid:$uid" "$wd"
done
touch "$ctrl/ready"
"""

_DAEMON = """
set -eu
until test -f /maslab-control/ready; do sleep 0.1; done
exec git daemon --reuseaddr --listen=127.0.0.1 --port=9418 --export-all --enable=receive-pack \
--base-path=/maslab-control/shared --strict-paths /maslab-control/shared/origin.git
"""
_WAIT_REMOTE = """
set -eu
i=0
until git ls-remote git://127.0.0.1/origin.git >/dev/null 2>&1; do
    i=$((i + 1))
    test "$i" -lt 50
    sleep 0.1
done
"""

class DockerExecService:
    def __init__(self, name, config, *, run_dir, runner=None):
        self.run_dir = Path(run_dir).absolute()
        if (not MOUNT_NAME_RE.fullmatch(name) or not _COMPONENT.fullmatch(self.run_dir.name)
                or self.run_dir.resolve() != self.run_dir):
            raise RegistryError("invalid Docker service or Run path")
        self.name = name
        self.config = validate_docker(config)
        self.runner = runner if runner is not None else _run_cli
        self.container = f"maslab-{self.run_dir.name}-{name}"
        self.world = self.run_dir / "world"
        self.metadata = self.world / f".service-{name}.json"
        self.digest = hashlib.sha256(json.dumps(self.config, sort_keys=True).encode()).hexdigest()
        self.seats = {sel: (str(20000 + index), binding)
                      for index, (sel, binding) in enumerate(sorted(self.config["role_bindings"].items()))}

    @contextmanager
    def _lock(self, *, create=False, shared=False):
        if self.run_dir.resolve() != self.run_dir or not self.run_dir.is_dir():
            raise WorldError("SERVICE_STATE", "Invalid Run directory")
        if create:
            self.world.mkdir(mode=0o700, exist_ok=True)
        try:
            fd = os.open(self.world, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        except FileNotFoundError:
            yield None
            return
        except OSError:
            raise WorldError("SERVICE_STATE", "Invalid service state directory") from None
        try:
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise WorldError("SERVICE_STATE", "Service state directory must be controller-owned and private")
            fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
            yield fd
        finally:
            os.close(fd)

    def _load(self):
        try:
            fd = os.open(self.metadata, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        except OSError:
            raise WorldError("SERVICE_STATE", "Unsafe service metadata") from None
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 4096):
                raise WorldError("SERVICE_STATE", "Unsafe service metadata")
            try:
                record = json.load(f)
            except (ValueError, UnicodeError):
                raise WorldError("SERVICE_STATE", "Invalid service metadata") from None
        if (not isinstance(record, dict) or record.get("container") != self.container
                or record.get("config_digest") != self.digest
                or not isinstance(record.get("owner"), str) or not _ID.fullmatch(record["owner"])
                or type(record.get("ready")) is not bool
                or not isinstance(record.get("id"), str)
                or not (record["id"] == "" and not record["ready"] or _ID.fullmatch(record["id"]))):
            raise WorldError("SERVICE_STATE", "Service metadata does not match this Run")
        return record

    def _save(self, record):
        fd, tmp = tempfile.mkstemp(dir=self.world, prefix=".docker-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf8") as f:
                json.dump(record, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.metadata)
            directory = os.open(self.world, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def _docker(self, *args, timeout=45, limit=16384):
        try:
            return self.runner(["docker", *args], timeout=timeout, max_output_bytes=limit)
        except (OSError, subprocess.SubprocessError):
            raise WorldError("SERVICE_UNAVAILABLE", "Docker CLI unavailable") from None

    def _admin(self, *args, timeout=45):
        result = self._docker(*args, timeout=timeout)
        if result["exit_code"] or result["timed_out"] or result["truncated"]:
            # Daemon diagnostics can contain image metadata; never propagate administrative output.
            raise WorldError("SERVICE_UNAVAILABLE", f"Docker {args[0]} failed for service {self.name}")
        return result["stdout"].strip()

    def _existing(self, record, *, require_isolation):
        cid = self._admin("container", "ls", "-a", "--no-trunc", "--filter",
                          f"name=^/{self.container}$", "--format", "{{.ID}}")
        if not cid:
            return None
        if not _ID.fullmatch(cid) or (record["id"] and record["id"] != cid):
            raise WorldError("SERVICE_STATE", "Unexpected container identity")
        destinations = [_CONTROL, *(binding["workdir"] for _, binding in self.seats.values())]
        # An image may itself declare additional writable VOLUMEs. Refuse any unexpected
        # mount before running the image, including bind mounts and writable shared paths.
        allowed = " ".join(f'(eq .Destination "{path}")' for path in destinations)
        fmt = ('{{.Id}} {{.Name}} {{index .Config.Labels "org.maslab.owner"}} '
               '{{.HostConfig.NetworkMode}} {{.State.Running}}'
               f'{{{{if ne (len .Mounts) {len(destinations)}}}}} bad-mount{{{{end}}}}'
               '{{range .Mounts}}{{if not (and (eq .Type "volume") (or ' + allowed +
               '))}} bad-mount{{end}}{{end}}')
        fields = self._admin("inspect", "--format", fmt, cid).split()
        if len(fields) < 5 or fields[:3] != [cid, "/" + self.container, record["owner"]]:
            raise WorldError("SERVICE_STATE", "Container ownership does not match this Run")
        if require_isolation and (len(fields) != 5 or fields[3] != "none" or fields[4] not in ("true", "false")):
            raise WorldError("SERVICE_STATE", "Container network or mounts do not match the workspace")
        return cid, fields[4] == "true"

    def _create(self, record):
        opts = ["create", "--name", self.container, "--label", "org.maslab.owner=" + record["owner"],
                "--network", "none", "--no-healthcheck", "--log-driver=none", "--read-only", "--ipc=none", "--pull=never", "--pids-limit=256",
                "--memory=2g", "--cpus=2", "--cap-drop=ALL", "--cap-add=CHOWN", "--cap-add=FOWNER",
                "--cap-add=DAC_OVERRIDE", "--security-opt=no-new-privileges", "--user", _DAEMON_UID,
                "--workdir", "/", "--entrypoint", "/usr/bin/env"]
        for proxy in ("http_proxy", "https_proxy", "ftp_proxy", "no_proxy", "all_proxy"):
            for key in (proxy, proxy.upper()):
                opts += ["--env", key + "="]
        for path in [_CONTROL, *(binding["workdir"] for _, binding in self.seats.values())]:
            opts += ["--mount", f"type=volume,destination={path},volume-nocopy"]
        command = ["/bin/sh", "-c", _DAEMON] if self.config["shared_git_remote"] else ["/bin/sleep", "infinity"]
        cid = self._admin(*opts, self.config["image"], "-i", "PATH=/usr/bin:/bin", "HOME=/nonexistent", *command)
        if not _ID.fullmatch(cid):
            raise WorldError("SERVICE_STATE", "Docker did not return a container ID")
        record["id"] = cid
        self._save(record)
        if not self._existing(record, require_isolation=True):
            raise WorldError("SERVICE_STATE", "New container disappeared before initialization")
        self._admin("start", cid)
        bindings = [v for uid, entry in self.seats.values() for v in (entry["workdir"], entry["branch"], uid)]
        self._admin("exec", "--user", "0:0", "--workdir", "/", cid, "/usr/bin/env", "-i",
                    "PATH=/usr/bin:/bin", "HOME=/nonexistent", "GIT_CONFIG_NOSYSTEM=1",
                    "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_COUNT=1", "GIT_CONFIG_KEY_0=safe.directory",
                    "GIT_CONFIG_VALUE_0=*", "/bin/sh", "-c", _BOOTSTRAP, "init", self.config["workdir"],
                    "yes" if self.config["shared_git_remote"] else "no", *bindings, timeout=300)
        self._await_remote(cid)
        record["ready"] = True
        self._save(record)
        return cid

    def _await_remote(self, cid):
        if self.config["shared_git_remote"]:
            self._admin("exec", "--user", _DAEMON_UID, cid, "/usr/bin/env", "-i", "PATH=/usr/bin:/bin",
                        "HOME=/nonexistent", "/bin/sh", "-c", _WAIT_REMOTE, timeout=15)

    def _attach(self):
        record = self._load()
        if record is None:
            record = {"container": self.container, "id": "", "ready": False, "config_digest": self.digest,
                      "owner": secrets.token_hex(32)}
            self._save(record)  # Save intent before the daemon can create any external resources.
        existing = self._existing(record, require_isolation=record["ready"])
        if existing and record["ready"]:
            cid, running = existing
            if not running:
                self._admin("start", cid)
                self._await_remote(cid)
            return cid
        if record["ready"]:
            raise WorldError("SERVICE_STATE", "The Run's existing container is missing")
        if existing:
            # A controller interrupted before bootstrap completed leaves no user work.
            self._admin("rm", "--force", "--volumes", existing[0])
        record["id"] = ""
        self._save(record)
        return self._create(record)

    @contextmanager
    def _running(self):
        with self._lock(create=True, shared=True) as fd:
            record = self._load()
            if record and record["ready"]:
                existing = self._existing(record, require_isolation=True)
                if existing and existing[1]:
                    yield existing[0]
                    return
            # flock upgrades may release the shared lock. Re-read all state after
            # taking exclusive ownership and recheck the ID after downgrading.
            fcntl.flock(fd, fcntl.LOCK_EX)
            if record and not self._load():
                raise WorldError("SERVICE_STATE", "Container was removed while waiting")
            cid = self._attach()
            fcntl.flock(fd, fcntl.LOCK_SH)
            attached = self._load()
            if not attached or attached["id"] != cid or not attached["ready"]:
                raise WorldError("SERVICE_STATE", "Container changed during initialization")
            yield cid

    @contextmanager
    def _workspace_lock(self, uid):
        # Isolate same-seat commands (and their timeout cleanup) across controller
        # processes. Other seats hold different inodes and can run tests concurrently.
        path = self.world / f".service-{self.name}-uid-{uid}.lock"
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        except OSError:
            raise WorldError("SERVICE_STATE", "Unsafe workspace lock") from None
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != 0o600):
                raise WorldError("SERVICE_STATE", "Unsafe workspace lock")
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def initialize(self):
        with self._lock(create=True):
            self._attach()

    def _seat(self, actor):
        matches = [sel for sel in self.seats if actor_matches_selector(sel, actor=actor)]
        direct = [sel for sel in matches if sel.startswith("agent:")]
        selected = direct or matches
        if len(selected) == 1:
            return self.seats[selected[0]]
        return None

    def help(self, actor):
        seat = self._seat(actor)
        info = {"type": "docker_exec", "description": self.config["description"], "ops": [], "parameters": {}}
        if not seat:
            return info
        _, binding = seat
        params = {f"{self.name}.diff": {"mutating": False}}
        if binding.get("allowed_commands") != []:
            params[f"{self.name}.exec"] = {"mutating": True, "argv": ["executable", "arg", "..."]}
        return {**info, **binding, "ops": list(params), "parameters": params}

    def is_mutating(self, op):
        if op not in ("exec", "diff"):
            raise WorldError("UNKNOWN_OP", "Unknown Docker workspace operation")
        return op == "exec"

    def _command(self, binding, params):
        if set(params) == {"command"} and isinstance(params["command"], str):
            try:
                argv = shlex.split(params["command"])
            except ValueError:
                raise WorldError("BAD_ARGUMENT", "Invalid command quoting") from None
        elif set(params) == {"argv"}:
            argv = params["argv"]
        else:
            raise WorldError("BAD_ARGUMENT", "Supply an argv list")
        if (not isinstance(argv, list) or not argv or len(argv) > 256 or not
                all(isinstance(a, str) and "\0" not in a for a in argv) or not argv[0]
                or sum(map(len, argv)) > 32768):
            raise WorldError("BAD_ARGUMENT", "Invalid command argv")
        patterns = binding.get("allowed_commands")
        if patterns is not None and not any(fnmatch.fnmatchcase(shlex.join(argv), p) for p in patterns):
            raise WorldError("FORBIDDEN", "Command does not match this workspace binding")
        return argv

    def call(self, actor, op, params):
        seat = self._seat(actor)
        if not seat:
            raise WorldError("FORBIDDEN", "Actor has no unambiguous workspace binding")
        mutating = self.is_mutating(op)
        if not isinstance(params, dict) or (not mutating and params):
            raise WorldError("BAD_ARGUMENT", "Invalid Docker workspace parameters")
        uid, binding = seat
        wd = binding["workdir"]
        env = ["/usr/bin/env", "-i", "PATH=" + _PATH, "HOME=" + wd + "/.git/maslab-home",
               "TMPDIR=" + wd + "/.git/maslab-home/tmp", "LANG=C.UTF-8"]
        if mutating:
            command = self._command(binding, params)
        else:
            # Worktree config, aliases, hooks, fsmonitor, filters and external diff helpers
            # belong to the actor. Use only the immutable baseline's config for a read-only check.
            env += ["HOME=/nonexistent", "PATH=/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_OPTIONAL_LOCKS=0",
                    "GIT_INDEX_FILE=" + wd + "/.git/index", "GIT_ALTERNATE_OBJECT_DIRECTORIES=" + wd + "/.git/objects"]
            command = ["git", "-c", "safe.directory=*", "-c", "core.hooksPath=/dev/null",
                       "--git-dir=" + _CONTROL + "/base.git", "--work-tree=" + wd, "diff",
                       "--no-ext-diff", "--no-textconv", "--ignore-submodules=all", "--binary", "HEAD", "--"]
        seconds = self.config["timeout_seconds"]
        with self._running() as cid, self._workspace_lock(uid):
            result = self._docker("exec", "--user", uid + ":" + uid, "--workdir", wd, cid,
                                  *env, "/usr/bin/timeout", "--kill-after=1s", "--", f"{seconds}s", *command,
                                  timeout=seconds + 4, limit=self.config["max_output_bytes"])
            if result["timed_out"] or result["exit_code"] in (124, 137):
                # The local CLI can time out before its guest exits. Bound the cleanup to
                # this seat's numeric UID: it has no CAP_KILL, and cannot signal any peer.
                # A diff runs a fixed, guest-time-limited Git process with no user helpers.
                if mutating:
                    cleanup = self._docker("exec", "--user", uid + ":" + uid, "--workdir", "/", cid,
                                           "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "/bin/sh", "-c",
                                           "kill -KILL -1 2>/dev/null || true")
                    # The cleanup shell can itself receive SIGKILL (128 + 9).
                    if cleanup["timed_out"] or cleanup["exit_code"] not in (0, 137):
                        raise WorldError("SERVICE_UNAVAILABLE", f"Docker timeout cleanup failed for {self.name}")
                result = dict(result, timed_out=True)
        return result, {"mutated": mutating, "target_keys": [wd]}

    def snapshot(self):
        with self._lock(shared=True) as present:
            record = self._load() if present is not None else None
        return {"type": "docker_exec", "container": self.container, "initialized": bool(record and record["ready"])}

    def close(self):
        """The container and its volumes remain available across a controller restart."""

    def teardown(self):
        with self._lock() as present:
            record = self._load() if present is not None else None
            if record:
                existing = self._existing(record, require_isolation=False)
                if existing:
                    self._admin("rm", "--force", "--volumes", existing[0])
                self.metadata.unlink()
                for uid, _ in self.seats.values():
                    (self.world / f".service-{self.name}-uid-{uid}.lock").unlink(missing_ok=True)
