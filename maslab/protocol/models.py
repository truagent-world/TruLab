from __future__ import annotations

"""Flat channel records for Context-server v3.

Messages belong to one channel. There is no thread id and no parent channel.
"""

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
