from __future__ import annotations

from maslab.protocol.models import Message
import hashlib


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


def collaboration_context(channel, channel_id, bound_groups, collaborators, directories):
    """Format only controller-filtered identities and authorized paths."""
    if isinstance(bound_groups, (list, tuple)):
        group_text = ", ".join(str(g) for g in bound_groups if g) or "无"
    else:
        group_text = str(bound_groups) if bound_groups else "无"
    lines = [f"当前频道：{channel['name']} ({channel_id})；绑定组：{group_text}", "可协作成员："]
    lines.extend(f"- {a['name']}：{a['role']}；@{a['raft_name']}" for a in collaborators)
    lines.append("授权目录（按需读取其中的规则与业务资料；Run 根目录及 channels/ 父目录不可列目录，请直接访问以下绝对路径）：")
    lines.extend(f"- {label} → {path}" for label, path in directories)
    return "\n".join(lines) + "\n"
