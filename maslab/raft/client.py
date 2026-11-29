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
    def __init__(self, server_id: str | None, transport: Transport) -> None:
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

    def for_server(self, server_id: str):
        from uuid import UUID
        scoped = RaftClient(str(UUID(server_id)), self.transport)
        scoped.token, scoped._email, scoped._password = self.token, self._email, self._password
        return scoped

    def list_servers(self) -> list[dict]:
        status, data = self._call("GET", "/api/servers")
        if status >= 400 or not isinstance(data, list):
            raise RaftError(self._message(data, "读取 server 列表失败"), status)
        return data

    def get_server(self) -> dict:
        status, data = self._call("GET", f"/api/servers/{self.server_id}")
        return self._data(status, data, "读取 server")

    def create_server(self, name: str, slug: str) -> dict:
        status, data = self._call("POST", "/api/servers", {"name": name, "slug": slug})
        return self._data(status, data, "创建 server")

    def list_channels(self) -> list[dict]:
        status, data = self._call("GET", "/api/channels")
        if status >= 400 or not isinstance(data, list):
            raise RaftError(self._message(data, "读取频道列表失败"), status)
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
                raise RaftError(self._message(data, "删除 Agent 失败"), status)
        status, data = self._call("DELETE", f"/api/servers/{self.server_id}")
        if status not in (200,204,404):
            raise RaftError(self._message(data, "删除 server 失败"), status)

    def list_agents(self) -> list[dict]:
        status, payload = self._call("GET", "/api/agents")
        if status >= 400 or not isinstance(payload, list):
            raise RaftError(self._message(payload, "读取 agent 失败"), status)
        return [item for item in payload if isinstance(item, dict)]

    def create_agent(self, name: str, description: str = AGENT_DESCRIPTION) -> dict:
        status, payload = self._call(
            "POST",
            "/api/agents",
            {"name": name, "description": description, "external": True},
        )
        data = self._data(status, payload, f"创建 agent {name}")
        agent = data.get("agent") if isinstance(data.get("agent"), dict) else data
        if not isinstance(agent, dict) or not isinstance(agent.get("id"), str):
            raise RaftError(f"创建 agent {name} 没有返回 id")
        return agent


    def mint_agent_key(self, agent_id: str) -> str:
        status, payload = self._call("POST", f"/api/agents/{agent_id}/credentials", {})
        data = self._data(status, payload, "签发 agent 凭证")
        key = data.get("apiKey")
        if not isinstance(key, str):
            raise RaftError("签发 agent 凭证没有返回 apiKey")
        return key


    def create_channel(self, name: str, visibility: str = "private", description: str = CHANNEL_DESCRIPTION) -> dict:
        status, payload = self._call(
            "POST",
            "/api/channels",
            {"name": name, "visibility": visibility, "description": description},
        )
        data = self._data(status, payload, f"创建频道 {name}")
        channel = data.get("channel") if isinstance(data.get("channel"), dict) else data
        if not isinstance(channel, dict) or not isinstance(channel.get("id"), str):
            raise RaftError(f"创建频道 {name} 没有返回 id")
        return channel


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

    def get_channel(self, channel_id: str) -> dict:
        status, payload = self._call("GET", f"/api/channels/{channel_id}")
        data = self._data(status, payload, "读取频道/Thread")
        channel = data.get("channel", data)
        if channel.get("type") == "thread" and not channel.get("parentChannelId"):
            root = channel.get("parentMessageId")
            status, payload = self._call("GET", f"/api/messages/context/{root}")
            context = self._data(status, payload, "解析 Thread 父频道")
            if context.get("targetMessageId") != root or not context.get("channelId"):
                raise RaftError("Thread 根消息关联无效")
            channel["parentChannelId"] = context["channelId"]
        return channel

    def _native_task_for_root(self, channel_id: str, root_id: str) -> dict | None:
        status, payload = self._call("GET", f"/api/tasks/channel/{channel_id}")
        rows = self._data(status, payload, "读取原生任务看板").get("tasks")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise RaftError("原生任务看板响应无效")
        return next((row for row in rows if row.get("messageId") == root_id), None)

    def sync_native_task(self, channel_id: str, root_id: str, status: str, assignee_id: str | None) -> str:
        """Project the controller's task onto its existing Raft root message."""
        desired = {
            "unassigned": "todo",
            "active": "in_progress",
            "terminal": "done",
            "open": "todo",
            "claimed": "in_progress",
            "todo": "todo",
            "in_progress": "in_progress",
            "done": "done",
        }[status]
        task = self._native_task_for_root(channel_id, root_id)
        if task is None:
            http_status, payload = self._call("POST", "/api/tasks/convert-message", {"messageId": root_id})
            if http_status == 409 and self._message(payload, "") == "already converted":
                task = self._native_task_for_root(channel_id, root_id)
            else:
                task = self._data(http_status, payload, "关联原生任务").get("task")
        if (not isinstance(task, dict) or task.get("channelId") != channel_id
                or task.get("messageId") != root_id or not isinstance(task.get("id"), str) or not task["id"]):
            raise RaftError("原生任务与根消息或频道不一致")

        task_id = task["id"]

        def update(field: str, body: dict) -> dict:
            code, payload = self._call("PATCH", f"/api/tasks/{task_id}/{field}", body)
            updated = self._data(code, payload, "更新原生任务").get("task")
            if not isinstance(updated, dict) or updated.get("id") != task_id:
                raise RaftError("原生任务更新响应无效")
            return updated

        owner_type = "agent" if assignee_id else None
        if (task.get("claimedByType"), task.get("claimedById")) != (owner_type, assignee_id):
            # Raft only allows assignment on unfinished tasks.
            if task["status"] == "done":
                task = update("status", {"status": "todo"})
            assignee = {"type": "agent", "id": assignee_id} if assignee_id else None
            task = update("assignee", {"assignee": assignee})
        if task["status"] != desired:
            task = update("status", {"status": desired})
        if (task.get("status"), task.get("claimedByType"), task.get("claimedById")) != (desired, owner_type, assignee_id):
            raise RaftError("原生任务的状态或负责人未同步")
        return task_id

    def create_thread(self, channel_id: str, root_id: str) -> dict:
        status, payload = self._call("POST", f"/api/channels/{channel_id}/threads", {"parentMessageId": root_id})
        return self._data(status, payload, "创建 Thread")

    def thread_followers(self, thread_id: str) -> list[dict]:
        status, payload = self._call("GET", f"/api/channels/threads/followers?threadChannelIds={thread_id}")
        data = self._data(status, payload, "读取 Thread 关注者")
        return [a for t in data.get("threads", []) for a in t.get("agents", [])]

    def threads(self, channel_id: str) -> list[dict]:
        # Native lookup is keyed by root messages. Request explicit windows;
        # the unfiltered legacy endpoint deliberately caps thread summaries.
        rows = self.messages(channel_id)
        found = {}
        for offset in range(0, len(rows), 50):
            ids = ",".join(r["id"] for r in rows[offset:offset+50])
            status, payload = self._call("GET", f"/api/channels/{channel_id}/threads?parentMessageIds={ids}")
            data = self._data(status, payload, "读取 Thread")
            for item in data.get("threads", data).values():
                if isinstance(item, dict) and item.get("threadChannelId"):
                    tid = item["threadChannelId"]
                    found[tid] = self.get_channel(tid)
        return list(found.values())

    def post_message(self, channel_id: str, content: str, random_id: str | None = None) -> dict:
        body = {"channelId": channel_id, "content": content}
        if random_id:
            body["randomId"] = random_id
        status, payload = self._call("POST", "/api/messages", body)
        data = self._data(status, payload, "发送消息")
        return data.get("message", data)

    def messages(self, channel_id: str, after: int = 0) -> list[dict]:
        found = {}
        cursor = after
        while True:
            status, payload = self._call("GET", f"/api/messages/channel/{channel_id}?limit=200&after={cursor}")
            data = self._data(status, payload, "读取消息")
            rows = data.get("messages", [])
            if not isinstance(rows, list):
                raise RaftError("消息分页响应不正确")
            rows = [r for r in rows if isinstance(r, dict)]
            if not rows:
                break
            newest = max(int(r.get("seq", 0)) for r in rows)
            if newest <= cursor:
                raise RaftError("消息分页没有前进，拒绝跳过历史")
            found.update({r["id"]: r for r in rows})
            cursor = newest
            if len(rows) < 200:
                break
        return sorted(found.values(), key=lambda r: int(r.get("seq", 0)))

    def send_as_agent(self, api_key: str, channel_name: str, content: str, seen_up_to: int,
                      *, target: str | None = None, idempotency_key: str | None = None, continue_anyway: bool = False) -> dict:
        body = {"target": target or f"#{channel_name}", "content": content, "seenUpToSeq": seen_up_to}
        if continue_anyway:
            body["continueAnyway"] = True
        if idempotency_key:
            body["idempotencyKey"] = idempotency_key
        with self._http_lock:
            status, payload = self.transport("POST", "/internal/agent-api/send", api_key, body, None)
        data = self._data(status, payload, "agent 发送")
        if data.get("state") == "held":
            raise RaftError("消息被 Raft 暂缓，结果已保留。检查 log 后可用 flush <agent> <target-id> 发送，不会重跑模型", code="send_held")
        return data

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
