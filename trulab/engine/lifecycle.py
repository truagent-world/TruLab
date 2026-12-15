from __future__ import annotations

"""Bind each Run to one Raft server and manage its lifecycle."""

from pathlib import Path
import shutil
from uuid import UUID, uuid4

from trulab.protocol.errors import RegistryError
from trulab.runtime.registry import RunRegistry
from trulab.raft.client import RaftError
from trulab.runtime.environment import RunEnvironment


def _exclusive(registry, server_id):
    UUID(server_id)
    for path in registry.directory.parent.glob("*/state.json"):
        if path.parent.resolve() == registry.directory:
            continue
        other = RunRegistry(path.parent).read()
        if other.get("server_id") == server_id:
            raise RegistryError(f"server is already used by Run {other['id']}")


def _find(client, slug):
    matches = [s for s in client.list_servers() if s.get("slug") == slug and not s.get("deletedAt")]
    if len(matches) > 1:
        raise RegistryError("server slug is not unique; refusing to bind")
    return matches[0] if matches else None


class WorkspaceCompatibilityError(RegistryError):
    """Safe, fixed messages describing a backend workspace incompatibility."""


def workspace_channels(client):
    """Inspect backend-owned channels without adopting them into the scenario."""
    if client.list_agents():
        raise WorkspaceCompatibilityError("Backend workspace already has extra Agents; cannot guarantee experiment isolation. Use a workspace with automatic Agents disabled.")
    channels = [c for c in client.list_channels() if c.get("name") != "all"]
    if any(c.get("type") != "private" or c.get("parentChannelId") or c.get("parentId")
           or c.get("allowExternalAgents") or c.get("allowGuestAgents") for c in channels):
        raise WorkspaceCompatibilityError("Backend workspace contains shared channels or existing tasks; cannot use it as a new isolated experiment workspace.")
    return {c["id"]: {"type": c["type"]} for c in channels}


def ensure_server(registry, client, *, create=False):
    state = registry.read()
    if state.get("deleting"):
        raise RegistryError("Run is being deleted; retry delete; it cannot resume")
    sid = state.get("server_id")
    if sid:
        _exclusive(registry, sid)
        scoped = client.for_server(sid)
        try:
            server = scoped.get_server()
        except RaftError as exc:
            if exc.status == 404:
                raise RegistryError("Original server is missing or inaccessible; refusing to create a replacement server") from exc
            raise
        if server["id"] != sid or server.get("slug") != state.get("server_slug"):
            raise RegistryError("Run server binding does not match")
        if not state["agents"] and not state["channels"] and not state.get("scenario_initialized"):
            if workspace_channels(scoped) != state.get("backend_channels", {}):
                raise WorkspaceCompatibilityError("Backend workspace initial channels changed; create a new Run; existing objects are not adopted automatically.")
        return scoped
    if state["agents"] or state["channels"]:
        raise RegistryError("Legacy Run has no bound server; use bind <Run> --server <ID>")
    slug = state.get("server_slug")
    if not slug:
        if not create:
            raise RegistryError("Run has no initialized server")
        slug = "trulab-" + uuid4().hex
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
            raise RegistryError("Run already has a server binding or creation record; refusing to rebind")
        _exclusive(registry, server_id)
        scoped = client.for_server(server_id)
        server = scoped.get_server()
        agents = {a["id"] for a in scoped.list_agents() if not a.get("deletedAt")}
        channels = {c["id"] for c in scoped.list_channels() if c.get("name") != "all"}
        if agents != set(state["agents"]) or channels != set(state["channels"]):
            raise RegistryError("Server objects do not match the legacy Run; split shared experiments first; cannot bind as a whole")
        for task in state["tasks"].values():
            channel_id = task.get("channel_id") if isinstance(task, dict) else None
            if channel_id is not None and channel_id not in state["channels"]:
                raise RegistryError("Task channel_id is not among this Run's channels")
        with registry.transaction() as current:
            current.update(server_id=server_id, server_slug=server["slug"])
    finally:
        registry.close()


def delete_run(directory, client, *, state_dir=Path("state")):
    directory = Path(directory)
    if directory.absolute() != directory.resolve():
        raise RegistryError("Refusing to delete a Run through a symlink or path traversal")
    registry = RunRegistry(directory)
    registry.acquire_controller()
    try:
        state = registry.read()
        sid = state.get("server_id")
        if not sid and state.get("server_slug"):
            server = _find(client, state["server_slug"])
            sid = server["id"] if server else None
        if not sid and (state["agents"] or state["channels"]):
            raise RegistryError("Legacy Run has no bound server; refusing to guess the deletion scope")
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
                    raise RegistryError("Server binding does not match; refusing to delete")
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
