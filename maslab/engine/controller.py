"""Run commands, task scheduling and durable Agent conversations."""
from __future__ import annotations

from contextlib import nullcontext
import getpass
import queue
import re
import threading
import time
from pathlib import Path
from uuid import uuid4

from maslab.engine.prompt import (
    build_turn_prompt,
    explicit_send,
    is_system,
    mentions_agent,
    message_text,
    rows_to_messages,
    session_rejected,
)
from maslab.engine.repl import _loop, connect, execute_command, local_server_generation
import maslab.engine.tool_router as tool_router
from maslab.observability.observer import Observer, observed_reply
from maslab.observability.trace import Trace
from maslab.protocol.errors import RegistryError
from maslab.protocol.policy import ContextPolicy
from maslab.protocol.runtime_config import RuntimeConfig
from maslab.raft.client import RaftError
from maslab.runtime.environment import EnvError, RunEnvironment
from maslab.runtime.harness import DshHarness, HarnessError
from maslab.runtime.interface import AgentRuntime
from maslab.runtime.key_store import load_keys, save_keys
from maslab.runtime.registry import RunRegistry
from maslab.runtime.tools import TaskServer
from maslab.workflow.events import evaluate_file_predicate, has_pending_blocking_events, persist_clock, tick_events
from maslab.workflow.tasks import Tasks
from maslab.world.gateway import WorldGateway


MAX_HELD_REREVIEWS = RuntimeConfig.max_held_rereviews


