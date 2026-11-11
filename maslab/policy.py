from __future__ import annotations

from maslab.models import Message


CHANNEL_CONTEXT_BYTES = 100_000


class ContextPolicy:
    """Choose the slice of the shared log that one harness call can see."""

    def __init__(self, max_bytes: int = CHANNEL_CONTEXT_BYTES) -> None:
        if max_bytes < 1:
            raise ValueError("max_bytes must be positive")
        self.max_bytes = max_bytes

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
