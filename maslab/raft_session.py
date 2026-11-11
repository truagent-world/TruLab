"""Terminal session whose agents and channels live on the local Raft server.

Quitting this process does not remove them. A channel ends when it is archived.
An agent ends when it is archived. History stays on the server either way.
The DeepSeek API key remains only in this process.
"""

from __future__ import annotations

import getpass
import json
import queue
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable, Optional

from maslab.harness import DshHarness, HarnessError, HarnessStopped
from maslab.key_store import load_keys, save_keys
from maslab.models import Message
from maslab.policy import ContextPolicy
from maslab.raft_api import AGENT_DESCRIPTION, CHANNEL_DESCRIPTION, RaftClient, RaftError, urllib_transport
from maslab.secrets import CredentialError, normalize_api_key
from maslab.trace import Trace

HELP = """\
命令:
  channels                         列出服务器上未归档的频道
  archived                         列出已归档的频道
  create <频道>                    在服务器上创建频道并进入
  use <频道>                       选择当前频道，归档的也可以进入
  archive [频道]                   归档频道：历史保留，不能再写入
  unarchive [频道]                 恢复已归档的频道
  agents                           列出服务器上未归档的外部 agent
  removed                          列出已归档的 agent
  agent <名字> dsh                 创建 agent 并绑定 API key。已绑定的 agent 不会再询问
  remove <agent>                   归档 agent，并解除它的 API key
  allow <agent> [agent...]         把这些 agent 加入当前频道
  deny <agent> [agent...]          把这些 agent 移出当前频道
  who                              当前频道的 agent
  send <文本>                      往当前频道发一条消息
  run                              立刻检查一次，让有新消息的 agent 各回复一轮
  auto on|off                     默认打开。off 不打断正在跑的这一轮，只停止自动开始下一轮
  log                              打印当前频道的上下文
  help
  quit

agent 和频道都记在本机 Raft server 上。退出这个会话不会删除它们。
"""

ENV_PATH = Path.home() / "code/raft-source/.dev-env-maslab.json"
BASE = "http://localhost:13055"
POLL_SECONDS = 1.0


