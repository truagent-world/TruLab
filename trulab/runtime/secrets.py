"""Check an API key typed for one agent.

The value stays in process memory. It is never written into the repository
or printed.
"""
from __future__ import annotations

class CredentialError(RuntimeError):
    pass


def normalize_api_key(value: str) -> str:
    """Accept a key typed by the user. The error text never includes the value."""
    key = value.strip()
    if not key:
        raise CredentialError("No API key entered")
    if not key.startswith("sk-") or len(key) < 10 or any(character.isspace() for character in key):
        raise CredentialError("This is not a valid DeepSeek API key")
    return key
