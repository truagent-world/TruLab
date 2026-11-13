from __future__ import annotations

"""Check an API key typed for one agent.

The value stays in process memory. It is never written into the repository
or printed.
"""


class CredentialError(RuntimeError):
    pass


def normalize_api_key(value: str) -> str:
    """Accept a key typed by the user. The error text never includes the value."""
    key = value.strip()
    if not key:
        raise CredentialError("没有输入 API key")
    if not key.startswith("sk-") or len(key) < 10 or any(character.isspace() for character in key):
        raise CredentialError("这不是可用的 DeepSeek API key")
    return key