class RaftSession:
    def __init__(
        self,
        client: RaftClient,
        harness: object,
        trace_path: Path,
        read_secret: Optional[Callable[[str], str]] = None,
        key_path: Optional[Path] = None,
        generation_reader: Optional[Callable[[], str]] = None,
    ) -> None:
        self.client = client
        self.harness = harness
        self.trace = Trace(trace_path)
        self.trace_path = trace_path
        self.read_secret = read_secret
        self.key_path = key_path or Path("state/agent-keys.json")
        self._generation_reader = generation_reader or local_server_generation
        self.server_generation = ""
        self.policy = ContextPolicy()
        self.api_keys: dict[str, str] = {}
        self.raft_keys: dict[str, str] = {}
        self.current: Optional[str] = None
        self.auto_run = True
        self.stop_runs = threading.Event()
        self.lock = threading.RLock()
        self._notes: queue.Queue[str] = queue.Queue()
        self._thinking_agents: set[str] = set()
        self._missing_noted: set[str] = set()
        self._seen_seq: dict[tuple[str, str], int] = {}
        self.agents: list[dict] = []
        self.channels: list[dict] = []
        self.archived_channels: list[dict] = []
        self._arm_auto()

    def reload(self) -> None:
        self._sync_generation()
        self.agents = [
            agent for agent in self.client.list_agents()
            if agent.get("description") == AGENT_DESCRIPTION and not agent.get("deletedAt")
        ]
        self.channels = self._lab_channels(self.client.list_channels("exclude"))
        self.archived_channels = self._lab_channels(self.client.list_channels("only"))
        self._prune_keys()

    def _sync_generation(self) -> None:
        try:
            generation = self._generation_reader()
        except RaftError:
            self.api_keys.clear()
            self._apply_harness_keys()
            if self.server_generation:
                save_keys(self.key_path, "", {})
            self.server_generation = ""
            raise
        if generation == self.server_generation:
            return
        self.server_generation = generation
        self.api_keys = load_keys(self.key_path, generation)
        save_keys(self.key_path, generation, self.api_keys)
        self._apply_harness_keys()

    def _apply_harness_keys(self) -> None:
        if isinstance(self.harness, DshHarness):
            self.harness.api_keys.clear()
            self.harness.api_keys.update(self.api_keys)

    def _remember_key(self, agent_id: str, key: str) -> None:
        self.api_keys[agent_id] = key
        self._apply_harness_keys()
        save_keys(self.key_path, self.server_generation, self.api_keys)

    def _prune_keys(self) -> None:
        live = {str(agent.get("id")) for agent in self.agents}
        stale = [agent_id for agent_id in self.api_keys if agent_id not in live]
        if not stale:
            return
        for agent_id in stale:
            self.api_keys.pop(agent_id, None)
            self.raft_keys.pop(agent_id, None)
        self._apply_harness_keys()
        save_keys(self.key_path, self.server_generation, self.api_keys)

    def execute(self, line: str) -> Optional[str]:
        text = line.strip()
        command, _, rest = text.partition(" ")
        if command in {"quit", "exit"}:
            self._halt_agents()
        elif command == "auto" and rest.strip().lower() == "off":
            self.auto_run = False
        with self.lock:
            return self._execute(line)

    def _halt_agents(self) -> None:
        self.auto_run = False
        self.stop_runs.set()
        if isinstance(self.harness, DshHarness):
            self.harness.cancel_all()

    def _execute(self, line: str) -> Optional[str]:
        text = line.strip()
        if not text:
            return ""
        command, _, rest = text.partition(" ")
        rest = rest.strip()
        try:
            if command in {"quit", "exit"}:
                return None
            if command == "help":
                return HELP
            if command == "channels":
                return self._channels(self.channels, "还没有未归档的频道")
            if command == "archived":
                return self._channels(self.archived_channels, "没有已归档的频道")
            if command == "create":
                return self._create(rest)
            if command == "use":
                return self._use(rest)
            if command == "archive":
                return self._archive(rest)
            if command == "unarchive":
                return self._unarchive(rest)
            if command == "agents":
                return self._agents()
            if command == "removed":
                return self._removed()
            if command == "agent":
                return self._agent(rest)
            if command == "remove":
                return self._remove(rest)
            if command == "allow":
                return self._allow(rest.split())
            if command == "deny":
                return self._deny(rest.split())
            if command == "who":
                return self._who()
            if command == "send":
                return self._send(rest)
            if command == "run":
                return self._run()
            if command == "auto":
                return self._auto(rest)
            if command == "log":
                return self._log()
            return f"未知命令: {command}\n{HELP}"
        except RaftError as exc:
            return str(exc)

    def _lab_channels(self, channels: list[dict]) -> list[dict]:
        return [
            channel for channel in self._regular(channels)
            if channel.get("description") == CHANNEL_DESCRIPTION
        ]

    def _regular(self, channels: list[dict]) -> list[dict]:
        chosen = []
        for channel in channels:
            if channel.get("type") not in {None, "channel", "private"}:
                continue
            if channel.get("name") == "all":
                continue
            chosen.append(channel)
        return chosen

    def _channels(self, channels: list[dict], empty: str) -> str:
        if not channels:
            return empty
        lines = []
        for channel in channels:
            mark = "*" if channel.get("id") == self.current else " "
            lines.append(f"{mark} {channel.get('name')}")
        return "\n".join(lines)

    def _find_channel(self, name: str) -> Optional[dict]:
        for channel in self.channels + self.archived_channels:
            if channel.get("name") == name:
                return channel
        return None

    def _require_current(self) -> dict:
        for channel in self.channels + self.archived_channels:
            if channel.get("id") == self.current:
                return channel
        raise RaftError("先 create 或 use 一个频道")

    def _create(self, name: str) -> str:
        if not name or any(character.isspace() for character in name):
            return "用法: create <频道>"
        try:
            created = self.client.create_channel(name)
        except RaftError as exc:
            if exc.code == "archived_name_collision":
                return f"#{name} 这个名字属于已归档的频道。用 unarchive {name} 恢复。"
            if "already taken" in str(exc):
                self.reload()
                existing = self._find_channel(name)
                if existing is None:
                    raise
                self.current = existing.get("id")
                return f"已进入 #{name}。它本来就在服务器上。"
            raise
        self.reload()
        self.current = created.get("id")
        return f"已在服务器上创建并进入 #{name}。还没有 agent 能看见它。"

    def _use(self, name: str) -> str:
        self.reload()
        channel = self._find_channel(name)
        if channel is None:
            return f"没有这个频道: {name}"
        self.current = channel.get("id")
        if channel in self.archived_channels or channel.get("archivedAt"):
            return f"当前频道 #{name}（已归档，历史还在）"
        return f"当前频道 #{name}"

    def _archive(self, name: str) -> str:
        channel = self._named_or_current(name, "用法: archive [频道]")
        self.client.archive_channel(str(channel["id"]))
        self.reload()
        return f"已归档 #{channel.get('name')}。历史还在，这个频道不能再写入。"

    def _unarchive(self, name: str) -> str:
        channel = self._named_or_current(name, "用法: unarchive [频道]")
        self.client.unarchive_channel(str(channel["id"]))
        self.reload()
        return f"已恢复 #{channel.get('name')}。"

    def _named_or_current(self, name: str, usage: str) -> dict:
        if name:
            self.reload()
            channel = self._find_channel(name)
            if channel is None:
                raise RaftError(f"没有这个频道: {name}")
            return channel
        if self.current is None:
            raise RaftError(usage)
        return self._require_current()

    def _agents(self) -> str:
        self.reload()
        if not self.agents:
            return "(服务器上还没有外部 agent)"
        lines = []
        for agent in self.agents:
            state = "已绑定 key" if agent.get("id") in self.api_keys else "还没有 key"
            lines.append(f"{agent.get('name')}  {state}")
        return "\n".join(lines)

    def _removed(self) -> str:
        names = [str(agent.get("name")) for agent in self.client.archived_agents() if agent.get("name")]
        if not names:
            return "没有已归档的 agent"
        return "\n".join(names)

    def _agent_by_name(self, name: str) -> Optional[dict]:
        for agent in self.agents:
            if agent.get("name") == name:
                return agent
        return None

    def _agent(self, rest: str) -> str:
        parts = rest.split()
        if len(parts) != 2 or parts[1] != "dsh":
            return "用法: agent <名字> dsh"
        name = parts[0]
        self.reload()
        existing = self._agent_by_name(name)
        if existing is not None and str(existing.get("id")) in self.api_keys:
            return f"服务器上已有 agent {name}，API key 仍绑定着。"
        try:
            key = normalize_api_key(self._prompt_api_key(name))
        except CredentialError as exc:
            return f"未绑定：{exc}"
        if existing is None:
            try:
                created = self.client.create_agent(name)
            except RaftError as exc:
                if "already taken" not in str(exc):
                    raise
                created = None
            self.reload()
            existing = self._agent_by_name(name) or created
            verb = "已在服务器上创建" if created is not None else "服务器上已有"
        else:
            verb = "服务器上已有"
        agent_id = existing.get("id")
        if not isinstance(agent_id, str):
            raise RaftError(f"{name} 没有 agent id")
        self._remember_key(agent_id, key)
        self._missing_noted.discard(name)
        self._spawn_thinkers()
        return (
            f"{verb} agent {name}。API key 会保持绑定，"
            "直到删除这个 agent，或停止、重启 Raft server。"
        )

    def _prompt_api_key(self, name: str) -> str:
        prompt = f"请输入 {name} 的 DeepSeek API key（不会回显）: "
        if self.read_secret is not None:
            return self.read_secret(prompt)
        try:
            return getpass.getpass(prompt)
        except (EOFError, KeyboardInterrupt):
            return ""

    def _remove(self, name: str) -> str:
        if not name:
            return "用法: remove <agent>"
        self.reload()
        agent = self._agent_by_name(name)
        if agent is None:
            return f"没有这个 agent: {name}"
        agent_id = str(agent["id"])
        self.client.archive_agent(agent_id)
        self.api_keys.pop(agent_id, None)
        self.raft_keys.pop(agent_id, None)
        self.reload()
        return f"已归档 agent {name}。它不再出现在名单里。"

    def _allow(self, names: list[str]) -> str:
        channel = self._require_current()
        if channel.get("id") in {item.get("id") for item in self.archived_channels}:
            return "这个频道已归档，不能再加入 agent。"
        if not names:
            return "用法: allow <agent> [agent...]"
        self.reload()
        for name in names:
            agent = self._agent_by_name(name)
            if agent is None:
                return f"没有这个 agent: {name}"
            self.client.add_agent(str(channel["id"]), str(agent["id"]))
            self._seen_seq[(str(agent["id"]), str(channel["id"]))] = self._latest_seq(str(channel["id"]))
        shown = ", ".join(agent.get("name", "") for agent in self.client.agent_members(str(channel["id"])))
        return f"#{channel.get('name')} 可见: {shown}"

    def _deny(self, names: list[str]) -> str:
        channel = self._require_current()
        if not names:
            return "用法: deny <agent> [agent...]"
        self.reload()
        for name in names:
            agent = self._agent_by_name(name)
            if agent is None:
                return f"没有这个 agent: {name}"
            self.client.remove_agent(str(channel["id"]), str(agent["id"]))
        members = self.client.agent_members(str(channel["id"]))
        shown = ", ".join(agent.get("name", "") for agent in members) if members else "(无)"
        return f"#{channel.get('name')} 可见: {shown}"

    def _who(self) -> str:
        channel = self._require_current()
        members = self.client.agent_members(str(channel["id"]))
        if not members:
            return f"#{channel.get('name')} 还没有 agent"
        return f"#{channel.get('name')} 可见: {', '.join(str(agent.get('name')) for agent in members)}"

    def _send(self, body: str) -> str:
        channel = self._require_current()
        if not body:
            return "用法: send <文本>"
        if channel.get("id") in {item.get("id") for item in self.archived_channels} or channel.get("archivedAt"):
            return "这个频道已归档，不能再写入。"
        self.client.post_message(str(channel["id"]), body)
        self.trace.append(
            {
                "op": "post",
                "source": "raft",
                "sender": "human",
                "channel": channel.get("name"),
                "body": body,
            }
        )
        self._spawn_thinkers()
        return f"#{channel.get('name')} human: {body}"

    def _auto(self, rest: str) -> str:
        choice = rest.strip().lower()
        if choice in {"", "status"}:
            return "自动回复已打开。" if self.auto_run else "自动回复已关闭。"
        if choice == "on":
            self.stop_runs.clear()
            if isinstance(self.harness, DshHarness):
                self.harness.allow_runs()
            self.auto_run = True
            self._arm_auto()
            return "自动回复已打开。别人的新消息会直接进入每个相关 agent 的引导思考，由它自己决定发不发。旧消息和刚加入的 agent 不会补跑。"
        if choice == "off":
            self.auto_run = False
            return "自动回复已关闭。正在跑的这一轮会结束，之后不再自动开始或停止下一轮。"
        return "用法: auto on|off"

    def poll(self) -> str:
        if not self.auto_run or self.stop_runs.is_set():
            return ""
        self._spawn_thinkers()
        return ""

    def _note(self, text: str) -> None:
        if text:
            self._notes.put(text)

    def drain_notes(self) -> list[str]:
        lines: list[str] = []
        while True:
            try:
                lines.append(self._notes.get_nowait())
            except queue.Empty:
                return lines

    def _note_missing(self, name: str) -> None:
        if name in self._missing_noted:
            return
        self._missing_noted.add(name)
        self._note(f"{name} 还没有这次会话的 API key，新消息暂时不能进入引导思考。")

    def _spawn_thinkers(self) -> None:
        if not self.auto_run or self.stop_runs.is_set():
            return
        self.reload()
        for agent in list(self.agents):
            agent_id = str(agent.get("id"))
            if agent_id in self._thinking_agents:
                continue
            if not self._agent_has_unseen(agent):
                continue
            if agent_id not in self.api_keys:
                self._note_missing(str(agent.get("name")))
                continue
            self._thinking_agents.add(agent_id)
            threading.Thread(
                target=self._think_agent,
                args=(agent_id,),
                name=f"think-{agent.get('name')}",
                daemon=True,
            ).start()

    def _think_agent(self, agent_id: str) -> None:
        resume = True
        try:
            while self.auto_run and not self.stop_runs.is_set():
                with self.lock:
                    if not self.auto_run or self.stop_runs.is_set():
                        return
                    target = self._claim_target(agent_id)
                if target is None:
                    return
                note = self._reply_once(target[0], target[1], [], True)
                if note:
                    self._note(note)
                elif agent_id not in self.api_keys:
                    return
                with self.lock:
                    if self.auto_run and not self.stop_runs.is_set():
                        self._spawn_thinkers()
        except RaftError as exc:
            self._note(str(exc))
            resume = False
        finally:
            with self.lock:
                self._thinking_agents.discard(agent_id)
                if resume and self.auto_run and not self.stop_runs.is_set():
                    try:
                        self._spawn_thinkers()
                    except RaftError as exc:
                        self._note(str(exc))

    def _claim_target(self, agent_id: str) -> Optional[tuple[dict, dict]]:
        self.reload()
        agent = next((item for item in self.agents if str(item.get("id")) == agent_id), None)
        if agent is None or agent_id not in self.api_keys:
            return None
        for channel in self.channels:
            if self._has_unseen(agent, channel):
                return agent, channel
        return None

    def _agent_has_unseen(self, agent: dict) -> bool:
        return any(self._has_unseen(agent, channel) for channel in self.channels)

    def _has_unseen(self, agent: dict, channel: dict) -> bool:
        channel_id = str(channel.get("id"))
        members = {item.get("id") for item in self.client.agent_members(channel_id)}
        if agent.get("id") not in members:
            return False
        seen = self._seen_seq.get((str(agent.get("id")), channel_id), 0)
        for row in self.client.messages(channel_id):
            if _is_system(row) or not _text(row):
                continue
            if int(row.get("seq") or 0) > seen and not _from_agent(row, agent):
                return True
        return False

    def prompt_text(self) -> str:
        label = "-"
        for channel in self.channels + self.archived_channels:
            if channel.get("id") == self.current:
                label = str(channel.get("name"))
                break
        flag = " auto" if self.auto_run else ""
        return f"#{label}{flag}> "

    def _arm_auto(self) -> None:
        self.reload()
        for agent in self.agents:
            agent_id = str(agent.get("id"))
            for channel in self.channels:
                channel_id = str(channel.get("id"))
                members = {item.get("id") for item in self.client.agent_members(channel_id)}
                if agent.get("id") not in members:
                    continue
                self._seen_seq[(agent_id, channel_id)] = self._latest_seq(channel_id)

    def _latest_seq(self, channel_id: str) -> int:
        rows = self.client.messages(channel_id)
        return max((int(row.get("seq") or 0) for row in rows), default=0)

    def _leave_auto_sweep(self, automatic: bool) -> bool:
        return self.stop_runs.is_set() or (automatic and not self.auto_run)

    def _run(self, automatic: bool = False) -> str:
        self.reload()
        replies: list[str] = []
        missing: list[str] = []
        for agent in self.agents:
            if self._leave_auto_sweep(automatic):
                break
            if str(agent.get("id")) in self._thinking_agents:
                replies.append(f"{agent.get('name')} 正在引导思考。")
                continue
            for channel in self.channels:
                if self._leave_auto_sweep(automatic):
                    break
                reply = self._reply_once(agent, channel, missing, automatic)
                if reply:
                    replies.append(reply)
        if self._leave_auto_sweep(automatic) and not replies and not missing:
            return ""
        if not replies and not missing:
            return "没有 agent 需要回复"
        lines = list(replies)
        if missing:
            lines.append("这些 agent 还没有这次会话的 API key: " + " ".join(missing))
        return "\n".join(lines)

    def _reply_once(self, agent: dict, channel: dict, missing: list[str], automatic: bool) -> Optional[str]:
        channel_id = str(channel["id"])
        agent_id = str(agent.get("id"))
        name = str(agent.get("name"))
        mark = (agent_id, channel_id)
        with self.lock:
            rows = self.client.messages(channel_id)
            members = {item.get("id") for item in self.client.agent_members(channel_id)}
            if agent.get("id") not in members:
                return None
            chat = [row for row in rows if not _is_system(row) and _text(row)]
            chat.sort(key=lambda row: int(row.get("seq") or 0))
            seen = self._seen_seq.get(mark, 0)
            consumed = max((int(row.get("seq") or 0) for row in rows), default=0)
            if automatic:
                unseen = [
                    row for row in chat
                    if int(row.get("seq") or 0) > seen and not _from_agent(row, agent)
                ]
                if not unseen:
                    if consumed > seen:
                        self._seen_seq[mark] = consumed
                    return None
            elif not chat or _from_agent(chat[-1], agent):
                return None
            if agent_id not in self.api_keys:
                if name not in missing:
                    missing.append(name)
                return None
            messages = [
                Message(
                    id=str(row.get("id") or row.get("seq")),
                    channel=str(channel.get("name")),
                    sender=_sender(row),
                    body=_text(row),
                    seq=int(row.get("seq") or 0),
                )
                for row in chat
            ]
            history = self.policy.render(messages)
            prompt = _auto_task(name, history) if automatic else history
        try:
            result = self.harness.turn(
                agent_id,
                prompt,
                self._workspace(channel),
                dsh_home=self._dsh_home(agent),
            )
        except HarnessStopped:
            self.stop_runs.set()
            return None
        except HarnessError as exc:
            with self.lock:
                if automatic and consumed > self._seen_seq.get(mark, 0):
                    self._seen_seq[mark] = consumed
            return f"#{channel.get('name')} {name}: {exc}"
        body = _explicit_send(result.text) if automatic else result.text.strip()
        if body:
            body = _with_steps(body, tuple(getattr(result, "steps", ()) or ()))
        seen_up_to = max((int(row.get("seq") or 0) for row in rows), default=0)
        with self.lock:
            if body:
                self.client.send_as_agent(self._raft_key(agent), str(channel.get("name")), body, seen_up_to)
            current = self._seen_seq.get(mark, 0)
            if consumed > current:
                self._seen_seq[mark] = consumed
            if not body:
                return None
            self.trace.append(
                {
                    "op": "post",
                    "source": "raft",
                    "sender": agent.get("name"),
                    "channel": channel.get("name"),
                    "body": body,
                }
            )
        return f"#{channel.get('name')} {name}: {body}"

    def _raft_key(self, agent: dict) -> str:
        agent_id = str(agent["id"])
        key = self.raft_keys.get(agent_id)
        if key is None:
            key = self.client.mint_agent_key(agent_id)
            self.raft_keys[agent_id] = key
        return key

    def _workspace(self, channel: dict) -> Path:
        return (self.trace_path.parent / "workspaces" / str(channel.get("name"))).resolve()

    def _dsh_home(self, agent: dict) -> Path:
        return (self.trace_path.parent / "dsh-homes" / str(agent.get("name"))).resolve()

    def _log(self) -> str:
        channel = self._require_current()
        rows = self.client.messages(str(channel["id"]))
        rows.sort(key=lambda row: int(row.get("seq") or 0))
        lines = [f"#{channel.get('name')} {_sender(row)}: {_text(row)}" for row in rows if _text(row)]
        if not lines:
            return f"#{channel.get('name')} 还没有消息"
        return "\n".join(lines)


