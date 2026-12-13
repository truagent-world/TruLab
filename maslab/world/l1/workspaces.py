"""Controlled workspace topology and the ``ws.*`` provider.

A workspace is a ``readonly`` projection of a seed directory, a ``shared``
zero-pre-solving writable directory projected with per-agent read/write ACLs,
an ``isolated`` per-agent copy, or a ``git`` workspace: a controller-private
canonical bare repo plus an agent-safe clone seed used for authentic
local-modify-then-merge collaboration. ``shared`` writes are audited at turn
boundaries with UID-attributed filesystem snapshots. All file delivery moved to
``world.files`` / ``file.*``; the old artifact store is gone.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
from typing import Any, Iterator, Literal

from maslab.protocol.errors import RegistryError, WorldError
from maslab.world.l1.mounts import _validate_allowed_by
from maslab.world.l2.types import OpResult, fit_world_response
from maslab.world.store import WORLD_DIR, authorize_actor, check_under, safe_world_rel


WS_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,63}$")
_WS_KEYS = frozenset({"mode", "src", "access_by", "description", "branch"})
_MODES = frozenset({"readonly", "shared", "isolated", "git"})
_INTERNAL_STAGING_RE = re.compile(r"^.*\.staging$")
# Snapshot budget defaults keep a single turn audit bounded.
_SNAPSHOT_MAX_FILES = 2000
_SNAPSHOT_MAX_HASH_BYTES = 16 * 1024 * 1024
_WS_PARAMS: dict[str, set[str]] = {
    "ws.list": set(),
    "ws.status": {"workspace"},
    "ws.sync": {"workspace"},
    "ws.diff": {"workspace", "against"},
    "ws.merge": {"workspace", "message", "expected_head", "dry_run"},
}

_GIT_BASELINE_NAME = "MasLab Baseline"
_GIT_BASELINE_EMAIL = "baseline@maslab.local"
_GIT_AGENT_EMAIL_DOMAIN = "maslab.local"
_CONFLICT_PREVIEW_LIMIT = 4000
_MERGE_MESSAGE_LIMIT = 500
_GIT_TIMEOUT = 60


def _selectors(
    raw: Any,
    *,
    groups: set[str] | None,
    agent_names: set[str] | None,
    label: str,
    default: list[str] | None = None,
) -> list[str]:
    if raw is None:
        return list(default or [])
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise RegistryError(f"{label} 必须是选择器列表")
    if not raw:
        return []
    rest = [item for item in raw if item != "*"]
    validated: list[str] = []
    if rest:
        validated = list(_validate_allowed_by(rest, groups=groups, agent_names=agent_names, label=label) or [])
    if "*" in raw:
        return ["*"] + [item for item in validated if item != "*"]
    return validated


def _safe_segments(value: str, label: str) -> list[str]:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value or value.startswith("/"):
        raise RegistryError(f"{label} 路径不合法: {value!r}")
    parts = value.split("/")
    if any(part in {"", ".", ".."} or part.startswith(".") for part in parts):
        raise RegistryError(f"{label} 不允许空段、隐藏段或路径穿越: {value}")
    return parts


def _src_rel(raw: Any, label: str) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw:
        raise RegistryError(f"{label} 必须是 world/workspaces/ 下的相对路径")
    text = raw
    if not text.startswith("world/"):
        _safe_segments(text, label)
        text = "world/workspaces/" + text
    rel = safe_world_rel(text, label)
    parts = rel.parts
    if len(parts) < 3 or parts[1] != "workspaces":
        raise RegistryError(f"{label} 必须位于 world/workspaces/ 下: {raw}")
    return rel.as_posix()


def _validate_branch(raw: Any, label: str) -> str:
    if raw is None:
        return "main"
    if (
        not isinstance(raw, str)
        or not BRANCH_RE.fullmatch(raw)
        or ".." in raw
        or raw.startswith("/")
        or raw.endswith("/")
        or "//" in raw
        or raw.endswith(".lock")
        or "@{" in raw
    ):
        raise RegistryError(f"{label} 分支名不合法: {raw!r}")
    return raw


def validate_workspaces_config(
    raw_ws: Any,
    template_dir: Path,
    *,
    groups: set[str] | None = None,
    agent_names: set[str] | None = None,
) -> dict[str, Any]:
    """Validate ``world.workspaces.<ws_id>`` topology (readonly / shared / isolated / git)."""
    if raw_ws is None:
        return {}
    if not isinstance(raw_ws, dict) or not raw_ws:
        raise RegistryError("world.workspaces 必须是非空对象")
    template_dir = Path(template_dir)
    normalized: dict[str, dict[str, Any]] = {}
    for ws_id, spec in raw_ws.items():
        label = f"world.workspaces.{ws_id}"
        if not isinstance(ws_id, str) or not WS_ID_RE.fullmatch(ws_id):
            raise RegistryError(f"world.workspaces id 不合法: {ws_id!r}")
        if not isinstance(spec, dict):
            raise RegistryError(f"{label} 字段不合法")
        if "artifacts" in spec:
            raise RegistryError(f"{label}.artifacts 已移除；请改用 world.files 的 collections")
        if set(spec) - _WS_KEYS:
            raise RegistryError(f"{label} 字段不合法")
        mode = spec.get("mode")
        if mode == "isolated_copy":
            raise RegistryError(f"{label}.mode 不再支持 isolated_copy；请改用 isolated")
        if mode not in _MODES:
            raise RegistryError(f"{label}.mode 必须是 readonly、shared、isolated 或 git")
        if "branch" in spec and mode != "git":
            raise RegistryError(f"{label}.branch 仅在 mode='git' 时允许")
        description = spec.get("description", "")
        if not isinstance(description, str):
            raise RegistryError(f"{label}.description 必须是字符串")
        src_rel = _src_rel(spec.get("src"), f"{label}.src")
        if src_rel is not None:
            src_path = template_dir / src_rel
            check_under(src_path, template_dir / WORLD_DIR / "workspaces")
            if src_path.is_symlink() or not src_path.is_dir():
                raise RegistryError(f"{label}.src 必须是 world/workspaces/ 下的真实目录")
            for child in src_path.rglob("*"):
                if child.is_symlink():
                    raise RegistryError(f"{label}.src 不允许符号链接: {child.name}")
        entry: dict[str, Any] = {
            "mode": mode,
            "access_by": _selectors(
                spec.get("access_by", ["*"]),
                groups=groups,
                agent_names=agent_names,
                label=f"{label}.access_by",
                default=["*"],
            ),
            "description": description,
        }
        if src_rel is not None:
            entry["src"] = src_rel
        if mode == "git":
            entry["branch"] = _validate_branch(spec.get("branch"), f"{label}.branch")
        normalized[ws_id] = entry
    return normalized


def _copy_tree_nofollow(src: Path, dest: Path, *, skip_git: bool = False) -> None:
    dest.mkdir(mode=0o700, exist_ok=True)
    os.chmod(dest, 0o700)
    for child in sorted(src.iterdir(), key=lambda item: item.name):
        if skip_git and child.name == ".git":
            continue
        if child.is_symlink():
            raise RegistryError(f"工作区种子不允许符号链接: {child.name}")
        target = dest / child.name
        if child.is_dir():
            _copy_tree_nofollow(child, target, skip_git=skip_git)
            continue
        if not child.is_file():
            raise RegistryError(f"工作区种子只能包含普通文件: {child.name}")
        fd, temporary = tempfile.mkstemp(prefix=".ws-seed-", dir=dest)
        try:
            with os.fdopen(fd, "wb") as output, child.open("rb") as reader:
                shutil.copyfileobj(reader, output)
                output.flush()
                os.fsync(output.fileno())
                os.fchmod(output.fileno(), 0o600)
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def _git_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_PAGER": "cat",
            "LC_ALL": "C",
            "LANG": "C",
        }
    )
    if extra:
        env.update(extra)
    return env


def _git(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            env=_git_env(env),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=_GIT_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RegistryError(f"无法执行 git: {exc}") from exc
    stdout = proc.stdout.decode("utf-8", "replace")
    stderr = proc.stderr.decode("utf-8", "replace")
    if check and proc.returncode != 0:
        command = "git " + " ".join(args)
        raise RegistryError(f"git 命令失败 ({command}): {stderr.strip() or stdout.strip()}")
    return proc.returncode, stdout, stderr


def _git_head(path: Path) -> str | None:
    code, out, _err = _git(["rev-parse", "--verify", "HEAD"], cwd=path, check=False)
    if code != 0:
        return None
    sha = out.strip()
    return sha or None


def _stage_git_bare_repo(
    ws_id: str,
    *,
    src: Path | None,
    branch: str,
    world_dir: Path,
    bare: Path,
) -> None:
    """Materialize ``world/repos/<ws_id>.git`` from a seed directory or existing repo."""
    if bare.is_symlink():
        raise RegistryError(f"工作区 {ws_id} 的 bare 仓库不能是符号链接")
    if bare.exists():
        if not bare.is_dir():
            raise RegistryError(f"工作区 {ws_id} 的 bare 仓库路径不是目录")
        os.chmod(bare, 0o700)
        return
    if src is not None and (src / ".git").exists():
        head = _git_head(src)
        if head is not None:
            _git(["clone", "--bare", "--quiet", "--", str(src), str(bare)], cwd=world_dir)
            # The configured primary branch always tracks the seed repository HEAD.
            _git(["update-ref", f"refs/heads/{branch}", head], cwd=bare)
            _git(["symbolic-ref", "HEAD", f"refs/heads/{branch}"], cwd=bare)
            os.chmod(bare, 0o700)
            return
    # Plain seed directory, no seed at all, or an existing repo with no commits.
    baseline = Path(tempfile.mkdtemp(prefix=f".ws-baseline-{ws_id}-", dir=str(world_dir)))
    try:
        work = baseline / "work"
        _git(["init", "--quiet", "-b", branch, str(work)], cwd=world_dir)
        if src is not None:
            _copy_tree_nofollow(src, work, skip_git=True)
        _git(["add", "-A"], cwd=work)
        _git(
            ["commit", "--allow-empty", "--quiet", "-m", "Initial baseline"],
            cwd=work,
            env={
                "GIT_AUTHOR_NAME": _GIT_BASELINE_NAME,
                "GIT_AUTHOR_EMAIL": _GIT_BASELINE_EMAIL,
                "GIT_COMMITTER_NAME": _GIT_BASELINE_NAME,
                "GIT_COMMITTER_EMAIL": _GIT_BASELINE_EMAIL,
            },
        )
        _git(["clone", "--bare", "--quiet", "--", str(work), str(bare)], cwd=world_dir)
    finally:
        shutil.rmtree(baseline, ignore_errors=True)
    os.chmod(bare, 0o700)


def _stage_git_seed(ws_id: str, *, branch: str, bare: Path, seeds: Path, world_dir: Path) -> None:
    """Clone the agent-safe seed from the canonical bare repo and drop ``origin``."""
    seed = seeds / ws_id
    if seed.is_symlink():
        raise RegistryError(f"工作区 {ws_id} 的 seed 不能是符号链接")
    if seed.exists():
        if not seed.is_dir():
            raise RegistryError(f"工作区 {ws_id} 的 seed 路径不是目录")
        if (seed / ".git").is_dir():
            # A resumed run may have been interrupted between clone and remote cleanup.
            code, remotes, _err = _git(["remote"], cwd=seed, check=False)
            if code == 0 and "origin" in remotes.split():
                _git(["remote", "remove", "origin"], cwd=seed, check=False)
            for key, value in (
                ("user.name", "MasLab Agent"),
                ("user.email", f"agent@{_GIT_AGENT_EMAIL_DOMAIN}"),
                ("init.defaultBranch", branch),
                ("commit.gpgsign", "false"),
            ):
                _git(["config", key, value], cwd=seed, check=False)
        os.chmod(seed, 0o700)
        return
    _git(
        ["clone", "--quiet", "--no-hardlinks", "--branch", branch, "--", str(bare), str(seed)],
        cwd=world_dir,
    )
    _git(["remote", "remove", "origin"], cwd=seed)
    for key, value in (
        ("user.name", "MasLab Agent"),
        ("user.email", f"agent@{_GIT_AGENT_EMAIL_DOMAIN}"),
        ("init.defaultBranch", branch),
        ("commit.gpgsign", "false"),
    ):
        _git(["config", key, value], cwd=seed)
    os.chmod(seed, 0o700)


def _stage_git_workspace(
    ws_id: str,
    spec: dict[str, Any],
    *,
    template_dir: Path,
    world_dir: Path,
    seeds: Path,
    repos: Path,
) -> None:
    src: Path | None = None
    src_rel = spec.get("src")
    if src_rel:
        src = template_dir / src_rel
        check_under(src, template_dir / WORLD_DIR / "workspaces")
        if src.is_symlink() or not src.is_dir():
            raise RegistryError(f"工作区 {ws_id} 的 src 必须是真实目录")
    branch = spec.get("branch") or "main"
    bare = repos / f"{ws_id}.git"
    _stage_git_bare_repo(ws_id, src=src, branch=branch, world_dir=world_dir, bare=bare)
    _stage_git_seed(ws_id, branch=branch, bare=bare, seeds=seeds, world_dir=world_dir)


def stage_workspaces(workspaces_cfg: dict[str, Any], template_dir: Path, world_dir: Path) -> None:
    """Stage workspace seeds and canonical bare repos. No artifact store is created."""
    if not workspaces_cfg:
        return
    template_dir = Path(template_dir)
    world_dir = Path(world_dir)
    if world_dir.is_symlink():
        raise RegistryError("Run world 目录不能是符号链接")
    world_dir.mkdir(mode=0o700, exist_ok=True)
    os.chmod(world_dir, 0o700)
    seeds = world_dir / "workspace_seeds"
    if seeds.exists() and (seeds.is_symlink() or not seeds.is_dir()):
        raise RegistryError("workspace_seeds 必须是目录")
    seeds.mkdir(mode=0o700, exist_ok=True)
    os.chmod(seeds, 0o700)
    needs_repos = any(spec.get("mode") == "git" for spec in workspaces_cfg.values())
    repos = world_dir / "repos"
    if needs_repos:
        if repos.exists() and (repos.is_symlink() or not repos.is_dir()):
            raise RegistryError("repos 必须是目录")
        repos.mkdir(mode=0o700, exist_ok=True)
        os.chmod(repos, 0o700)
    for ws_id, spec in workspaces_cfg.items():
        if spec.get("mode") == "git":
            _stage_git_workspace(
                ws_id,
                spec,
                template_dir=template_dir,
                world_dir=world_dir,
                seeds=seeds,
                repos=repos,
            )
            continue
        src_rel = spec.get("src")
        if not src_rel:
            continue
        src = template_dir / src_rel
        check_under(src, template_dir / WORLD_DIR / "workspaces")
        if src.is_symlink() or not src.is_dir():
            raise RegistryError(f"工作区 {ws_id} 的 src 必须是真实目录")
        dest = seeds / ws_id
        check_under(dest, seeds)
        if dest.exists():
            continue
        _copy_tree_nofollow(src, dest)


def _iter_actors(actors: Any) -> Iterator[dict[str, Any]]:
    if isinstance(actors, dict):
        for key, value in actors.items():
            if isinstance(value, dict):
                item = dict(value)
                item.setdefault("name", key)
                item.setdefault("agent_id", item.get("agent_id") or key)
                yield item
            elif isinstance(value, (list, tuple, set, frozenset)):
                yield {"name": str(key), "agent_id": str(key), "group_names": [str(item) for item in value]}
            else:
                yield {"name": str(key), "agent_id": str(key), "group_names": []}
        return
    if isinstance(actors, (list, tuple)):
        for item in actors:
            if isinstance(item, dict):
                yield item


def projection_specs(
    workspaces_cfg: dict[str, Any],
    world_dir: Path,
    actors: Any,
) -> dict[str, dict[str, list[tuple[str, Path | None]]]]:
    """Return per-agent ``readonly``, ``shared``, ``isolated``, and ``git`` seed projections."""
    world_dir = Path(world_dir)
    out: dict[str, dict[str, list[tuple[str, Path | None]]]] = {}
    for actor in _iter_actors(actors):
        if actor.get("is_system"):
            continue
        key = str(actor.get("name") or actor.get("agent_id") or "")
        if not key:
            continue
        readonly: list[tuple[str, Path | None]] = []
        shared: list[tuple[str, Path | None]] = []
        isolated: list[tuple[str, Path | None]] = []
        git: list[tuple[str, Path | None]] = []
        for ws_id, spec in (workspaces_cfg or {}).items():
            if not authorize_actor(list(spec.get("access_by") or []), actor, default_allow=False):
                continue
            mode = spec.get("mode")
            if mode == "git":
                git.append((ws_id, world_dir / "workspace_seeds" / ws_id))
                continue
            seed: Path | None = None
            if spec.get("src"):
                seed = world_dir / "workspace_seeds" / ws_id
            pair = (ws_id, seed)
            if mode == "readonly":
                readonly.append(pair)
            elif mode == "shared":
                shared.append(pair)
            else:
                isolated.append(pair)
        out[key] = {"readonly": readonly, "shared": shared, "isolated": isolated, "git": git}
    return out


def snapshot_shared_workspace(
    root: Path,
    *,
    max_files: int = _SNAPSHOT_MAX_FILES,
    max_hash_bytes: int = _SNAPSHOT_MAX_HASH_BYTES,
) -> dict[str, dict[str, Any]]:
    """Capture a bounded metadata+hash snapshot of a shared workspace tree.

    Symlinks are never followed and are omitted from the snapshot, so a
    workspace cannot point the auditor at controller-private files. Every
    regular file is captured, including dotfiles. ``sha256`` is ``None`` when a
    file exceeds ``max_hash_bytes``, and at most ``max_files`` files are
    captured. ``mtime_ns`` lets a rewrite be detected even when the content is
    identical.
    """
    root = Path(root)
    snapshot: dict[str, dict[str, Any]] = {}
    if root.is_symlink() or not root.is_dir():
        return snapshot
    remaining = max(0, int(max_files))
    if remaining == 0:
        return snapshot
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        kept: list[str] = []
        for name in dirnames:
            child = current / name
            if child.is_symlink() or _INTERNAL_STAGING_RE.match(name):
                continue
            kept.append(name)
        dirnames[:] = kept
        for name in filenames:
            if remaining <= 0:
                return snapshot
            path = current / name
            try:
                info = path.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                continue
            try:
                rel = path.relative_to(root).as_posix()
            except ValueError:
                continue
            digest: str | None = None
            if info.st_size <= max_hash_bytes:
                digest = _sha256_nofollow(path)
            snapshot[rel] = {
                "size": int(info.st_size),
                "mtime_ns": int(info.st_mtime_ns),
                "uid": int(info.st_uid),
                "sha256": digest,
            }
            remaining -= 1
    return snapshot


def _sha256_nofollow(path: Path) -> str | None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError:
        return None
    try:
        digest = hashlib.sha256()
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None
    finally:
        os.close(fd)


def _snapshot_entry_changed(before: dict[str, Any], after: dict[str, Any]) -> bool:
    if before.get("size") != after.get("size"):
        return True
    before_sha = before.get("sha256")
    after_sha = after.get("sha256")
    if before_sha is not None and after_sha is not None:
        return before_sha != after_sha
    return before.get("mtime_ns") != after.get("mtime_ns")


def diff_shared_snapshots(
    before: dict[str, dict[str, Any]],
    after: dict[str, dict[str, Any]],
    *,
    uid_to_actor: dict[int, str] | None = None,
    default_actor: str = "",
) -> dict[str, Any]:
    """Diff two shared workspace snapshots and attribute each change.

    ``created`` / ``modified`` files are attributed through ``uid_to_actor``
    using the file's post-change owner; ``deleted`` files are attributed to
    ``default_actor`` because the deleting actor leaves no inode behind.
    """
    created: list[str] = []
    modified: list[str] = []
    deleted: list[str] = []
    changes: list[dict[str, Any]] = []
    mapping = uid_to_actor or {}

    for rel in sorted(after):
        entry = after[rel]
        if rel not in before:
            action = "created"
            created.append(rel)
        elif _snapshot_entry_changed(before[rel], entry):
            action = "modified"
            modified.append(rel)
        else:
            continue
        uid = entry.get("uid")
        actor = mapping.get(uid, default_actor) if isinstance(uid, int) else default_actor
        changes.append(
            {
                "path": rel,
                "action": action,
                "actor": actor,
                "uid": uid if isinstance(uid, int) else None,
                "sha256": entry.get("sha256"),
            }
        )

    for rel in sorted(before):
        if rel in after:
            continue
        entry = before[rel]
        uid = entry.get("uid")
        deleted.append(rel)
        changes.append(
            {
                "path": rel,
                "action": "deleted",
                "actor": default_actor,
                "uid": uid if isinstance(uid, int) else None,
                "sha256": entry.get("sha256"),
            }
        )

    return {"created": created, "modified": modified, "deleted": deleted, "changes": changes}


def _sanitize_email(name: str) -> str:
    local = re.sub(r"[^A-Za-z0-9._+-]", "-", name).strip(".-")
    return f"{local or 'agent'}@{_GIT_AGENT_EMAIL_DOMAIN}"


class WorkspaceProvider:
    """L1 ``ws.*`` provider: topology plus authenticated git collaboration."""

    name: str = "workspaces"
    namespace: str | None = "ws"
    concurrency: Literal["serialized", "concurrent"] = "serialized"
    read_only: bool = False

    def __init__(
        self,
        workspaces: dict[str, Any] | None = None,
        *,
        run_dir: Path | None = None,
        sandbox_root_resolver: Any | None = None,
        invariant_runner: Any | None = None,
    ) -> None:
        self.workspaces: dict[str, dict[str, Any]] = dict(workspaces or {})
        self.run_dir = Path(run_dir).resolve() if run_dir is not None else None
        self.sandbox_root_resolver = sandbox_root_resolver
        self._invariant_runner = invariant_runner

    def initialize(self) -> None:
        return None

    def close(self) -> None:
        return None

    # ------------------------------------------------------------------ views
    def _visible(self, actor: dict[str, Any] | None) -> list[str]:
        names = list(self.workspaces)
        if actor is None:
            return sorted(names)
        return sorted(
            name
            for name in names
            if authorize_actor(list(self.workspaces[name].get("access_by") or []), actor, default_allow=False)
        )

    def _can_access(self, actor: dict[str, Any], ws_id: str) -> bool:
        spec = self.workspaces.get(ws_id) or {}
        return authorize_actor(list(spec.get("access_by") or []), actor, default_allow=False)

    def prompt_summary(self, actor: dict[str, Any] | None = None) -> str:
        names = self._visible(actor)
        if not names:
            return ""
        return "可用工作区: " + ", ".join(names)

    def _help_ops(self, actor: dict[str, Any]) -> list[str]:
        visible = self._visible(actor)
        if not visible:
            return []
        if any(self.workspaces[name].get("mode") == "git" for name in visible):
            return ["ws.list", "ws.status", "ws.sync", "ws.diff", "ws.merge"]
        return ["ws.list"]

    def help(self, actor: dict[str, Any]) -> dict[str, Any] | None:
        ops = self._help_ops(actor)
        if not ops:
            return None
        return fit_world_response(
            {
                "type": "workspaces",
                "ops": ops,
                "op_params": {op: sorted(_WS_PARAMS[op]) for op in ops},
                "workspaces": self._visible(actor),
            }
        )

    def _summary_row(self, actor: dict[str, Any], ws_id: str) -> dict[str, Any]:
        spec = self.workspaces.get(ws_id) or {}
        mode = spec.get("mode")
        row: dict[str, Any] = {
            "workspace": ws_id,
            "mode": mode,
            "description": spec.get("description") or "",
            "can_access": self._can_access(actor, ws_id),
        }
        if mode == "shared":
            row["mounted_rel_path"] = f"workspaces_shared/{ws_id}"
        elif mode == "readonly":
            row["mounted_rel_path"] = f"workspaces_ro/{ws_id}"
        else:
            row["sandbox_rel_path"] = f"workspaces/{ws_id}"
        if mode == "git":
            row["branch"] = spec.get("branch") or "main"
            try:
                row["head_sha"] = self._canonical_head(ws_id)
            except WorldError:
                row["head_sha"] = None
        return row

    # ---------------------------------------------------------------- git core
    def _world_dir(self) -> Path:
        if self.run_dir is None:
            raise WorldError("CONFIG_ERROR", "当前场景未配置 world 运行目录")
        return self.run_dir / WORLD_DIR

    def _bare_repo(self, ws_id: str) -> Path:
        return self._world_dir() / "repos" / f"{ws_id}.git"

    def _git_spec(self, ws_id: Any) -> tuple[str, dict[str, Any]]:
        if not isinstance(ws_id, str) or not ws_id:
            raise WorldError("BAD_REQUEST", "workspace 必须是非空字符串")
        spec = self.workspaces.get(ws_id)
        if not isinstance(spec, dict):
            raise WorldError("NOT_FOUND", f"未知工作区: {ws_id}", details={"workspace": ws_id})
        if spec.get("mode") != "git":
            raise WorldError("BAD_REQUEST", f"工作区 {ws_id} 不是 git 模式", details={"workspace": ws_id})
        return ws_id, spec

    def _require_git(self, actor: dict[str, Any], ws_id: Any) -> tuple[str, dict[str, Any]]:
        ws_id, spec = self._git_spec(ws_id)
        if not self._can_access(actor, ws_id):
            raise WorldError(
                "FORBIDDEN",
                f"角色 {actor.get('name')} 无权访问工作区 {ws_id}",
                details={"reason": "workspace_denied", "workspace": ws_id},
            )
        return ws_id, spec

    def _git(
        self,
        args: list[str],
        *,
        cwd: Path,
        env: dict[str, str] | None = None,
        check: bool = True,
    ) -> tuple[int, str, str]:
        try:
            return _git(args, cwd=cwd, env=env, check=check)
        except RegistryError as exc:
            raise WorldError("INTERNAL_ERROR", str(exc), details={"reason": "git_failed"}) from exc

    def _rev_parse(self, cwd: Path, ref: str) -> str:
        _code, out, _err = self._git(["rev-parse", "--verify", ref], cwd=cwd)
        sha = out.strip()
        if not sha:
            raise WorldError("INTERNAL_ERROR", f"无法解析 git 引用: {ref}")
        return sha

    def _canonical_head(self, ws_id: str) -> str:
        _ws, spec = self._git_spec(ws_id)
        branch = spec.get("branch") or "main"
        return self._rev_parse(self._bare_repo(ws_id), f"refs/heads/{branch}")

    def _canonical_base(self, ws_id: str, head: str) -> str:
        bare = self._bare_repo(ws_id)
        _code, out, _err = self._git(["rev-list", "--max-parents=0", head], cwd=bare)
        roots = [line for line in out.splitlines() if line.strip()]
        if not roots:
            raise WorldError("INTERNAL_ERROR", f"无法定位工作区 {ws_id} 的基线提交")
        return roots[0].strip()

    def _log(self, repo: Path, ref: str, limit: int) -> list[dict[str, Any]]:
        _code, out, _err = self._git(
            ["log", f"--max-count={limit}", "--format=%H%x1f%an%x1f%s%x1f%aI", ref],
            cwd=repo,
            check=False,
        )
        rows: list[dict[str, Any]] = []
        for line in out.splitlines():
            parts = line.split("\x1f")
            if len(parts) != 4:
                continue
            rows.append({"sha": parts[0], "author": parts[1], "message": parts[2], "date": parts[3]})
        return rows

    def _sandbox_root(self, actor: dict[str, Any]) -> Path:
        if self.sandbox_root_resolver is None:
            raise WorldError("CONFIG_ERROR", "当前场景未配置沙盒目录解析器")
        agent_id = actor.get("agent_id") or actor.get("name")
        if not agent_id:
            raise WorldError("FORBIDDEN", "调用者缺少 agent_id", details={"reason": "unauthenticated"})
        try:
            raw = self.sandbox_root_resolver(str(agent_id))
        except Exception as exc:  # pragma: no cover - defensive
            raise WorldError("FORBIDDEN", "无法解析调用者沙盒", details={"reason": "sandbox_unresolved"}) from exc
        if raw is None:
            raise WorldError("FORBIDDEN", "调用者没有可用沙盒", details={"reason": "sandbox_unresolved"})
        root = Path(raw)
        if root.is_symlink() or not root.is_dir():
            raise WorldError("FORBIDDEN", "调用者沙盒目录不合法", details={"reason": "sandbox_unresolved"})
        return root.resolve()

    def _clone_path(self, actor: dict[str, Any], ws_id: str) -> Path:
        root = self._sandbox_root(actor)
        clone = root / "workspaces" / ws_id
        try:
            check_under(clone, root)
        except RegistryError as exc:
            raise WorldError(
                "FORBIDDEN",
                f"工作区副本路径越出沙盒: {ws_id}",
                details={"reason": "sandbox_escape", "workspace": ws_id},
            ) from exc
        if clone.is_symlink() or not clone.is_dir():
            raise WorldError(
                "BAD_REQUEST",
                f"沙盒中不存在 git 工作区副本 workspaces/{ws_id}，请稍后重试或联系控制器",
                details={"reason": "missing_sandbox_clone", "workspace": ws_id},
            )
        git_dir = clone / ".git"
        if git_dir.is_symlink() or not git_dir.is_dir():
            raise WorldError(
                "BAD_REQUEST",
                f"沙盒工作区 workspaces/{ws_id} 不是 git 仓库",
                details={"reason": "missing_sandbox_clone", "workspace": ws_id},
            )
        if not clone.resolve().is_relative_to(root):
            raise WorldError(
                "FORBIDDEN",
                f"工作区副本路径越出沙盒: {ws_id}",
                details={"reason": "sandbox_escape", "workspace": ws_id},
            )
        return clone

    def _try_clone_path(self, actor: dict[str, Any], ws_id: str) -> Path | None:
        try:
            return self._clone_path(actor, ws_id)
        except WorldError:
            return None

    def _actor_identity(self, actor: dict[str, Any]) -> tuple[str, str]:
        name = str(actor.get("name") or actor.get("agent_id") or "agent")
        return name, _sanitize_email(name)

    @staticmethod
    def _fit_truncated(data: dict[str, Any], key: str) -> dict[str, Any]:
        """Fit a response, shrinking ``key`` until the socket limit is satisfied."""
        try:
            return fit_world_response(data)
        except WorldError as exc:
            if exc.code != "RESULT_TOO_LARGE":
                raise
        text = str(data.get(key) or "")
        for size in (60000, 20000, 8000, 4000, 1000, 0):
            candidate = dict(data)
            candidate[key] = text[:size]
            candidate["truncated"] = True
            try:
                return fit_world_response(candidate)
            except WorldError as exc:
                if exc.code != "RESULT_TOO_LARGE":
                    raise
        raise WorldError("RESULT_TOO_LARGE", "结果超出 world 响应上限")

    # ------------------------------------------------------------- operations
    def _op_status(self, actor: dict[str, Any], params: dict[str, Any]) -> OpResult:
        ws_id, _spec = self._require_git(actor, params.get("workspace"))
        branch = _spec.get("branch") or "main"
        head = self._canonical_head(ws_id)
        data: dict[str, Any] = {
            "workspace": ws_id,
            "branch": branch,
            "head_sha": head,
            "base_sha": self._canonical_base(ws_id, head),
            "commits": self._log(self._bare_repo(ws_id), f"refs/heads/{branch}", 10),
        }
        clone = self._try_clone_path(actor, ws_id)
        if clone is not None:
            data["local_head_sha"] = self._rev_parse(clone, "HEAD")
            _code, out, _err = self._git(["status", "--porcelain"], cwd=clone)
            data["local_dirty"] = bool(out.strip())
        return OpResult(
            data=fit_world_response(data),
            mutated=False,
            target_keys=[f"ws:{ws_id}"],
        )

    def _op_sync(self, actor: dict[str, Any], params: dict[str, Any]) -> OpResult:
        ws_id, spec = self._require_git(actor, params.get("workspace"))
        branch = spec.get("branch") or "main"
        clone = self._clone_path(actor, ws_id)
        bare = self._bare_repo(ws_id)
        head = self._canonical_head(ws_id)
        self._git(
            ["fetch", "--quiet", "--no-tags", str(bare), f"refs/heads/{branch}:refs/remotes/origin/{branch}"],
            cwd=clone,
        )
        local_head = self._rev_parse(clone, "HEAD")
        remote_ref = f"origin/{branch}"
        code, out, _err = self._git(["rev-list", "--count", f"HEAD..refs/remotes/origin/{branch}"], cwd=clone, check=False)
        behind = int(out.strip()) if code == 0 and out.strip().isdigit() else 0
        data = {
            "workspace": ws_id,
            "branch": branch,
            "head_sha": head,
            "remote_ref": remote_ref,
            "local_head_sha": local_head,
            "behind_count": behind,
        }
        return OpResult(data=fit_world_response(data), mutated=False, target_keys=[f"ws:{ws_id}"])

    def _op_diff(self, actor: dict[str, Any], params: dict[str, Any]) -> OpResult:
        ws_id, spec = self._require_git(actor, params.get("workspace"))
        against = params.get("against", "head")
        if against not in {"head", "base"}:
            raise WorldError("BAD_REQUEST", "against 仅支持 head 或 base", details={"param": "against"})
        branch = spec.get("branch") or "main"
        clone = self._clone_path(actor, ws_id)
        bare = self._bare_repo(ws_id)
        world_dir = self._world_dir()
        tmp = Path(tempfile.mkdtemp(prefix=".ws-diff-", dir=str(world_dir)))
        try:
            self._git(["init", "--quiet", str(tmp)], cwd=world_dir)
            self._git(["fetch", "--quiet", "--no-tags", str(bare), f"refs/heads/{branch}"], cwd=tmp)
            canonical = self._rev_parse(tmp, "FETCH_HEAD")
            if against == "base":
                _code, out, _err = self._git(["rev-list", "--max-parents=0", canonical], cwd=tmp)
                roots = [line for line in out.splitlines() if line.strip()]
                base_ref = roots[0].strip() if roots else canonical
            else:
                base_ref = canonical
            self._git(["fetch", "--quiet", "--no-tags", str(clone), "HEAD"], cwd=tmp)
            local_head = self._rev_parse(tmp, "FETCH_HEAD")
            _code, diff, _err = self._git(
                ["diff", "--no-color", "--no-ext-diff", base_ref, local_head],
                cwd=tmp,
                check=False,
            )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        data = {
            "workspace": ws_id,
            "branch": branch,
            "against": against,
            "head_sha": canonical,
            "local_head_sha": local_head,
            "diff": diff,
        }
        return OpResult(
            data=self._fit_truncated(data, "diff"),
            mutated=False,
            target_keys=[f"ws:{ws_id}"],
        )

    @staticmethod
    def _conflict_preview(work: Path, files: list[str]) -> str:
        chunks: list[str] = []
        total = 0
        for rel in files:
            path = work / rel
            if path.is_symlink() or not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            hunk: list[str] = []
            inside = False
            for line in text.splitlines():
                if line.startswith("<<<<<<<"):
                    inside = True
                if inside:
                    hunk.append(line)
                if line.startswith(">>>>>>>"):
                    inside = False
            if not hunk:
                continue
            block = f"--- {rel} ---\n" + "\n".join(hunk)
            remaining = _CONFLICT_PREVIEW_LIMIT - total
            if remaining <= 0:
                break
            block = block[:remaining]
            chunks.append(block)
            total += len(block)
        return "\n".join(chunks)[:_CONFLICT_PREVIEW_LIMIT]

    def _op_merge(self, actor: dict[str, Any], params: dict[str, Any]) -> OpResult:
        ws_id, spec = self._require_git(actor, params.get("workspace"))
        branch = spec.get("branch") or "main"
        dry_run = params.get("dry_run", False)
        if type(dry_run) is not bool:
            raise WorldError("BAD_REQUEST", "dry_run 必须是布尔值", details={"param": "dry_run"})
        message = params.get("message")
        if message is not None and (
            not isinstance(message, str) or not message.strip() or len(message) > _MERGE_MESSAGE_LIMIT
        ):
            raise WorldError(
                "BAD_REQUEST",
                f"message 必须是非空字符串且不超过 {_MERGE_MESSAGE_LIMIT} 字符",
                details={"param": "message"},
            )
        expected_head = params.get("expected_head")
        if expected_head is not None and (not isinstance(expected_head, str) or not expected_head.strip()):
            raise WorldError("BAD_REQUEST", "expected_head 必须是非空字符串", details={"param": "expected_head"})

        clone = self._clone_path(actor, ws_id)
        _code, porcelain, _err = self._git(["status", "--porcelain"], cwd=clone)
        if porcelain.strip():
            raise WorldError(
                "BAD_REQUEST",
                f"工作区 {ws_id} 存在未提交改动，请先在本地 git commit 后再合并",
                details={
                    "reason": "dirty_worktree",
                    "workspace": ws_id,
                    "branch": branch,
                    "target_key": f"ws:{ws_id}",
                },
            )

        bare = self._bare_repo(ws_id)
        current_head = self._canonical_head(ws_id)
        if expected_head is not None and expected_head != current_head:
            raise WorldError(
                "CONFLICT",
                f"工作区 {ws_id} 的远端已变化：期望 {expected_head}，实际 {current_head}",
                details={
                    "reason": "head_mismatch",
                    "workspace": ws_id,
                    "branch": branch,
                    "expected_head": expected_head,
                    "actual_head": current_head,
                    "target_key": f"ws:{ws_id}",
                },
            )

        local_head = self._rev_parse(clone, "HEAD")
        has_current = self._git(["cat-file", "-e", f"{current_head}^{{commit}}"], cwd=clone, check=False)[0] == 0
        if has_current:
            ancestor_code, _out, _err = self._git(
                ["merge-base", "--is-ancestor", local_head, current_head], cwd=clone, check=False
            )
            if ancestor_code == 0:
                data = {
                    "workspace": ws_id,
                    "branch": branch,
                    "merged": False,
                    "already_up_to_date": True,
                    "head_sha": current_head,
                }
                return OpResult(data=fit_world_response(data), mutated=False, target_keys=[f"ws:{ws_id}"])

        actor_name, actor_email = self._actor_identity(actor)
        commit_message = message.strip() if isinstance(message, str) else f"Merge {actor_name} into {branch}"
        identity = {
            "GIT_AUTHOR_NAME": actor_name,
            "GIT_AUTHOR_EMAIL": actor_email,
            "GIT_COMMITTER_NAME": actor_name,
            "GIT_COMMITTER_EMAIL": actor_email,
            "GIT_MERGE_AUTOEDIT": "no",
        }
        world_dir = self._world_dir()
        merge_root = Path(tempfile.mkdtemp(prefix=".ws-merge-", dir=str(world_dir)))
        work = merge_root / "work"
        try:
            self._git(
                ["clone", "--quiet", "--no-hardlinks", "--branch", branch, "--", str(bare), str(work)],
                cwd=world_dir,
            )
            self._git(["fetch", "--quiet", "--no-tags", str(clone), "HEAD"], cwd=work)
            ancestor_code, _a_out, _a_err = self._git(
                ["merge-base", "--is-ancestor", "FETCH_HEAD", current_head], cwd=work, check=False
            )
            if ancestor_code == 0:
                data = {
                    "workspace": ws_id,
                    "branch": branch,
                    "merged": False,
                    "already_up_to_date": True,
                    "head_sha": current_head,
                }
                return OpResult(data=fit_world_response(data), mutated=False, target_keys=[f"ws:{ws_id}"])
            code, merge_out, merge_err = self._git(
                ["merge", "--no-ff", "--no-edit", "-m", commit_message, "FETCH_HEAD"],
                cwd=work,
                env=identity,
                check=False,
            )
            if code != 0:
                _u_code, unmerged, _u_err = self._git(
                    ["diff", "--name-only", "--diff-filter=U"], cwd=work, check=False
                )
                files = [line.strip() for line in unmerged.splitlines() if line.strip()]
                if files:
                    preview = self._conflict_preview(work, files)
                    raise WorldError(
                        "CONFLICT",
                        f"合并冲突 ({ws_id}): {', '.join(files)}",
                        details={
                            "reason": "merge_conflict",
                            "workspace": ws_id,
                            "branch": branch,
                            "head_sha": current_head,
                            "conflicting_files": files,
                            "conflict_preview": preview,
                            "target_key": f"ws:{ws_id}",
                        },
                    )
                raise WorldError(
                    "INTERNAL_ERROR",
                    f"合并失败 ({ws_id}): {merge_err.strip() or merge_out.strip()}",
                    details={"reason": "merge_failed", "workspace": ws_id},
                )
            new_head = self._rev_parse(work, "HEAD")
            _d_code, changed, _d_err = self._git(
                ["diff", "--name-only", current_head, new_head], cwd=work, check=False
            )
            files_changed = [line.strip() for line in changed.splitlines() if line.strip()]
            if dry_run:
                data = {
                    "workspace": ws_id,
                    "branch": branch,
                    "merged": True,
                    "dry_run": True,
                    "head_sha": current_head,
                    "files_changed": files_changed,
                }
                return OpResult(data=fit_world_response(data), mutated=False, target_keys=[f"ws:{ws_id}"])
            push_code, push_out, push_err = self._git(
                ["push", "--quiet", str(bare), f"HEAD:refs/heads/{branch}"],
                cwd=work,
                check=False,
            )
            if push_code != 0:
                raise WorldError(
                    "CONFLICT",
                    f"无法推送工作区 {ws_id} 的合并结果：{push_err.strip() or push_out.strip()}",
                    details={
                        "reason": "non_fast_forward",
                        "workspace": ws_id,
                        "branch": branch,
                        "head_sha": current_head,
                        "target_key": f"ws:{ws_id}",
                    },
                )
            if self._invariant_runner is not None:
                try:
                    self._invariant_runner()
                except BaseException:
                    self._git(["update-ref", f"refs/heads/{branch}", current_head], cwd=bare, check=False)
                    raise
            data = {
                "workspace": ws_id,
                "branch": branch,
                "merged": True,
                "head_sha": new_head,
                "previous_head_sha": current_head,
                "files_changed": files_changed,
            }
            return OpResult(data=fit_world_response(data), mutated=True, target_keys=[f"ws:{ws_id}"])
        finally:
            shutil.rmtree(merge_root, ignore_errors=True)

    # ---------------------------------------------------------------- dispatch
    def execute(
        self,
        actor: dict[str, Any],
        op: str,
        params: dict[str, Any],
        *,
        read_only_check: bool = False,
    ) -> OpResult:
        full_op = op if op.startswith("ws.") else f"ws.{op}"
        if full_op not in _WS_PARAMS:
            raise WorldError("UNKNOWN_OP", f"未知工作区操作: {full_op}")
        if not isinstance(params, dict):
            raise WorldError("BAD_REQUEST", f"{full_op} 参数必须是 JSON 对象")
        extra = set(params) - _WS_PARAMS[full_op]
        if extra:
            raise WorldError("BAD_REQUEST", f"{full_op} 参数不合法: 未知参数 {sorted(extra)}")
        if read_only_check and full_op == "ws.merge":
            raise WorldError("FORBIDDEN", "只读检查不能执行 ws.merge", details={"reason": "read_only_violation"})
        if full_op == "ws.list":
            rows = [self._summary_row(actor, name) for name in self._visible(actor)]
            return OpResult(data=fit_world_response({"workspaces": rows}), mutated=False, target_keys=[])
        if full_op == "ws.status":
            return self._op_status(actor, params)
        if full_op == "ws.sync":
            return self._op_sync(actor, params)
        if full_op == "ws.diff":
            return self._op_diff(actor, params)
        return self._op_merge(actor, params)
