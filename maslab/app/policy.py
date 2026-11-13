from __future__ import annotations

from maslab.app.models import Message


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
        blocks = [_format_message(message) for message in messages]
        while blocks and _nbytes("\n\n".join(blocks)) > self.max_bytes:
            if len(blocks) == 1:
                return _trim(blocks[0], self.max_bytes)
            blocks.pop(0)
        return "\n\n".join(blocks)


def _format_message(message: Message) -> str:
    return f"[#{message.channel} seq={message.seq} {message.sender}]\n{message.body}"


def _nbytes(text: str) -> int:
    return len(text.encode("utf-8"))


def _trim(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def collaboration_context(channel, channel_id, group_name, collaborators, directories):
    """Format only controller-filtered identities and authorized paths."""
    lines = [f"当前频道：{channel['name']} ({channel_id})；所属组：{group_name or '无'}", "可协作成员："]
    lines.extend(f"- {a['name']}：{a['role']}；@{a['raft_name']}" for a in collaborators)
    lines.append("授权目录（按需读取其中的规则与业务资料）：")
    lines.extend(f"- {label} → {path}" for label, path in directories)
    return "\n".join(lines) + "\n"