def _is_system(row: dict) -> bool:
    return row.get("messageType") == "system" or row.get("senderType") == "system"


_RAFT_SEND = re.compile(r"```raft-send[^\n]*\n(.*?)```", re.DOTALL | re.IGNORECASE)


def _with_steps(body: str, steps: tuple[str, ...]) -> str:
    if not steps:
        return body
    if len(steps) == 1:
        return f"工作步骤：{steps[0]}\n\n{body}"
    return "工作步骤：\n" + "\n".join(steps) + "\n\n" + body


def _explicit_send(text: str) -> str | None:
    matches = list(_RAFT_SEND.finditer(text))
    if not matches:
        return None
    body = matches[-1].group(1).strip()
    if not body or body == "NO_REPLY":
        return None
    return body


def _auto_task(agent_name: str, history: str) -> str:
    return (
        f"你是频道里的 agent {agent_name}。下面是这个频道最近的消息。\n"
        "只有在有人 @你、消息明确是在对你说、你确实欠一条需要交接的回复、或者你对别人的计划、判断、结论有具体意见或疑惑时才发言。"
        "别人之间的交谈、系统通知，以及没有新内容的附和，都不要发消息。\n"
        "你和同一频道的其他 agent 共用这个工作目录，可以同时查看和编辑里面的文件。\n"
        "需要你参与时，先沟通再行动。具体行动包括调用工具、改文件、查资料和直接给出最终结论。"
        "频道里还没有一份大家都能看见的协作计划时，这一轮只写计划：谁做什么、按什么顺序，并请相关的人确认或补充；不要调用工具，也不要开始做任务。\n"
        "如果已经有人提出计划，沿着那份计划补充或确认，不要另起一份。计划已经明确、而且轮到你做其中一部分时，再开始行动。\n"
        "相互之间可以挑战。对别人的计划、判断或结论有不同意见或疑惑时，直接写出来：哪里不同意或哪里没把握，理由是什么，你建议怎么改。只表示同意、或者没有新内容的附和，仍然不要发。\n"
        "频道里能看见的只有你明确发出的正文。看到别人以「工作步骤：」开头的消息时，把它当作协作进度，不要只为了确认这些步骤而发言。\n"
        "如果这一轮用了工具，在 raft-send 之前另写一段，用 1 到 3 句中文说明这几步在做什么，不要写工具名或命令：\n"
        "```raft-steps\n"
        "查看仓库里有哪些模块\n"
        "```\n"
        "要发言时，最后只输出：\n"
        "```raft-send\n"
        "要发送的正文\n"
        "```\n"
        "不发言时，最后只输出：\n"
        "```raft-send\n"
        "NO_REPLY\n"
        "```\n\n"
        f"频道消息：\n{history}"
    )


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


