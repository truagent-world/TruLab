"""Registry of agents, groups, roles, channel ownership, and private sessions.

Channel transcripts stay on Raft. This file records who belongs where,
which groups a channel belongs to, and which of an agent's own sessions
still exist.
"""

from __future__ import annotations

import json
from pathlib import Path


DEFAULT_GROUP = "default"
ACTIVE_GROUP = "active"
PUBLIC_CHANNEL = "public"


class RegistryError(RuntimeError):
    pass


class Registry:
    def __init__(self, path: Path) -> None:
        self.path = path
        loaded = _load(path)
        self.data, migrated = _normalize(loaded)
        if migrated or DEFAULT_GROUP not in self.data["groups"]:
            self.data["groups"].setdefault(DEFAULT_GROUP, {})
            self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)

    def group_names(self) -> list[str]:
        return sorted(self.data["groups"])

    def create_group(self, name: str) -> None:
        checked = _label(name, "group")
        if checked in {DEFAULT_GROUP, ACTIVE_GROUP, PUBLIC_CHANNEL}:
            raise RegistryError(f"{checked} 不能作为工作 group")
        if checked in self.data["groups"]:
            raise RegistryError(f"已有 group {checked}")
        self.data["groups"][checked] = {}
        self.save()

    def groups_of(self, agent: str) -> list[str]:
        record = self.data["agents"].get(agent)
        if not isinstance(record, dict):
            return []
        groups = record.get("groups")
        if not isinstance(groups, list):
            return []
        return [item for item in groups if isinstance(item, str)]

    def role_of(self, agent: str) -> str:
        record = self.data["agents"].get(agent)
        if not isinstance(record, dict):
            return ""
        role = record.get("role")
        return role if isinstance(role, str) else ""

    def ensure_agent(self, name: str, role: str, groups: list[str]) -> None:
        checked = _label(name, "agent")
        record = self.data["agents"].setdefault(checked, {})
        record["role"] = role.strip()
        record.setdefault("intro", "")
        record["groups"] = self._assign(self._real_groups(groups))
        record.setdefault("sessions", {})
        self.save()

    def set_role(self, name: str, role: str) -> None:
        record = self._require_agent(name)
        record["role"] = role.strip()
        self.save()

    def intro_of(self, agent: str) -> str:
        record = self.data["agents"].get(agent)
        if not isinstance(record, dict):
            return ""
        intro = record.get("intro")
        return intro.strip() if isinstance(intro, str) else ""

    def set_intro(self, name: str, intro: str) -> None:
        record = self._require_agent(name)
        record["intro"] = intro.strip()
        self.save()

    def join_group(self, name: str, group: str) -> set[str]:
        record = self._require_agent(name)
        checked = _label(group, "group")
        if checked in {DEFAULT_GROUP, ACTIVE_GROUP}:
            raise RegistryError(f"{checked} 不能手动加入")
        if checked not in self.data["groups"]:
            raise RegistryError(f"没有这个 group: {checked}")
        current = self.groups_of(name)
        removed = {DEFAULT_GROUP} if DEFAULT_GROUP in current else set()
        work = self.work_groups_of(name)
        if checked not in work:
            work.append(checked)
        record["groups"] = self._assign(work)
        self.save()
        return removed

    def leave_group(self, name: str, group: str) -> tuple[set[str], set[str]]:
        record = self._require_agent(name)
        checked = _label(group, "group")
        if checked in {DEFAULT_GROUP, ACTIVE_GROUP}:
            raise RegistryError(f"{checked} 不能手动退出")
        work = self.work_groups_of(name)
        if checked not in work:
            raise RegistryError(f"{name} 不在 group {checked} 里")
        work.remove(checked)
        updated = set(self._assign(work))
        record["groups"] = self._assign(work)
        self.save()
        return {checked}, set(updated)

    def members_of(self, group: str) -> list[str]:
        return sorted(
            name for name in self.data["agents"]
            if group in self.groups_of(name)
        )

    def note_channel(self, channel_id: str, channel_name: str, groups: list[str]) -> None:
        owners = self.check_channel_groups(groups)
        current = self.data["channels"].get(channel_id)
        if isinstance(current, dict) and current.get("kind") in {"public", "group"}:
            raise RegistryError(f"#{channel_name} 不是工作频道，不能改归属")
        if isinstance(current, dict) and current.get("groups"):
            return
        self.data["channels"][channel_id] = {
            "name": channel_name,
            "groups": owners,
            "kind": "scenario",
        }
        self.save()

    def note_public_channel(self, channel_id: str, channel_name: str) -> None:
        self.data["public_channel"] = {"id": channel_id, "name": channel_name}
        home = self.data["groups"].setdefault(ACTIVE_GROUP, {})
        if not isinstance(home, dict):
            home = {}
            self.data["groups"][ACTIVE_GROUP] = home
        home["channel_id"] = channel_id
        home["channel"] = channel_name
        self.data["channels"][channel_id] = {
            "name": channel_name,
            "groups": [ACTIVE_GROUP],
            "kind": "public",
        }
        self.save()

    def public_channel(self) -> dict | None:
        item = self.data.get("public_channel")
        if isinstance(item, dict) and isinstance(item.get("id"), str) and isinstance(item.get("name"), str):
            return {"id": item["id"], "name": item["name"]}
        return None

    def attach_group_channel(self, group: str, channel_id: str, channel_name: str) -> None:
        if group not in self.data["groups"] or group == DEFAULT_GROUP:
            raise RegistryError(f"没有这个 group: {group}")
        record = self.data["groups"][group]
        if not isinstance(record, dict):
            record = {}
            self.data["groups"][group] = record
        record["channel_id"] = channel_id
        record["channel"] = channel_name
        self.data["channels"][channel_id] = {
            "name": channel_name,
            "groups": [group],
            "kind": "group",
        }
        self.save()

    def group_channel(self, group: str) -> dict | None:
        record = self.data["groups"].get(group)
        if not isinstance(record, dict):
            return None
        channel_id = record.get("channel_id")
        channel_name = record.get("channel")
        if isinstance(channel_id, str) and isinstance(channel_name, str):
            return {"id": channel_id, "name": channel_name}
        return None

    def channel_kind(self, channel_id: str) -> str:
        record = self.data["channels"].get(channel_id)
        if not isinstance(record, dict):
            return ""
        kind = record.get("kind")
        if kind in {"public", "group", "scenario"}:
            return str(kind)
        if record.get("groups"):
            return "scenario"
        return ""

    def groups_of_channel(self, channel_id: str) -> list[str]:
        record = self.data["channels"].get(channel_id)
        if not isinstance(record, dict) or not isinstance(record.get("groups"), list):
            return []
        return [item for item in record["groups"] if isinstance(item, str) and item != DEFAULT_GROUP]

    def check_channel_groups(self, groups: list[str]) -> list[str]:
        if not groups:
            raise RegistryError("频道至少要属于一个 group")
        chosen = []
        for group in groups:
            checked = _label(group, "group")
            if checked == DEFAULT_GROUP:
                raise RegistryError("default 不能关联频道")
            if checked == ACTIVE_GROUP:
                raise RegistryError("active 目前只有公共频道 #public，不能把工作频道挂到 active 上")
            if checked not in self.data["groups"]:
                raise RegistryError(f"没有这个 group: {checked}")
            if checked not in chosen:
                chosen.append(checked)
        return chosen

    def work_groups_of(self, agent: str) -> list[str]:
        skipped = {DEFAULT_GROUP, ACTIVE_GROUP}
        return [group for group in self.groups_of(agent) if group not in skipped]

    def is_active(self, agent: str) -> bool:
        return ACTIVE_GROUP in self.groups_of(agent)

    def can_enter(self, agent: str, channel_id: str) -> bool:
        if not self.is_active(agent):
            return False
        if self.channel_kind(channel_id) == "public":
            return True
        return bool(self._qualifying(agent) & set(self.groups_of_channel(channel_id)))

    def note_session(
        self,
        agent: str,
        channel_id: str,
        channel_name: str,
        session_id: str,
        status: str,
    ) -> None:
        record = self.data["agents"].setdefault(
            agent, {"role": "", "intro": "", "groups": [DEFAULT_GROUP], "sessions": {}}
        )
        record.setdefault("intro", "")
        record.setdefault("groups", [DEFAULT_GROUP])
        sessions = record.setdefault("sessions", {})
        sessions[channel_id] = {
            "channel": channel_name,
            "session_id": session_id,
            "status": status,
        }
        self.save()

    def mark_session_left(self, agent: str, channel_id: str) -> None:
        record = self.data["agents"].get(agent)
        if not isinstance(record, dict):
            return
        sessions = record.get("sessions")
        if not isinstance(sessions, dict) or channel_id not in sessions:
            return
        item = sessions[channel_id]
        if isinstance(item, dict):
            item["status"] = "left"
            self.save()

    def own_sessions(self, agent: str) -> list[dict]:
        record = self.data["agents"].get(agent)
        if not isinstance(record, dict) or not isinstance(record.get("sessions"), dict):
            return []
        found = []
        for channel_id, item in record["sessions"].items():
            if isinstance(item, dict):
                found.append({"channel_id": channel_id, **item})
        return found

    def roster(self) -> str:
        lines = ["名册："]
        names = sorted(self.data["agents"])
        if not names:
            lines.append("- （还没有 agent）")
            return "\n".join(lines)
        for name in names:
            role = self.role_of(name) or "未设置"
            intro = self.intro_of(name) or "（空）"
            groups = " ".join(self.groups_of(name)) or DEFAULT_GROUP
            lines.append(f"- {name} 角色:{role} 自我介绍:{intro} group:{groups}")
        return "\n".join(lines)

    def _qualifying(self, agent: str) -> set[str]:
        return set(self.groups_of(agent)) - {DEFAULT_GROUP}

    def _assign(self, work: list[str]) -> list[str]:
        if not work:
            return [DEFAULT_GROUP]
        return [ACTIVE_GROUP, *work]

    def _real_groups(self, groups: list[str]) -> list[str]:
        chosen = []
        for group in groups:
            checked = _label(group, "group")
            if checked in {DEFAULT_GROUP, ACTIVE_GROUP}:
                continue
            if checked not in self.data["groups"]:
                raise RegistryError(f"没有这个 group: {checked}")
            if checked not in chosen:
                chosen.append(checked)
        return chosen

    def _require_agent(self, name: str) -> dict:
        record = self.data["agents"].get(name)
        if not isinstance(record, dict):
            raise RegistryError(f"没有这个 agent 的登记: {name}")
        return record


