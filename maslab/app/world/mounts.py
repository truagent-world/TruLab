"""Read-only external world mounts (Web & MCP) implementing the ``WorldProvider`` protocol."""
from __future__ import annotations

from copy import deepcopy
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import select
import socket
import subprocess
import threading
import time
from typing import Any, Literal
import urllib.error
import urllib.parse
import urllib.request

from maslab.app.runtime_config import RuntimeConfig
from maslab.app.world.provider import OpResult
from maslab.app.world.store import authorize_actor
from maslab.protocol.errors import RegistryError, WorldError
from maslab.protocol.task_machine import validate_selectors


MOUNT_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
WEB_PRESET_OVERRIDES = {"description", "allowed_by", "allowed_domains", "blocked_domains"}
WEB_MOUNT_KEYS = {
    "type",
    "description",
    "allowed_by",
    "allowed_domains",
    "blocked_domains",
    "allow_private_network",
    "timeout_seconds",
    "max_response_bytes",
}
MCP_MOUNT_KEYS = {
    "type",
    "transport",
    "description",
    "allowed_by",
    "allow_tools",
    "block_tools",
    "timeout_seconds",
    "max_response_bytes",
    "command",
    "env",
    "cwd",
    "url",
    "headers",
    "allowed_domains",
    "blocked_domains",
    "allow_private_network",
}
MAX_REDIRECTS = 5


