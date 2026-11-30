"""Persist DeepSeek API keys for the life of one local Raft server process.

The file is local and mode 0600. A new server process gets a new generation,
so keys from the previous process are discarded.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from maslab.platform.runtime.secrets import normalize_api_key, CredentialError


def load_keys(path: Path, generation: str) -> dict[str, str]:
    if not generation or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict) or data.get("server_generation") != generation:
        return {}
    raw = data.get("keys")
    if not isinstance(raw, dict):
        return {}
    keys: dict[str, str] = {}
    for agent_id, value in raw.items():
        if not isinstance(agent_id, str) or not isinstance(value, str):
            continue
        try:
            keys[agent_id] = normalize_api_key(value)
        except CredentialError:
            continue
    return keys


def save_keys(path: Path, generation: str, keys: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps({"server_generation": generation, "keys": keys}, ensure_ascii=False),
        encoding="utf-8",
    )
    os.chmod(temporary, 0o600)
    temporary.replace(path)
    os.chmod(path, 0o600)
