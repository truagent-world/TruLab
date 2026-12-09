from __future__ import annotations

import hashlib

from maslab.protocol.models import Message


CHANNEL_CONTEXT_BYTES = 100_000


class ContextPolicy:
    """Choose the slice of the shared log that one harness call can see."""

    def __init__(self, max_bytes: int = CHANNEL_CONTEXT_BYTES) -> None:
        if max_bytes < 1:
            raise ValueError("max_bytes must be positive")
        self.max_bytes = max_bytes

    def pending_batch(self, messages: list[Message]) -> list[Message]:
        """Consume the earliest unread prefix, not the latest history window."""
        selected = []
        size = 0
        for message in messages:
            additional = _nbytes(_format_message(message)) + (2 if selected else 0)
            if not selected and additional > self.max_bytes:
                raise ValueError(f"消息 {message.id} 超过上下文预算 {self.max_bytes} 字节；本轮未消费，请缩短消息")
            if selected and size + additional > self.max_bytes:
                break
            selected.append(message)
            size += additional
        return selected

    def render(self, messages: tuple[Message, ...] | list[Message]) -> str:
        return self.render_with_manifest(messages)[0]

    def render_with_manifest(self, messages):
        """Return the exact rendered slice and message-level inclusion metadata."""
        selected = list(messages)
        blocks = [_format_message(message) for message in selected]
        while len(blocks) > 1 and _nbytes("\n\n".join(blocks)) > self.max_bytes:
            blocks.pop(0)
            selected.pop(0)
        text = "\n\n".join(blocks)
        trimmed = _nbytes(text) > self.max_bytes
        if trimmed:
            text = _trim(text, self.max_bytes)
        return text, {"candidate_count": len(messages), "included": [
            {"message_id": m.id, "seq": m.seq, "partial": trimmed,
             "content_sha256": hashlib.sha256(m.body.encode("utf-8")).hexdigest(),
             "revision_semantics": "observed_body_digest",
             "submitted_fragment_sha256": hashlib.sha256((text if trimmed else _format_message(m)).encode("utf-8")).hexdigest()}
            for m in selected], "dropped_message_ids": [m.id for m in messages[:len(messages)-len(selected)]],
            "max_bytes": self.max_bytes, "rendered_bytes": _nbytes(text)}


def _format_message(message: Message) -> str:
    return f"[#{message.channel} seq={message.seq} {message.sender}]\n{message.body}"


def _nbytes(text: str) -> int:
    return len(text.encode("utf-8"))


def _trim(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def collaboration_context(channel, channel_id, collaborators, world_access=()):
    """Format one flat channel plus the caller's WorldGateway resource summary.

    Task channels and collaboration channels share this text. Membership does
    not grant world writes, and the text never lists filesystem directories.
    """
    if not isinstance(channel, dict) or not isinstance(channel.get("name"), str) or not channel["name"]:
        raise ValueError("channel 必须包含名称")
    if not isinstance(channel_id, str) or not channel_id:
        raise ValueError("channel_id 必须是非空字符串")
    task_id = channel.get("task_id")
    if task_id is not None and not isinstance(task_id, str):
        raise ValueError("task_id 必须是字符串或 null")
    kind = "任务频道" if task_id else "协作频道"
    lines = [f"当前频道：{channel['name']} ({channel_id})；类型：{kind}"]
    if task_id:
        lines.append(f"绑定任务：{task_id}")
    lines.append("可协作成员：")
    if not collaborators:
        lines.append("- （无）")
    else:
        for agent in collaborators:
            if not isinstance(agent, dict) or not isinstance(agent.get("name"), str):
                raise ValueError("collaborators 必须是带 name 的对象列表")
            role = agent.get("role") or ""
            handle = agent.get("raft_name") or agent["name"]
            lines.append(f"- {agent['name']}：{role}；@{handle}")
    lines.append("WorldGateway 资源（按个人身份鉴权，频道成员身份不授予世界写权限）：")
    if isinstance(world_access, str) or not isinstance(world_access, (list, tuple)):
        raise ValueError("world_access 必须是资源摘要列表")
    if not world_access:
        lines.append("- （无额外资源摘要）")
    else:
        for item in world_access:
            lines.append(f"- {item}")
    return "\n".join(lines) + "\n"
