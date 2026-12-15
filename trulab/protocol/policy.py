from __future__ import annotations

import hashlib

from trulab.protocol.models import Message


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
                raise ValueError(f"Message {message.id} exceeds the context budget of {self.max_bytes} bytes; it was not consumed this turn, so shorten the message")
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


def discussion_block(text, manifest, *, incremental=False):
    """Label the supplied slice without claiming the entire log was included."""
    label = "New Channel Messages" if incremental else "Channel Messages"
    if manifest.get("dropped_message_ids"):
        label += " (earlier messages omitted)"
    if any(item.get("partial") for item in manifest.get("included", ())):
        label += " (messages truncated)"
    return f"\n[{label}]\n{text}"
