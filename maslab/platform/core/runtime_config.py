"""Platform-level engineering and sandbox runtime configuration."""
from __future__ import annotations

from dataclasses import dataclass

from maslab.protocol.event_schema import DEFAULT_MESSAGE_MAX_BYTES
from maslab.protocol.world_schema import DEFAULT_WORLD_IO_TIMEOUT_SECONDS, DEFAULT_WORLD_RESPONSE_MAX_BYTES


DEFAULT_DISABLED_PLUGINS: tuple[str, ...] = (
    "tool-web",
    "tool-subagent",
    "tool-subagent-fork",
    "tool-subagent-control",
    "tool-agent-team",
    "tool-workflow",
)


@dataclass(frozen=True)
class RuntimeConfig:
    """Engineering limits, polling cadence, retry backoff, and harness guardrails."""

    context_max_bytes: int = 100_000
    tool_read_max_bytes: int = 48_000
    message_max_bytes: int = DEFAULT_MESSAGE_MAX_BYTES
    poll_interval_seconds: float = 1.0
    file_sync_interval_seconds: float = 1.0
    max_held_rereviews: int = 2
    held_backoff_seconds: float = 2.0
    error_backoff_seconds: float = 15.0
    harness_timeout_seconds: float | None = None
    world_io_timeout_seconds: float = DEFAULT_WORLD_IO_TIMEOUT_SECONDS
    world_response_max_bytes: int = DEFAULT_WORLD_RESPONSE_MAX_BYTES
    disabled_plugins: tuple[str, ...] = DEFAULT_DISABLED_PLUGINS

    def __post_init__(self) -> None:
        if self.context_max_bytes < 1:
            raise ValueError("context_max_bytes must be positive")
        if self.tool_read_max_bytes < 1:
            raise ValueError("tool_read_max_bytes must be positive")
        if self.message_max_bytes < 1:
            raise ValueError("message_max_bytes must be positive")
        if self.poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be positive")
        if self.file_sync_interval_seconds <= 0:
            raise ValueError("file_sync_interval_seconds must be positive")
        if self.max_held_rereviews < 0:
            raise ValueError("max_held_rereviews must be non-negative")
        if self.held_backoff_seconds < 0 or self.error_backoff_seconds < 0:
            raise ValueError("backoff seconds must be non-negative")
        if self.harness_timeout_seconds is not None and self.harness_timeout_seconds <= 0:
            raise ValueError("harness_timeout_seconds must be positive")
        if self.world_io_timeout_seconds <= 0:
            raise ValueError("world_io_timeout_seconds must be positive")
        if self.world_response_max_bytes < 1:
            raise ValueError("world_response_max_bytes must be positive")
