"""Small client for the local raft.build server.

The experiment uses the server as the durable record of agents, channels,
membership, and messages. Harness credentials are not sent here.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from typing import Callable, Optional

Transport = Callable[[str, str, Optional[str], Optional[dict], Optional[str]], tuple[int, object]]

AGENT_DESCRIPTION = "mas-context-lab external deepseek"
CHANNEL_DESCRIPTION = "mas-context-lab"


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
    base: str = "http://localhost:13055",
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
        raise RaftError("本机 Raft server 没有响应") from exc


class RaftClient:
    def __init__(self, server_id: str, transport: Transport) -> None:
        self.server_id = server_id
        self.transport = transport
        self.token: Optional[str] = None
        self._email: Optional[str] = None
        self._password: Optional[str] = None
        self._http_lock = threading.Lock()

    def login(self, email: str, password: str) -> None:
        with self._http_lock:
            self._email = email
            self._password = password
            self._login_once()

    def _login_once(self) -> None:
        if not self._email or self._password is None:
            raise RaftError("没有可续期的登录")
        status, payload = self.transport(
            "POST",
            "/api/auth/login",
            None,
            {"email": self._email, "password": self._password},
            None,
        )
        data = self._data(status, payload, "登录")
        token = data.get("accessToken") or data.get("token")
        if not isinstance(token, str):
            raise RaftError("登录响应里没有 access token")
        self.token = token

    def list_agents(self) -> list[dict]:
        status, payload = self._call("GET", "/api/agents")
        if status >= 400 or not isinstance(payload, list):
            raise RaftError(self._message(payload, "读取 agent 失败"), status)
        return [item for item in payload if isinstance(item, dict)]

    def create_agent(self, name: str) -> dict:
        status, payload = self._call(
            "POST",
            "/api/agents",
            {"name": name, "description": AGENT_DESCRIPTION, "external": True},
        )
        data = self._data(status, payload, f"创建 agent {name}")
        agent = data.get("agent") if isinstance(data.get("agent"), dict) else data
        if not isinstance(agent, dict) or not isinstance(agent.get("id"), str):
            raise RaftError(f"创建 agent {name} 没有返回 id")
        return agent

    def archived_agents(self) -> list[dict]:
        status, payload = self._call("GET", "/api/agents/archived")
        data = self._data(status, payload, "读取已归档 agent")
        agents = data.get("agents")
        if not isinstance(agents, list):
            return []
        return [item for item in agents if isinstance(item, dict)]

    def archive_agent(self, agent_id: str) -> None:
        status, payload = self._call("DELETE", f"/api/agents/{agent_id}")
        if status >= 400:
            raise RaftError(self._message(payload, "归档 agent 失败"), status, self._code(payload))

    def mint_agent_key(self, agent_id: str) -> str:
        status, payload = self._call("POST", f"/api/agents/{agent_id}/credentials", {})
        data = self._data(status, payload, "签发 agent 凭证")
        key = data.get("apiKey")
        if not isinstance(key, str):
            raise RaftError("签发 agent 凭证没有返回 apiKey")
        return key

    def list_channels(self, archived: str) -> list[dict]:
        status, payload = self._call("GET", f"/api/channels?archived={archived}")
        if status >= 400 or not isinstance(payload, list):
            raise RaftError(self._message(payload, "读取频道失败"), status)
        return [item for item in payload if isinstance(item, dict)]

    def create_channel(self, name: str) -> dict:
        status, payload = self._call(
            "POST",
            "/api/channels",
            {"name": name, "visibility": "public", "description": CHANNEL_DESCRIPTION},
        )
        data = self._data(status, payload, f"创建频道 {name}")
        channel = data.get("channel") if isinstance(data.get("channel"), dict) else data
        if not isinstance(channel, dict) or not isinstance(channel.get("id"), str):
            raise RaftError(f"创建频道 {name} 没有返回 id")
        return channel

    def archive_channel(self, channel_id: str) -> None:
        status, payload = self._call("POST", f"/api/channels/{channel_id}/archive", {})
        if status >= 400:
            raise RaftError(self._message(payload, "归档频道失败"), status, self._code(payload))

    def unarchive_channel(self, channel_id: str) -> None:
        status, payload = self._call("POST", f"/api/channels/{channel_id}/unarchive", {})
        if status >= 400:
            raise RaftError(self._message(payload, "恢复频道失败"), status, self._code(payload))

    def agent_members(self, channel_id: str) -> list[dict]:
        status, payload = self._call("GET", f"/api/channels/{channel_id}/members")
        data = self._data(status, payload, "读取频道成员")
        agents = data.get("agents")
        if not isinstance(agents, list):
            return []
        return [item for item in agents if isinstance(item, dict)]

    def add_agent(self, channel_id: str, agent_id: str) -> None:
        status, payload = self._call(
            "POST",
            f"/api/channels/{channel_id}/members",
            {"agentId": agent_id},
        )
        if status >= 400:
            raise RaftError(self._message(payload, "加入频道失败"), status, self._code(payload))

    def remove_agent(self, channel_id: str, agent_id: str) -> None:
        status, payload = self._call("DELETE", f"/api/channels/{channel_id}/members/agent/{agent_id}")
        if status >= 400:
            raise RaftError(self._message(payload, "移出频道失败"), status, self._code(payload))

    def post_message(self, channel_id: str, content: str) -> None:
        status, payload = self._call("POST", "/api/messages", {"channelId": channel_id, "content": content})
        if status >= 400:
            raise RaftError(self._message(payload, "发送消息失败"), status, self._code(payload))

    def messages(self, channel_id: str) -> list[dict]:
        status, payload = self._call("GET", f"/api/messages/channel/{channel_id}?limit=200")
        data = self._data(status, payload, "读取消息")
        messages = data.get("messages")
        if not isinstance(messages, list):
            return []
        return [item for item in messages if isinstance(item, dict)]

    def send_as_agent(self, api_key: str, channel_name: str, content: str, seen_up_to: int) -> None:
        with self._http_lock:
            status, payload = self.transport(
                "POST",
                "/internal/agent-api/send",
                api_key,
                {"target": f"#{channel_name}", "content": content, "seenUpToSeq": seen_up_to},
                None,
            )
        if status >= 400:
            raise RaftError(self._message(payload, "agent 发送失败"), status, self._code(payload))

    def _call(self, method: str, path: str, body: Optional[dict] = None, retry: bool = True) -> tuple[int, object]:
        with self._http_lock:
            status, payload = self.transport(method, path, self.token, body, self.server_id)
            if status == 401 and retry and self._email:
                self._login_once()
                status, payload = self.transport(method, path, self.token, body, self.server_id)
            return status, payload

    def _data(self, status: int, payload: object, what: str) -> dict:
        if status >= 400 or not isinstance(payload, dict):
            raise RaftError(self._message(payload, f"{what}失败"), status, self._code(payload))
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
