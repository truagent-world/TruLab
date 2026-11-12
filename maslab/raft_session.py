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

from maslab.environment import EnvError, Environment
from maslab.harness import DshHarness, HarnessError, HarnessStopped
from maslab.key_store import load_keys, save_keys
from maslab.models import Message
from maslab.policy import ContextPolicy
from maslab.registry import (
    ACTIVE_GROUP,
    DEFAULT_GROUP,
    PUBLIC_CHANNEL,
    Registry,
    RegistryError,
    channels_to_leave,
)
from maslab.raft_api import AGENT_DESCRIPTION, CHANNEL_DESCRIPTION, RaftClient, RaftError, urllib_transport
from maslab.secrets import CredentialError, normalize_api_key
from maslab.trace import Trace

HELP = """\
命令:
  channels                         列出服务器上未归档的频道
  archived                         列出已归档的频道
  create <频道> <group> [group...] 创建工作频道并进入。频道属于这些 group
  use <频道>                       选择当前频道，归档的也可以进入
  archive [频道]                   归档工作频道：历史保留，不能再写入
  unarchive [频道]                 恢复已归档的频道
  agents                           列出 agent、角色、自我介绍和 group
  removed                          列出已归档的 agent
  groups                           列出 group、成员和组内公共频道
  group <名字>                     创建 group，并带上它的组内公共频道
  agent <名字> dsh                 创建 agent。需要 API key、group、角色和自我介绍
  role <agent> <角色>              设置角色。所有 agent 都看得到
  intro <agent> <文本>             设置自我介绍。文本留空则清空
  join <agent> <group>             加入工作 group，进入 active、#public 和组内公共频道
  leave <agent> <group>            退出 group。不再共享所属 group 的频道会离开
  remove <agent>                   归档 agent，并解除它的 API key
  allow <agent> [agent...]         把这些 agent 加入当前工作频道
  deny <agent> [agent...]          把这些 agent 移出当前工作频道
  who                              当前频道的 agent、角色、自我介绍和 group
  send <文本>                      往当前频道发一条消息
  run                              立刻检查一次，让有新消息的 agent 各回复一轮
  auto on|off                     默认打开。off 不打断正在跑的这一轮，只停止自动开始下一轮
  log                              打印当前频道的上下文
  doc <名字>                       在当前频道放一份 Markdown
  resource <名字> <数量>           在当前频道的资源库增加一项
  env                             查看全局公共频道、组内公共频道和当前频道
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
        self._noted: set[str] = set()
        self._session_path = Path(self.key_path).resolve().parent / "dsh-sessions.json"
        self._session_ids = _load_session_ids(self._session_path)
        self._live_feed: dict[str, list[str]] = {}
        state_dir = Path(self.key_path).resolve().parent
        self.registry = Registry(state_dir / "registry.json")
        self.env = Environment(self.trace_path.resolve().parent, state_dir)
        self.env.read_secret = self._prompt_secret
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
            if command == "groups":
                return self._groups()
            if command == "group":
                return self._group(rest)
            if command == "role":
                return self._role(rest)
            if command == "intro":
                return self._intro(rest)
            if command == "join":
                return self._join_group(rest)
            if command == "leave":
                return self._leave_group(rest)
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
            if command == "doc":
                return self._doc(rest)
            if command == "resource":
                return self._resource(rest)
            if command == "env":
                return self._env()
            return f"未知命令: {command}\n{HELP}"
        except (RaftError, EnvError, RegistryError) as exc:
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
            channel_id = str(channel.get("id"))
            mark = "*" if channel.get("id") == self.current else " "
            kind = self.registry.channel_kind(channel_id)
            owners = " ".join(self.registry.groups_of_channel(channel_id))
            if kind == "public":
                label = "全局公共"
            elif kind == "group":
                label = f"组内公共 {owners}".strip()
            else:
                label = owners or "（未关联 group）"
            lines.append(f"{mark} {channel.get('name')}  {label}")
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

    def _create(self, rest: str) -> str:
        parts = rest.split()
        if len(parts) < 2 or "/" in parts[0] or parts[0] in {".", ".."}:
            return "用法: create <频道> <group> [group...]。default 不能关联频道"
        name, groups = parts[0], parts[1:]
        if name == PUBLIC_CHANNEL:
            channel = self._ensure_public_channel()
            self.current = channel.get("id")
            return "已进入 #public。这是全局公共频道，其中的环境资源是公共资源。"
        for group_name in self.registry.group_names():
            home = self.registry.group_channel(group_name)
            if home and home["name"] == name:
                self.current = home["id"]
                self.env.ensure_channels([(home["id"], home["name"])], force=True)
                return f"已进入 #{name}。这是 group {group_name} 的组内公共频道，其中的环境资源归这个 group 共用。"
        try:
            owners = self.registry.check_channel_groups(groups)
        except RegistryError as exc:
            return str(exc)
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
                channel_id = str(existing.get("id"))
                self.current = channel_id
                self.env.ensure_channels(self._env_pairs(), force=True)
                kind = self.registry.channel_kind(channel_id)
                if kind == "public":
                    return "已进入 #public。这是全局公共频道，其中的环境资源是公共资源。"
                if kind == "group":
                    owners_now = " ".join(self.registry.groups_of_channel(channel_id))
                    return f"已进入 #{name}。这是 group {owners_now} 的组内公共频道。"
                current = self.registry.groups_of_channel(channel_id)
                if not current:
                    self.registry.note_channel(channel_id, name, owners)
                    current = owners
                return f"已进入 #{name}。所属 group: {' '.join(current)}。"
            raise
        self.reload()
        channel_id = str(created.get("id"))
        self.current = channel_id
        self.registry.note_channel(channel_id, name, owners)
        self.env.ensure_channels(self._env_pairs(), force=True)
        return f"已在服务器上创建并进入 #{name}。所属 group: {' '.join(owners)}。还没有 agent 能看见它。"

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
        kind = self.registry.channel_kind(str(channel.get("id")))
        if kind == "public":
            return "全局公共频道不能归档。"
        if kind == "group":
            return "组内公共频道跟着 group 走，不能单独归档。"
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
            name = str(agent.get("name"))
            state = "已绑定 key" if agent.get("id") in self.api_keys else "还没有 key"
            role = self.registry.role_of(name) or "未设置"
            intro = self.registry.intro_of(name) or "（空）"
            groups = " ".join(self.registry.groups_of(name)) or DEFAULT_GROUP
            lines.append(f"{name}  角色:{role}  自我介绍:{intro}  group:{groups}  {state}")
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
        groups = self._prompt_line(
            f"请输入 {name} 要加入的 group，多个用空格分开。直接回车则留在 {DEFAULT_GROUP}: "
        ).split()
        role = self._prompt_line(f"请输入 {name} 的角色，可留空: ").strip()
        intro = self._prompt_line(f"请输入 {name} 的自我介绍，可留空: ").strip()
        self.registry.ensure_agent(name, role, groups)
        self.registry.set_intro(name, intro)
        self.env.ensure_agent(name)
        self._ensure_public_channel()
        entered = []
        if self.registry.is_active(name):
            public = self.registry.public_channel()
            if public is not None:
                entered.append(f"#{public['name']}")
            for group in self.registry.groups_of(name):
                home = self.registry.group_channel(group)
                if home is None:
                    raise RegistryError(f"group {group} 还没有组内公共频道")
                self._enroll(name, self._channel_by_id(home["id"]))
                entered.append(f"#{home['name']}")
        self._missing_noted.discard(name)
        self._spawn_thinkers()
        access = f"已进入 {' '.join(entered)}。" if entered else "仍在 default，还不能进入任何频道。"
        return (
            f"{verb} agent {name}。角色:{role or '未设置'}。自我介绍:{intro or '（空）'}。"
            f"group:{' '.join(self.registry.groups_of(name))}。"
            f"{access}"
            "API key 会保持绑定，直到删除这个 agent，或停止、重启 Raft server。"
        )

    def _prompt_secret(self, prompt: str) -> str:
        if self.read_secret is not None:
            return self.read_secret(prompt)
        try:
            return getpass.getpass(prompt)
        except (EOFError, KeyboardInterrupt):
            return ""

    def _prompt_line(self, prompt: str) -> str:
        if self.read_secret is not None:
            return self.read_secret(prompt)
        try:
            return input(prompt)
        except EOFError:
            return ""

    def _prompt_api_key(self, name: str) -> str:
        return self._prompt_secret(f"请输入 {name} 的 DeepSeek API key（不会回显）: ")

    def prepare_admin(self) -> str:
        try:
            self.env.ensure_admin()
            self._ensure_public_channel()
        except (EnvError, RaftError, RegistryError) as exc:
            return str(exc)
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
        channel_id = str(channel["id"])
        kind = self.registry.channel_kind(channel_id)
        owners = self.registry.groups_of_channel(channel_id)
        if kind != "public" and not owners:
            return f"#{channel.get('name')} 还没有所属 group，不能加入 agent。"
        for name in names:
            agent = self._agent_by_name(name)
            if agent is None:
                return f"没有这个 agent: {name}"
            if not self.registry.can_enter(name, channel_id):
                if not self.registry.is_active(name):
                    return f"{name} 还在 default，没有有效 group，不能进入频道。"
                joined = " ".join(self.registry.groups_of(name)) or DEFAULT_GROUP
                return (
                    f"{name} 还不能进入 #{channel.get('name')}。"
                    f"这个频道属于 group {' '.join(owners)}，要先加入其中至少一个。"
                    f"现在的 group: {joined}。"
                )
            self.client.add_agent(channel_id, str(agent["id"]))
            self._seen_seq[(str(agent["id"]), str(channel["id"]))] = self._latest_seq(str(channel["id"]))
            self._bind_channel(name, channel)
        shown = ", ".join(agent.get("name", "") for agent in self.client.agent_members(str(channel["id"])))
        return f"#{channel.get('name')} 可见: {shown}"

    def _deny(self, names: list[str]) -> str:
        channel = self._require_current()
        if not names:
            return "用法: deny <agent> [agent...]"
        self.reload()
        kind = self.registry.channel_kind(str(channel.get("id")))
        if kind == "public":
            return "全局公共频道不能移出 agent。"
        if kind == "group":
            return "组内公共频道跟着 group 走。要离开它，用 leave。"
        for name in names:
            agent = self._agent_by_name(name)
            if agent is None:
                return f"没有这个 agent: {name}"
            self.client.remove_agent(str(channel["id"]), str(agent["id"]))
            self._release_channel(name, channel)
        members = self.client.agent_members(str(channel["id"]))
        shown = ", ".join(agent.get("name", "") for agent in members) if members else "(无)"
        return f"#{channel.get('name')} 可见: {shown}"

    def _who(self) -> str:
        channel = self._require_current()
        members = self.client.agent_members(str(channel["id"]))
        if not members:
            return f"#{channel.get('name')} 还没有 agent"
        shown = []
        for agent in members:
            name = str(agent.get("name"))
            role = self.registry.role_of(name) or "未设置"
            intro = self.registry.intro_of(name) or "（空）"
            groups = " ".join(self.registry.groups_of(name)) or DEFAULT_GROUP
            shown.append(f"{name}(角色:{role} 自我介绍:{intro} group:{groups})")
        return f"#{channel.get('name')} 可见: {', '.join(shown)}"

    def _groups(self) -> str:
        lines = []
        for name in self.registry.group_names():
            members = " ".join(self.registry.members_of(name)) or "（无）"
            home = self.registry.group_channel(name)
            channel = f"  频道 #{home['name']}" if home else ""
            if name == ACTIVE_GROUP:
                title = "全局活跃"
            elif name == DEFAULT_GROUP:
                title = "未活跃"
            else:
                title = "工作组"
            lines.append(f"{name}  {title}  {members}{channel}")
        return "\n".join(lines)

    def _group(self, name: str) -> str:
        if not name or " " in name:
            return "用法: group <名字>"
        if name in {DEFAULT_GROUP, ACTIVE_GROUP, PUBLIC_CHANNEL}:
            return f"{name} 不能作为工作 group"
        self._ensure_public_channel()
        self.reload()
        existing = self._find_channel(name)
        if existing is not None and self.registry.channel_kind(str(existing.get("id"))) not in {"", "group"}:
            return f"#{name} 已经是别的频道，不能当作组内公共频道。"
        if name in self.registry.group_names() and self.registry.group_channel(name):
            return f"已有 group {name}。组内公共频道是 #{name}。"
        if name not in self.registry.group_names():
            self.registry.create_group(name)
        channel = self._open_named_channel(name)
        channel_id = str(channel.get("id"))
        self.registry.attach_group_channel(name, channel_id, name)
        self.env.ensure_channels([(channel_id, name)], force=True)
        return f"已创建 group {name}。组内公共频道是 #{name}，里面的环境资源归这个 group 共用。"

    def _role(self, rest: str) -> str:
        name, _, role = rest.partition(" ")
        role = role.strip()
        if not name or not role:
            return "用法: role <agent> <角色>"
        self.registry.set_role(name, role)
        return f"{name} 的角色是 {role}。"

    def _intro(self, rest: str) -> str:
        name, _, intro = rest.partition(" ")
        name = name.strip()
        if not name:
            return "用法: intro <agent> <文本>"
        if self._agent_by_name(name) is None:
            return f"没有这个 agent: {name}"
        self.registry.set_intro(name, intro)
        shown = self.registry.intro_of(name) or "（空）"
        return f"{name} 的自我介绍是 {shown}。"

    def _join_group(self, rest: str) -> str:
        name, _, group = rest.partition(" ")
        group = group.strip()
        if not name or not group:
            return "用法: join <agent> <group>"
        if self._agent_by_name(name) is None:
            return f"没有这个 agent: {name}"
        self.registry.join_group(name, group)
        self.env.ensure_agent(name)
        self._ensure_public_channel()
        home = self.registry.group_channel(group)
        if home is None:
            raise RegistryError(f"group {group} 还没有组内公共频道")
        self._enroll(name, self._channel_by_id(home["id"]))
        stayed = " ".join(self.registry.groups_of(name))
        return f"{name} 加入 group {group}，并进入 #public 和 #{home['name']}。现在的 group: {stayed}。"

    def _leave_group(self, rest: str) -> str:
        name, _, group = rest.partition(" ")
        group = group.strip()
        if not name or not group:
            return "用法: leave <agent> <group>"
        self.reload()
        if self._agent_by_name(name) is None:
            return f"没有这个 agent: {name}"
        _removed, new_groups = self.registry.leave_group(name, group)
        roster = self.channels + self.archived_channels
        memberships = {}
        channel_groups = {}
        for channel in roster:
            channel_id = str(channel["id"])
            members = self.client.agent_members(channel_id)
            memberships[channel_id] = [str(item.get("name")) for item in members if item.get("name")]
            channel_groups[channel_id] = set(self.registry.groups_of_channel(channel_id))
        public = self.registry.public_channel()
        still_active = bool(set(new_groups) - {DEFAULT_GROUP})
        pinned = {public["id"]} if public and still_active else set()
        leaving = channels_to_leave(name, new_groups, memberships, channel_groups, pinned)
        notes: list[str] = []
        dropped_names = []
        for channel_id in leaving:
            channel = next(item for item in roster if str(item.get("id")) == channel_id)
            agent = self._agent_by_name(name)
            if agent is not None:
                self.client.remove_agent(channel_id, str(agent["id"]))
            self._release_channel(name, channel)
            dropped_names.append(str(channel.get("name")))
        stayed = " ".join(sorted(new_groups))
        dropped = " ".join(dropped_names)
        suffix = "".join(f" {item}" for item in notes)
        return f"{name} 现在的 group: {stayed}。离开的频道: {dropped or '（无）'}。{suffix}".rstrip()

    def _ensure_public_channel(self) -> dict:
        self.reload()
        saved = self.registry.public_channel()
        if saved is not None and self._find_channel(saved["name"]) is not None:
            channel = self._channel_by_id(saved["id"])
        else:
            channel = self._open_named_channel(PUBLIC_CHANNEL)
            self.registry.note_public_channel(str(channel.get("id")), PUBLIC_CHANNEL)
        channel_id = str(channel.get("id"))
        self.env.ensure_channels([(channel_id, PUBLIC_CHANNEL)], force=True)
        for agent in self.agents:
            agent_name = agent.get("name")
            if isinstance(agent_name, str) and self.registry.is_active(agent_name):
                self._enroll(agent_name, channel)
        return channel

    def _open_named_channel(self, name: str) -> dict:
        self.reload()
        found = self._find_channel(name)
        if found is not None:
            return found
        self.client.create_channel(name)
        self.reload()
        found = self._find_channel(name)
        if found is None:
            raise RaftError(f"频道 #{name} 没有建出来")
        return found

    def _channel_by_id(self, channel_id: str) -> dict:
        self.reload()
        for channel in self.channels + self.archived_channels:
            if str(channel.get("id")) == channel_id:
                return channel
        raise RaftError("没有这个频道")

    def _enroll(self, agent_name: str, channel: dict) -> None:
        agent = self._agent_by_name(agent_name)
        if agent is None:
            return
        channel_id = str(channel.get("id"))
        members = {item.get("id") for item in self.client.agent_members(channel_id)}
        if agent.get("id") not in members:
            self.client.add_agent(channel_id, str(agent["id"]))
            self._seen_seq[(str(agent["id"]), channel_id)] = self._latest_seq(channel_id)
        self.env.ensure_agent(agent_name)
        self.env.grant_channel(agent_name, channel_id, str(channel.get("name")))

    def _shared_channels(self, agent_name: str) -> list[tuple[str, str]]:
        found = []
        if not self.registry.is_active(agent_name):
            return found
        public = self.registry.public_channel()
        if public is not None:
            found.append((public["id"], public["name"]))
        for group in self.registry.groups_of(agent_name):
            if group == DEFAULT_GROUP:
                continue
            home = self.registry.group_channel(group)
            if home is not None:
                found.append((home["id"], home["name"]))
        return found

    def _bind_channel(self, agent_name: str, channel: dict) -> None:
        self.env.ensure_agent(agent_name)
        self.env.grant_channel(agent_name, str(channel["id"]), str(channel.get("name")))
        for channel_id, channel_name in self._shared_channels(agent_name):
            self.env.ensure_channels([(channel_id, channel_name)], force=True)
            self.env.grant_channel(agent_name, channel_id, channel_name)

    def _release_channel(self, agent_name: str, channel: dict) -> None:
        channel_id = str(channel["id"])
        try:
            self.env.revoke_channel(agent_name, channel_id)
        except EnvError:
            pass
        self.registry.mark_session_left(agent_name, channel_id)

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
        try:
            self.env.ensure_channels(self._env_pairs(), force=False)
        except EnvError as exc:
            self._note_once(str(exc))
            return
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
        except (RaftError, EnvError) as exc:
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
        if not self.env.channel_ready(channel_id):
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
        self.env.ensure_channels(self._env_pairs(), force=True)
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
            channel_name = str(channel.get("name"))
            env_text = self._context_header(name, channel_name)
            session_id = self._session_ids.get(f"{channel_id}:{agent_id}")
            if automatic:
                fresh_rows = unseen
            else:
                fresh_rows = [row for row in chat if int(row.get("seq") or 0) > seen] or chat[-1:]
            if session_id:
                fresh = self.policy.render(_rows_to_messages(fresh_rows, channel_name))
                arrived = [
                    line for line in self._live_feed.pop(agent_id, [])
                    if line and line not in fresh
                ]
                if arrived:
                    fresh = "\n".join(arrived) + ("\n\n" + fresh if fresh else "")
                prompt = _resume_task(name, fresh, env_text, automatic)
            else:
                self._live_feed.pop(agent_id, None)
                prompt = _auto_task(name, history, env_text) if automatic else f"{env_text}\n\n频道消息：\n{history}"
        try:
            self.env.ensure_channels([(channel_id, channel_name)], force=not automatic)
        except EnvError as exc:
            if automatic:
                return None
            return f"#{channel_name} {name}: {exc}"
        if not self.env.channel_ready(channel_id):
            if automatic:
                return None
            return f"#{channel_name} 的环境还没有准备好。执行 env 重试。"
        self._bind_channel(name, channel)
        run = self.env.agent_run(
            channel_id,
            channel_name,
            name,
            [channel_name for _channel_id, channel_name in self._shared_channels(name)],
        )
        key_file = self.env.write_key(self.api_keys[agent_id])
        stop_watch = threading.Event()
        watcher = threading.Thread(
            target=self._watch_current_task,
            args=(agent, channel_id, consumed, stop_watch),
            name=f"steer-{name}",
            daemon=True,
        )
        watcher.start()
        try:
            try:
                result = self._turn_session(
                    agent_id, prompt, run, key_file, session_id, channel_id,
                )
            except HarnessStopped:
                self.stop_runs.set()
                return None
            except HarnessError as exc:
                self._remember_session(channel_id, agent_id, getattr(exc, "session_id", None))
                with self.lock:
                    if automatic and consumed > self._seen_seq.get(mark, 0):
                        self._seen_seq[mark] = consumed
                return f"#{channel.get('name')} {name}: {exc}"
            body = _explicit_send(result.text) if automatic else result.text.strip()
            if body:
                body = _with_steps(body, tuple(getattr(result, "steps", ()) or ()))
            seen_up_to = max((int(row.get("seq") or 0) for row in rows), default=0)
            self._remember_session(channel_id, agent_id, result.session_id)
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
        finally:
            stop_watch.set()
            watcher.join(timeout=2)
            key_file.unlink(missing_ok=True)

    def _watch_current_task(self, agent: dict, channel_id: str, seen_seq: int, stop: threading.Event) -> None:
        agent_id = str(agent.get("id"))
        seen: set[str] = set()
        while not stop.wait(POLL_SECONDS):
            try:
                rows = self.client.messages(channel_id)
            except RaftError:
                return
            for row in rows:
                if int(row.get("seq") or 0) <= seen_seq or not _enters_current_task(row, agent):
                    continue
                key = str(row.get("id") or row.get("seq"))
                if key in seen:
                    continue
                seen.add(key)
                self._live_feed.setdefault(agent_id, []).append(_text(row))

    def _turn_session(
        self,
        agent_id: str,
        prompt: str,
        run: object,
        key_file: Path,
        session_id: str | None,
        channel_id: str,
    ):
        try:
            return self.harness.turn(
                agent_id, prompt, run.cwd, run=run, key_file=key_file, session_id=session_id,
            )
        except HarnessError as exc:
            self._remember_session(channel_id, agent_id, getattr(exc, "session_id", None))
            if session_id and _session_rejected(str(exc)):
                self._forget_session(channel_id, agent_id)
                return self.harness.turn(
                    agent_id, prompt, run.cwd, run=run, key_file=key_file, session_id=None,
                )
            raise

    def _remember_session(self, channel_id: str, agent_id: str, session_id: str | None) -> None:
        if not session_id:
            return
        self._session_ids[f"{channel_id}:{agent_id}"] = session_id
        _save_session_ids(self._session_path, self._session_ids)
        agent_name = next(
            (str(item.get("name")) for item in self.agents if str(item.get("id")) == agent_id),
            "",
        )
        channel_name = next(
            (str(item.get("name")) for item in self.channels + self.archived_channels if str(item.get("id")) == channel_id),
            channel_id,
        )
        if agent_name:
            self.registry.note_session(agent_name, channel_id, channel_name, session_id, "active")

    def _forget_session(self, channel_id: str, agent_id: str) -> None:
        if self._session_ids.pop(f"{channel_id}:{agent_id}", None) is None:
            return
        _save_session_ids(self._session_path, self._session_ids)

    def _raft_key(self, agent: dict) -> str:
        agent_id = str(agent["id"])
        key = self.raft_keys.get(agent_id)
        if key is None:
            key = self.client.mint_agent_key(agent_id)
            self.raft_keys[agent_id] = key
        return key

    def _env_pairs(self) -> list[tuple[str, str]]:
        pairs = []
        for channel in self.channels + self.archived_channels:
            channel_id = channel.get("id")
            name = channel.get("name")
            if isinstance(channel_id, str) and isinstance(name, str):
                pairs.append((channel_id, name))
        return pairs

    def _note_once(self, text: str) -> None:
        if text in self._noted:
            return
        self._noted.add(text)
        self._note(text)

    def _context_header(self, agent_name: str, channel_name: str) -> str:
        extras = []
        public = self.registry.public_channel()
        if public is not None and self.registry.is_active(agent_name):
            extras.append(("全局公共频道", public["name"]))
        for group in self.registry.groups_of(agent_name):
            home = self.registry.group_channel(group)
            if home is not None:
                extras.append((f"group {group} 的组内公共频道", home["name"]))
        lines = [
            self.registry.roster(),
            self.env.prompt_dirs(channel_name, extras),
            "你自己的经历（只有你能读；别的 agent 要了解时，在频道里问你）：",
        ]
        sessions = self.registry.own_sessions(agent_name)
        if not sessions:
            lines.append("- （还没有）")
        for item in sessions:
            status = "已离开" if item.get("status") == "left" else "进行中"
            path = self.env.data_root / "dsh-homes" / agent_name / str(item.get("channel"))
            lines.append(f"- #{item.get('channel')} {status} {path}")
        return "\n".join(lines)

    def _current_directory(self) -> tuple[Path, str]:
        channel = self._require_current()
        channel_id = str(channel.get("id"))
        channel_name = str(channel.get("name"))
        self.env.ensure_channels([(channel_id, channel_name)], force=True)
        return self.env.paths(channel_name).channel_dir, f"#{channel_name}"

    def _doc(self, rest: str) -> str:
        name = rest.strip()
        if not name:
            return "用法: doc <名字>。文档放在当前频道。"
        directory, where = self._current_directory()
        path = self.env.place_document(directory, name)
        return f"已放入 {where}: {path}"

    def _resource(self, rest: str) -> str:
        parts = rest.split()
        if len(parts) < 2 or not parts[-1].isdigit():
            return "用法: resource <名字> <数量>。资源放在当前频道。"
        capacity = int(parts[-1])
        name = " ".join(parts[:-1])
        directory, where = self._current_directory()
        self.env.place_resource(directory, name, capacity)
        return f"已放入 {where}: {name} 剩余 {capacity}/{capacity}"

    def _env(self) -> str:
        self.reload()
        self._ensure_public_channel()
        entries: list[tuple[str, str]] = []
        pairs: list[tuple[str, str]] = []
        public = self.registry.public_channel()
        if public is not None:
            entries.append(("全局公共", public["name"]))
            pairs.append((public["id"], public["name"]))
        for group in self.registry.group_names():
            home = self.registry.group_channel(group)
            if home is None:
                continue
            entries.append((f"group {group}", home["name"]))
            pairs.append((home["id"], home["name"]))
        if self.current is not None:
            channel = self._require_current()
            channel_id = str(channel.get("id"))
            channel_name = str(channel.get("name"))
            entries.append((f"当前 #{channel_name}", channel_name))
            pairs.append((channel_id, channel_name))
        if pairs:
            self.env.ensure_channels(pairs, force=True)
        return self.env.describe_channels(entries)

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


def _resume_task(agent_name: str, fresh: str, env_text: str, automatic: bool) -> str:
    rules = ""
    if automatic:
        rules = (
            "只有在有人 @你、消息明确是在对你说、你确实欠一条需要交接的回复、或者你对别人的计划、判断、结论有具体意见或疑惑时才发言。"
            "不发言时，最后只输出：\n```raft-send\nNO_REPLY\n```\n"
            "要发言时，最后只输出：\n```raft-send\n要发送的正文\n```\n"
        )
    return (
        f"你是频道里的 agent {agent_name}。继续你在这个频道里的同一段经历。\n"
        f"{rules}"
        "下面只是这次新出现的消息。\n\n"
        f"{env_text}\n\n"
        f"新消息：\n{fresh}"
    )


def _session_rejected(message: str) -> bool:
    text = message.lower()
    return "does not exist" in text or "was recorded in" in text or "cannot be adopted" in text


def _load_session_ids(path: Path) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {key: value for key, value in data.items() if isinstance(key, str) and isinstance(value, str)}


def _save_session_ids(path: Path, sessions: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(sessions, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def _mentions(text: str, name: str) -> bool:
    return f"@{name}" in text


def _enters_current_task(row: dict, agent: dict) -> bool:
    """Human messages and explicit @mentions can enter the current task."""
    if _is_system(row) or _from_agent(row, agent) or not _text(row):
        return False
    if row.get("senderType") == "agent":
        return _mentions(_text(row), str(agent.get("name")))
    return True


def _auto_task(agent_name: str, history: str, env_text: str) -> str:
    return (
        f"你是频道里的 agent {agent_name}。下面是这个频道最近的消息。\n"
        "只有在有人 @你、消息明确是在对你说、你确实欠一条需要交接的回复、或者你对别人的计划、判断、结论有具体意见或疑惑时才发言。"
        "别人之间的交谈、系统通知，以及没有新内容的附和，都不要发消息。\n"
        "这一轮的文件权限写在下面的环境目录里。同一频道的 agent 共用频道内目录；所有频道共用公共目录。只读目录不能改。\n"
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
        f"{env_text}\n\n"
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
        admin_note = session.prepare_admin()
        if admin_note:
            writer.write(admin_note + "\n")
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
