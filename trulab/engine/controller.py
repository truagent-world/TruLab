from __future__ import annotations

"""Run commands, flat channel scheduling, and durable Agent conversations."""

from collections import defaultdict
from contextlib import contextmanager, nullcontext
import getpass
import queue
import re
import sys
import threading
import time
from pathlib import Path
from uuid import uuid4

from trulab.engine.prompt import (
    build_claim_prompt,
    build_turn_prompt,
    explicit_send,
    is_archived,
    is_incoming,
    mentions_agent,
    message_text,
    rows_to_messages,
    session_rejected,
)
from trulab.engine.repl import _loop, connect, execute_command, local_server_generation
import trulab.engine.tool_router as tool_router
from trulab.engine.tool_router import CLAIM_TARGET_ID
from trulab.observability.observer import Observer, observed_reply
from trulab.observability.trace import Trace
from trulab.protocol.agents import normalize_selector
from trulab.protocol.errors import RegistryError
from trulab.protocol.policy import ContextPolicy, discussion_block
from trulab.protocol.runtime_config import RuntimeConfig
from trulab.raft.client import RaftError
from trulab.runtime.environment import EnvError, RunEnvironment
from trulab.runtime.harness import HarnessError, HarnessStopped
from trulab.runtime.router import RuntimeRouter, for_run
from trulab.runtime.key_store import load_keys, save_keys
from trulab.runtime.registry import RunRegistry
from trulab.runtime.tools import TaskServer
from trulab.workflow.events import has_pending_blocking_events, persist_clock
from trulab.workflow.tasks import Tasks
from trulab.world.gateway import WorldGateway
from trulab.world.l1.workspaces import diff_shared_snapshots, snapshot_shared_workspace


MAX_HELD_REREVIEWS = RuntimeConfig.max_held_rereviews


