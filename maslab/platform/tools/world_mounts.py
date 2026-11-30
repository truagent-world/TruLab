"""Read-only external world mounts (Web & MCP) with lightweight allow/block boundary checks."""
from __future__ import annotations

from copy import deepcopy
import ipaddress
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from maslab.platform.core.runtime_config import RuntimeConfig
from maslab.protocol.errors import RegistryError, WorldError
# Also re-export the schema helpers used through the historical app module.
from maslab.protocol.world_schema import (
    MCP_MOUNT_KEYS, MOUNT_NAME_RE, WEB_MOUNT_KEYS, WEB_PRESET_OVERRIDES, _is_blocked_ip,
    _normalize_str_dict, _normalize_string_list, _safe_rel_cwd, _validate_allowed_by,
    host_matches_domain, normalize_domain_list, validate_host_rules, validate_mounts_config,
)


MAX_REDIRECTS = 5


def validate_url_target(
    url: Any,
    *,
    allowed_domains: list[str],
    blocked_domains: list[str],
    allow_private_network: bool,
    resolver=socket.getaddrinfo,
    check_dns: bool = True,
) -> str:
    """Validate HTTP(S) URL scheme, domain allow/block lists, and private-network boundary."""
    if not isinstance(url, str) or not url.strip():
        raise WorldError("INVALID_URL", "url 必须是非空 HTTP(S) URL")
    target = url.strip()
    parsed = urllib.parse.urlsplit(target)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise WorldError("INVALID_URL", f"仅允许 http/https URL: {target}")
    host = parsed.hostname.lower().rstrip(".")

    ip_literal = validate_host_rules(host, allowed_domains=allowed_domains, blocked_domains=blocked_domains,
                                     allow_private_network=allow_private_network)
    if not allow_private_network and ip_literal is None and check_dns:
        try:
            infos = resolver(host, None, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise WorldError("DNS_ERROR", f"域名解析失败: {host} ({exc})", details={"host": host}) from exc
        resolved_ips: list[str] = []
        for _fam, _kind, _proto, _canon, sockaddr in infos:
            addr = sockaddr[0].split("%", 1)[0]
            resolved_ips.append(addr)
            ip_obj = ipaddress.ip_address(addr)
            if _is_blocked_ip(ip_obj):
                raise WorldError(
                    "PRIVATE_NETWORK_BLOCKED",
                    f"域名解析到受限内网或回环地址: {host} -> {addr}",
                    details={"host": host, "ip": addr},
                )
        if not resolved_ips:
            raise WorldError("DNS_ERROR", f"域名未返回任何可用地址: {host}", details={"host": host})
    return target


class _BoundaryRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validate every HTTP redirect target against domain/IP boundary rules."""

    def __init__(
        self,
        *,
        allowed_domains: list[str],
        blocked_domains: list[str],
        allow_private_network: bool,
        resolver=socket.getaddrinfo,
    ) -> None:
        self.allowed_domains = allowed_domains
        self.blocked_domains = blocked_domains
        self.allow_private_network = allow_private_network
        self.resolver = resolver

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        hops = getattr(req, "_maslab_redirects", 0) + 1
        if hops > MAX_REDIRECTS:
            raise WorldError("TOO_MANY_REDIRECTS", f"重定向次数超过上限 ({MAX_REDIRECTS})")
        resolved_url = urllib.parse.urljoin(req.full_url, newurl)
        validate_url_target(
            resolved_url,
            allowed_domains=self.allowed_domains,
            blocked_domains=self.blocked_domains,
            allow_private_network=self.allow_private_network,
            resolver=self.resolver,
        )
        next_req = super().redirect_request(req, fp, code, msg, headers, resolved_url)
        if next_req is not None:
            next_req._maslab_redirects = hops
        return next_req


class ReadOnlyWebMount:
    """Stateless read-only HTTP GET mount with domain/private-network checks."""

    def __init__(
        self,
        name: str,
        config: dict[str, Any],
        *,
        runtime: RuntimeConfig,
        resolver=socket.getaddrinfo,
        opener_factory=None,
    ) -> None:
        self.name = name
        self.config = dict(config)
        self.allowed_by: list[str] = list(config.get("allowed_by") or [])
        self.allowed_domains: list[str] = list(config.get("allowed_domains") or [])
        self.blocked_domains: list[str] = list(config.get("blocked_domains") or [])
        self.allow_private_network: bool = bool(config.get("allow_private_network", False))
        self.timeout_seconds: float = float(config.get("timeout_seconds", runtime.world_io_timeout_seconds))
        self.max_response_bytes: int = int(config.get("max_response_bytes", runtime.world_response_max_bytes))
        self.resolver = resolver
        self._opener_factory = opener_factory

    def _open_url(self, req: urllib.request.Request):
        if self._opener_factory is not None:
            opener = self._opener_factory(
                allowed_domains=self.allowed_domains,
                blocked_domains=self.blocked_domains,
                allow_private_network=self.allow_private_network,
                resolver=self.resolver,
            )
            return opener.open(req, timeout=self.timeout_seconds)
        handler = _BoundaryRedirectHandler(
            allowed_domains=self.allowed_domains,
            blocked_domains=self.blocked_domains,
            allow_private_network=self.allow_private_network,
            resolver=self.resolver,
        )
        opener = urllib.request.build_opener(handler)
        return opener.open(req, timeout=self.timeout_seconds)

    def help(self, _actor: dict) -> dict[str, Any]:
        return {
            "type": "web",
            "read_only": True,
            "description": self.config.get("description", ""),
            "allowed_domains": list(self.allowed_domains),
            "blocked_domains": list(self.blocked_domains),
            "allow_private_network": self.allow_private_network,
            "ops": [
                {
                    "op": f"{self.name}.fetch",
                    "params": {"url": "http(s) URL (read-only GET)"},
                }
            ],
        }

    def call(self, _actor: dict, op: str, params: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        if op != "fetch":
            raise WorldError("UNKNOWN_OP", f"web 挂载 {self.name} 仅支持只读操作 {self.name}.fetch")
        unknown = set(params) - {"url"}
        if unknown:
            raise WorldError("BAD_REQUEST", f"{self.name}.fetch 存在未知参数: {sorted(unknown)}")
        clean_url = validate_url_target(
            params.get("url"),
            allowed_domains=self.allowed_domains,
            blocked_domains=self.blocked_domains,
            allow_private_network=self.allow_private_network,
            resolver=self.resolver,
        )
        req = urllib.request.Request(
            clean_url,
            method="GET",
            headers={"User-Agent": "Context-server-World/2.0 (read-only)"},
        )
        try:
            with self._open_url(req) as resp:
                raw = resp.read(self.max_response_bytes + 1)
                final_url = resp.geturl() or clean_url
                status = getattr(resp, "status", None) or resp.getcode() or 200
                ctype = (resp.headers.get("Content-Type") or "") if getattr(resp, "headers", None) else ""
        except WorldError:
            raise
        except urllib.error.HTTPError as exc:
            raise WorldError(
                "WEB_HTTP_ERROR",
                f"HTTP {exc.code}: {exc.reason}",
                details={"status": exc.code, "url": clean_url},
            ) from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, WorldError):
                raise exc.reason
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise WorldError("TIMEOUT", f"请求超时: {clean_url}", details={"url": clean_url}) from exc
            raise WorldError("WEB_ERROR", f"网页请求失败: {exc.reason}", details={"url": clean_url}) from exc
        except (TimeoutError, socket.timeout) as exc:
            raise WorldError("TIMEOUT", f"请求超时: {clean_url}", details={"url": clean_url}) from exc
        except OSError as exc:
            raise WorldError("WEB_ERROR", f"网络读取失败: {exc}", details={"url": clean_url}) from exc

        truncated = len(raw) > self.max_response_bytes
        if truncated:
            raw = raw[: self.max_response_bytes]
        text = raw.decode("utf-8", errors="replace")
        return (
            {
                "url": final_url,
                "status": int(status),
                "content_type": ctype,
                "text": text,
                "truncated": truncated,
                "external_untrusted": True,
            },
            {"mutated": False, "target_keys": [final_url]},
        )

    def close(self) -> None:
        return None


def _truncate_json_value(value: Any, max_bytes: int) -> tuple[Any, bool]:
    encoded = json.dumps(value, ensure_ascii=False).encode("utf-8")
    if len(encoded) <= max_bytes:
        return value, False
    preview = encoded[:max_bytes].decode("utf-8", errors="ignore")
    return preview, True


class ReadOnlyMcpMount:
    """Read-only MCP mount supporting stdio and HTTP JSON-RPC 2.0 servers."""

    def __init__(
        self,
        name: str,
        config: dict[str, Any],
        *,
        run_dir: Path,
        runtime: RuntimeConfig,
        resolver=socket.getaddrinfo,
        http_opener=None,
    ) -> None:
        self.name = name
        self.config = dict(config)
        self.run_dir = Path(run_dir).resolve()
        self.transport: str = config["transport"]
        self.allowed_by: list[str] = list(config.get("allowed_by") or [])
        self.allow_tools: list[str] = list(config.get("allow_tools") or [])
        self.block_tools: list[str] = list(config.get("block_tools") or [])
        self.timeout_seconds: float = float(config.get("timeout_seconds", runtime.world_io_timeout_seconds))
        self.max_response_bytes: int = int(config.get("max_response_bytes", runtime.world_response_max_bytes))
        self.resolver = resolver
        self._http_opener = http_opener
        self._rpc_lock = threading.Lock()
        self._init_lock = threading.Lock()
        self._id_lock = threading.Lock()
        self._next_id = 0
        self._proc: subprocess.Popen | None = None
        self._stdout_buf = bytearray()
        self._session_id: str | None = None
        self._initialized = False
        self._tools_cache: dict[str, dict[str, Any]] | None = None

    def _tool_policy_check(self, tool_name: str, tool_meta: dict[str, Any] | None) -> None:
        if tool_name in self.block_tools:
            raise WorldError("TOOL_BLOCKED", f"MCP 工具被黑名单禁用: {tool_name}", details={"tool": tool_name})
        if self.allow_tools and tool_name not in self.allow_tools:
            raise WorldError("TOOL_NOT_ALLOWED", f"MCP 工具不在白名单内: {tool_name}", details={"tool": tool_name})
        if tool_meta is None:
            raise WorldError("UNKNOWN_OP", f"MCP 挂载 {self.name} 未提供工具: {tool_name}", details={"tool": tool_name})
        annotations = tool_meta.get("annotations") or {}
        if annotations.get("destructiveHint") is True or annotations.get("readOnlyHint") is False:
            raise WorldError(
                "READ_ONLY_VIOLATION",
                f"MCP 工具 {tool_name} 标记为非只读/破坏性操作，已拦截",
                details={"tool": tool_name},
            )
        if not self.allow_tools and annotations.get("readOnlyHint") is not True:
            raise WorldError(
                "READ_ONLY_VIOLATION",
                f"未配置 allow_tools 时仅放行显式声明 annotations.readOnlyHint=true 的只读 MCP 工具: {tool_name}",
                details={"tool": tool_name},
            )

    def _alloc_id(self) -> int:
        with self._id_lock:
            self._next_id += 1
            return self._next_id

    def _start_stdio_locked(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        env = dict(os.environ)
        env.update(self.config.get("env") or {})
        cwd_rel = self.config.get("cwd")
        cwd = str((self.run_dir / cwd_rel).resolve()) if cwd_rel else str(self.run_dir)
        try:
            self._proc = subprocess.Popen(
                self.config["command"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
                cwd=cwd,
                env=env,
            )
        except OSError as exc:
            raise WorldError("MCP_ERROR", f"启动 MCP stdio 进程失败 ({self.name}): {exc}") from exc
        self._stdout_buf = bytearray()
        self._initialized = False

    def _read_stdio_response_locked(self, expected_id: int) -> dict[str, Any]:
        assert self._proc is not None and self._proc.stdout is not None
        deadline = time.monotonic() + self.timeout_seconds
        fd = self._proc.stdout.fileno()
        while True:
            while b"\n" not in self._stdout_buf:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise WorldError("TIMEOUT", f"MCP stdio 响应超时 ({self.name})")
                ready, _, _ = select.select([fd], [], [], remaining)
                if not ready:
                    raise WorldError("TIMEOUT", f"MCP stdio 响应超时 ({self.name})")
                chunk = os.read(fd, 4096)
                if not chunk:
                    if self._stdout_buf:
                        break
                    raise WorldError("MCP_ERROR", f"MCP stdio 进程提前退出 ({self.name})")
                self._stdout_buf.extend(chunk)
            if b"\n" in self._stdout_buf:
                line_bytes, _, rest = bytes(self._stdout_buf).partition(b"\n")
                self._stdout_buf = bytearray(rest)
            else:
                line_bytes = bytes(self._stdout_buf)
                self._stdout_buf.clear()
            raw = line_bytes.decode("utf-8", errors="replace").strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except ValueError as exc:
                raise WorldError("MCP_ERROR", f"MCP stdio 返回非法 JSON: {raw[:200]}") from exc
            if isinstance(msg, dict) and msg.get("id") == expected_id:
                if "error" in msg and msg["error"] is not None:
                    err = msg["error"]
                    raise WorldError("MCP_ERROR", str(err.get("message") if isinstance(err, dict) else err))
                return msg.get("result") if isinstance(msg.get("result"), dict) else {"value": msg.get("result")}

    def _stdio_rpc_locked(self, method: str, params: dict[str, Any] | None = None, *, notify: bool = False) -> dict[str, Any]:
        self._start_stdio_locked()
        assert self._proc is not None and self._proc.stdin is not None
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        req_id = None
        if not notify:
            req_id = self._alloc_id()
            payload["id"] = req_id
        frame = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            self._proc.stdin.write(frame)
            self._proc.stdin.flush()
        except OSError as exc:
            raise WorldError("MCP_ERROR", f"写入 MCP stdio 失败: {exc}") from exc
        if notify:
            return {}
        assert req_id is not None
        return self._read_stdio_response_locked(req_id)

    def _http_rpc(self, method: str, params: dict[str, Any] | None = None, *, notify: bool = False) -> dict[str, Any]:
        endpoint = validate_url_target(
            self.config["url"],
            allowed_domains=list(self.config.get("allowed_domains") or []),
            blocked_domains=list(self.config.get("blocked_domains") or []),
            allow_private_network=bool(self.config.get("allow_private_network", False)),
            resolver=self.resolver,
        )
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        req_id = None
        if not notify:
            req_id = self._alloc_id()
            payload["id"] = req_id
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        headers.update(self.config.get("headers") or {})
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers=headers,
        )
        try:
            if self._http_opener is not None:
                ctx = self._http_opener(req, timeout=self.timeout_seconds)
            else:
                handler = _BoundaryRedirectHandler(
                    allowed_domains=list(self.config.get("allowed_domains") or []),
                    blocked_domains=list(self.config.get("blocked_domains") or []),
                    allow_private_network=bool(self.config.get("allow_private_network", False)),
                    resolver=self.resolver,
                )
                ctx = urllib.request.build_opener(handler).open(req, timeout=self.timeout_seconds)
            with ctx as resp:
                sid = resp.headers.get("Mcp-Session-Id") if getattr(resp, "headers", None) else None
                if sid:
                    self._session_id = sid
                raw = resp.read(self.max_response_bytes + 1)
        except WorldError:
            raise
        except urllib.error.HTTPError as exc:
            raise WorldError("MCP_HTTP_ERROR", f"MCP HTTP {exc.code}: {exc.reason}", details={"status": exc.code}) from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, WorldError):
                raise exc.reason
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise WorldError("TIMEOUT", f"MCP HTTP 超时: {self.name}") from exc
            raise WorldError("MCP_ERROR", f"MCP HTTP 请求失败: {exc.reason}") from exc
        except (TimeoutError, socket.timeout) as exc:
            raise WorldError("TIMEOUT", f"MCP HTTP 超时: {self.name}") from exc
        except OSError as exc:
            raise WorldError("MCP_ERROR", f"MCP HTTP 通信失败: {exc}") from exc

        if notify or not raw.strip():
            return {}
        try:
            msg = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError as exc:
            raise WorldError("MCP_ERROR", "MCP HTTP 返回非法 JSON") from exc
        if isinstance(msg, dict) and msg.get("error") is not None:
            err = msg["error"]
            raise WorldError("MCP_ERROR", str(err.get("message") if isinstance(err, dict) else err))
        res = msg.get("result") if isinstance(msg, dict) else None
        return res if isinstance(res, dict) else {"value": res}

    def _ensure_initialized(self) -> None:
        if self.transport == "stdio":
            with self._rpc_lock:
                self._start_stdio_locked()
                if not self._initialized:
                    self._stdio_rpc_locked(
                        "initialize",
                        {
                            "protocolVersion": "2024-11-05",
                            "capabilities": {},
                            "clientInfo": {"name": "maslab", "version": "2.0"},
                        },
                    )
                    self._stdio_rpc_locked("notifications/initialized", notify=True)
                    self._initialized = True
            return

        with self._init_lock:
            if not self._initialized:
                self._http_rpc(
                    "initialize",
                    {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "maslab", "version": "2.0"},
                    },
                )
                self._http_rpc("notifications/initialized", notify=True)
                self._initialized = True

    def _rpc(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._ensure_initialized()
        if self.transport == "stdio":
            with self._rpc_lock:
                return self._stdio_rpc_locked(method, params)
        return self._http_rpc(method, params)

    def _load_catalog(self) -> dict[str, dict[str, Any]]:
        if self._tools_cache is not None:
            return self._tools_cache
        res = self._rpc("tools/list", {})
        tools_list = res.get("tools") or []
        catalog: dict[str, dict[str, Any]] = {}
        if isinstance(tools_list, list):
            for item in tools_list:
                if isinstance(item, dict) and isinstance(item.get("name"), str):
                    catalog[item["name"]] = deepcopy(item)
        with self._init_lock:
            if self._tools_cache is None:
                self._tools_cache = catalog
            return self._tools_cache

    def list_tools(self) -> list[dict[str, Any]]:
        catalog = self._load_catalog()
        allowed: list[dict[str, Any]] = []
        for tname, tmeta in catalog.items():
            try:
                self._tool_policy_check(tname, tmeta)
            except WorldError:
                continue
            allowed.append(deepcopy(tmeta))
        return allowed

    def help(self, _actor: dict) -> dict[str, Any]:
        info: dict[str, Any] = {
            "type": "mcp",
            "transport": self.transport,
            "read_only": True,
            "description": self.config.get("description", ""),
            "allow_tools": list(self.allow_tools),
            "block_tools": list(self.block_tools),
        }
        try:
            tools = self.list_tools()
            info["ops"] = [
                {
                    "op": f"{self.name}.{t['name']}",
                    "description": t.get("description", ""),
                    "input_schema": t.get("inputSchema") or {},
                }
                for t in tools
            ]
        except Exception as exc:
            info["ops"] = []
            info["error"] = str(exc)
        return info

    def call(self, _actor: dict, op: str, params: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        catalog = self._load_catalog()
        tool_meta = catalog.get(op)
        self._tool_policy_check(op, tool_meta)
        res = self._rpc("tools/call", {"name": op, "arguments": dict(params or {})})
        raw_content = res.get("content")
        trimmed, truncated = _truncate_json_value(raw_content, self.max_response_bytes)
        return (
            {
                "tool": op,
                "content": trimmed,
                "is_error": bool(res.get("isError", False)),
                "truncated": truncated,
                "external_untrusted": True,
            },
            {"mutated": False, "target_keys": [f"{self.name}.{op}"]},
        )

    def close(self) -> None:
        with self._rpc_lock:
            proc = self._proc
            self._proc = None
            self._initialized = False
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
            except OSError:
                pass
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass


MOUNT_BUILDERS = {
    "web": ReadOnlyWebMount,
    "mcp": ReadOnlyMcpMount,
}


def build_mount(name: str, cfg: dict[str, Any], *, run_dir: Path, runtime: RuntimeConfig):
    """Instantiate a read-only external mount by config.type."""
    if "preset" in cfg:
        cfg = validate_mounts_config({name: cfg})[name]
    mtype = cfg.get("type")
    if mtype == "web":
        return ReadOnlyWebMount(name, cfg, runtime=runtime)
    if mtype == "mcp":
        return ReadOnlyMcpMount(name, cfg, run_dir=run_dir, runtime=runtime)
    raise RegistryError(f"不支持的 world mount 类型: {mtype!r}")