def _from_agent(row: dict, agent: dict) -> bool:
    if row.get("senderId") == agent.get("id"):
        return True
    return row.get("senderType") == "agent" and _sender(row) == agent.get("name")


def local_server_generation(port: int = 13055) -> str:
    listed = subprocess.run(
        ["/usr/sbin/lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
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
    server_id = env["server"]["id"]

    def transport(method, path, token, body, server_id_header):
        return urllib_transport(method, path, token, body, server_id_header, base=base)

    client = RaftClient(server_id, transport)
    client.login(owner["email"], owner["password"])
    return client


def run_raft_chat(trace_path: Path, timeout: float | None = None, client: Optional[RaftClient] = None) -> None:
    if client is None:
        client = connect()
    session = RaftSession(client, DshHarness(timeout=timeout), trace_path)
    _loop(session)


def _loop(session: RaftSession, stdin=None, stdout=None) -> None:
    reader = sys.stdin if stdin is None else stdin
    writer = sys.stdout if stdout is None else stdout
    interactive = stdin is None and sys.stdin.isatty()
    stop = threading.Event()
    if interactive:
        writer.write(HELP)
        names = " ".join(str(agent.get("name")) for agent in session.agents)
        if names:
            writer.write("服务器上的 agent: " + names + "\n")
        else:
            writer.write("服务器上还没有 agent 和需要使用的频道。用 create 建频道，用 agent <名字> dsh 创建 agent 并输入 API key。\n")
        writer.write("自动回复默认打开。别人的新消息会直接进入每个相关 agent 的引导思考，由它自己决定发不发。\n")
        threading.Thread(target=_watch, args=(session, writer, stop), daemon=True).start()
    try:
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
        session._halt_agents()
        stop.set()


def _watch(session: RaftSession, writer, stop: threading.Event) -> None:
    last_error = ""
    while not stop.is_set():
        try:
            with session.lock:
                session.poll()
        except Exception as exc:
            text = str(exc)
            if text != last_error:
                session._note(text)
                last_error = text
        else:
            last_error = ""
        try:
            first = session._notes.get(timeout=POLL_SECONDS)
        except queue.Empty:
            continue
        if stop.is_set():
            break
        lines = [first, *session.drain_notes()]
        with session.lock:
            prompt = session.prompt_text()
        writer.write("\n" + "\n".join(lines) + "\n" + prompt)
        writer.flush()