class RunController:
    def __init__(
        self,
        client,
        harness: RuntimeRouter,
        directory,
        *,
        create=False,
        state_dir=Path("state"),
        read_secret=None,
        runtime: RuntimeConfig | None = None,
    ):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", directory.name):
            raise RegistryError("Run ID allows only 1–32 letters, digits, underscores, and hyphens")
        self.client, self.harness = client, harness
        self.runtime = runtime or RuntimeConfig()
        self.registry = RunRegistry(directory, create=create)
        self.registry.acquire_controller()
        try:
            from trulab.engine.lifecycle import ensure_server
            self.client = ensure_server(self.registry, client, create=create)
        except BaseException:
            self.registry.close()
            raise
        self.lock = threading.RLock()
        self._poll_lock = threading.Lock()
        self._key_lock = threading.Lock()
        self._world_lock = threading.RLock()
        self.world = None
        self._notes = queue.Queue()
        self._thinking_agents = set()
        self._agent_locks = defaultdict(threading.RLock)
        self._interrupted_agents = set()
        self._retry_after = {}
        self._schedule_elapsed = None
        self._schedule_last_tick = None
        self._schedule_last_saved = 0.0
        self._poll_count = 0
        self._last_activity_at = time.monotonic()
        self.stop_runs = threading.Event()
        self.auto_run = True
        self.current = None
        self.read_secret = read_secret
        self.env = RunEnvironment(directory, state_dir)
        self.env.read_secret = self._prompt_secret
        self.trace = Trace(directory / "events.jsonl", recover=True)
        self.policy = ContextPolicy(max_bytes=self.runtime.context_max_bytes)
        self.key_path = state_dir / f"agent-keys-{directory.name}.json"
        self.generation = local_server_generation()
        self.api_keys = load_keys(self.key_path, self.generation)
        self.raft_keys = {}
        self._agent_tool_send_count = {}
        self._active_prompt_seen = {}
        self._active_claim_turns = {}
        self.socket = None
        self.tasks = Tasks(
            self.registry,
            self.client,
            self.trace,
            actor_resolver=self._actor_for,
            world_checker=self.check_world,
        )
        self.agents = []
        self.reload()
        self.observer = Observer(self.registry, secrets=self.api_keys.values())
        self.trace.on_append = self.observer.legacy
        self.trace.on_publication = self.observer.system_publication
        self.registry.on_commit = self.observer.system_changed

    def reload(self):
        state = self.registry.read()
        self.harness.bind(state)
        self.agents = [{**agent, "id": aid} for aid, agent in state["agents"].items()]
        self.channels = [{**channel, "id": cid} for cid, channel in state["channels"].items()]
        self._ensure_world_loaded(state)

    def _ensure_world_loaded(self, state=None):
        lock = getattr(self, "_world_lock", None)
        with lock if lock is not None else nullcontext():
            if getattr(self, "world", None) is not None:
                return self.world
            data = state if state is not None else self.registry.read()
            world_cfg = (data.get("config") or {}).get("world")
            if not world_cfg:
                return None
            self.world = self._build_world_gateway(world_cfg)
            return self.world

    def _build_world_gateway(self, world_cfg: dict) -> WorldGateway:
        return WorldGateway.from_run(
            self.registry.directory,
            world_cfg,
            runtime=getattr(self, "runtime", None),
            sandbox_root_resolver=self.env.sandbox_root,
        )

    def _actor_for(self, aid, state=None, *, is_system=False):
        if is_system or aid is None:
            return {
                "agent_id": None,
                "name": "system",
                "role": "system",
                "groups": [],
                "group_names": [],
                "is_system": True,
            }
        data = state if state is not None else self.registry.read()
        agent = data["agents"].get(aid)
        if not agent:
            raise RegistryError("Agent does not belong to this Run")
        groups = list(agent.get("groups") or [])
        group_names = [data["groups"][gid]["name"] for gid in groups if gid in data.get("groups", {})]
        return {
            "agent_id": aid,
            "name": agent["name"],
            "role": agent.get("role", ""),
            "groups": groups,
            "group_names": group_names,
            "is_system": False,
        }

    def check_world(self, op, params=None, *, task=None, actor=None) -> bool:
        """Run a silent World predicate without refreshing activity timers."""
        gateway = self._ensure_world_loaded()
        if gateway is None:
            raise RegistryError("The current Scenario has no World enabled; cannot evaluate World predicates")
        if actor is None:
            actor = self._actor_for(None, is_system=True)
        return gateway.check(actor, op, params or {}, task=task)

    def dispatch_world(self, aid, op, params=None, *, is_system=False):
        gateway = self._ensure_world_loaded()
        if gateway is None:
            raise RegistryError("The current Scenario has no service resource tools enabled")
        self._last_activity_at = time.monotonic()
        actor = self._actor_for(aid, is_system=is_system)
        try:
            result, audit = gateway.call(actor, op, params or {})
        except Exception as exc:
            err_code = getattr(exc, "code", None) or type(exc).__name__
            err_details = getattr(exc, "details", None) or None
            signals = list(getattr(exc, "_concurrency_signals", ()) or ())
            if getattr(self, "trace", None):
                rec = {
                    "op": "service_resource_call",
                    "agent_id": aid,
                    "actor": actor["name"],
                    "world_op": op,
                    "ok": False,
                    "mutated": False,
                    "error_code": err_code,
                    "error": str(exc)[:400],
                }
                if signals:
                    rec["concurrency_signals"] = signals
                self.trace.append(rec)
            observer = getattr(self, "observer", None)
            if observer and hasattr(observer, "service_resource_call"):
                observer.service_resource_call(
                    aid, op, ok=False, mutated=False, error_code=err_code,
                    error=str(exc), details=err_details,
                    **({"concurrency_signals": signals} if signals else {}),
                )
            raise
        mutated = bool(audit.get("mutated"))
        target_keys = list(audit.get("target_keys") or [])
        signals = list(audit.get("concurrency_signals") or [])
        if getattr(self, "trace", None):
            rec = {
                "op": "service_resource_call",
                "agent_id": aid,
                "actor": actor["name"],
                "world_op": op,
                "ok": True,
                "mutated": mutated,
                "target_keys": target_keys,
            }
            if signals:
                rec["concurrency_signals"] = signals
            self.trace.append(rec)
        observer = getattr(self, "observer", None)
        if observer and hasattr(observer, "service_resource_call"):
            observer.service_resource_call(
                aid, op, ok=True, mutated=mutated, target_keys=target_keys,
                **({"revisions": audit["revisions"]} if audit.get("revisions") else {}),
                **({"concurrency_signals": signals} if signals else {}),
            )
        return result

    def _prompt_secret(self, prompt):
        return self.read_secret(prompt) if self.read_secret else getpass.getpass(prompt)

    @staticmethod
    def _channel_kind(channel: dict) -> str:
        kind = channel.get("kind") if isinstance(channel, dict) else None
        if kind in {"task", "collab"}:
            return kind
        if isinstance(channel, dict) and channel.get("task_id"):
            return "task"
        return "collab"

    @staticmethod
    def _desired_channel_members(state: dict, cid: str) -> set:
        channel = state["channels"][cid]
        selectors = channel.get("members_selectors") or ()
        if channel.get("wildcard") or "*" in selectors:
            return set(state["agents"].keys())
        explicit = {aid for aid in channel.get("agents", []) if aid in state["agents"]}
        bound_groups = set(channel.get("groups") or [])
        via_groups = {
            aid
            for aid, agent in state["agents"].items()
            if bound_groups & set(agent.get("groups") or [])
        }
        return explicit | via_groups

    def _raft_member_ids(self, cid) -> set:
        found = set()
        for row in self.client.agent_members(cid) or []:
            if isinstance(row, dict):
                if row.get("id"):
                    found.add(row["id"])
                elif row.get("agentId"):
                    found.add(row["agentId"])
            elif isinstance(row, str):
                found.add(row)
        return found

    def prepare_admin(self):
        try:
            self.env.ensure_admin()
            state = self.registry.read()
            for aid in state["agents"]:
                self.env.ensure_agent(aid)
            self.reconcile_members()
            if self.socket is None:
                self.socket = TaskServer(self.env.data_root / "tools.sock", self.identify, self.tool_dispatch)
            return ""
        except (OSError, EnvError, RaftError, RegistryError) as exc:
            return str(exc)

    def identify(self, uid):
        accounts = self.env._load_state().get("agents", {})
        matches = [
            aid for aid, record in accounts.items()
            if record.get("uid") == uid and aid in self.registry.read()["agents"]
        ]
        if len(matches) != 1:
            raise RegistryError("This process identity is not an Agent in this Run")
        return matches[0]

    def require_member(self, aid, cid):
        state = self.registry.read()
        if aid not in state["agents"] or cid not in state["channels"]:
            raise RegistryError("Agent/Channel does not belong to this Run")
        if aid not in self._desired_channel_members(state, cid):
            raise RegistryError("Not an explicit Channel member or a member of a bound Group")
        if aid not in self._raft_member_ids(cid):
            raise RegistryError("Only Channel members can access or operate on this Channel")

    def _tool_target(self, aid, value):
        return tool_router.tool_target(self, aid, value)

    @staticmethod
    def _tool_request_id(request):
        return tool_router.tool_request_id(request)

    def _read_discussion(self, aid, request):
        return tool_router.read_discussion(self, aid, request)

    def _has_active_agents(self):
        with self.lock:
            return bool(getattr(self, "_thinking_agents", ()))

    def _advance_tool_seen(self, aid, target_id, seq):
        return tool_router.advance_tool_seen(self, aid, target_id, seq)

    def _send_discussion(self, aid, request):
        return tool_router.send_discussion(self, aid, request)

    def _task_receipts(self):
        return tool_router.task_receipts(self)

    def tool_dispatch(self, aid, request):
        with self._agent_locks[aid]:
            if aid in self._interrupted_agents or not self.registry.read()["agents"][aid].get("enabled", True):
                raise RegistryError("Agent is paused")
        with self.observer.world_scope(aid) if request.get("action") == "world" else nullcontext():
            return tool_router.tool_dispatch(self, aid, request)

    def transition_task(self, task_id, aid, action, *, note=None, from_tool=False):
        return tool_router.transition_task(self, task_id, aid, action, note=note, from_tool=from_tool)

    def _named(self, bucket, name):
        raw = str(name).strip() if name is not None else ""
        items = self.registry.read()[bucket]
        if raw in items:
            return raw
        matches = [key for key, item in items.items() if item.get("name") == raw]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            candidates = [raw]
            if bucket == "agents" and raw.startswith("@") and len(raw) > 1:
                stripped = raw[1:]
                candidates.append(stripped)
                name_matches = [key for key, item in items.items() if item.get("name") == stripped]
                if len(name_matches) == 1:
                    return name_matches[0]
            for candidate in candidates:
                raft_matches = [key for key, item in items.items() if item.get("raft_name") == candidate]
                if len(raft_matches) == 1:
                    return raft_matches[0]
        raise RegistryError(f"Cannot find a unique {bucket}: {name}")

    def _server_name(self, kind, name):
        safe = re.sub(r"[^a-z0-9_-]", "-", name.lower()).strip("-")[:23] or kind
        return f"{safe}-{uuid4().hex[:8]}"

    def set_agent_enabled(self, aid, enabled):
        with self._agent_locks[aid]:
            with self.registry.transaction() as state:
                state["agents"][aid]["enabled"] = enabled
            if not enabled:
                with self.lock:
                    self._retry_after.pop(aid, None)
                    running = aid in self._thinking_agents
                if running:
                    self._interrupted_agents.add(aid)
                    self.harness.interrupt_agent(aid)

    def _check_turn(self, aid):
        if aid in self._interrupted_agents:
            raise HarnessStopped("Agent turn was interrupted", reason="cancelled")

    def create_agent(self, name, role="", api_key=None, *, enabled=True):
        if any(agent["name"] == name for agent in self.registry.read()["agents"].values()):
            raise RegistryError("An Agent with this name already exists")
        agent = self.client.create_agent(
            self._server_name("agent", name),
            description=f"TruLab run:{self.registry.directory.name}",
        )
        aid = agent["id"]
        with self.registry.transaction() as state:
            state["agents"][aid] = {"name": name, "raft_name": agent["name"], "role": role, "groups": [], "enabled": enabled}
        self.env.ensure_agent(aid)
        self._enroll_agent(aid)
        self.reload()
        if api_key:
            self.bind_key(aid, api_key)
        return aid

    def _enroll_agent(self, aid):
        state = self.registry.read()
        for cid, channel in state["channels"].items():
            if not isinstance(channel, dict) or channel.get("archived") or channel.get("archivedAt"):
                continue
            if aid not in self._desired_channel_members(state, cid):
                continue
            try:
                actual = self._raft_member_ids(cid)
            except Exception:
                actual = set(channel.get("members") or [])
            if aid not in actual:
                self._sync_channel_member(aid, cid, True)

    def bind_key(self, aid, api_key):
        if getattr(self, "observer", None):
            self.observer.trace.register_secret(api_key)
        self.api_keys[aid] = api_key
        self.harness.set_api_key(aid, api_key)
        save_keys(
            self.key_path,
            self.generation,
            {key: value for key, value in self.api_keys.items() if key in self.registry.read()["agents"]},
        )

    def _resolve_binding(self, state, members, groups, agents):
        wildcard = False
        selectors = []
        norm_groups = []
        norm_agents = []
        group_ids = {info["name"]: gid for gid, info in state["groups"].items() if isinstance(info, dict) and info.get("name")}
        agent_ids = {info["name"]: aid for aid, info in state["agents"].items() if isinstance(info, dict) and info.get("name")}

        def add_group(gid):
            if gid not in norm_groups:
                norm_groups.append(gid)

        def add_agent(aid):
            if aid not in norm_agents:
                norm_agents.append(aid)

        def take(token):
            nonlocal wildcard
            if not isinstance(token, str) or not token.strip():
                raise RegistryError("Channel member selector must be a non-empty string")
            token = token.strip()
            if token in state["groups"]:
                add_group(token)
                return
            if token in state["agents"]:
                add_agent(token)
                return
            selector = normalize_selector(
                token,
                groups=set(group_ids),
                agent_names=set(agent_ids),
                allow_wildcard=True,
                label="channel.members",
            )
            if selector not in selectors:
                selectors.append(selector)
            if selector == "*":
                wildcard = True
            elif selector.startswith("group:"):
                add_group(group_ids[selector[len("group:"):]])
            elif selector.startswith("agent:"):
                add_agent(agent_ids[selector[len("agent:"):]])

        for token in list(members or []) + list(groups or []) + list(agents or ()):
            take(token)
        return wildcard, selectors, norm_groups, norm_agents

    def create_channel(
        self,
        name,
        *,
        members=None,
        groups=(),
        agents=(),
        wake_mode="all",
        kind="collab",
        task_id=None,
        adhoc=False,
        created_by=None,
        topic=None,
    ):
        if not isinstance(name, str) or not name.strip():
            raise RegistryError("Channel name cannot be empty")
        name = name.strip()
        if kind not in {"collab", "task"}:
            raise RegistryError("Channel kind must be collab or task")
        if adhoc and kind != "collab":
            raise RegistryError("Ad-hoc channels must be collaboration channels")
        if wake_mode not in {"all", "mention_only", "none"}:
            raise RegistryError("Channel wake_mode must be all, mention_only, or none")
        if topic is not None:
            if not isinstance(topic, str):
                raise RegistryError("Channel topic must be a string")
            topic = topic.strip()[:200] or None
        state = self.registry.read()
        if any(channel.get("name") == name for channel in state["channels"].values() if isinstance(channel, dict)):
            raise RegistryError("A Channel with this name already exists")
        wildcard, selectors, norm_groups, norm_agents = self._resolve_binding(state, members, groups, agents)
        raft_requested = self._server_name("channel", name)
        kwargs = {
            "visibility": "private",
            "description": f"TruLab run:{self.registry.directory.name}",
        }
        if task_id:
            kwargs["task_id"] = task_id
        channel = self.client.create_channel(raft_requested, **kwargs)
        cid = channel["id"]
        raft_name = channel.get("name") or raft_requested
        with self.registry.transaction() as data:
            data["channels"][cid] = {
                "id": cid,
                "name": name,
                "raft_name": raft_name,
                "kind": kind,
                "task_id": task_id,
                "adhoc": bool(adhoc),
                "created_by": created_by,
                "topic": topic,
                "wildcard": wildcard,
                "members_selectors": selectors,
                "groups": norm_groups,
                "agents": norm_agents,
                "members": [],
                "wake_mode": wake_mode,
            }
        self.reload()
        for aid in sorted(self._desired_channel_members(self.registry.read(), cid)):
            self._sync_channel_member(aid, cid, True)
        return cid

    def create_group(self, name):
        if not isinstance(name, str) or not name.strip():
            raise RegistryError("Group name cannot be empty")
        existing = next((gid for gid, group in self.registry.read()["groups"].items() if group["name"] == name), None)
        if existing is not None:
            return existing
        gid = "G" + uuid4().hex
        with self.registry.transaction() as state:
            existing = next((key for key, group in state["groups"].items() if group["name"] == name), None)
            if existing is not None:
                return existing
            state["groups"][gid] = {"name": name}
        return gid

    def _sync_channel_member(self, aid, cid, joined):
        with self.registry.transaction() as data:
            opkey = f"membership:{aid}:{cid}"
            data["operations"][opkey] = {"kind": "membership", "agent": aid, "channel": cid, "joined": joined}
        if joined:
            if aid not in self._raft_member_ids(cid):
                self.client.add_member(cid, aid)
            self.env.ensure_agent(aid)
        else:
            self.env.stop_agent(aid)
            if aid in self._raft_member_ids(cid):
                self.client.remove_member(cid, aid)
            observer = getattr(self, "observer", None)
            if observer:
                observer.trace.emit(
                    "agent.channel_left",
                    agent_id=aid,
                    channel_id=cid,
                    data={"time_semantics": "successful_server_removal_confirmation_not_transition_time"},
                )
        observer = getattr(self, "observer", None)
        if observer:
            observer.trace.emit(
                "channel.permission_applied",
                agent_id=aid,
                channel_id=cid,
                data={
                    "status": "granted" if joined else "revoked",
                    "semantics": "raft_membership_not_world_permission",
                },
            )
        with self.registry.transaction() as data:
            members = data["channels"][cid]["members"]
            if joined and aid not in members:
                members.append(aid)
            if not joined and aid in members:
                members.remove(aid)
            data["operations"].pop(opkey, None)

    def set_member(self, aid, cid, joined):
        state = self.registry.read()
        if aid not in state["agents"] or cid not in state["channels"]:
            raise RegistryError("Agent/Channel does not belong to this Run")
        channel = state["channels"][cid]
        if not joined:
            if channel.get("wildcard") or "*" in (channel.get("members_selectors") or ()):
                raise RegistryError("Cannot remove an individual member from an all-members Channel")
            bound = set(channel.get("groups") or [])
            if bound & set(state["agents"][aid].get("groups") or []):
                raise RegistryError("This Agent has access to this Channel through a bound Group; remove it from that Group with leave")
        with self.registry.transaction() as data:
            agents_list = data["channels"][cid].setdefault("agents", [])
            if joined and aid not in agents_list:
                agents_list.append(aid)
            elif not joined and aid in agents_list:
                agents_list.remove(aid)
        self._sync_channel_member(aid, cid, joined)

    def join_group(self, aid, gid):
        state = self.registry.read()
        if aid not in state["agents"] or gid not in state["groups"]:
            raise RegistryError("Agent or Group does not belong to this Run")
        with self.registry.transaction() as data:
            data["operations"][f"join:{aid}:{gid}"] = {"kind": "join_group", "agent": aid, "group": gid}
            if gid not in data["agents"][aid]["groups"]:
                data["agents"][aid]["groups"].append(gid)
        state = self.registry.read()
        for cid, channel in state["channels"].items():
            if channel.get("archived") or channel.get("archivedAt"):
                continue
            if gid in (channel.get("groups") or []):
                self._sync_channel_member(aid, cid, True)
        with self.registry.transaction() as data:
            data["operations"].pop(f"join:{aid}:{gid}", None)

    def leave_group(self, aid, gid):
        state = self.registry.read()
        if aid not in state["agents"] or gid not in state["groups"]:
            raise RegistryError("Agent or Group does not belong to this Run")
        self.env.stop_agent(aid)
        with self.registry.transaction() as data:
            data["operations"][f"leave:{aid}:{gid}"] = {"kind": "leave_group", "agent": aid, "group": gid}
            groups = data["agents"][aid]["groups"]
            if gid in groups:
                groups.remove(gid)
        state = self.registry.read()
        for cid, channel in state["channels"].items():
            if channel.get("archived") or channel.get("archivedAt"):
                continue
            if aid not in self._desired_channel_members(state, cid):
                try:
                    actual = self._raft_member_ids(cid)
                except Exception:
                    actual = set()
                if aid in actual or aid in channel.get("members", []):
                    self._sync_channel_member(aid, cid, False)
        with self.registry.transaction() as data:
            data["operations"].pop(f"leave:{aid}:{gid}", None)

    def reconcile_members(self):
        state = self.registry.read()
        for aid in list(state.get("agents") or {}):
            self.env.ensure_agent(aid)
        for op in list(state["operations"].values()):
            if op.get("kind") == "membership":
                self._sync_channel_member(op["agent"], op["channel"], op["joined"])
            elif op.get("kind") == "leave_group":
                self.leave_group(op["agent"], op["group"])
            elif op.get("kind") == "join_group":
                self.join_group(op["agent"], op["group"])
        state = self.registry.read()
        for cid, channel in state["channels"].items():
            if not isinstance(channel, dict) or channel.get("archived") or channel.get("archivedAt"):
                continue
            try:
                actual = self._raft_member_ids(cid)
            except Exception:
                actual = set()
            desired = self._desired_channel_members(state, cid)
            for aid in sorted(desired - actual):
                self._sync_channel_member(aid, cid, True)
            extras = (actual | set(channel.get("members") or [])) - desired
            for aid in sorted(extras):
                if aid in state["agents"]:
                    self._sync_channel_member(aid, cid, False)
                elif aid in actual:
                    self.client.remove_member(cid, aid)
            with self.registry.transaction() as data:
                if cid in data["channels"]:
                    data["channels"][cid]["members"] = sorted(desired)

    def target(self, target_id=None):
        tid = target_id or self.current
        if not tid:
            raise RegistryError("Use a channel first with use")
        state = self.registry.read()
        if tid not in state["channels"]:
            raise RegistryError("Target does not belong to this Run")
        return self._channel_target(tid, state["channels"][tid]), tid

    def _channel_target(self, tid, stored):
        try:
            info = {} if is_archived(stored) else self.client.get_channel(tid)
        except Exception:
            info = None
        if not isinstance(info, dict):
            info = {}
        merged = dict(info)
        merged["id"] = tid
        merged["name"] = stored.get("name") or merged.get("name") or tid
        merged["raft_name"] = stored.get("raft_name") or merged.get("name")
        merged["kind"] = self._channel_kind(stored)
        merged["task_id"] = stored.get("task_id")
        merged["wake_mode"] = stored.get("wake_mode", "all")
        merged["archived"] = is_archived(stored) or is_archived(info)
        return merged

    @contextmanager
    def writable_channel(self, target):
        # A local task transition must not archive the channel between check and post.
        with self.registry.channel_lock(task_id=target["task_id"], channel_id=target["id"]):
            channel = self.registry.read()["channels"][target["id"]]
            if is_archived(target) or is_archived(channel):
                raise RegistryError("Target is archived and read-only")
            yield channel

    def board(self):
        state = self.registry.read()
        fsm = self.tasks.machine(state)
        agents = state.get("agents") or {}
        tasks = [task for task in (state.get("tasks") or {}).values() if isinstance(task, dict)]
        sections = []
        for status in fsm.states:
            lines = []
            for task in tasks:
                if task.get("status") != status:
                    continue
                owner = task.get("assignee_agent_id")
                if owner and owner in agents:
                    assignee = agents[owner].get("name") or owner
                else:
                    assignee = "-"
                channel_id = task.get("channel_id") or "-"
                lines.append(f"  {task['id']}  [{task.get('phase')}]  {task.get('title')}  {assignee}  {channel_id}")
            sections.append(f"[{status}]\n" + "\n".join(lines))
        return "\n".join(sections)

    def execute(self, line):
        return execute_command(self, line)

    def _targets(self):
        return [self._channel_target(cid, stored)
                for cid, stored in self.registry.read()["channels"].items() if isinstance(stored, dict)]

    def _archive_unread(self, aid, cid, progress):
        floor = tool_router.read_through(progress)
        return [row for row in self.client.messages(cid, floor)
                if int(row.get("seq") or 0) > floor and is_incoming(row, aid)]

    def _has_triggering_messages(self, aid, cid, target, state, task, seen_floor):
        rows = self.client.messages(cid, seen_floor)
        fresh = [row for row in rows if is_incoming(row, aid)]
        if not fresh:
            return False
        channel = state["channels"].get(cid) or {}
        kind = self._channel_kind(channel or target)
        agent = state["agents"][aid]
        handle = agent["raft_name"]
        mentioned = any(mentions_agent(row, aid, handle) for row in fresh)
        if kind == "task":
            if task is None:
                return mentioned
            fsm = self.tasks.machine(state)
            if fsm.is_terminal(task.get("status")):
                return False
            if aid in (task.get("active_members") or []):
                return True
            return mentioned
        wake_mode = channel.get("wake_mode", target.get("wake_mode", "all"))
        if wake_mode == "none":
            return False
        if wake_mode == "mention_only":
            return mentioned
        return True

    def _eligible(self, aid, target, state):
        cid = target["id"]
        try:
            self.require_member(aid, cid)
        except RegistryError:
            return False
        channel = state["channels"].get(cid) or {}
        progress = (state.get("sessions") or {}).get(f"{aid}:{cid}", {})
        if is_archived(channel) or is_archived(target):
            return bool(self._archive_unread(aid, cid, progress))
        kind = self._channel_kind(channel or target)
        task = None
        if kind == "task":
            task_id = channel.get("task_id") or target.get("task_id")
            if task_id:
                task = (state.get("tasks") or {}).get(task_id)
        fsm = self.tasks.machine(state)
        pending = progress.get("pending")
        if isinstance(pending, dict):
            if not pending.get("held"):
                return True
            if task and fsm.is_terminal(task["status"]) and not pending.get("held_needs_review"):
                return False
            if pending.get("held_needs_review") or progress.get("wake"):
                return True
            seen_floor = max(int(progress.get("seen", 0) or 0), int(pending.get("held_at_seq", pending.get("seen", 0)) or 0))
            return self._has_triggering_messages(aid, cid, target, state, task, seen_floor)
        if pending:
            return True
        if task and fsm.is_terminal(task["status"]):
            return False
        if progress.get("wake"):
            return True
        return self._has_triggering_messages(aid, cid, target, state, task, int(progress.get("seen", 0) or 0))

    def _claim_queue_check(self, aid, state):
        fsm = self.tasks.machine(state)
        actor = self._actor_for(aid, state)
        opened = []
        for task in (state.get("tasks") or {}).values():
            if not isinstance(task, dict):
                continue
            try:
                if fsm.is_unassigned(task.get("status")) and fsm.is_eligible(actor, task, is_member=True):
                    opened.append(task)
            except RegistryError:
                continue
        sessions = state.get("sessions") or {}
        claim_sess = sessions.get(f"{aid}:{CLAIM_TARGET_ID}") or {}
        if not opened:
            rev = int(state.get("task_queue_revision") or 0)
            recheck_rev = int(claim_sess.get("recheck_rev") or 0)
            return rev, recheck_rev, []
        rev = int(state.get("task_queue_revision") or 1)
        prefix = f"{aid}:"
        recheck_rev = int(claim_sess.get("recheck_rev") or 0)
        for key, sess in sessions.items():
            if isinstance(key, str) and key.startswith(prefix) and isinstance(sess, dict):
                recheck_rev = max(recheck_rev, int(sess.get("recheck_rev") or 0))
        checked = int(claim_sess.get("queue_seen") or 0)
        recheck_seen = int(claim_sess.get("recheck_seen") or 0)
        if rev > checked or recheck_rev > recheck_seen:
            return rev, recheck_rev, opened
        return rev, recheck_rev, []

    def poll(self):
        poll_lock = self.__dict__.setdefault("_poll_lock", threading.Lock())
        with poll_lock:
            if time.monotonic() - getattr(self, "_receipts_polled_at", 0) > 2:
                self._task_receipts()
                self._receipts_polled_at = time.monotonic()
            if getattr(self, "observer", None) and time.monotonic() - getattr(self, "_trace_polled_at", 0) > 2:
                self.observer.scan_messages(self.client, self._targets())
                self._trace_polled_at = time.monotonic()
            self._spawn_thinkers()
            self._poll_count = getattr(self, "_poll_count", 0) + 1
        return ""

    def is_quiescent(self, now=None) -> bool:
        now = time.monotonic() if now is None else float(now)
        if getattr(self, "_poll_count", 0) < 1:
            return False
        if self._has_active_agents():
            return False
        with self.lock:
            retry_after = dict(getattr(self, "_retry_after", {}))
        if any(ts > now for ts in retry_after.values()):
            return False
        state = self.registry.read()
        if has_pending_blocking_events(state):
            return False
        fsm = self.tasks.machine(state)
        tasks = state.get("tasks") or {}
        for op in (state.get("operations") or {}).values():
            if not isinstance(op, dict) or op.get("kind") != "create_task" or not op.get("requester_agent_id"):
                continue
            task = tasks.get(op.get("id"))
            if not task or not fsm.is_terminal(task.get("status")):
                continue
            if not op.get("receipt_sent") and not op.get("receipt_skipped"):
                return False
        targets = self._targets()
        for aid, agent in state["agents"].items():
            if not agent.get("enabled", True) or not self.runtime_ready(aid):
                continue
            for target in targets:
                if self._eligible(aid, target, state):
                    return False
            if self._claim_queue_check(aid, state)[2]:
                return False
        return True

    def _spawn_thinkers(self, force=False):
        if self.stop_runs.is_set() or (not force and not self.auto_run):
            return
        targets = self._targets()
        for aid, agent in self.registry.read()["agents"].items():
            if not agent.get("enabled", True):
                continue
            with self.lock:
                if aid in self._thinking_agents or self._retry_after.get(aid, 0) > time.monotonic():
                    continue
                if not self.runtime_ready(aid):
                    continue
            state = self.registry.read()
            if aid not in state["agents"]:
                continue
            task_targets = []
            collab_targets = []
            held_targets = []
            archived_targets = []
            for target in targets:
                if is_archived(target):
                    archived_targets.append(target)
                    continue
                pending = (state.get("sessions") or {}).get(f"{aid}:{target['id']}", {}).get("pending")
                if isinstance(pending, dict) and pending.get("held"):
                    held_targets.append(target)
                    continue
                if target.get("kind") == "task":
                    task_targets.append(target)
                else:
                    collab_targets.append(target)
            chosen = None
            mode = None
            for target in task_targets:
                if self._eligible(aid, target, state):
                    chosen, mode = target, "channel"
                    break
            if mode is None:
                for target in collab_targets:
                    if self._eligible(aid, target, state):
                        chosen, mode = target, "channel"
                        break
            if mode is None and self._claim_queue_check(aid, state)[2]:
                mode = "claim"
            if mode is None:
                for target in held_targets + archived_targets:
                    if self._eligible(aid, target, state):
                        chosen, mode = target, "channel"
                        break
            if mode is None:
                continue
            with self._agent_locks[aid]:
                if not self.registry.read()["agents"][aid].get("enabled", True):
                    continue
                with self.lock:
                    if self.stop_runs.is_set() or aid in self._thinking_agents:
                        continue
                    self._thinking_agents.add(aid)
                    self._last_activity_at = time.monotonic()
                # Reopen the adapter only once the interrupted worker has exited.
                if aid in self._interrupted_agents:
                    self.harness.allow_agent(aid)
                    self._interrupted_agents.remove(aid)
            threading.Thread(target=self._work, args=(aid, chosen), daemon=True).start()

    def _fail_work(self, aid, target_id, exc):
        error_event = {"op": "work_failed", "agent_id": aid, "target_id": target_id, "error_type": type(exc).__name__}
        if getattr(exc, "code", None):
            error_event["error_code"] = exc.code
        if getattr(exc, "status", None) is not None:
            error_event["http_status"] = exc.status
        if getattr(self, "trace", None):
            self.trace.append(error_event)
        try:
            name = self.registry.read()["agents"][aid]["name"]
        except Exception:
            name = aid
        self._note(f"{name}: {exc}")
        runtime = getattr(self, "runtime", RuntimeConfig())
        delay = runtime.held_backoff_seconds if getattr(exc, "code", None) == "send_held" else runtime.error_backoff_seconds
        with self.lock:
            self._retry_after[aid] = time.monotonic() + delay

    def _work(self, aid, target):
        try:
            if target is None:
                self.claim_once(aid)
            else:
                self.reply_once(aid, target)
        except Exception as exc:
            with self._agent_locks[aid]:
                if aid not in self._interrupted_agents:
                    self._fail_work(aid, target["id"] if target else CLAIM_TARGET_ID, exc)
        finally:
            with self.lock:
                self._thinking_agents.discard(aid)
                self._last_activity_at = time.monotonic()

    def _raft_key(self, aid):
        key_lock = self.__dict__.setdefault("_key_lock", threading.Lock())
        with key_lock:
            if aid not in self.raft_keys:
                self.raft_keys[aid] = self.client.mint_agent_key(aid)
            return self.raft_keys[aid]

    def _publish(self, aid, target, pending, continue_anyway=False):
        observer = getattr(self, "observer", None)
        receipt = None
        if pending["body"]:
            submission = observer.submission(aid, target, pending) if observer else nullcontext()
            with self.writable_channel(target) as channel, submission:
                raft_name = channel.get("raft_name") or channel["name"]
                receipt = self.client.send_as_agent(
                    self._raft_key(aid),
                    raft_name,
                    pending["body"],
                    pending["seen"],
                    target=f"#{raft_name}",
                    idempotency_key=pending["id"],
                    continue_anyway=continue_anyway,
                )
        if observer:
            observer.delivered(aid, target, pending, receipt)
        return receipt

    def _deliver(self, aid, target, pending, continue_anyway=False):
        cid = target["id"]
        self.require_member(aid, cid)
        try:
            self._publish(aid, target, pending, continue_anyway)
        except RaftError as exc:
            if not continue_anyway and getattr(exc, "code", None) == "send_held":
                held_count = int(pending.get("held_count", 0)) + 1
                seen_seq = int(pending.get("seen", 0) or 0)
                held_at_seq = seen_seq
                try:
                    rows = self.client.messages(cid, seen_seq)
                    held_at_seq = max((int(row.get("seq") or 0) for row in rows), default=seen_seq)
                except Exception:
                    pass
                max_rereviews = getattr(getattr(self, "runtime", None), "max_held_rereviews", MAX_HELD_REREVIEWS)
                held_pending = {
                    **pending,
                    "held": True,
                    "held_count": held_count,
                    "held_needs_review": held_count <= max_rereviews,
                    "held_at_seq": held_at_seq,
                }
                self.registry.update_progress(aid, cid, pending=held_pending)
                if getattr(self, "trace", None):
                    self.trace.append({
                        "op": "result_held",
                        "agent_id": aid,
                        "target_id": cid,
                        "result_id": pending["id"],
                        "seen": seen_seq,
                        "held_count": held_count,
                        "error_code": exc.code,
                    })
            raise
        self.registry.update_progress(aid, cid, pending=None, seen=pending["seen"], wake=False)
        if getattr(self, "trace", None):
            self.trace.append({
                "op": "delivered",
                "agent_id": aid,
                "target_id": cid,
                "result_id": pending["id"],
                "seen": pending["seen"],
                "published": bool(pending["body"]),
            })
        try:
            name = self.registry.read()["agents"][aid]["name"]
        except Exception:
            name = aid
        self._note(f"{name} → {cid}: {pending['body'] or '(no public reply needed)'}")

    def _readonly_workspace_dirs(self, actor):
        gateway = self._ensure_world_loaded()
        if gateway is None or not getattr(gateway, "has_workspaces", False):
            return ()
        try:
            projections = gateway.workspace_projections_for([actor]) or {}
        except Exception:
            return ()
        spec = projections.get(actor.get("name")) or projections.get(actor.get("agent_id")) or {}
        found = []
        for pair in spec.get("readonly") or []:
            ws_id = pair[0] if isinstance(pair, (list, tuple)) and pair else pair
            if not isinstance(ws_id, str) or not ws_id:
                continue
            candidates = []
            if hasattr(self.env, "readonly_workspace_path"):
                try:
                    candidates.append(self.env.readonly_workspace_path(ws_id))
                except Exception:
                    pass
            data_root = getattr(self.env, "data_root", None)
            if data_root is not None:
                candidates.append(Path(data_root) / "workspaces_ro" / ws_id)
            for path in candidates:
                try:
                    if Path(path).exists():
                        found.append(Path(path))
                        break
                except OSError:
                    continue
        return tuple(found)

    def _shared_workspace_paths(self, actor):
        """Resolve ``[(ws_id, path)]`` for the shared workspaces this actor may write."""
        gateway = self._ensure_world_loaded()
        if gateway is None or not getattr(gateway, "has_workspaces", False):
            return []
        try:
            projections = gateway.workspace_projections_for([actor]) or {}
        except Exception:
            return []
        spec = projections.get(actor.get("name")) or projections.get(actor.get("agent_id")) or {}
        found: list[tuple[str, Path]] = []
        for pair in spec.get("shared") or []:
            ws_id = pair[0] if isinstance(pair, (list, tuple)) and pair else pair
            if not isinstance(ws_id, str) or not ws_id:
                continue
            candidates = []
            if hasattr(self.env, "shared_workspace_path"):
                try:
                    candidates.append(self.env.shared_workspace_path(ws_id))
                except Exception:
                    pass
            data_root = getattr(self.env, "data_root", None)
            if data_root is not None:
                candidates.append(Path(data_root) / "workspaces_shared" / ws_id)
            for path in candidates:
                try:
                    if Path(path).is_dir():
                        found.append((ws_id, Path(path)))
                        break
                except OSError:
                    continue
        return found

    def _shared_workspace_dirs(self, actor):
        return tuple(path for _ws_id, path in self._shared_workspace_paths(actor))

    def _uid_actor_names(self) -> dict[int, str]:
        """Map shared-workspace file UIDs to scenario actor names."""
        try:
            raw = self.env.uid_to_agent_map() or {}
        except Exception:
            return {}
        if not raw:
            return {}
        try:
            agents = self.registry.read().get("agents") or {}
        except Exception:
            agents = {}
        names: dict[int, str] = {}
        for uid, agent_id in raw.items():
            agent = agents.get(agent_id) if isinstance(agents, dict) else None
            if isinstance(agent, dict) and agent.get("name"):
                names[uid] = str(agent["name"])
            else:
                names[uid] = str(agent_id)
        return names

    def _begin_shared_turn(self, actor):
        """Snapshot every accessible shared workspace and record the actor's reads."""
        before: dict[str, dict] = {}
        paths = self._shared_workspace_paths(actor)
        if not paths:
            return before
        gateway = self._ensure_world_loaded()
        if gateway is None:
            return before
        actor_name = str(actor.get("name") or actor.get("agent_id") or "")
        for ws_id, path in paths:
            try:
                snapshot = snapshot_shared_workspace(path)
            except Exception:
                continue
            before[ws_id] = snapshot
            keys = [f"ws_shared:{ws_id}/{rel}" for rel in snapshot]
            if keys:
                try:
                    gateway.tracker.record_read(actor_name, keys)
                except Exception:
                    continue
        return before

    def _finish_shared_turn(self, actor, before, *, aid=None):
        """Diff turn-boundary shared snapshots, feed the tracker, and emit an audit event."""
        if not before:
            return []
        gateway = self._ensure_world_loaded()
        if gateway is None:
            return []
        actor_name = str(actor.get("name") or actor.get("agent_id") or "")
        uid_to_actor = self._uid_actor_names()
        paths = dict(self._shared_workspace_paths(actor))
        observer = getattr(self, "observer", None)
        audited: list[dict] = []
        for ws_id, snapshot in before.items():
            path = paths.get(ws_id)
            if path is None:
                continue
            try:
                after = snapshot_shared_workspace(path)
            except Exception:
                continue
            diff = diff_shared_snapshots(
                snapshot,
                after,
                uid_to_actor=uid_to_actor,
                default_actor=actor_name,
            )
            changes = list(diff.get("changes") or [])
            if not changes:
                continue
            signals: list[dict] = []
            for change in changes:
                keys = [f"ws_shared:{ws_id}/{change.get('path')}"]
                try:
                    detected = gateway.tracker.record_write(
                        str(change.get("actor") or actor_name),
                        f"ws.shared.{change.get('action')}",
                        keys,
                    )
                except Exception:
                    detected = []
                for signal in detected:
                    signals.append({"workspace": ws_id, "path": change.get("path"), **signal})
            audited.extend({**change, "workspace": ws_id} for change in changes)
            if observer is not None:
                try:
                    observer.observe_workspace_fs_changed(
                        ws_id,
                        actor_name,
                        created=diff.get("created") or [],
                        modified=diff.get("modified") or [],
                        deleted=diff.get("deleted") or [],
                        changes=changes,
                        concurrency_signals=signals,
                        agent_id=aid,
                    )
                except Exception:
                    pass
        return audited

    def _model_turn(self, aid, prompt_text, resume_id, run, key, runtime_kind, *, target=None, manifest=None, task=None):
        observer = getattr(self, "observer", None)
        cid = target["id"] if target is not None else CLAIM_TARGET_ID
        if getattr(self, "trace", None):
            self.trace.append({
                "op": "model_start",
                "agent_id": aid,
                "target_id": cid,
                "resume": bool(resume_id),
                "claim_check": target is None,
            })
        try:
            if observer:
                with observer.attempt(aid, target, prompt_text, resume_id, run, manifest, task, runtime_kind=runtime_kind) as (sink, observed):
                    options = {"event_sink": sink} if getattr(self.harness, "supports_events", False) else {}
                    result = self.harness.turn(aid, prompt_text, run.cwd, run=run, key_file=key, session_id=resume_id, **options)
                    observed[0] = result
                    return result
            return self.harness.turn(aid, prompt_text, run.cwd, run=run, key_file=key, session_id=resume_id)
        except Exception as exc:
            if getattr(self, "trace", None):
                self.trace.append({"op": "model_failed", "agent_id": aid, "target_id": cid, "error_type": type(exc).__name__})
            raise

    @observed_reply
    def reply_once(self, aid, target):
        cid = target["id"]
        self.require_member(aid, cid)
        state = self.registry.read()
        channel = state["channels"][cid]
        progress = state["sessions"].get(f"{aid}:{cid}", {})
        archived = is_archived(channel) or is_archived(target)
        pending_existing = None if archived else progress.get("pending")
        held_pending = None
        if isinstance(pending_existing, dict) and pending_existing.get("held"):
            held_pending = pending_existing
        elif pending_existing:
            with self._agent_locks[aid]:
                self._check_turn(aid)
                self._deliver(aid, target, pending_existing)
            return
        fsm = self.tasks.machine(state)
        task = None
        if self._channel_kind(channel) == "task" and channel.get("task_id"):
            task = (state.get("tasks") or {}).get(channel["task_id"])
        if (not archived and task and fsm.is_terminal(task["status"])
                and not (held_pending and held_pending.get("held_needs_review"))):
            return
        rows = self._archive_unread(aid, cid, progress) if archived else self.client.messages(cid)
        if archived and not rows:
            return
        observer = getattr(self, "observer", None)
        if observer:
            observer.observe_messages(rows, cid)
        effective_seen = int(progress.get("seen", 0) or 0)
        if held_pending:
            effective_seen = max(effective_seen, int(held_pending.get("seen", 0) or 0))
        unread = [row for row in rows if int(row.get("seq") or 0) > effective_seen]
        channel_name = channel.get("name") or cid
        batch = self.policy.pending_batch(rows_to_messages(unread, channel_name))
        consumed = max((message.seq for message in batch), default=effective_seen)
        if held_pending and unread and len(batch) == sum(1 for row in unread if message_text(row)):
            consumed = max(consumed, max(int(row.get("seq") or 0) for row in unread))
        fresh = [row for row in unread if int(row.get("seq") or 0) <= consumed]
        context_rows = [row for row in rows if int(row.get("seq") or 0) <= consumed]
        actor = self._actor_for(aid, state)
        self.env.ensure_agent(aid)
        readonly_dirs = self._readonly_workspace_dirs(actor)
        shared_dirs = self._shared_workspace_dirs(actor)
        shared_before = self._begin_shared_turn(actor)
        run = self.env.agent_run(
            aid,
            cid,
            readonly_workspace_dirs=readonly_dirs,
            shared_workspace_dirs=shared_dirs,
        )
        session_id = progress.get("id")
        if observer:
            observer.observe_turn_prepared(
                aid,
                cid,
                sandbox_root=run.cwd,
                workspace_roots=run.add_dirs,
                session_id=session_id,
                platform_task_id=task["id"] if task else None,
            )
        header, rendered = build_turn_prompt(
            self, aid, target, state,
            task=task, run=run, fresh=fresh, held_pending=held_pending, fsm=fsm,
        )
        full_text, full_manifest = rendered(rows_to_messages(context_rows, channel_name))
        fresh_text, fresh_manifest = rendered(rows_to_messages(fresh, channel_name))
        full = header + discussion_block(full_text, full_manifest)
        prompt = header + discussion_block(fresh_text, fresh_manifest, incremental=True) if session_id else full
        runtime_kind, credential = self._runtime_credentials(aid)
        key = self.env.write_key(credential) if credential else None

        def turn(prompt_text, resume_id):
            return self._model_turn(aid, prompt_text, resume_id, run, key, runtime_kind, target=target,
                                    manifest=full_manifest if prompt_text == full else fresh_manifest, task=task)

        try:
            with self.lock:
                tool_sends_before = self.__dict__.setdefault("_agent_tool_send_count", {}).get(aid, 0)
                self.__dict__.setdefault("_active_prompt_seen", {})[(aid, cid)] = consumed
            try:
                result = turn(prompt, session_id)
            except HarnessError as exc:
                if not (runtime_kind == 'dsh' and session_id and session_rejected(str(exc))):
                    # A failed run may have partially executed tools. Keep its
                    # session for inspection/retry, but never advance seen.
                    if exc.session_id:
                        self.registry.update_progress(aid, cid, id=exc.session_id)
                    raise
                self.registry.update_progress(aid, cid, id=None)
                if key:
                    key.unlink(missing_ok=True)
                key = self.env.write_key(credential) if credential else None
                result = turn(full, None)
            # A transition tool may have archived the channel during this turn.
            # Only acknowledge the submitted batch, never the new terminal update.
            if archived or is_archived(self.target(cid)[0]):
                with self._agent_locks[aid]:
                    self._check_turn(aid)
                    self.registry.update_progress(aid, cid, id=result.session_id or session_id, seen=consumed, wake=False)
                    if observer:
                        observer.archive_read()
                    if getattr(self, "trace", None):
                        self.trace.append({"op": "archive_read", "agent_id": aid, "target_id": cid, "seen": consumed})
                return
            with self.lock:
                used_tool_send = self.__dict__.setdefault("_agent_tool_send_count", {}).get(aid, 0) > tool_sends_before
            body = explicit_send(result.text)
            if (
                body is None
                and "```raft-send" not in result.text
                and result.text.strip() != "NO_REPLY"
                and not used_tool_send
            ):
                body = result.text.strip()
            pending = {"id": str(uuid4()), "body": body or "", "seen": consumed}
            if held_pending:
                pending["held_count"] = int(held_pending.get("held_count", 0))
            with self._agent_locks[aid]:
                self._check_turn(aid)
                self.registry.update_progress(aid, cid, id=result.session_id or session_id, pending=pending)
                if observer:
                    observer.saved(pending["id"])
                if getattr(self, "trace", None):
                    self.trace.append({"op": "result_saved", "agent_id": aid, "target_id": cid, "result_id": pending["id"]})
                self._deliver(aid, target, pending)
        finally:
            self._finish_shared_turn(actor, shared_before, aid=aid)
            with self.lock:
                self.__dict__.setdefault("_active_prompt_seen", {}).pop((aid, cid), None)
            if key:
                key.unlink(missing_ok=True)

    @observed_reply
    def claim_once(self, aid):
        state = self.registry.read()
        rev, recheck_rev, opened = self._claim_queue_check(aid, state)
        if not opened:
            return
        if not self.runtime_ready(aid):
            raise RegistryError("Claim check requires a ready Agent Runtime")
        fsm = self.tasks.machine(state)
        prompt = build_claim_prompt(self, aid, state, opened=opened, fsm=fsm)
        progress = self.registry.progress(aid, CLAIM_TARGET_ID)
        session_id = progress.get("id")
        self.env.ensure_agent(aid)
        run = self.env.agent_run(aid, "claim_queue")
        runtime_kind, credential = self._runtime_credentials(aid)
        key = self.env.write_key(credential) if credential else None
        token = uuid4().hex
        slot = {"token": token, "claimed_ids": [], "in_flight_ids": set()}
        with self.lock:
            self.__dict__.setdefault("_active_claim_turns", {})[aid] = slot

        def turn(prompt_text, resume_id):
            return self._model_turn(aid, prompt_text, resume_id, run, key, runtime_kind, manifest={})

        try:
            try:
                result = turn(prompt, session_id)
            except HarnessError as exc:
                if exc.session_id:
                    self.registry.update_progress(aid, CLAIM_TARGET_ID, id=exc.session_id)
                if not (runtime_kind == 'dsh' and session_id and session_rejected(str(exc))):
                    raise
                self.registry.update_progress(aid, CLAIM_TARGET_ID, id=None)
                if key:
                    key.unlink(missing_ok=True)
                key = self.env.write_key(credential) if credential else None
                result = turn(prompt, None)
            with self._agent_locks[aid]:
                self._check_turn(aid)
                self.registry.update_progress(
                    aid,
                    CLAIM_TARGET_ID,
                    id=result.session_id or session_id,
                    queue_seen=rev,
                    recheck_seen=recheck_rev,
                )
                if getattr(self, "trace", None):
                    self.trace.append({
                        "op": "claim_turn_completed",
                        "agent_id": aid,
                        "claimed_ids": list(slot.get("claimed_ids") or []),
                    })
        finally:
            with self.lock:
                self.__dict__.setdefault("_active_claim_turns", {}).pop(aid, None)
            if key:
                key.unlink(missing_ok=True)

    def _runtime_credentials(self, aid):
        harness = self.harness
        kind = harness.kind_for(aid)
        if harness.spec(aid).get("credential_env"):
            credential = harness.credential(aid)
        else:
            credential = self.api_keys.get(aid)
        if credential:
            harness.set_api_key(aid, credential)
            if getattr(self, "observer", None):
                self.observer.trace.register_secret(credential)
        return kind, credential

    def runtime_ready(self, aid):
        return self.harness.ready(aid, self.api_keys)

    def _note(self, text):
        if text:
            self._notes.put(text)

    def drain_notes(self):
        result = []
        while True:
            try:
                result.append(self._notes.get_nowait())
            except queue.Empty:
                return result

    def prompt_text(self):
        return f"[{self.registry.directory.name}] {self.current or '-'}{' auto' if self.auto_run else ''}> "

    def _halt_agents(self, reason=None):
        if self.stop_runs.is_set():
            return
        if reason is None:
            error = sys.exc_info()[1]
            reason = "manual_stop" if isinstance(error, KeyboardInterrupt) else "error" if error else "controller_exit"
        self.stop_runs.set()
        self.auto_run = False
        self.harness.cancel_all()
        try:
            persist_clock(self)
        except Exception:
            pass
        deadline = time.monotonic() + 10
        while self._thinking_agents and time.monotonic() < deadline:
            time.sleep(0.05)
        if self.socket:
            self.socket.close()
            self.socket = None
        if not self._thinking_agents:
            if getattr(self, "world", None) is not None:
                try:
                    self.world.close()
                finally:
                    self.world = None
            if getattr(self, "observer", None):
                self.observer.close(reason)
            self.registry.close()


def run_experiment(
    directory,
    timeout=None,
    *,
    create=False,
    client=None,
    duration=None,
    idle_timeout=None,
    non_interactive=False,
    runtime: RuntimeConfig | None = None,
    agent_runtimes=None,
):
    rt = runtime or RuntimeConfig()
    harness = for_run(directory, agent_runtimes, timeout=timeout if timeout is not None else rt.harness_timeout_seconds, runtime=rt)
    session = RunController(client or connect(), harness, directory, create=create, runtime=rt)
    try:
        harness.validate_agents()
        _loop(session, duration=duration, idle_timeout=idle_timeout, non_interactive=non_interactive)
    finally:
        session._halt_agents()
