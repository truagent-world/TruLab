from __future__ import annotations

"""Small client for the local raft.build server.

The experiment uses the server as the durable record of agents, channels,
membership, and messages. Harness credentials are not sent here.
"""

import json
import threading
import urllib.error
import urllib.request
from typing import Callable, Optional

Transport = Callable[[str, str, Optional[str], Optional[dict], Optional[str]], tuple[int, object]]

AGENT_DESCRIPTION = "TruLab external deepseek"
CHANNEL_DESCRIPTION = "TruLab"


class RaftError(RuntimeError):
    def __init__(self, message: str, status: int = 0, code: Optional[str] = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def urllib_transport(
    method: str,
    path: str,
    token: Optional[str],
    body: Optional[dict],
    server_id: Optional[str],
    base: str = "http://localhost:13051",
) -> tuple[int, object]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if server_id:
        headers["X-Server-Id"] = server_id
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload: object = json.loads(raw)
        except json.JSONDecodeError:
            payload = raw[:300]
        return exc.code, payload
    except urllib.error.URLError as exc:
        raise RaftError("Local Raft server did not respond") from exc


class RaftClient:
    def __init__(self, server_id: str | None, transport: Transport) -> None:
        self.server_id = server_id
        self.transport = transport
        self.token: Optional[str] = None
        self._email: Optional[str] = None
        self._password: Optional[str] = None
        self._auth_lock = threading.Lock()
        self._auth_generation = 0

    def login(self, email: str, password: str) -> None:
        with self._auth_lock:
            self._email = email
            self._password = password
            self._login_once()

    def _login_once(self) -> None:
        if not self._email or self._password is None:
            raise RaftError("No login available to refresh")
        status, payload = self.transport(
            "POST",
            "/api/auth/login",
            None,
            {"email": self._email, "password": self._password},
            None,
        )
        data = self._data(status, payload, "log in")
        token = data.get("accessToken") or data.get("token")
        if not isinstance(token, str):
            raise RaftError("Login response has no access token")
        self.token = token
        self._auth_generation += 1

    def for_server(self, server_id: str):
        from uuid import UUID
        scoped = RaftClient(str(UUID(server_id)), self.transport)
        with self._auth_lock:
            scoped.token, scoped._email, scoped._password = self.token, self._email, self._password
        return scoped

    def list_servers(self) -> list[dict]:
        status, data = self._call("GET", "/api/servers")
        if status >= 400 or not isinstance(data, list):
            raise RaftError(self._message(data, "Failed to read server list"), status)
        return data

    def get_server(self) -> dict:
        status, data = self._call("GET", f"/api/servers/{self.server_id}")
        return self._data(status, data, "read server")

    def create_server(self, name: str, slug: str) -> dict:
        status, data = self._call("POST", "/api/servers", {"name": name, "slug": slug})
        return self._data(status, data, "create server")

    def list_channels(self) -> list[dict]:
        status, data = self._call("GET", "/api/channels")
        if status >= 400 or not isinstance(data, list):
            raise RaftError(self._message(data, "Failed to read channel list"), status)
        return data

    def delete_server(self) -> None:
        try:
            self.get_server()
        except RaftError as exc:
            if exc.status == 404:
                return
            raise
        for agent in self.list_agents():
            status, data = self._call("DELETE", f"/api/agents/{agent['id']}")
            if status not in (200,204,404):
                raise RaftError(self._message(data, "Failed to delete Agent"), status)
        status, data = self._call("DELETE", f"/api/servers/{self.server_id}")
        if status not in (200,204,404):
            raise RaftError(self._message(data, "Failed to delete server"), status)

    def list_agents(self) -> list[dict]:
        status, payload = self._call("GET", "/api/agents")
        if status >= 400 or not isinstance(payload, list):
            raise RaftError(self._message(payload, "Failed to read agents"), status)
        return [item for item in payload if isinstance(item, dict)]

    def create_agent(self, name: str, description: str = AGENT_DESCRIPTION) -> dict:
        status, payload = self._call(
            "POST",
            "/api/agents",
            {"name": name, "description": description, "external": True},
        )
        data = self._data(status, payload, f"create agent {name}")
        agent = data.get("agent") if isinstance(data.get("agent"), dict) else data
        if not isinstance(agent, dict) or not isinstance(agent.get("id"), str):
            raise RaftError(f"Creating agent {name} did not return an id")
        return agent


    def mint_agent_key(self, agent_id: str) -> str:
        status, payload = self._call("POST", f"/api/agents/{agent_id}/credentials", {})
        data = self._data(status, payload, "issue agent credentials")
        key = data.get("apiKey")
        if not isinstance(key, str):
            raise RaftError("Issuing agent credentials did not return an apiKey")
        return key


    def create_channel(
        self,
        name: str,
        visibility: str = "private",
        description: str = CHANNEL_DESCRIPTION,
        task_id: str | None = None,
    ) -> dict:
        """Create a collaboration channel, or a task channel when ``task_id`` is set."""
        body = {"name": name, "visibility": visibility, "description": description}
        if task_id is not None:
            if not isinstance(task_id, str) or not task_id.strip():
                raise RaftError("Task Channel task_id must be a non-empty string")
            body["taskId"] = task_id
        status, payload = self._call("POST", "/api/channels", body)
        data = self._data(status, payload, f"create channel {name}")
        channel = data.get("channel") if isinstance(data.get("channel"), dict) else data
        if not isinstance(channel, dict) or not isinstance(channel.get("id"), str):
            raise RaftError(f"Creating channel {name} did not return an id")
        return channel

    def agent_members(self, channel_id: str) -> list[dict]:
        status, payload = self._call("GET", f"/api/channels/{channel_id}/members")
        data = self._data(status, payload, "read channel members")
        agents = data.get("agents")
        if not isinstance(agents, list):
            return []
        return [item for item in agents if isinstance(item, dict)]

    def add_member(self, channel_id: str, agent_id: str) -> None:
        status, payload = self._call(
            "POST",
            f"/api/channels/{channel_id}/members",
            {"agentId": agent_id},
        )
        if status >= 400:
            raise RaftError(self._message(payload, "Failed to join channel"), status, self._code(payload))

    def remove_member(self, channel_id: str, agent_id: str) -> None:
        status, payload = self._call("DELETE", f"/api/channels/{channel_id}/members/agent/{agent_id}")
        if status >= 400:
            raise RaftError(self._message(payload, "Failed to leave channel"), status, self._code(payload))

    def add_agent(self, channel_id: str, agent_id: str) -> None:
        self.add_member(channel_id, agent_id)

    def remove_agent(self, channel_id: str, agent_id: str) -> None:
        self.remove_member(channel_id, agent_id)

    def get_channel(self, channel_id: str) -> dict:
        status, payload = self._call("GET", f"/api/channels/{channel_id}")
        data = self._data(status, payload, "read channel")
        channel = data.get("channel", data)
        if not isinstance(channel, dict):
            raise RaftError("Failed to read channel")
        return channel

    def post_message(self, channel_id: str, content: str, random_id: str | None = None) -> dict:
        body = {"channelId": channel_id, "content": content}
        if random_id:
            body["randomId"] = random_id
        status, payload = self._call("POST", "/api/messages", body)
        data = self._data(status, payload, "post message")
        return data.get("message", data)

    def messages(self, channel_id: str, after: int = 0) -> list[dict]:
        found = {}
        cursor = after
        while True:
            status, payload = self._call("GET", f"/api/messages/channel/{channel_id}?limit=200&after={cursor}")
            data = self._data(status, payload, "read messages")
            rows = data.get("messages", [])
            if not isinstance(rows, list):
                raise RaftError("Invalid message pagination response")
            rows = [r for r in rows if isinstance(r, dict)]
            if not rows:
                break
            newest = max(int(r.get("seq", 0)) for r in rows)
            if newest <= cursor:
                raise RaftError("Message pagination did not advance; refusing to skip history")
            found.update({r["id"]: r for r in rows})
            cursor = newest
            if len(rows) < 200:
                break
        return sorted(found.values(), key=lambda r: int(r.get("seq", 0)))

    def post_agent_message(self, api_key: str, channel_name: str, content: str, seen_up_to: int,
                           *, target: str | None = None, idempotency_key: str | None = None, continue_anyway: bool = False) -> dict:
        body = {"target": target or f"#{channel_name}", "content": content, "seenUpToSeq": seen_up_to}
        if continue_anyway:
            body["continueAnyway"] = True
        if idempotency_key:
            body["idempotencyKey"] = idempotency_key
        status, payload = self.transport("POST", "/internal/agent-api/send", api_key, body, None)
        data = self._data(status, payload, "send as agent")
        if data.get("state") == "held":
            raise RaftError("Message was held by Raft and the result was saved. After checking log, use flush <agent> <target-id> to send it without rerunning the model", code="send_held")
        return data

    def send_as_agent(self, api_key: str, channel_name: str, content: str, seen_up_to: int,
                      *, target: str | None = None, idempotency_key: str | None = None, continue_anyway: bool = False) -> dict:
        return self.post_agent_message(
            api_key,
            channel_name,
            content,
            seen_up_to,
            target=target,
            idempotency_key=idempotency_key,
            continue_anyway=continue_anyway,
        )

    def _call(self, method: str, path: str, body: Optional[dict] = None, retry: bool = True) -> tuple[int, object]:
        with self._auth_lock:
            token, generation = self.token, self._auth_generation
        status, payload = self.transport(method, path, token, body, self.server_id)
        if status != 401 or not retry:
            return status, payload
        with self._auth_lock:
            if not self._email:
                return status, payload
            # Only the first failed request for this login refreshes it.
            if generation == self._auth_generation:
                self._login_once()
            token = self.token
        return self.transport(method, path, token, body, self.server_id)

    def _data(self, status: int, payload: object, what: str) -> dict:
        if status >= 400 or not isinstance(payload, dict):
            raise RaftError(self._message(payload, f"Failed to {what}"), status, self._code(payload))
        return payload

    def _message(self, payload: object, fallback: str) -> str:
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, str) and error.strip():
                return error
        if isinstance(payload, str) and payload.strip():
            return payload[:300]
        return fallback

    def _code(self, payload: object) -> Optional[str]:
        if isinstance(payload, dict) and isinstance(payload.get("code"), str):
            return payload["code"]
        return None
