from __future__ import annotations

"""Bind each Run to one Raft server and manage its lifecycle."""

from pathlib import Path
import shutil
from uuid import UUID, uuid4

from maslab.protocol.errors import RegistryError
from maslab.runtime.registry import RunRegistry
from maslab.raft.client import RaftError
from maslab.runtime.environment import RunEnvironment


def _exclusive(registry, server_id):
    UUID(server_id)
    for path in registry.directory.parent.glob("*/state.json"):
        if path.parent.resolve() == registry.directory:
            continue
        other = RunRegistry(path.parent).read()
        if other.get("server_id") == server_id:
            raise RegistryError(f"server 已被 Run {other['id']} 使用")


def _find(client, slug):
    matches = [s for s in client.list_servers() if s.get("slug") == slug and not s.get("deletedAt")]
    if len(matches) > 1:
        raise RegistryError("server slug 不唯一，拒绝绑定")
    return matches[0] if matches else None


class WorkspaceCompatibilityError(RegistryError):
    """Safe, fixed messages describing a backend workspace incompatibility."""


def workspace_channels(client):
    """Inspect backend-owned channels without adopting them into the scenario."""
    if client.list_agents():
        raise WorkspaceCompatibilityError("后端空间已有额外 Agent，无法保证实验隔离。请使用未启用自动 Agent 的空间。")
    channels = [c for c in client.list_channels() if c.get("name") != "all"]
    if any(c.get("type") != "private" or c.get("parentChannelId") or c.get("parentId")
           or c.get("allowExternalAgents") or c.get("allowGuestAgents") for c in channels):
        raise WorkspaceCompatibilityError("后端空间包含共享频道或已有任务，无法作为新的隔离实验空间。")
    return {c["id"]: {"type": c["type"]} for c in channels}


def ensure_server(registry, client, *, create=False):
    state = registry.read()
    if state.get("deleting"):
        raise RegistryError("Run 正在删除；请重试 delete，不能恢复运行")
    sid = state.get("server_id")
    if sid:
        _exclusive(registry, sid)
        scoped = client.for_server(sid)
        try:
            server = scoped.get_server()
        except RaftError as exc:
            if exc.status == 404:
                raise RegistryError("原 server 不存在或不可访问；拒绝创建替代 server") from exc
            raise
        if server["id"] != sid or server.get("slug") != state.get("server_slug"):
            raise RegistryError("Run 的 server 绑定不一致")
        if not state["agents"] and not state["channels"] and not state.get("scenario_initialized"):
            if workspace_channels(scoped) != state.get("backend_channels", {}):
                raise WorkspaceCompatibilityError("后端空间的初始频道已变化，请创建新的运行；不会自动接管已有对象。")
        return scoped
    if state["agents"] or state["channels"]:
        raise RegistryError("旧 Run 尚未绑定 server；请使用 bind <Run> --server <ID>")
    slug = state.get("server_slug")
    if not slug:
        if not create:
            raise RegistryError("Run 尚未初始化 server")
        slug = "maslab-" + uuid4().hex
        with registry.transaction() as current:
            current["server_slug"] = slug
    # The persisted slug recovers a committed POST whose response was lost.
    server = _find(client, slug)
    if server is None:
        try:
            server = client.create_server(state["id"], slug)
        except RaftError as exc:
            if exc.status != 409:
                raise
            server = _find(client, slug)
            if server is None:
                raise
    sid = server["id"]
    _exclusive(registry, sid)
    scoped = client.for_server(sid)
    # Backend workspace objects and scenario objects have separate ownership.
    # Persist the baseline with the binding so retries cannot silently adopt changes.
    baseline = workspace_channels(scoped)
    with registry.transaction() as current:
        current["server_id"] = sid
        current["backend_channels"] = baseline
    return scoped


def bind_existing(directory, client, server_id):
    registry = RunRegistry(directory)
    registry.acquire_controller()
    try:
        state = registry.read()
        if state.get("server_id") or state.get("server_slug") or state.get("deleting"):
            raise RegistryError("Run 已有 server 绑定或创建记录，拒绝改绑")
        _exclusive(registry, server_id)
        scoped = client.for_server(server_id)
        server = scoped.get_server()
        agents = {a["id"] for a in scoped.list_agents() if not a.get("deletedAt")}
        channels = {c["id"] for c in scoped.list_channels() if c.get("name") != "all"}
        if agents != set(state["agents"]) or channels != set(state["channels"]):
            raise RegistryError("server 对象与旧 Run 不一致；先拆分共享实验，不能整体绑定")
        for task in state["tasks"].values():
            channel_id = task.get("channel_id") if isinstance(task, dict) else None
            if channel_id is not None and channel_id not in state["channels"]:
                raise RegistryError("Task 的 channel_id 不在本 Run 的频道中")
        with registry.transaction() as current:
            current.update(server_id=server_id, server_slug=server["slug"])
    finally:
        registry.close()


def delete_run(directory, client, *, state_dir=Path("state")):
    directory = Path(directory)
    if directory.absolute() != directory.resolve():
        raise RegistryError("拒绝通过符号链接或路径穿越删除 Run")
    registry = RunRegistry(directory)
    registry.acquire_controller()
    try:
        state = registry.read()
        sid = state.get("server_id")
        if not sid and state.get("server_slug"):
            server = _find(client, state["server_slug"])
            sid = server["id"] if server else None
        if not sid and (state["agents"] or state["channels"]):
            raise RegistryError("旧 Run 未绑定 server；拒绝猜测删除范围")
        if sid:
            _exclusive(registry, sid)
            scoped = client.for_server(sid)
            try:
                server = scoped.get_server()
            except RaftError as exc:
                if exc.status not in (403, 404) or not state.get("deleting"):
                    raise
            else:
                if server.get("slug") != state.get("server_slug"):
                    raise RegistryError("server 绑定不一致，拒绝删除")
        env = RunEnvironment(directory, state_dir)
        env.ensure_admin()
        with registry.transaction() as current:
            current["deleting"] = True
            if sid:
                current["server_id"] = sid
        if sid and not state.get("server_deleted"):
            scoped.delete_server()
            with registry.transaction() as current:
                current["server_deleted"] = True
        # Keep the deletion intent and account map until cleanup has succeeded.
        env.destroy()
        for name in (f"agent-keys-{directory.name}.json",
                     f"env-accounts-{directory.name}.json",
                     f"env-accounts-{directory.name}.lock"):
            (state_dir / name).unlink(missing_ok=True)
        shutil.rmtree(registry.directory)
    finally:
        registry.close()
