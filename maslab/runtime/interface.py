"""Execution contract. Business permissions remain owned by TruAgent."""
from typing import Protocol
from pathlib import Path
from maslab.protocol.models import HarnessResult


class AgentRuntime(Protocol):
    kind: str
    supports_events: bool

    def set_api_key(self, agent_id: str, api_key: str) -> None: ...
    def turn(self, agent_id: str, prompt: str, workspace: Path, *,
             run=None, key_file=None, session_id=None, event_sink=None) -> HarnessResult: ...
    def cancel_all(self) -> None: ...
    def allow_runs(self) -> None: ...
