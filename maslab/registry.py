"""Registry of agents, blocks, roles, and private session index.

Channel transcripts stay on Raft. This file is the formal record of who
belongs where, and which of an agent's own sessions still exist.
"""

from __future__ import annotations

import json
from pathlib import Path


DEFAULT_BLOCK = "default"


class RegistryError(RuntimeError):
    pass


class Registry:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.data = _load(path)
        self.data.setdefault("blocks", {})
        self.data.setdefault("agents", {})
        if DEFAULT_BLOCK not in self.data["blocks"]:
            self.data["blocks"][DEFAULT_BLOCK] = {}
            self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)

    def block_names(self) -> list[str]:
        return sorted(self.data["blocks"])

    def create_block(self, name: str) -> None:
        checked = _label(name, "block")
        if checked in self.data["blocks"]:
            raise RegistryError(f"已有 block {checked}")
        self.data["blocks"][checked] = {}
        self.save()

    def blocks_of(self, agent: str) -> list[str]:
        record = self.data["agents"].get(agent)
        if not isinstance(record, dict):
            return []
        blocks = record.get("blocks")
        if not isinstance(blocks, list):
            return []
        return [item for item in blocks if isinstance(item, str)]

    def role_of(self, agent: str) -> str:
        record = self.data["agents"].get(agent)
        if not isinstance(record, dict):
            return ""
        role = record.get("role")
        return role if isinstance(role, str) else ""

    def ensure_agent(self, name: str, role: str, blocks: list[str]) -> None:
        checked = _label(name, "agent")
        chosen = [_label(block, "block") for block in blocks] or [DEFAULT_BLOCK]
        for block in chosen:
            self.data["blocks"].setdefault(block, {})
        record = self.data["agents"].setdefault(checked, {})
        record["role"] = role.strip()
        record["blocks"] = chosen
        record.setdefault("sessions", {})
        self.save()

    def set_role(self, name: str, role: str) -> None:
        record = self._require_agent(name)
        record["role"] = role.strip()
        self.save()

    def join_block(self, name: str, block: str) -> None:
        record = self._require_agent(name)
        checked = _label(block, "block")
        self.data["blocks"].setdefault(checked, {})
        blocks = self.blocks_of(name)
        if checked not in blocks:
            blocks.append(checked)
        record["blocks"] = blocks
        self.save()

    def leave_block(self, name: str, block: str) -> tuple[set[str], set[str]]:
        record = self._require_agent(name)
        checked = _label(block, "block")
        current = set(self.blocks_of(name))
        if checked not in current:
            raise RegistryError(f"{name} 不在 block {checked} 里")
        updated = current - {checked}
        if not updated:
            updated = {DEFAULT_BLOCK}
            self.data["blocks"].setdefault(DEFAULT_BLOCK, {})
        record["blocks"] = sorted(updated)
        self.save()
        return {checked}, set(updated)

    def members_of(self, block: str) -> list[str]:
        return sorted(
            name for name in self.data["agents"]
            if block in self.blocks_of(name)
        )

    def note_session(
        self,
        agent: str,
        channel_id: str,
        channel_name: str,
        session_id: str,
        status: str,
    ) -> None:
        record = self.data["agents"].setdefault(agent, {"role": "", "blocks": [DEFAULT_BLOCK], "sessions": {}})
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
            blocks = " ".join(self.blocks_of(name)) or DEFAULT_BLOCK
            lines.append(f"- {name} 角色:{role} block:{blocks}")
        return "\n".join(lines)

    def blocks_by_agent(self) -> dict[str, set[str]]:
        return {name: set(self.blocks_of(name)) for name in self.data["agents"]}

    def _require_agent(self, name: str) -> dict:
        record = self.data["agents"].get(name)
        if not isinstance(record, dict):
            raise RegistryError(f"没有这个 agent 的登记: {name}")
        return record


def channels_to_leave(
    agent: str,
    removed: set[str],
    new_blocks: set[str],
    channels: dict[str, list[str]],
    blocks_of: dict[str, set[str]],
) -> list[str]:
    """Channels this agent leaves when `removed` stops being one of its blocks.

    A channel involves the old block when the agent is in it. The agent stays
    only when some other member belongs to one of the agent's remaining blocks.
    """
    if not removed:
        return []
    leaving = []
    for channel_id, members in channels.items():
        if agent not in members:
            continue
        other_blocks: set[str] = set()
        for name in members:
            if name == agent:
                continue
            other_blocks |= blocks_of.get(name, set())
        if other_blocks & new_blocks:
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
        return {"blocks": {}, "agents": {}}
    if not isinstance(data, dict):
        return {"blocks": {}, "agents": {}}
    return data