def normalize_domain_list(raw: Any, label: str) -> list[str]:
    """Validate and normalize domain/hostname patterns for allow/block filtering."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise RegistryError(f"{label} 必须是字符串列表")
    domains: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise RegistryError(f"{label} 项必须是字符串: {item!r}")
        dom = item.strip().lower().lstrip(".").rstrip(".")
        if not dom or "://" in dom or "/" in dom or any(c.isspace() for c in dom):
            raise RegistryError(f"{label} 包含非法域名: {item!r}")
        if dom not in domains:
            domains.append(dom)
    return domains


def host_matches_domain(host: str, domain: str) -> bool:
    """Return True if host equals domain or is a subdomain of domain."""
    h = host.lower().rstrip(".")
    d = domain.lower().lstrip(".").rstrip(".")
    return h == d or h.endswith("." + d)


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    candidates = [ip]
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        candidates.append(ip.ipv4_mapped)
    return any(
        cand.is_private
        or cand.is_loopback
        or cand.is_link_local
        or cand.is_multicast
        or cand.is_reserved
        or cand.is_unspecified
        for cand in candidates
    )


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

    for dom in blocked_domains:
        if host_matches_domain(host, dom):
            raise WorldError("DOMAIN_BLOCKED", f"域名被黑名单拦截: {host}", details={"host": host, "domain": dom})

    ip_literal = None
    if not allow_private_network:
        if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
            raise WorldError("PRIVATE_NETWORK_BLOCKED", f"禁止访问本地或内网主机: {host}", details={"host": host})
        try:
            ip_literal = ipaddress.ip_address(host)
        except ValueError:
            ip_literal = None
        if ip_literal is not None and _is_blocked_ip(ip_literal):
            raise WorldError("PRIVATE_NETWORK_BLOCKED", f"禁止访问内网或回环地址: {host}", details={"host": host})

    if allowed_domains and not any(host_matches_domain(host, dom) for dom in allowed_domains):
        raise WorldError("DOMAIN_NOT_ALLOWED", f"域名不在白名单内: {host}", details={"host": host})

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


def _normalize_string_list(raw: Any, label: str) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise RegistryError(f"{label} 必须是字符串列表")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise RegistryError(f"{label} 项必须是非空字符串")
        val = item.strip()
        if val not in out:
            out.append(val)
    return out


def _normalize_str_dict(raw: Any, label: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RegistryError(f"{label} 必须是键值对象")
    out: dict[str, str] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k.strip() or not isinstance(v, str):
            raise RegistryError(f"{label} 键值必须为字符串")
        out[k.strip()] = v
    return out


def _safe_rel_cwd(value: Any, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value or ":" in value:
        raise RegistryError(f"{label} 必须是安全相对路径")
    parts = value.split("/")
    if any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        raise RegistryError(f"{label} 不允许绝对路径或路径穿越: {value}")
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value:
        raise RegistryError(f"{label} 路径不规范: {value}")
    return path.as_posix()


def _validate_allowed_by(raw: Any, *, groups: set[str] | None, agent_names: set[str] | None, label: str) -> list[str] | None:
    if raw is None:
        return None
    if groups is not None and agent_names is not None:
        return validate_selectors(raw, groups=groups, agent_names=agent_names, label=label)
    if not isinstance(raw, list) or not raw:
        raise RegistryError(f"{label} 必须是非空字符串列表")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or ":" not in item:
            raise RegistryError(f"{label} 选择器格式不合法: {item!r}")
        kind, name = item.split(":", 1)
        if kind not in {"group", "agent"} or not name.strip():
            raise RegistryError(f"{label} 选择器前缀仅支持 group: 或 agent:: {item!r}")
        if item not in out:
            out.append(item)
    return out


def validate_mounts_config(
    raw_mounts: Any,
    *,
    groups: set[str] | None = None,
    agent_names: set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Validate and normalize declarative ``config.world.mounts`` definitions."""
    if raw_mounts is None:
        return {}
    if not isinstance(raw_mounts, dict):
        raise RegistryError("world.mounts 必须是对象")
    normalized: dict[str, dict[str, Any]] = {}
    for name, cfg in raw_mounts.items():
        if not isinstance(name, str) or not MOUNT_NAME_RE.fullmatch(name) or name == "help":
            raise RegistryError(f"world.mounts 名称不合法: {name!r}")
        if not isinstance(cfg, dict):
            raise RegistryError(f"world.mounts.{name} 必须是对象")
        if "preset" in cfg:
            if cfg["preset"] != "web_readonly":
                raise RegistryError(f"world.mounts.{name} 使用了未知 preset")
            overrides = {key: value for key, value in cfg.items() if key != "preset"}
            if overrides.keys() - WEB_PRESET_OVERRIDES:
                raise RegistryError(f"world.mounts.{name}.web_readonly 含不支持的覆写字段")
            cfg = {
                "type": "web",
                "allow_private_network": False,
                "timeout_seconds": RuntimeConfig.world_io_timeout_seconds,
                "max_response_bytes": RuntimeConfig.world_response_max_bytes,
                **overrides,
            }
        mtype = cfg.get("type")
        if mtype not in {"web", "mcp"}:
            raise RegistryError(f"world.mounts.{name}.type 仅支持 web 或 mcp")

        allowed_keys = WEB_MOUNT_KEYS if mtype == "web" else MCP_MOUNT_KEYS
        unknown = set(cfg) - allowed_keys
        if unknown:
            raise RegistryError(f"world.mounts.{name} 包含未知字段: {sorted(unknown)}")

        description = cfg.get("description", "")
        if not isinstance(description, str):
            raise RegistryError(f"world.mounts.{name}.description 必须是字符串")

        allowed_by = _validate_allowed_by(
            cfg.get("allowed_by"),
            groups=groups,
            agent_names=agent_names,
            label=f"world.mounts.{name}.allowed_by",
        )

        timeout = cfg.get("timeout_seconds")
        if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0):
            raise RegistryError(f"world.mounts.{name}.timeout_seconds 必须为正数")
        max_bytes = cfg.get("max_response_bytes")
        if max_bytes is not None and (type(max_bytes) is not int or max_bytes < 1):
            raise RegistryError(f"world.mounts.{name}.max_response_bytes 必须是正整数")

        allowed_domains = normalize_domain_list(cfg.get("allowed_domains"), f"world.mounts.{name}.allowed_domains")
        blocked_domains = normalize_domain_list(cfg.get("blocked_domains"), f"world.mounts.{name}.blocked_domains")
        allow_private = cfg.get("allow_private_network", False)
        if not isinstance(allow_private, bool):
            raise RegistryError(f"world.mounts.{name}.allow_private_network 必须是布尔值")

        entry: dict[str, Any] = {
            "type": mtype,
            "description": description,
        }
        if allowed_by is not None:
            entry["allowed_by"] = allowed_by
        if timeout is not None:
            entry["timeout_seconds"] = float(timeout)
        if max_bytes is not None:
            entry["max_response_bytes"] = int(max_bytes)

        if mtype == "web":
            entry["allowed_domains"] = allowed_domains
            entry["blocked_domains"] = blocked_domains
            entry["allow_private_network"] = allow_private
            normalized[name] = entry
            continue

        transport = cfg.get("transport")
        if transport not in {"stdio", "http"}:
            raise RegistryError(f"world.mounts.{name}.transport 仅支持 stdio 或 http")
        entry["transport"] = transport
        entry["allow_tools"] = _normalize_string_list(cfg.get("allow_tools"), f"world.mounts.{name}.allow_tools")
        entry["block_tools"] = _normalize_string_list(cfg.get("block_tools"), f"world.mounts.{name}.block_tools")

        if transport == "stdio":
            if "url" in cfg or "headers" in cfg:
                raise RegistryError(f"world.mounts.{name} stdio 传输不支持 url/headers")
            raw_cmd = cfg.get("command")
            if not isinstance(raw_cmd, list) or not raw_cmd or any(not isinstance(x, str) or not x for x in raw_cmd):
                raise RegistryError(f"world.mounts.{name}.command 必须是非空字符串列表")
            entry["command"] = list(raw_cmd)
            if "env" in cfg:
                entry["env"] = _normalize_str_dict(cfg.get("env"), f"world.mounts.{name}.env")
            cwd = _safe_rel_cwd(cfg.get("cwd"), f"world.mounts.{name}.cwd")
            if cwd is not None:
                entry["cwd"] = cwd
        else:
            if any(k in cfg for k in ("command", "env", "cwd")):
                raise RegistryError(f"world.mounts.{name} http 传输不支持 command/env/cwd")
            raw_url = cfg.get("url")
            try:
                clean_url = validate_url_target(
                    raw_url,
                    allowed_domains=allowed_domains,
                    blocked_domains=blocked_domains,
                    allow_private_network=allow_private,
                    check_dns=False,
                )
            except WorldError as exc:
                raise RegistryError(f"world.mounts.{name}.url 不合法: {exc}") from exc
            entry["url"] = clean_url
            entry["allowed_domains"] = allowed_domains
            entry["blocked_domains"] = blocked_domains
            entry["allow_private_network"] = allow_private
            if "headers" in cfg:
                entry["headers"] = _normalize_str_dict(cfg.get("headers"), f"world.mounts.{name}.headers")
        normalized[name] = entry
    return normalized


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

    concurrency: Literal["serialized", "concurrent"] = "concurrent"
    read_only: bool = True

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

    @property
    def namespace(self) -> str:
        return self.name

    def initialize(self) -> None:
        return None

    def prompt_summary(self, actor: dict[str, Any] | None = None) -> str:
        if actor is not None and not authorize_actor(self.allowed_by, actor, default_allow=True):
            return ""
        return f"只读外部挂载: {self.name}({self.config['type']})"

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

    def help(self, actor: dict[str, Any]) -> dict[str, Any] | None:
        if not authorize_actor(self.allowed_by, actor, default_allow=True):
            return None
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

    def execute(
        self,
        actor: dict[str, Any],
        op: str,
        params: dict[str, Any],
        *,
        read_only_check: bool = False,
    ) -> OpResult:
        if not authorize_actor(self.allowed_by, actor, default_allow=True):
            raise WorldError("FORBIDDEN", f"当前角色无权访问只读挂载 {self.name}")
        data, audit = self.call(actor, op, params)
        return OpResult(
            data=data,
            mutated=False,
            target_keys=list((audit or {}).get("target_keys") or []),
        )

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

    concurrency: Literal["serialized", "concurrent"] = "concurrent"
    read_only: bool = True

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

    @property
    def namespace(self) -> str:
        return self.name

    def initialize(self) -> None:
        return None

    def prompt_summary(self, actor: dict[str, Any] | None = None) -> str:
        if actor is not None and not authorize_actor(self.allowed_by, actor, default_allow=True):
            return ""
        return f"只读外部挂载: {self.name}({self.config['type']})"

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

    def help(self, actor: dict[str, Any]) -> dict[str, Any] | None:
        if not authorize_actor(self.allowed_by, actor, default_allow=True):
            return None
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

    def execute(
        self,
        actor: dict[str, Any],
        op: str,
        params: dict[str, Any],
        *,
        read_only_check: bool = False,
    ) -> OpResult:
        if not authorize_actor(self.allowed_by, actor, default_allow=True):
            raise WorldError("FORBIDDEN", f"当前角色无权访问只读挂载 {self.name}")
        data, audit = self.call(actor, op, params)
        return OpResult(
            data=data,
            mutated=False,
            target_keys=list((audit or {}).get("target_keys") or []),
        )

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
