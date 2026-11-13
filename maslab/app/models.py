from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Message:
    id: str
    channel: str
    sender: str
    body: str
    seq: int


@dataclass(frozen=True)
class HarnessResult:
    text: str
    raw: str
    session_id: str | None = None
    steps: tuple[str, ...] = ()
