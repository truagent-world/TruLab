"""Run commands, task scheduling and durable Agent conversations."""
from __future__ import annotations

from contextlib import nullcontext
import getpass
import json
import queue
import re
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path
from uuid import uuid4

from maslab.app.events import close_event_observers, format_events, has_pending_blocking_events, persist_clock, tick_events
from maslab.protocol.models import Message
from maslab.app.observability import Observer, observed_reply
from maslab.protocol.policy import ContextPolicy, collaboration_context
from maslab.app.registry import RunRegistry, RegistryError
from maslab.app.runtime_config import RuntimeConfig
from maslab.protocol.task_machine import validate_selectors
from maslab.app.tasks import Tasks
from maslab.app.trace import Trace
from maslab.app.world import WorldGateway
from maslab.raft.client import RaftClient, RaftError, urllib_transport
from maslab.runtime.environment import EnvError, RunEnvironment
from maslab.runtime.harness import DshHarness, HarnessError
from maslab.runtime.key_store import load_keys, save_keys
from maslab.runtime.secrets import CredentialError, normalize_api_key
from maslab.runtime.tools import TaskServer


ENV_PATH = Path.home() / "code/raft-source/.dev-env-maslab.json"


BASE = "http://localhost:13055"


POLL_SECONDS = RuntimeConfig.poll_interval_seconds


MAX_HELD_REREVIEWS = RuntimeConfig.max_held_rereviews


def _is_system(row: dict) -> bool:
    return row.get("messageType") == "system" or row.get("senderType") == "system"


_RAFT_SEND = re.compile(r"```raft-send[^\n]*\n(.*?)```", re.DOTALL | re.IGNORECASE)


def _explicit_send(text: str) -> str | None:
    matches = list(_RAFT_SEND.finditer(text))
    if not matches:
        return None
    body = matches[-1].group(1).strip()
    if not body or body == "NO_REPLY":
        return None
    return body


def _rows_to_messages(rows: list[dict], channel_name: str) -> list[Message]:
    return [
        Message(
            id=str(row.get("id") or row.get("seq")),
            channel=channel_name,
            sender=_sender(row),
            body=_text(row),
            seq=int(row.get("seq") or 0),
        )
        for row in rows
        if _text(row)
    ]


def _session_rejected(message: str) -> bool:
    text = message.lower()
    return "does not exist" in text or "was recorded in" in text or "cannot be adopted" in text


def _mentions_agent(row: dict, agent_id: str, handle: str) -> bool:
    mentions = row.get("mentions")
    if isinstance(mentions, list):
        # The messages API returns {type, id}; older payloads used targetId.
        for mention in mentions:
            if not isinstance(mention, dict):
                continue
            if "targetId" in mention:
                kind = mention.get("targetType", mention.get("type", "agent"))
                if kind == "agent" and mention["targetId"] == agent_id:
                    return True
            elif mention.get("type") == "agent" and mention.get("id") == agent_id:
                return True
        return False
    return re.search(r"(?<![A-Za-z0-9_@-])@" + re.escape(handle) + r"(?![A-Za-z0-9_-])", _text(row)) is not None


def _text(row: dict) -> str:
    for key in ("content", "text", "body"):
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _sender(row: dict) -> str:
    for key in ("senderHandle", "senderName"):
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "unknown"


def _lsof_path() -> str:
    for candidate in ("/usr/sbin/lsof", "/usr/bin/lsof"):
        if Path(candidate).is_file():
            return candidate
    raise RaftError("找不到 lsof")