class RunController:
    def __init__(
        self,
        client,
        harness: AgentRuntime,
        directory,
        *,
        create=False,
        state_dir=Path("state"),
        read_secret=None,
        runtime: RuntimeConfig | None = None,
    ):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", directory.name):
            raise RegistryError("Run ID 只允许 1–32 位字母、数字、下划线和短横线")
        self.client, self.harness = client, harness
        self.runtime = runtime or RuntimeConfig()
        self.registry = RunRegistry(directory, create=create)
        self.registry.acquire_controller()
        try:
            from maslab.engine.lifecycle import ensure_server
            self.client = ensure_server(self.registry, client, create=create)
        except BaseException:
            self.registry.close()
            raise
        self.lock = threading.RLock()
        self._poll_lock = threading.Lock()
        self._sync_lock = threading.Lock()
        self._key_lock = threading.Lock()
        self._world_lock = threading.RLock()
        self.world = None
        self._notes = queue.Queue()
        self._thinking_agents = set()
        self._retry_after = {}
        self._last_file_sync = 0.0
        self._sync_thread_active = False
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
        self.socket = None
        self.tasks = Tasks(
            self.registry,
            self.client,
            self.require_member,
            self.trace,
            actor_resolver=self._actor_for,
            world_checker=self.check_world,
            file_checker=self.check_file_guard,
        )
        self.agents = []
        self.reload()
        self.observer = Observer(self.registry, secrets=self.api_keys.values())
        self.trace.on_append = self.observer.legacy
        self.trace.on_publication = self.observer.system_publication
        self.registry.on_commit = self.observer.system_changed

    def reload(self):
        state = self.registry.read()
        if hasattr(self.harness, 'bind'):
            self.harness.bind(state)
        self.agents = [dict(id=aid, **a) for aid, a in state["agents"].items()]
        self.channels = [dict(id=cid, **c) for cid, c in state["channels"].items()]
        self._ensure_world_loaded(state)

    def _ensure_world_loaded(self, state=None):
        lock = getattr(self, "_world_lock", None) or nullcontext()
        with lock:
            if getattr(self, "world", None) is not None:
                return self.world
            data = state if state is not None else self.registry.read()
            world_cfg = (data.get("config") or {}).get("world")
            if not world_cfg:
                return None
            self.world = self._build_world_gateway(world_cfg)
            return self.world

    def _resolve_channel_dir(self, channel_name: str) -> Path | None:
        channels = self.registry.read().get("channels", {})
        for cid, info in channels.items():
            if isinstance(info, dict) and info.get("name") == channel_name:
                env = getattr(self, "env", None)
                if env is None:
                    return None
                return env.paths(cid).channel_dir
        return None

    def _resolve_public_dir(self) -> Path | None:
        env = getattr(self, "env", None)
        if env is not None and getattr(env, "data_root", None):
            return env.data_root / "public"
        return None

    def _read_task_views(self) -> list[dict]:
        state = self.registry.read()
        channels = state.get("channels") or {}
        agents = state.get("agents") or {}
        views = []
        for t in (state.get("tasks") or {}).values():
            views.append(
                {
                    "id": t["id"],
                    "channel": channels.get(t["channel_id"], {}).get("name", ""),
                    "title": t["title"],
                    "status": t["status"],
                    "phase": t["phase"],
                    "assignee": agents.get(t["assignee_agent_id"], {}).get("name") if t.get("assignee_agent_id") else None,
                    "eligible": tuple(t["eligible"]) if t.get("eligible") else (),
                    "thread_id": t["thread_id"],
                }
            )
        return views

    def _build_world_gateway(self, world_cfg: dict) -> WorldGateway:
        return WorldGateway.from_run(
            self.registry.directory,
            world_cfg,
            runtime=getattr(self, "runtime", None),
            channel_dir_resolver=self._resolve_channel_dir,
            public_dir_resolver=self._resolve_public_dir,
            task_reader=self._read_task_views,
        )

    def _actor_for(self, aid, state=None, *, is_system=False):
        if is_system or aid is None:
            return {"agent_id": None, "name": "system", "role": "system", "groups": [], "group_names": [], "is_system": True}
        data = state if state is not None else self.registry.read()
        agent = data["agents"].get(aid)
        if not agent:
            raise RegistryError("Agent 不属于本 Run")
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
        """Execute a silent predicate against World without refreshing activity timers or logs."""
        gateway = self._ensure_world_loaded()
        if gateway is None:
            raise RegistryError("当前场景未启用 World，无法执行世界谓词检查")
        if actor is None:
            actor = self._actor_for(None, is_system=True)
        return gateway.check(actor, op, params or {}, task=task)

    def check_file_guard(self, guard: dict) -> bool:
        return evaluate_file_predicate(self, guard)

    def dispatch_world(self, aid, op, params=None, *, is_system=False):
        gateway = self._ensure_world_loaded()
        if gateway is None:
            raise RegistryError("当前场景未启用服务型资源工具")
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
                **({"concurrency_signals": signals} if signals else {}),
            )
        return result

    def _prompt_secret(self, prompt):
        return self.read_secret(prompt) if self.read_secret else getpass.getpass(prompt)

    @staticmethod
    def _desired_channel_members(state: dict, cid: str) -> set[str]:
        channel = state["channels"][cid]
        explicit = {aid for aid in channel.get("agents", []) if aid in state["agents"]}
        bound_groups = set(channel.get("groups") or [])
        via_groups = {
            aid
            for aid, agent in state["agents"].items()
            if bound_groups & set(agent.get("groups") or [])
        }
        return explicit | via_groups

    def prepare_admin(self):
        try:
            self.env.ensure_admin()
            state = self.registry.read()
            self.env.ensure_channels([(cid, cid) for cid in state["channels"]], force=True)
            for aid in state["agents"]:
                self.env.ensure_agent(aid)
            self.reconcile_members()
            if self.socket is None:
                self.socket = TaskServer(self.registry.directory / "tools.sock", self.identify, self.tool_dispatch)
            self.tasks.recover()
            return ""
        except (OSError, EnvError, RaftError, RegistryError) as exc:
            return str(exc)

    def identify(self, uid):
        accounts = self.env._load_state().get("agents", {})
        matches = [aid for aid, record in accounts.items() if record.get("uid") == uid and aid in self.registry.read()["agents"]]
        if len(matches) != 1:
            raise RegistryError("这个进程身份不是本 Run 的 Agent")
        return matches[0]

    def require_member(self, aid, cid):
        state = self.registry.read()
        if aid not in state["agents"] or cid not in state["channels"]:
            raise RegistryError("Agent/Channel 不属于本 Run")
        if aid not in self._desired_channel_members(state, cid):
            raise RegistryError("不是 Channel 的显式成员或绑定 Group 成员")
        if aid not in {a["id"] for a in self.client.agent_members(cid)}:
            raise RegistryError("只有 Channel 成员可以访问或操作")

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

    def _sync_files_safe(self):
        if not hasattr(self.env, "sync_files"):
            return
        sync_lock = self.__dict__.setdefault("_sync_lock", threading.Lock())
        with sync_lock:
            self.env.sync_files()
            self._last_file_sync = time.monotonic()

    def _advance_tool_seen(self, aid, target_id, seq):
        return tool_router.advance_tool_seen(self, aid, target_id, seq)

    def _send_discussion(self, aid, request):
        return tool_router.send_discussion(self, aid, request)

    def _task_receipts(self):
        return tool_router.task_receipts(self)

    def tool_dispatch(self, aid, request):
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
        raise RegistryError(f"找不到唯一的 {bucket}: {name}")

    def _server_name(self, kind, name):
        # Keep handles within Raft's 32-character limit; the server identifies the Run.
        safe = re.sub(r"[^a-z0-9_-]", "-", name.lower()).strip("-")[:23] or kind
        return f"{safe}-{uuid4().hex[:8]}"

    def create_agent(self, name, role="", api_key=None):
        if any(a["name"] == name for a in self.registry.read()["agents"].values()):
            raise RegistryError("已有同名 Agent")
        agent = self.client.create_agent(self._server_name("agent", name), description=f"mas-context-lab run:{self.registry.directory.name}")
        aid = agent["id"]
        with self.registry.transaction() as state:
            state["agents"][aid] = {"name": name, "raft_name": agent["name"], "role": role, "groups": []}
        self.env.ensure_agent(aid)
        if api_key:
            self.bind_key(aid, api_key)
        self.reload()
        return aid

    def bind_key(self, aid, api_key):
        if getattr(self,"observer",None):self.observer.trace.register_secret(api_key)
        self.api_keys[aid] = api_key
        self.harness.set_api_key(aid, api_key)
        save_keys(self.key_path, self.generation, {key: value for key, value in self.api_keys.items() if key in self.registry.read()["agents"]})

    def create_channel(self, name, *, groups=(), agents=(), wake_mode="all"):
        if wake_mode not in {"all", "mention_only", "none"}:
            raise RegistryError("Channel wake_mode 必须是 all、mention_only 或 none")
        state = self.registry.read()
        if any(c["name"] == name for c in state["channels"].values()):
            raise RegistryError("已有同名 Channel")
        norm_groups = list(dict.fromkeys(groups))
        norm_agents = list(dict.fromkeys(agents))
        if any(gid not in state["groups"] for gid in norm_groups):
            raise RegistryError("Channel 引用了不存在的 Group")
        if any(aid not in state["agents"] for aid in norm_agents):
            raise RegistryError("Channel 引用了不存在的 Agent")
        channel = self.client.create_channel(
            self._server_name("channel", name),
            visibility="private",
            description=f"mas-context-lab run:{self.registry.directory.name}",
        )
        cid = channel["id"]
        with self.registry.transaction() as data:
            data["channels"][cid] = {
                "name": name,
                "raft_name": channel["name"],
                "groups": norm_groups,
                "agents": norm_agents,
                "members": [],
                "wake_mode": wake_mode,
            }
        self.reload()
        self.env.ensure_channels([(cid, cid)], force=True)
        for aid in sorted(self._desired_channel_members(self.registry.read(), cid)):
            self._sync_channel_member(aid, cid, True)
        return cid

    def create_group(self, name):
        if not isinstance(name, str) or not name.strip():
            raise RegistryError("Group 名称不能为空")
        existing = next((gid for gid, g in self.registry.read()["groups"].items() if g["name"] == name), None)
        if existing is not None:
            return existing
        gid = "G" + uuid4().hex
        with self.registry.transaction() as state:
            existing = next((k for k, g in state["groups"].items() if g["name"] == name), None)
            if existing is not None:
                return existing
            state["groups"][gid] = {"name": name}
        return gid

    def _sync_channel_member(self, aid, cid, joined):
        # A durable desired membership repairs interrupted Raft/OS grant or revoke operations.
        with self.registry.transaction() as data:
            opkey = f"membership:{aid}:{cid}"
            data["operations"][opkey] = {"kind": "membership", "agent": aid, "channel": cid, "joined": joined}
        if joined:
            if aid not in {a["id"] for a in self.client.agent_members(cid)}:
                self.client.add_agent(cid, aid)
            self.env.ensure_agent(aid)
            self.env.grant_channel(aid, cid, cid)
        else:
            self.env.stop_agent(aid)
            if aid in {a["id"] for a in self.client.agent_members(cid)}:
                self.client.remove_agent(cid, aid)
            if getattr(self, "observer", None):
                self.observer.trace.emit(
                    "agent.channel_left",
                    agent_id=aid,
                    channel_id=cid,
                    data={"time_semantics": "successful_server_removal_confirmation_not_transition_time"},
                )
            self.env.revoke_channel(aid, cid)
        if getattr(self, "observer", None):
            self.observer.trace.emit(
                "channel.permission_applied",
                agent_id=aid,
                channel_id=cid,
                data={"status": "granted" if joined else "revoked", "semantics": "permission_operation_not_proof_of_read"},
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
            raise RegistryError("Agent/Channel 不属于本 Run")
        channel = state["channels"][cid]
        if not joined:
            bound = set(channel.get("groups") or [])
            if bound & set(state["agents"][aid].get("groups") or []):
                raise RegistryError("该 Agent 通过绑定 Group 拥有此 Channel 权限；请用 leave 从对应 Group 移除")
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
            raise RegistryError("Agent 或 Group 不属于本 Run")
        with self.registry.transaction() as data:
            data["operations"][f"join:{aid}:{gid}"] = {"kind": "join_group", "agent": aid, "group": gid}
            if gid not in data["agents"][aid]["groups"]:
                data["agents"][aid]["groups"].append(gid)
        state = self.registry.read()
        for cid, channel in state["channels"].items():
            if gid in (channel.get("groups") or []):
                self._sync_channel_member(aid, cid, True)
        with self.registry.transaction() as data:
            data["operations"].pop(f"join:{aid}:{gid}", None)

    def leave_group(self, aid, gid):
        state = self.registry.read()
        if aid not in state["agents"] or gid not in state["groups"]:
            raise RegistryError("Agent 或 Group 不属于本 Run")
        self.env.stop_agent(aid)
        # Persist removal intent before network calls; resume replays it.
        with self.registry.transaction() as data:
            data["operations"][f"leave:{aid}:{gid}"] = {"kind": "leave_group", "agent": aid, "group": gid}
            groups = data["agents"][aid]["groups"]
            if gid in groups:
                groups.remove(gid)
        state = self.registry.read()
        for cid in state["channels"]:
            if aid not in self._desired_channel_members(state, cid):
                actual = {a["id"] for a in self.client.agent_members(cid)}
                if aid in actual or aid in state["channels"][cid].get("members", []):
                    self._sync_channel_member(aid, cid, False)
        with self.registry.transaction() as data:
            data["operations"].pop(f"leave:{aid}:{gid}", None)

    def reconcile_members(self):
        state = self.registry.read()
        for op in list(state["operations"].values()):
            if op.get("kind") == "membership":
                self._sync_channel_member(op["agent"], op["channel"], op["joined"])
            elif op.get("kind") == "leave_group":
                self.leave_group(op["agent"], op["group"])
            elif op.get("kind") == "join_group":
                self.join_group(op["agent"], op["group"])
        state = self.registry.read()
        for cid, channel in state["channels"].items():
            actual = {a["id"] for a in self.client.agent_members(cid)}
            desired = self._desired_channel_members(state, cid)
            for aid in sorted(desired):
                if aid in actual:
                    self.env.ensure_agent(aid)
                    self.env.grant_channel(aid, cid, cid)
                else:
                    self._sync_channel_member(aid, cid, True)
            for aid in sorted((actual | set(channel.get("members", []))) - desired):
                if aid in state["agents"]:
                    self._sync_channel_member(aid, cid, False)
                elif aid in actual:
                    self.client.remove_agent(cid, aid)
            with self.registry.transaction() as data:
                data["channels"][cid]["members"] = sorted(desired)

    def target(self, target_id=None):
        tid = target_id or self.current
        if not tid:
            raise RegistryError("先 use 频道或 Thread")
        info = self.client.get_channel(tid)
        parent = info.get("parentChannelId") if info.get("type") == "thread" else tid
        if parent not in self.registry.read()["channels"]:
            raise RegistryError("目标不属于本 Run")
        return info, parent

    def board(self, cid):
        state = self.registry.read()
        fsm = self.tasks.machine(state)
        tasks = self.tasks.list(cid)
        sections = []
        for status in fsm.states:
            lines = [
                f"  {t['id']}  [{t['phase']}]  {t['title']}  {t['assignee_agent_id'] or '-'}  Thread={t['thread_id']}"
                for t in tasks
                if t["status"] == status
            ]
            sections.append(f"[{status}]\n" + "\n".join(lines))
        return "\n".join(sections)

    def execute(self, line):
        return execute_command(self, line)

    def _targets(self):
        # ponytail: polling scans Run history; use incremental target discovery
        # if experiments grow beyond a few channels and Threads.
        state = self.registry.read()
        targets = [self.client.get_channel(cid) for cid in state["channels"]]
        known = {t["id"] for t in targets}
        for cid in state["channels"]:
            for info in self.client.threads(cid):
                if info["id"] not in known:
                    targets.append(info)
                    known.add(info["id"])
        return [t for t in targets if not t.get("archivedAt")]

    def _board_check(self, aid, cid, state):
        fsm = self.tasks.machine(state)
        actor = self._actor_for(aid, state)
        opened = [
            t for t in state['tasks'].values()
            if t['channel_id'] == cid
            and fsm.is_unassigned(t['status'])
            and fsm.is_eligible(actor, t, is_member=True)
        ]
        revision = state.get('board_revisions', {}).get(cid, 1 if opened else 0)
        session = state['sessions'].get(f'{aid}:{cid}', {})
        checked = int(session.get('board_seen', 0))
        recheck_rev = int(session.get('board_recheck_rev', 0))
        recheck_seen = int(session.get('board_recheck_seen', 0))
        if opened and (revision > checked or recheck_rev > recheck_seen):
            return revision, recheck_rev, opened
        return revision, recheck_rev, []

    def _has_triggering_messages(self, aid, tid, target, state, task, seen_floor):
        rows = self.client.messages(tid, seen_floor)
        fresh = [r for r in rows if not is_system(r) and r.get("senderId") != aid and message_text(r)]
        if not fresh:
            return False
        if target.get("type") != "thread":
            channel_cfg = state["channels"].get(tid, {})
            wake_mode = channel_cfg.get("wake_mode", "all")
            if wake_mode == "none":
                return False
            # Task roots are bulletin entries, not a broadcast to every member.
            roots = {op.get("root_id") for op in state["operations"].values() if op.get("kind") == "create_task"}
            non_root = [r for r in fresh if r["id"] not in roots]
            if not non_root:
                return False
            if wake_mode == "mention_only":
                agent = state["agents"][aid]
                return any(mentions_agent(row, aid, agent["raft_name"]) for row in non_root)
            return True
        if task and task["assignee_agent_id"] == aid:
            return True
        if aid in {a["id"] for a in self.client.thread_followers(tid)}:
            return True
        agent = state["agents"][aid]
        return any(mentions_agent(row, aid, agent["raft_name"]) for row in fresh)

    def _eligible(self, aid, target, state):
        tid = target["id"]
        cid = target.get("parentChannelId") if target.get("type") == "thread" else tid
        try:
            self.require_member(aid, cid)
        except RegistryError:
            return False
        fsm = self.tasks.machine(state)
        progress = state["sessions"].get(f"{aid}:{tid}", {})
        pending = progress.get("pending")
        task = next((t for t in state["tasks"].values() if t["thread_id"] == tid), None)
        if isinstance(pending, dict):
            if not pending.get("held"):
                return True
            if task and fsm.is_terminal(task["status"]) and not pending.get("held_needs_review"):
                return False
            if pending.get("held_needs_review") or progress.get("wake"):
                return True
            seen_floor = max(int(progress.get("seen", 0)), int(pending.get("held_at_seq", pending.get("seen", 0))))
            return self._has_triggering_messages(aid, tid, target, state, task, seen_floor)
        if pending:
            return True
        if task and fsm.is_terminal(task["status"]):
            return False
        if progress.get("wake"):
            return True
        if target.get('type') != 'thread' and self._board_check(aid, cid, state)[2]:
            return True
        return self._has_triggering_messages(aid, tid, target, state, task, int(progress.get("seen", 0)))

    def poll(self):
        poll_lock = self.__dict__.setdefault('_poll_lock', threading.Lock())
        with poll_lock:
            if time.monotonic() - getattr(self, '_native_tasks_polled_at', 0) > 15:
                self.tasks.sync_native()
                self._native_tasks_polled_at = time.monotonic()
            if time.monotonic() - getattr(self, '_receipts_polled_at', 0) > 2:
                self._task_receipts()
                self._receipts_polled_at = time.monotonic()
            if getattr(self, 'observer', None) and time.monotonic() - getattr(self, '_trace_polled_at', 0) > 2:
                self.observer.scan_messages(self.client, self._targets())
                self._trace_polled_at = time.monotonic()
            if not getattr(self, '_sync_thread_active', False) and self._has_active_agents() and time.monotonic() - getattr(self, '_last_file_sync', 0.0) > 2:
                self._sync_files_safe()
            if tick_events(self):
                self._last_activity_at = time.monotonic()
            self._spawn_thinkers()
            self._poll_count = getattr(self, "_poll_count", 0) + 1
        return ""

    def is_quiescent(self, now: float | None = None) -> bool:
        """Return True only when all blocking events fired, no turns/retries are active,
        no task completion receipts are pending, and no agent has eligible unread/board work."""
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
            if isinstance(op, dict) and op.get("kind") == "create_task" and op.get("handoff"):
                task = tasks.get(op.get("id"))
                if task and fsm.is_terminal(task.get("status")) and not op.get("receipt_sent"):
                    return False
        targets = self._targets()
        keys = getattr(self, "api_keys", {})
        for aid in (state.get("agents") or {}):
            if not self.runtime_ready(aid):
                continue
            for target in targets:
                if self._eligible(aid, target, state):
                    return False
        return True

    def _spawn_thinkers(self, force=False):
        if self.stop_runs.is_set() or (not force and not self.auto_run):
            return
        targets = self._targets()
        agent_ids = list(self.registry.read()["agents"])
        for aid in agent_ids:
            with self.lock:
                if aid in self._thinking_agents or self._retry_after.get(aid, 0) > time.monotonic():
                    continue
                if not self.runtime_ready(aid):
                    continue
            state = self.registry.read()
            if aid not in state["agents"]:
                continue
            thread_targets = []
            channel_targets = []
            held_targets = []
            for target in targets:
                pending = state["sessions"].get(f"{aid}:{target['id']}", {}).get("pending")
                if isinstance(pending, dict) and pending.get("held"):
                    held_targets.append(target)
                elif target.get("type") == "thread":
                    thread_targets.append(target)
                else:
                    channel_targets.append(target)
            for target in (*thread_targets, *channel_targets, *held_targets):
                if self._eligible(aid, target, state):
                    with self.lock:
                        if self.stop_runs.is_set() or aid in self._thinking_agents:
                            break
                        self._thinking_agents.add(aid)
                        self._last_activity_at = time.monotonic()
                    threading.Thread(target=self._work, args=(aid, target), daemon=True).start()
                    break

    def _work(self, aid, target):
        try:
            self.reply_once(aid, target)
        except Exception as exc:
            error_event = {'op': 'work_failed', 'agent_id': aid, 'target_id': target['id'], 'error_type': type(exc).__name__}
            if getattr(exc, 'code', None):
                error_event['error_code'] = exc.code
            if getattr(exc, 'status', None) is not None:
                error_event['http_status'] = exc.status
            self.trace.append(error_event)
            self._note(f"{self.registry.read()['agents'][aid]['name']}: {exc}")
            runtime = getattr(self, "runtime", RuntimeConfig())
            delay = runtime.held_backoff_seconds if getattr(exc, 'code', None) == 'send_held' else runtime.error_backoff_seconds
            with self.lock:
                self._retry_after[aid] = time.monotonic() + delay
        finally:
            with self.lock:
                self._thinking_agents.discard(aid)
                self._last_activity_at = time.monotonic()

    def _raft_key(self, aid):
        key_lock = self.__dict__.setdefault('_key_lock', threading.Lock())
        with key_lock:
            if aid not in self.raft_keys:
                self.raft_keys[aid] = self.client.mint_agent_key(aid)
            return self.raft_keys[aid]

    def _publish(self, aid, target, pending, continue_anyway=False):
        cid = target.get("parentChannelId") if target.get("type") == "thread" else target["id"]
        name = self.registry.read()["channels"][cid]["raft_name"]
        ref = f"#{name}" + (":" + target["parentMessageId"][:8] if target.get("type") == "thread" else "")
        self._sync_files_safe()
        observer = getattr(self, "observer", None)
        receipt = None
        if pending["body"]:
            with observer.submission(aid, target, pending) if observer else nullcontext():
                receipt = self.client.send_as_agent(self._raft_key(aid), name, pending['body'], pending['seen'],
                    target=ref, idempotency_key=pending['id'], continue_anyway=continue_anyway)
        if observer:
            observer.delivered(aid, target, pending, receipt)
        return receipt

    def _deliver(self, aid, target, pending, continue_anyway=False):
        tid = target["id"]
        cid = target.get("parentChannelId") if target.get("type") == "thread" else tid
        self.require_member(aid, cid)
        try:
            self._publish(aid, target, pending, continue_anyway)
        except RaftError as exc:
            if not continue_anyway and getattr(exc, "code", None) == "send_held":
                held_count = int(pending.get("held_count", 0)) + 1
                seen_seq = int(pending.get("seen", 0))
                held_at_seq = seen_seq
                try:
                    rows = self.client.messages(tid, seen_seq)
                    held_at_seq = max((int(r.get("seq", 0)) for r in rows), default=seen_seq)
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
                self.registry.update_progress(aid, tid, pending=held_pending)
                self.trace.append({
                    "op": "result_held",
                    "agent_id": aid,
                    "target_id": tid,
                    "result_id": pending["id"],
                    "seen": seen_seq,
                    "held_count": held_count,
                    "error_code": exc.code,
                })
            raise
        board = {}
        if 'board_seen' in pending:
            board['board_seen'] = pending['board_seen']
        if 'board_recheck_seen' in pending:
            board['board_recheck_seen'] = pending['board_recheck_seen']
        self.registry.update_progress(aid, tid, pending=None, seen=pending["seen"], wake=False, **board)
        self.trace.append({"op": "delivered", "agent_id": aid, "target_id": tid,
                           "result_id": pending["id"], "seen": pending["seen"], 'published': bool(pending['body'])})
        self._note(f"{self.registry.read()['agents'][aid]['name']} → {tid}: {pending['body'] or '(无需公开回复)'}")

    @observed_reply
    def reply_once(self, aid, target):
        tid = target["id"]
        cid = target.get("parentChannelId") if target.get("type") == "thread" else tid
        self.require_member(aid, cid)
        progress = self.registry.progress(aid, tid)
        pending_existing = progress.get("pending")
        held_pending = None
        if isinstance(pending_existing, dict) and pending_existing.get("held"):
            held_pending = pending_existing
        elif pending_existing:
            # Never run tools again merely because the result could not send.
            self._deliver(aid, target, pending_existing)
            return
        state = self.registry.read()
        fsm = self.tasks.machine(state)
        task = next((t for t in state["tasks"].values() if t["thread_id"] == tid), None)
        if task and fsm.is_terminal(task["status"]) and not (held_pending and held_pending.get("held_needs_review")):
            return
        rows = self.client.messages(tid)
        if getattr(self,"observer",None):self.observer.observe_messages(rows,tid,cid)
        if target.get('type') != 'thread':
            board_revision, board_recheck_rev, opened = self._board_check(aid, cid, state)
        else:
            board_revision, board_recheck_rev, opened = None, None, []
        # Scheduling filters task announcements; rendering must include them so
        # the Agent actually reads every message acknowledged to Raft.
        effective_seen = int(progress.get("seen", 0))
        if held_pending:
            effective_seen = max(effective_seen, int(held_pending.get("seen", 0)))
        unread = [r for r in rows if int(r.get("seq", 0)) > effective_seen]
        batch = self.policy.pending_batch(rows_to_messages(unread, tid))
        consumed = max((m.seq for m in batch), default=effective_seen)
        if held_pending and unread and len(batch) == sum(1 for r in unread if message_text(r)):
            consumed = max(consumed, max(int(r.get("seq", 0)) for r in unread))
        fresh = [r for r in unread if int(r.get("seq", 0)) <= consumed]
        context_rows = [r for r in rows if int(r.get("seq", 0)) <= consumed]
        root = None
        if target.get("type") == "thread":
            root = next((r for r in self.client.messages(cid) if r["id"] == target["parentMessageId"]), None)
            if root is None:
                raise RegistryError("读不到 Thread 根消息，拒绝用不完整上下文执行")
            budget = getattr(self.policy, "max_bytes", getattr(getattr(self, "runtime", None), "context_max_bytes", 100_000))
            if len(message_text(root).encode("utf-8")) > budget:
                raise ValueError("Thread 根消息超过上下文预算；本轮未消费")
        member_map = {c: {a["id"] for a in self.client.agent_members(c)} for c in state["channels"]}
        accessible = [
            c for c in state["channels"]
            if aid in member_map[c] and aid in self._desired_channel_members(state, c)
        ]
        self.env.ensure_agent(aid)
        for channel_id in accessible:
            self.env.grant_channel(aid, channel_id, channel_id)
        self._sync_files_safe()  # Seeded inputs and atomic outputs must have the shared scope group before execution.
        run = self.env.agent_run(cid, tid, aid, accessible)
        header, rendered, is_claim_check_only = build_turn_prompt(
            self, aid, target, state,
            task=task, root=root, run=run, fresh=fresh, opened=opened, held_pending=held_pending, fsm=fsm,
        )
        full_text,full_manifest = rendered(rows_to_messages(context_rows, tid))
        fresh_text,fresh_manifest = rendered(rows_to_messages(fresh, tid))
        if root:
            root_ref={'message_id':root['id'],'source_channel_id':cid,'content_sha256':__import__('hashlib').sha256(message_text(root).encode()).hexdigest()}
            full_manifest['thread_root']=root_ref;fresh_manifest['thread_root']=root_ref
        full = header + "\n完整讨论：\n" + full_text
        prompt = header + "\n新增消息：\n" + fresh_text if progress.get("id") else full
        session_id = progress.get("id")
        credential = self.harness.credential(aid) if hasattr(self.harness, 'credential') and self.harness.spec(aid).get('credential_env') else self.api_keys.get(aid, '')
        if credential:
            self.harness.set_api_key(aid, credential)
            self.observer.trace.register_secret(credential)
        key = self.env.write_key(credential) if credential else None
        runtime_kind = self.harness.kind_for(aid) if hasattr(self.harness, 'kind_for') else getattr(self.harness, 'kind', 'dsh')
        def turn(prompt, session_id):
            self.trace.append({'op': 'model_start', 'agent_id': aid, 'target_id': tid, 'resume': bool(session_id), 'claim_check': bool(opened)})
            try:
                observer=getattr(self,'observer',None)
                if observer:
                    with observer.attempt(aid,target,prompt,session_id,run,full_manifest if prompt==full else fresh_manifest,task,runtime_kind=runtime_kind) as (sink,observed):
                        options={'event_sink':sink} if getattr(self.harness, 'supports_events', False) else {}
                        result=self.harness.turn(aid,prompt,run.cwd,run=run,key_file=key,session_id=session_id,**options)
                        observed[0]=result
                        return result
                return self.harness.turn(aid, prompt, run.cwd, run=run, key_file=key, session_id=session_id)
            except Exception as exc:
                self.trace.append({'op': 'model_failed', 'agent_id': aid, 'target_id': tid, 'error_type': type(exc).__name__})
                raise
        try:
            with self.lock:
                tool_sends_before = self.__dict__.setdefault('_agent_tool_send_count', {}).get(aid, 0)
                self.__dict__.setdefault('_active_prompt_seen', {})[(aid, tid)] = consumed
                if opened:
                    self.__dict__.setdefault('_active_claim_checks', {})[aid] = {
                        'claimed_ids': [],
                        'in_flight_ids': set(),
                    }
            try:
                result = turn(prompt, session_id)
            except HarnessError as exc:
                if not (runtime_kind == 'dsh' and session_id and session_rejected(str(exc))):
                    # A failed run may have partially executed tools. Keep its
                    # session for inspection/retry, but never advance seen.
                    if exc.session_id:
                        self.registry.update_progress(aid, tid, id=exc.session_id)
                    raise
                self.registry.update_progress(aid, tid, id=None)
                if key: key.unlink(missing_ok=True)
                key = self.env.write_key(credential) if credential else None
                result = turn(full, None)
            with self.lock:
                used_tool_send = self.__dict__.setdefault('_agent_tool_send_count', {}).get(aid, 0) > tool_sends_before
            body = explicit_send(result.text)
            if (
                body is None
                and "```raft-send" not in result.text
                and result.text.strip() != 'NO_REPLY'
                and not used_tool_send
                and not is_claim_check_only
            ):
                body = result.text.strip()
            pending = {"id": str(uuid4()), "body": body or "", "seen": consumed}
            if held_pending:
                pending["held_count"] = int(held_pending.get("held_count", 0))
            if board_revision is not None:
                pending['board_seen'] = board_revision
            if board_recheck_rev is not None:
                pending['board_recheck_seen'] = board_recheck_rev
            self.registry.update_progress(aid, tid, id=result.session_id or session_id, pending=pending)
            if getattr(self,"observer",None):self.observer.saved(pending["id"])
            self.trace.append({"op": "result_saved", "agent_id": aid, "target_id": tid, "result_id": pending["id"]})
            self._deliver(aid, target, pending)
        finally:
            with self.lock:
                self.__dict__.setdefault('_active_prompt_seen', {}).pop((aid, tid), None)
                if opened:
                    self.__dict__.setdefault('_active_claim_checks', {}).pop(aid, None)
            if key: key.unlink(missing_ok=True)
            self._sync_files_safe()

    def runtime_ready(self, aid):
        if hasattr(self.harness, 'ready'):
            return self.harness.ready(aid, self.api_keys)
        return aid in self.api_keys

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

    def _halt_agents(self):
        if self.stop_runs.is_set():
            return
        persist_clock(self)
        self.stop_runs.set()
        self.auto_run = False
        self.harness.cancel_all()
        # Do not close the state lease while worker completion is still writing.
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
            if getattr(self,"observer",None):self.observer.close()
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
    from maslab.runtime.router import for_run
    harness = for_run(directory, agent_runtimes, timeout=timeout if timeout is not None else rt.harness_timeout_seconds, runtime=rt)
    session = RunController(client or connect(), harness, directory, create=create, runtime=rt)
    try:
        if hasattr(harness, 'validate_agents'):
            harness.validate_agents()
        _loop(session, duration=duration, idle_timeout=idle_timeout, non_interactive=non_interactive)
    finally:
        session._halt_agents()
