"""Stable import path for scenario authors writing an L2 ``WorldHandler``."""
from __future__ import annotations

from maslab.world.l2 import (
    Actor,
    DocsFacade,
    OpResult,
    ReadContext,
    TxContext,
    WorkspacesFacade,
    WorldHandler,
    action,
    guard,
    invariant,
    query,
)
from maslab.protocol.errors import WorldError

__all__ = [
    "WorldHandler",
    "Actor",
    "OpResult",
    "TxContext",
    "ReadContext",
    "DocsFacade",
    "WorkspacesFacade",
    "action",
    "query",
    "guard",
    "invariant",
    "WorldError",
]