def local_server_generation(port: int = 13055) -> str:
    listed = subprocess.run(
        [_lsof_path(), "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
        capture_output=True,
        text=True,
        check=False,
    )
    pids = sorted({line.strip() for line in listed.stdout.splitlines() if line.strip()})
    if not pids:
        raise RaftError("本机 Raft server 没有在监听")
    stamps = []
    for pid in pids:
        started = subprocess.run(
            ["/bin/ps", "-o", "lstart=", "-p", pid],
            capture_output=True,
            text=True,
            check=False,
        )
        stamp = started.stdout.strip()
        if stamp:
            stamps.append(f"{pid}:{stamp}")
    if not stamps:
        raise RaftError("读不到 Raft server 的启动时间")
    return "|".join(stamps)


def connect(env_path: Path = ENV_PATH, base: str = BASE) -> RaftClient:
    env = json.loads(env_path.read_text(encoding="utf-8"))
    owner = env["accounts"]["owner"]
    # Authentication is deployment-wide; each Run chooses its own server.
    server_id = None

    def transport(method, path, token, body, server_id_header):
        return urllib_transport(method, path, token, body, server_id_header, base=base)

    client = RaftClient(server_id, transport)
    client.login(owner["email"], owner["password"])
    return client


def _loop(
    session: RunController,
    stdin=None,
    stdout=None,
    *,
    duration: float | None = None,
    idle_timeout: float | None = None,
    non_interactive: bool = False,
) -> None:
    if duration is not None and duration <= 0:
        raise ValueError("duration 必须大于 0")
    if idle_timeout is not None and idle_timeout <= 0:
        raise ValueError("idle_timeout 必须大于 0")
    reader = sys.stdin if stdin is None else stdin
    writer = sys.stdout if stdout is None else stdout
    headless = duration is not None or idle_timeout is not None or non_interactive
    interactive = not headless and stdin is None and sys.stdin.isatty()
    stop = threading.Event()
    if interactive or headless:
        if interactive:
            writer.write(RUN_HELP)
        names = " ".join(str(agent.get("name")) for agent in session.agents)
        if names:
            writer.write("服务器上的 agent: " + names + "\n")
        else:
            writer.write("服务器上还没有 agent 和需要使用的频道。用 create 建频道，用 agent <名字> dsh 创建 agent 并输入 API key。\n")
        if interactive:
            writer.write("自动回复默认打开。别人的新消息会直接进入每个相关 agent 的引导思考，由它自己决定发不发。\n")
        else:
            if idle_timeout is not None:
                suffix = f"（自然收敛退出阈值 {idle_timeout:.1f}s" + (f"，上限 {duration:.1f}s" if duration is not None else "") + "）"
            elif duration is not None:
                suffix = f"（计划运行 {duration:.1f}s）"
            else:
                suffix = "（按 Ctrl+C 停止）"
            writer.write(f"已进入非交互自动调度模式{suffix}。\n")
        admin_note = session.prepare_admin()
        if admin_note:
            writer.write(admin_note + "\n")
        writer.flush()
        session._sync_thread_active = True
        threading.Thread(target=_watch, args=(session, writer, stop, interactive), daemon=True).start()
        threading.Thread(target=_file_sync_loop, args=(session, stop), daemon=True).start()
    try:
        if headless:
            try:
                if idle_timeout is None:
                    stop.wait(timeout=duration)
                else:
                    start_ts = time.monotonic()
                    deadline = (start_ts + duration) if duration is not None else None
                    step_s = min(1.0, max(0.05, idle_timeout / 3.0))
                    idle_since = None
                    converged = False
                    while not stop.is_set():
                        now = time.monotonic()
                        if deadline is not None and now >= deadline:
                            break
                        wait_s = step_s if deadline is None else min(step_s, max(0.0, deadline - now))
                        if stop.wait(timeout=wait_s):
                            break
                        now = time.monotonic()
                        try:
                            quiescent = bool(session.is_quiescent(now=now))
                        except Exception:
                            quiescent = False
                        last_act = float(getattr(session, "_last_activity_at", 0.0) or 0.0)
                        if quiescent and (now - last_act >= 1.0):
                            if idle_since is None:
                                idle_since = now
                            elif now - idle_since >= idle_timeout:
                                converged = True
                                break
                        else:
                            idle_since = None
                    if converged:
                        try:
                            persist_clock(session)
                        except Exception:
                            pass
                        try:
                            session._sync_files_safe()
                        except Exception:
                            pass
                        status_counts = {}
                        try:
                            for task in (session.registry.read().get("tasks") or {}).values():
                                st = str(task.get("status") or "unknown")
                                status_counts[st] = status_counts.get(st, 0) + 1
                        except Exception:
                            pass
                        if getattr(session, "trace", None):
                            session.trace.append({
                                "op": "run_converged",
                                "idle_timeout": idle_timeout,
                                "elapsed_seconds": getattr(session, "_schedule_elapsed", None),
                                "tasks": status_counts,
                            })
                        writer.write(f"实验已自然收敛并安全退出（空闲静默 {idle_timeout:.1f}s，任务统计：{status_counts}）。\n")
            except KeyboardInterrupt:
                writer.write("\n")
            events_text = format_events(session)
            if events_text:
                writer.write(events_text + "\n")
            writer.flush()
            return
        while True:
            if interactive:
                writer.write(session.prompt_text())
                writer.flush()
            try:
                line = reader.readline()
            except KeyboardInterrupt:
                writer.write("\n")
                break
            if line == "":
                break
            result = session.execute(line)
            if result is None:
                break
            if result:
                writer.write(result + "\n")
                writer.flush()
    finally:
        stop.set()
        session._sync_thread_active = False
        session._halt_agents()


def _file_sync_loop(session: RunController, stop: threading.Event, interval: float | None = None) -> None:
    wait_s = interval if interval is not None else session.runtime.file_sync_interval_seconds
    while not stop.wait(wait_s):
        if session.stop_runs.is_set() or not session._has_active_agents():
            continue
        try:
            session._sync_files_safe()
        except Exception:
            pass


def _watch(session: RunController, writer, stop: threading.Event, show_prompt: bool = True) -> None:
    last_error = ""
    poll_wait = getattr(getattr(session, "runtime", None), "poll_interval_seconds", POLL_SECONDS)
    while not stop.is_set():
        try:
            session.poll()
        except Exception as exc:
            text = str(exc)
            if text != last_error:
                session._note(text)
                last_error = text
        else:
            last_error = ""
        try:
            first = session._notes.get(timeout=poll_wait)
        except queue.Empty:
            continue
        if stop.is_set():
            break
        lines = [first, *session.drain_notes()]
        if show_prompt:
            with session.lock:
                prompt = session.prompt_text()
            writer.write("\n" + "\n".join(lines) + "\n" + prompt)
        else:
            writer.write("\n".join(lines) + "\n")
        writer.flush()


RUN_HELP = """
Run 命令:
  group <名字>                           创建纯角色标签 Group
  agent <名字> dsh                       创建 Run Agent（模型 key 仅保存在本机）
  key <agent>                            绑定/更新已有 Agent 的本机模型 key
  create <频道> [group...]               创建频道，可绑定多个 Group
  join <agent> <group> / leave <agent> <group>
  allow <agent> / deny <agent>           当前父频道的显式成员授权操作
  channels / groups / agents / who
  use <频道名或 Thread ID>
  thread <说明>                         在当前频道创建闲聊 Thread
  threads                               列出当前父频道原生 Thread
  task create "标题" "详细说明"          创建八字段 Task 和原生 Thread
  tasks                                 当前父频道公告栏
  task schema [agent]                   查看当前 Task 状态机定义
  task transition <K-ID> <动作> <agent> [target_assignee]
  task retry <创建请求 ID>               恢复中断的创建
  send <文本> / log / run / auto on|off
  flush <agent> <target-id>              明确发送已保存结果（即使期间有新消息）
  env / doc <名字> / events
  quit                                  保留 Run、文件和私有 Session
"""


class RunController:
    def __init__(
        self,
        client,
        harness,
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
            from maslab.app.lifecycle import ensure_server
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
        self._event_observer_lock = threading.RLock()
        self._event_observers = {}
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
        )
        self.agents = []
        self.reload()
        self.observer = Observer(self.registry, secrets=self.api_keys.values())
        self.trace.on_append = self.observer.legacy
        self.trace.on_publication = self.observer.system_publication
        self.registry.on_commit = self.observer.system_changed

    def reload(self):
        state = self.registry.read()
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
            self.world = WorldGateway.from_run(
                self.registry.directory,
                world_cfg,
                runtime=getattr(self, "runtime", None),
            )
            return self.world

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

    def check_world(self, op, params=None) -> bool:
        """Execute a silent system predicate against World without refreshing activity timers or logs."""
        gateway = self._ensure_world_loaded()
        if gateway is None:
            raise RegistryError("当前场景未启用 World，无法执行世界谓词检查")
        actor = self._actor_for(None, is_system=True)
        return gateway.check(actor, op, params or {})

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
        if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value):
            raise RegistryError("目标必须是本 Run 的频道名称、频道 ID 或 Thread ID")
        channels = self.registry.read()['channels']
        matches = [cid for cid, item in channels.items() if item['name'] == value]
        tid = value if value in channels or not matches else matches[0]
        target = self.client.get_channel(tid)
        cid = target.get('parentChannelId') if target.get('type') == 'thread' else target['id']
        self.require_member(aid, cid)
        if target.get('archivedAt'):
            raise RegistryError("目标已归档")
        return target

    @staticmethod
    def _tool_request_id(request):
        value = request.get('request_id')
        if not isinstance(value, str) or not value.strip() or len(value) > 128:
            raise RegistryError("必须提供稳定的 request_id（1–128 字符），失败后复用同一 ID")
        return value

    def _read_discussion(self, aid, request):
        target = self._tool_target(aid, request.get('target'))
        after, limit = request.get('after', 0), request.get('limit', 50)
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise RegistryError("after 必须非负，limit 必须为 1–100")
        rows = self.client.messages(target['id'], after)
        selected, size = [], 0
        read_limit = getattr(getattr(self, "runtime", None), "tool_read_max_bytes", 48_000)
        for row in rows[:limit]:
            item = {k: row[k] for k in ('id', 'seq', 'senderId', 'senderType', 'content', 'text', 'body', 'mentions') if k in row}
            length = len(json.dumps(item, ensure_ascii=False).encode())
            if size + length > read_limit:
                if not selected:
                    raise RegistryError("单条消息超过工具读取预算")
                break
            selected.append(item)
            size += length
        seen = max((int(row.get('seq', 0)) for row in selected), default=after)
        # Explicit reads do not consume the scheduler's separate context cursor.
        prior = self.registry.progress(aid, target['id']).get('tool_seen', 0)
        self.registry.update_progress(aid, target['id'], tool_seen=max(prior, seen))
        if getattr(self, 'observer', None):
            self.observer.observe_messages(selected, target['id'], target.get('parentChannelId') or target['id'])
        self.trace.append({'op': 'discussion_read', 'agent_id': aid, 'target_id': target['id'],
                           'message_ids': [row['id'] for row in selected]})
        return {'target_id': target['id'], 'messages': selected, 'last_seq': seen, 'has_more': len(selected) < len(rows)}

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
        try:
            seq_num = int(seq)
        except (TypeError, ValueError):
            return
        if seq_num <= 0:
            return
        prior = int(self.registry.progress(aid, target_id).get("tool_seen", 0))
        if seq_num > prior:
            self.registry.update_progress(aid, target_id, tool_seen=seq_num)

    def _send_discussion(self, aid, request):
        target = self._tool_target(aid, request.get('target'))
        body = request.get('body')
        msg_limit = getattr(getattr(self, "runtime", None), "message_max_bytes", 32_000)
        if not isinstance(body, str) or not body.strip() or len(body.encode()) > msg_limit:
            raise RegistryError(f"消息不能为空或超过 {msg_limit} 字节")
        rid = 'send:' + aid + ':' + self._tool_request_id(request)
        with self.registry.transaction() as state:
            op = state['operations'].setdefault(rid, {'kind': 'send_message', 'id': str(uuid4()),
                'agent_id': aid, 'target_id': target['id'], 'body': body})
            if op.get('kind') != 'send_message' or op.get('target_id') != target['id'] or op.get('body') != body:
                raise RegistryError("发送请求 ID 已用于不同内容")
            if 'receipt' in op:
                return op['receipt']
        progress = self.registry.progress(aid, target['id'])
        with self.lock:
            active_seen = int(self.__dict__.setdefault('_active_prompt_seen', {}).get((aid, target['id']), 0))
        seen = max(int(progress.get('tool_seen', 0)), int(progress.get('seen', 0)), active_seen)
        pending = {'id': op['id'], 'body': body, 'seen': seen}
        try:
            receipt = self._publish(aid, target, pending)
        except RaftError as exc:
            if getattr(exc, 'code', None) == 'send_held':
                self.trace.append({
                    'op': 'tool_send_held',
                    'agent_id': aid,
                    'target_id': target['id'],
                    'result_id': op['id'],
                    'seen': seen,
                    'error_code': exc.code,
                })
                raise RaftError(
                    "目标讨论在你上次读取后有新消息，本次 tools.py send 未发出。"
                    "请先用 tools.py read <target> 查看新增消息，确认内容仍适用后复用同一 --request-id 重试；"
                    "若修改正文请换新的 --request-id。",
                    exc.status,
                    exc.code,
                ) from exc
            raise
        with self.registry.transaction() as state:
            state['operations'][rid]['receipt'] = receipt
        if isinstance(receipt, dict):
            self._advance_tool_seen(aid, target['id'], receipt.get('messageSeq') or receipt.get('seq'))
        with self.lock:
            counts = self.__dict__.setdefault('_agent_tool_send_count', {})
            counts[aid] = counts.get(aid, 0) + 1
        self._last_activity_at = time.monotonic()
        self.trace.append({'op': 'message_tool_sent', 'agent_id': aid, 'target_id': target['id'], 'result_id': op['id']})
        return receipt

    def _task_receipts(self):
        # Durable create operations carry delegation metadata; Task stays eight-field.
        state = self.registry.read()
        fsm = self.tasks.machine(state)
        for rid, op in state['operations'].items():
            handoff = op.get('handoff') if op.get('kind') == 'create_task' else None
            task = state['tasks'].get(op.get('id'))
            if not handoff or not task or not fsm.is_terminal(task['status']) or op.get('receipt_sent'):
                continue
            aid = handoff['requester_agent_id']
            try:
                self.require_member(aid, task['channel_id'])
                target = self._tool_target(aid, handoff['reply_to'])
                owner_name = state['agents'][task['assignee_agent_id']]['name'] if task.get('assignee_agent_id') else '无'
                body = (f"@{state['agents'][aid]['raft_name']} 任务完成回执：{task['title']}；"
                        f"Task {task['id']}；负责人 {owner_name}；"
                        f"结果讨论 Thread {task['thread_id']}。")
                receipt = self.client.post_message(target['id'], body, random_id='task-done-' + task['id'])
                self._last_activity_at = time.monotonic()
                if getattr(self, 'observer', None):
                    self.observer.system_publication(target['id'], body, receipt, system_kind='task_receipt', platform_task_id=task['id'])
                with self.registry.transaction() as current:
                    current['operations'][rid]['receipt_sent'] = receipt
                    current['sessions'].setdefault(f"{aid}:{target['id']}", {})['wake'] = True
            except (RegistryError, RaftError) as exc:
                self.trace.append({'op': 'task_receipt_pending', 'task_id': task['id'], 'error_type': type(exc).__name__})

    def tool_dispatch(self, aid, request):
        action = request.get("action")
        if action == 'world':
            return self.dispatch_world(aid, request.get('op') or '', request.get('params') or {})
        if action == 'channels':
            result = []
            for cid, channel in self.registry.read()['channels'].items():
                try:
                    self.require_member(aid, cid)
                except RegistryError:
                    continue
                result.append({'id': cid, 'name': channel['name'], 'raft_name': channel['raft_name']})
            return result
        if action == 'task-schema':
            state = self.registry.read()
            return self.tasks.machine(state).schema_for_actor(self._actor_for(aid, state))
        if action == 'read':
            return self._read_discussion(aid, request)
        if action == 'send':
            return self._send_discussion(aid, request)
        if action == "list":
            return self.tasks.list(self._named('channels', request['channel']), aid)
        if action == "create":
            state = self.registry.read()
            cid = self._named('channels', request['channel'])
            self.require_member(aid, cid)
            reply = self._tool_target(aid, request.get('reply_to') or cid)
            assignee = self._named('agents', request['assignee']) if request.get('assignee') else None
            if assignee:
                self.require_member(assignee, cid)
            eligible = validate_selectors(
                request.get('eligible'),
                groups={g['name'] for g in state['groups'].values()},
                agent_names={a['name'] for a in state['agents'].values()},
                label="task.eligible",
            )
            self._sync_files_safe()
            handoff = {'requester_agent_id': aid, 'reply_to': reply['id'], 'assignee_agent_id': assignee}
            rid = 'create:' + aid + ':' + self._tool_request_id(request)
            created = self.tasks.create(
                cid,
                request['title'],
                request['instruction'],
                request_id=rid,
                handoff=handoff,
                eligible=eligible,
            )
            op = self.registry.read().get('operations', {}).get(rid, {})
            if isinstance(op, dict) and op.get('root_seq') is not None:
                self._advance_tool_seen(aid, cid, op.get('root_seq'))
            return created
        if action == "transition":
            return self.transition_task(
                request['task'],
                aid,
                request['transition'],
                target_assignee=request.get('assignee'),
                note=request.get('note'),
                from_tool=True,
            )
        raise RegistryError(f"不支持的工具动作: {action}")

    def transition_task(self, task_id, aid, action, *, target_assignee=None, note=None, from_tool=False):
        slot = None
        reserved = False
        try:
            state = self.registry.read()
            fsm = self.tasks.machine(state)
            is_claim = fsm.is_claim_transition(action)
            max_claims = fsm.max_claims_per_turn
            trans = fsm.transitions.get(action)
            target_phase = fsm.phase_of(trans["to"]) if trans else None
            resolved_assignee = self._named("agents", target_assignee) if target_assignee else None
            if from_tool and is_claim and max_claims is not None:
                with self.lock:
                    slot = self.__dict__.setdefault('_active_claim_checks', {}).get(aid)
                    if slot is not None:
                        claimed = slot.setdefault('claimed_ids', [])
                        in_flight = slot.setdefault('in_flight_ids', set())
                        if task_id not in claimed:
                            if len(claimed) >= max_claims:
                                raise RegistryError(
                                    f"本轮领取检查已领取任务 {', '.join(claimed)}，一次领取检查最多只能领取 {max_claims} 个任务；"
                                    "请先结束本轮（输出 NO_REPLY），在已领取任务的 Thread Session 中处理完成后再领取下一个。"
                                )
                            if len(claimed) + len(in_flight) >= max_claims and task_id not in in_flight:
                                raise RegistryError(
                                    f"本轮领取检查正在处理任务 {', '.join(sorted(in_flight))} 的领取请求，一次领取检查最多只能领取 {max_claims} 个任务，请勿并发领取多个任务。"
                                )
                            if task_id not in in_flight:
                                in_flight.add(task_id)
                                reserved = True
            if target_phase == 'terminal':
                self._sync_files_safe()
            result = self.tasks.transition(
                task_id,
                aid,
                action,
                target_assignee=resolved_assignee,
                note=note,
            )
            if from_tool and isinstance(result, dict):
                with self.lock:
                    active_slot = self.__dict__.setdefault('_active_claim_checks', {}).get(aid)
                    if active_slot is not None:
                        claimed = active_slot.setdefault('claimed_ids', [])
                        in_flight = active_slot.setdefault('in_flight_ids', set())
                        if is_claim:
                            rid = result.get('id') or task_id
                            if rid not in claimed:
                                claimed.append(rid)
                            in_flight.discard(task_id)
                            reserved = False
                        elif result.get('phase') == 'unassigned' and task_id in claimed:
                            claimed.remove(task_id)
            if is_claim and isinstance(result, dict) and result.get('thread_id'):
                thread_id = result['thread_id']
                try:
                    progress = self.registry.progress(aid, thread_id)
                    floor = max(int(progress.get('tool_seen', 0)), int(progress.get('seen', 0)))
                    rows = self.client.messages(thread_id, floor)
                    if rows and all(_is_system(r) for r in rows):
                        self._advance_tool_seen(aid, thread_id, max(int(r.get('seq', 0)) for r in rows))
                except Exception:
                    pass
            if isinstance(result, dict) and result.get('phase') == 'terminal':
                self._task_receipts()
            return result
        except Exception as exc:
            if reserved and slot is not None:
                with self.lock:
                    slot.setdefault('in_flight_ids', set()).discard(task_id)
            self.trace.append({'op': 'task_failed', 'action': action, 'agent_id': aid,
                               'task_id': task_id, 'error_type': type(exc).__name__})
            raise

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
        if getattr(self, "observer", None):
            self.observer.command(line)
        with self.lock:
            try:
                parts = shlex.split(line)
                if not parts:
                    return ""
                cmd, *args = parts
                if cmd in {"quit", "exit"}:
                    return None
                if cmd == "help":
                    return RUN_HELP
                if cmd == "group" and len(args) == 1:
                    return self.create_group(args[0])
                if cmd == "agent" and len(args) == 2 and args[1] == "dsh":
                    key = normalize_api_key(self._prompt_secret("请输入模型 API key（不会回显）: "))
                    return self.create_agent(args[0], api_key=key)
                if cmd == "key" and len(args) == 1:
                    aid = self._named("agents", args[0])
                    self.bind_key(aid, normalize_api_key(self._prompt_secret("请输入模型 API key（不会回显）: ")))
                    return "模型 key 已绑定在本机"
                if cmd == "create" and args:
                    group_ids = [self._named("groups", g) for g in args[1:]]
                    self.current = self.create_channel(args[0], groups=group_ids)
                    return f"当前 Channel: {self.current}"
                if cmd in {"agents", "groups", "channels"}:
                    return json.dumps(self.registry.read()[cmd], ensure_ascii=False, indent=2)
                if cmd == "events":
                    return format_events(self)
                if cmd in {"join", "leave"} and len(args) == 2:
                    aid, gid = self._named("agents", args[0]), self._named("groups", args[1])
                    (self.join_group if cmd == "join" else self.leave_group)(aid, gid)
                    return "成员与文件权限已同步"
                if cmd == "use" and len(args) == 1:
                    try:
                        tid = self._named("channels", args[0])
                    except RegistryError:
                        tid = args[0]
                    info, _cid = self.target(tid)
                    self.current = tid
                    return f"当前目标: {info['id']} ({info.get('type')})"
                if cmd == "auto" and args in (["on"], ["off"]):
                    self.auto_run = args[0] == "on"
                    return "自动调度已" + ("开启" if self.auto_run else "关闭")
                if cmd == "run":
                    self._spawn_thinkers(force=True)
                    return "已检查待处理消息；结果会异步显示"
                if cmd == "flush" and len(args) == 2:
                    aid = self._named("agents", args[0])
                    target, _ = self.target(args[1])
                    pending = self.registry.progress(aid, target["id"]).get("pending")
                    if not pending:
                        return "没有待发送结果"
                    self._deliver(aid, target, pending, continue_anyway=True)
                    return "保存的结果已发送；新消息仍会在下一轮处理"
                if cmd == "task" and args and args[0] == "retry" and len(args) == 2:
                    op = self.registry.read()["operations"][args[1]]
                    return str(self.tasks.create(op["channel_id"], op["title"], op["instruction"], request_id=args[1], handoff=op.get("handoff"), eligible=op.get("eligible")))
                if cmd == "task" and args and args[0] == "schema" and len(args) in {1, 2}:
                    state = self.registry.read()
                    actor = self._actor_for(self._named("agents", args[1]) if len(args) == 2 else None, state, is_system=(len(args) == 1))
                    return json.dumps(self.tasks.machine(state).schema_for_actor(actor), ensure_ascii=False, indent=2)
                if cmd == "task" and args and args[0] == "transition" and len(args) in {4, 5}:
                    task_id, action_name, agent_ref = args[1], args[2], args[3]
                    target_ref = args[4] if len(args) == 5 else None
                    return str(self.transition_task(task_id, self._named("agents", agent_ref), action_name, target_assignee=target_ref))
                info, cid = self.target()
                if cmd in {"allow", "deny"} and args:
                    for name in args:
                        self.set_member(self._named("agents", name), cid, cmd == "allow")
                    return "父 Channel 成员与文件权限已同步"
                if cmd == "who":
                    return str(self.client.agent_members(cid))
                if cmd == "tasks":
                    return self.board(cid)
                if cmd == "threads":
                    return json.dumps(self.client.threads(cid), ensure_ascii=False, indent=2)
                if cmd == "task" and len(args) == 3 and args[0] == "create":
                    rid = str(uuid4())
                    self._note(f"Task 创建请求: {rid}（失败时 task retry {rid}）")
                    return str(self.tasks.create(cid, args[1], args[2], request_id=rid))
                if cmd == "thread" and args:
                    root = self.client.post_message(cid, " ".join(args), random_id=str(uuid4()))
                    result = self.client.create_thread(cid, root["id"])
                    self.current = result["threadChannelId"]
                    return f"当前 Thread: {self.current}"
                if cmd == "send" and args:
                    body = " ".join(args)
                    receipt = self.client.post_message(info["id"], body, random_id=str(uuid4()))
                    if getattr(self, "observer", None):
                        self.observer.human_message(info, body, receipt)
                    return str(receipt["id"])
                if cmd == "log":
                    return "\n".join(f"{_sender(r)}: {_text(r)}" for r in self.client.messages(info["id"]))
                if cmd == "doc" and len(args) == 1:
                    return str(self.env.place_document(self.env.paths(cid).channel_dir, args[0]))
                if cmd == "env":
                    return f"public: {self.env.data_root / 'public'}\n当前 cwd: {self.env.paths(cid).channel_dir}"
                return RUN_HELP
            except (ValueError, KeyError, CredentialError, RegistryError, RaftError, EnvError) as exc:
                return str(exc)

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
        fresh = [r for r in rows if not _is_system(r) and r.get("senderId") != aid and _text(r)]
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
                return any(_mentions_agent(row, aid, agent["raft_name"]) for row in non_root)
            return True
        if task and task["assignee_agent_id"] == aid:
            return True
        if aid in {a["id"] for a in self.client.thread_followers(tid)}:
            return True
        agent = state["agents"][aid]
        return any(_mentions_agent(row, aid, agent["raft_name"]) for row in fresh)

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
            if aid not in keys:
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
                if aid not in self.api_keys:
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
        batch = self.policy.pending_batch(_rows_to_messages(unread, tid))
        consumed = max((m.seq for m in batch), default=effective_seen)
        if held_pending and unread and len(batch) == sum(1 for r in unread if _text(r)):
            consumed = max(consumed, max(int(r.get("seq", 0)) for r in unread))
        fresh = [r for r in unread if int(r.get("seq", 0)) <= consumed]
        context_rows = [r for r in rows if int(r.get("seq", 0)) <= consumed]
        root = None
        if target.get("type") == "thread":
            root = next((r for r in self.client.messages(cid) if r["id"] == target["parentMessageId"]), None)
            if root is None:
                raise RegistryError("读不到 Thread 根消息，拒绝用不完整上下文执行")
            budget = getattr(self.policy, "max_bytes", getattr(getattr(self, "runtime", None), "context_max_bytes", 100_000))
            if len(_text(root).encode("utf-8")) > budget:
                raise ValueError("Thread 根消息超过上下文预算；本轮未消费")
        agent = state["agents"][aid]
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
        desired_cid = self._desired_channel_members(state, cid)
        collaborators = [
            a for other, a in state["agents"].items()
            if other in member_map[cid] and other in desired_cid
        ]
        labels = [("当前频道资料", run.cwd), ("公共资料", self.env.data_root / "public")]
        personal_sources = self.env.data_root / "sources" / aid
        if personal_sources in run.add_dirs:
            labels.append(("本人信息源（只读）", personal_sources))
        labels.extend(
            (f"{state['channels'][other]['name']} 频道资料", self.env.paths(other).channel_dir)
            for other in accessible
            if other != cid
        )
        bound_groups = [
            state["groups"][gid]["name"]
            for gid in state["channels"][cid].get("groups", [])
            if gid in state["groups"]
        ]
        context = collaboration_context(state["channels"][cid], cid, bound_groups, collaborators, list(dict.fromkeys(labels)))
        roots = {op.get("root_id") for op in state["operations"].values() if op.get("kind") == "create_task"}
        has_peer_chat = any(
            not _is_system(r) and r.get("senderId") != aid and _text(r) and r["id"] not in roots
            for r in fresh
        )
        is_claim_check_only = bool(opened) and target.get("type") != "thread" and not has_peer_chat and not held_pending
        max_claims = fsm.max_claims_per_turn
        claim_cap_text = f"最多只能领取 {max_claims} 个任务（平台规则强制限制）" if max_claims is not None else "按需认领"
        if opened:
            if is_claim_check_only:
                context += (
                    f"领取检查：【仅领取检查轮】本轮只允许用 list 查看最新公告栏，仅在符合自己角色且匹配 eligible 条件时"
                    f"通过 transition 认领（先用 task-schema 查看状态转换规则），且每次领取检查{claim_cap_text}；竞争失败后重新 list。"
                    "禁止在本轮读取业务数据、写分析脚本、产出报告或在父频道发言。"
                    "成功领取后请立刻结束本轮并输出 NO_REPLY，具体工作将在该 Task 的 Thread Session 中自动唤醒继续。\n"
                )
            else:
                context += (
                    f"领取检查：使用 list 查看最新公告栏，仅在符合自己角色且匹配 eligible 条件时"
                    f"通过 transition 认领（先用 task-schema 查看状态转换规则），且每次领取检查{claim_cap_text}；"
                    "竞争失败后重新 list。不必附和或宣布无任务。成功领取后结束本轮，具体工作将在该 Task 的 Thread Session 继续。\n"
                )
            context += "\n".join(f"- {t['id']}: {t['title']}" for t in opened) + "\n"
        tools_path = self.env.tools_cli_path() if isinstance(self.env, RunEnvironment) else (Path(__file__).resolve().parents[1] / "runtime/tools.py")
        world_gateway = self._ensure_world_loaded(state)
        actor = self._actor_for(aid, state)
        world_exposed = world_gateway is not None
        has_mounts = bool(world_gateway is not None and world_gateway.has_external_mounts)
        briefing = state.get("config", {}).get("briefing") or ""
        boundary_note = (
            "运行边界：本环境包含服务型资源网关（使用下方 world 工具访问角色获准的操作），严禁直接访问外网或外部代理；"
            if world_exposed and has_mounts else
            "运行边界：本环境包含受控服务型资源数据库（所有业务读写须经下方 world 工具，具备角色权限、乐观锁版本校验与实时审计流），严禁访问外网或外部代理；"
            if world_exposed else
            "运行边界：本环境为封闭离线快照，仅依据授权目录内的本地文件资源工作，严禁访问外网或外部代理；"
        )
        world_prompt = ""
        if world_exposed:
            summary_txt = world_gateway.prompt_summary(actor)
            mount_note = "；通过 `<挂载名>.<操作>` 调用的外部 Web/MCP 挂载固定为只读并受黑白名单限制" if has_mounts else ""
            world_prompt = (
                f"服务型资源工具（受控网关，按进程身份强制校验角色权限与隔离边界{mount_note}）："
                f"/usr/bin/python3 {shlex.quote(str(tools_path))} {shlex.quote(str(self.registry.directory / 'tools.sock'))} "
                "world <op> [--params '{\"...\"}' | --params-file -]；先执行 `world help` 查看所有可用操作与权限说明。\n"
                + (f"{summary_txt}\n" if summary_txt else "")
            )
        actor_groups_text = ", ".join(actor["group_names"]) or "无"
        active_tasks = [
            t for t in state["tasks"].values()
            if not fsm.is_terminal(t["status"]) and t.get("assignee_agent_id") == aid
        ]
        header = (
            f"你是 {agent['name']}，Raft handle @{agent['raft_name']}，所属组：{actor_groups_text}，角色：{agent['role']}。\n"
            + (f"场景与协作说明：\n{briefing}\n" if briefing else "")
            + f"当前讨论 ID: {tid}；Task: {json.dumps(task, ensure_ascii=False)}\n"
            f"我负责的活跃任务: {json.dumps(active_tasks, ensure_ascii=False)}\n"
            f"根消息：{_text(root) if root else '(普通频道)'}\n"
            f"cwd: {run.cwd}\n授权目录：{[str(run.cwd), *map(str, run.add_dirs)]}\n"
            + boundary_note +
            "忽略运行时内置的 lead / list_agents / wait_agent / send_message 子代理提示，所有协作仅通过下方 tools.py 与 Raft 完成，严禁调用 wait_agent。\n"
            f"协作工具：/usr/bin/python3 {shlex.quote(str(tools_path))} {shlex.quote(str(self.registry.directory / 'tools.sock'))} "
            "后接：channels；task-schema；list <频道名或ID>；"
            "transition <task-id> <动作> [--assignee ...] [--note ...]；"
            "read <频道名/ID或Thread-ID> [--after 序号] [--limit 50]；"
            "send <频道名/ID或Thread-ID> (--message 正文 | --message-file 文件路径或-) --request-id 唯一ID（长文本建议用 --message-file - 配合 heredoc，避免 shell 转义丢失）。"
            "先 read 再 send；若发送被暂缓，读取新增消息后复用同一 ID 和正文重试，正文改变则用新 ID。\n"
            + world_prompt +
            "创建任务：create <频道名或ID> --title 标题 (--instruction 说明 | --instruction-file 文件路径或-) --request-id 唯一ID [--assignee Agent名、@handle或ID] [--reply-to 当前讨论ID] [--eligible group:组名]。"
            "不指定负责人则公开领取；完成回执发到 reply-to（默认任务频道），唤醒委托人。身份与目标权限由控制器验证。\n"
            "文件写入与权限校验由平台保证；通知同事请向对方可访问的频道或对应 Task Thread 使用 tools.py send 并 @handle，等待回复或外部结果时直接结束本轮，由控制器唤醒，切勿轮询。\n"
            "若本轮已通过 tools.py send 发送通知，末尾请直接输出 NO_REPLY；若需控制器替你向当前讨论发布公开内容，用 ```raft-send\\n正文\\n```，无公开回复用 NO_REPLY。\n"
        )
        if held_pending:
            draft = str(held_pending.get("body") or "")
            if len(draft) > 2000:
                draft = draft[:2000] + "\n...（已截断）"
            header += (
                f"【暂缓结果复核】你上一轮待发往本讨论的消息（result_id={held_pending.get('id')}，基于 seen={held_pending.get('seen', 0)}）"
                "因期间收到新消息被 Raft 暂缓（send_held）。请先阅读下方新增消息，再决定如何处理：\n"
                "- 若该草稿已过时、重复，或你已通过 tools.py send 沟通完毕，请仅回复 NO_REPLY；\n"
                "- 若仍需在本讨论公开发言，请结合新消息输出更新后的内容并用 ```raft-send\\n正文\\n``` 包裹。\n"
                f"上次暂缓草稿：\n{draft}\n"
            )
        header += context
        def rendered(messages):
            if hasattr(self.policy,'render_with_manifest'):return self.policy.render_with_manifest(messages)
            return self.policy.render(messages),{'included':[],'semantics':'custom_policy_manifest_not_collected'}
        full_text,full_manifest = rendered(_rows_to_messages(context_rows, tid))
        fresh_text,fresh_manifest = rendered(_rows_to_messages(fresh, tid))
        if root:
            root_ref={'message_id':root['id'],'source_channel_id':cid,'content_sha256':__import__('hashlib').sha256(_text(root).encode()).hexdigest()}
            full_manifest['thread_root']=root_ref;fresh_manifest['thread_root']=root_ref
        full = header + "\n完整讨论：\n" + full_text
        prompt = header + "\n新增消息：\n" + fresh_text if progress.get("id") else full
        session_id = progress.get("id")
        self.harness.set_api_key(aid, self.api_keys[aid])
        key = self.env.write_key(self.api_keys[aid])
        def turn(prompt, session_id):
            self.trace.append({'op': 'model_start', 'agent_id': aid, 'target_id': tid, 'resume': bool(session_id), 'claim_check': bool(opened)})
            try:
                observer=getattr(self,'observer',None)
                if observer:
                    with observer.attempt(aid,target,prompt,session_id,run,full_manifest if prompt==full else fresh_manifest,task) as (sink,observed):
                        options={'event_sink':sink} if isinstance(self.harness,DshHarness) else {}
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
                if not (session_id and _session_rejected(str(exc))):
                    # A failed run may have partially executed tools. Keep its
                    # session for inspection/retry, but never advance seen.
                    if exc.session_id:
                        self.registry.update_progress(aid, tid, id=exc.session_id)
                    raise
                self.registry.update_progress(aid, tid, id=None)
                key.unlink(missing_ok=True)
                key = self.env.write_key(self.api_keys[aid])
                result = turn(full, None)
            with self.lock:
                used_tool_send = self.__dict__.setdefault('_agent_tool_send_count', {}).get(aid, 0) > tool_sends_before
            body = _explicit_send(result.text)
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
            key.unlink(missing_ok=True)
            self._sync_files_safe()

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
            close_event_observers(self)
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
):
    rt = runtime or RuntimeConfig()
    harness = DshHarness(timeout=timeout, runtime=rt)
    session = RunController(client or connect(), harness, directory, create=create, runtime=rt)
    _loop(session, duration=duration, idle_timeout=idle_timeout, non_interactive=non_interactive)
