"""Errors shared by protocol validation and platform execution."""
from __future__ import annotations


class RegistryError(RuntimeError):
    pass


class WorldError(RuntimeError):
    """Structured domain error surfaced to Agents with machine-readable code."""

    def __init__(self, code: str, message: str, *, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = str(code)
        self.details = dict(details) if isinstance(details, dict) else {}