def channels_to_leave(
    agent: str,
    new_groups: set[str],
    channels: dict[str, list[str]],
    channel_groups: dict[str, set[str]],
    pinned: set[str] | None = None,
) -> list[str]:
    """Channels this agent must leave because it no longer shares an owning group.

    default never qualifies. A channel that belongs to several groups still
    keeps the agent when the agent remains in any one of those groups.
    Pinned channels, such as the global public channel, stay.
    """
    qualifying = set(new_groups) - {DEFAULT_GROUP}
    held = pinned or set()
    leaving = []
    for channel_id, members in channels.items():
        if channel_id in held or agent not in members:
            continue
        owners = set(channel_groups.get(channel_id, set())) - {DEFAULT_GROUP}
        if qualifying & owners:
            continue
        leaving.append(channel_id)
    return leaving


def _label(name: str, kind: str) -> str:
    if not name or "/" in name or "\0" in name or name in {".", ".."} or any(character.isspace() for character in name):
        raise RegistryError(f"{kind} 名字不能包含空格或斜杠")
    return name


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _normalize(data: dict) -> tuple[dict, bool]:
    migrated = False
    if "groups" not in data and isinstance(data.get("blocks"), dict):
        data["groups"] = data.pop("blocks")
        migrated = True
    data.setdefault("groups", {})
    data.setdefault("agents", {})
    data.setdefault("channels", {})
    if DEFAULT_GROUP not in data["groups"]:
        data["groups"][DEFAULT_GROUP] = {}
        migrated = True
    if ACTIVE_GROUP not in data["groups"]:
        data["groups"][ACTIVE_GROUP] = {}
        migrated = True
    for record in data["agents"].values():
        if not isinstance(record, dict):
            continue
        if "groups" not in record and isinstance(record.get("blocks"), list):
            record["groups"] = record.pop("blocks")
            migrated = True
    return data, migrated
