"""Offline world configuration, filesystem paths and HTTP domain policy."""
from __future__ import annotations

import ipaddress
from pathlib import Path, PurePosixPath
import re
from typing import Any
import unicodedata

from maslab.protocol.errors import RegistryError, WorldError
from maslab.protocol.task_machine import validate_selectors


DEFAULT_WORLD_IO_TIMEOUT_SECONDS = 15.0
DEFAULT_WORLD_RESPONSE_MAX_BYTES = 64_000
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


def validate_host_rules(host: str, *, allowed_domains, blocked_domains, allow_private_network):
    """Apply domain and IP-literal restrictions without performing DNS lookups."""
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
    return ip_literal


_HTTP_AUTHORITY = re.compile(r"https?://([^/?#]+)", re.ASCII | re.IGNORECASE)
_LEADING_URL_CONTROLS = "".join(map(chr, range(33)))
_REMOVE_URL_WHITESPACE = str.maketrans("", "", "\t\r\n")
_AUTHORITY_DELIMITERS = str.maketrans("", "", "@:#?")


def _http_hostname(target: str) -> str:
    """Extract the HTTP hostname used by the transport's URL policy, without network imports."""
    syntax = target.lstrip(_LEADING_URL_CONTROLS).translate(_REMOVE_URL_WHITESPACE)
    match = _HTTP_AUTHORITY.match(syntax)
    if not match:
        raise WorldError("INVALID_URL", "仅允许有效的 HTTP(S) URL")
    authority = match[1]
    if not authority.isascii():
        # Reject delimiters introduced by normalization anywhere in the authority.
        normalized = unicodedata.normalize("NFKC", authority.translate(_AUTHORITY_DELIMITERS))
        if any(c in "/?#@:" for c in normalized):
            raise WorldError("INVALID_URL", "URL 主机不合法")

    host_port = authority.rpartition("@")[2]
    host = host_port.partition(":")[0]
    if "[" in authority or "]" in authority:
        if "[" not in authority or "]" not in authority:
            raise WorldError("INVALID_URL", "IPv6 地址不合法")
        prefix, bracket, tail = host_port.partition("[")
        if bracket:
            host, _, suffix = tail.partition("]")
            if prefix or (suffix and not suffix.startswith(":")):
                raise WorldError("INVALID_URL", "IPv6 地址不合法")
        if not re.fullmatch(r"v[0-9A-Fa-f]+\..+", host):
            try:
                ipaddress.IPv6Address(host)
            except ValueError:
                raise WorldError("INVALID_URL", "IPv6 地址不合法") from None
    if not host:
        raise WorldError("INVALID_URL", "URL 缺少主机")
    # Domain checks depend on the hostname only. The transport interprets the port.
    return host.lower().rstrip(".")


def validate_static_url(url: Any, *, allowed_domains, blocked_domains, allow_private_network) -> str:
    """Check a configured HTTP(S) endpoint without resolving names or opening connections."""
    if not isinstance(url, str) or not url.strip():
        raise WorldError("INVALID_URL", "url 必须是非空 HTTP(S) URL")
    target = url.strip()
    validate_host_rules(_http_hostname(target), allowed_domains=allowed_domains,
                        blocked_domains=blocked_domains, allow_private_network=allow_private_network)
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
            cfg = {"type": "web", "allow_private_network": False,
                   "timeout_seconds": DEFAULT_WORLD_IO_TIMEOUT_SECONDS,
                   "max_response_bytes": DEFAULT_WORLD_RESPONSE_MAX_BYTES, **overrides}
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
                clean_url = validate_static_url(
                    raw_url,
                    allowed_domains=allowed_domains,
                    blocked_domains=blocked_domains,
                    allow_private_network=allow_private,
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


WORLD_DIR = "world"
ALLOWED_WORLD_KEYS = {"handler", "db", "database", "description", "settings", "expose_to_agents", "mounts"}


def _safe_world_rel(value, label: str) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value or ":" in value or len(value) > 1024:
        raise RegistryError(f"{label} 必须是相对 POSIX 路径")
    parts = value.split("/")
    if any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        raise RegistryError(f"{label} 不允许绝对路径、隐藏文件或路径穿越: {value}")
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value:
        raise RegistryError(f"{label} 路径不规范: {value}")
    if parts[0] != WORLD_DIR or len(parts) < 2:
        raise RegistryError(f"{label} 必须位于 {WORLD_DIR}/ 目录内: {value}")
    return path


def _check_under(path: Path, root: Path) -> None:
    root = root.absolute()
    path = path.absolute()
    if root.is_symlink() or not path.is_relative_to(root):
        raise RegistryError("世界文件路径越出授权目录或使用符号链接")
    for part in [path, *path.parents]:
        if part == root:
            break
        if part.is_symlink():
            raise RegistryError("世界文件路径不允许符号链接")
    if not path.resolve().is_relative_to(root.resolve()):
        raise RegistryError("世界文件路径越出授权目录")


def _database_config(raw, template: Path, *, groups=None, agent_names=None) -> dict:
    if not isinstance(raw, dict) or set(raw) - {"engine", "seed_sql", "db", "tables"}:
        raise RegistryError("world.database 字段不合法")
    if raw.get("engine", "sqlite") != "sqlite":
        raise RegistryError("world.database.engine 仅支持 sqlite")
    sources = raw.keys() & {"seed_sql", "db"}
    if len(sources) != 1:
        raise RegistryError("world.database 需要指定 seed_sql 或 db 其中之一")
    source = next(iter(sources))
    rel = _safe_world_rel(raw[source], f"world.database.{source}")
    path = template / rel
    _check_under(path, template / WORLD_DIR)
    suffix = ".sql" if source == "seed_sql" else ".sqlite"
    if rel.suffix.lower() != suffix or not path.is_file():
        raise RegistryError(f"world.database.{source} 需要已有的 {suffix} 文件")

    tables = raw.get("tables")
    if not isinstance(tables, dict) or not tables:
        raise RegistryError("world.database.tables 必须是非空对象")
    normalized = {}
    seen = set()
    for name, table in tables.items():
        if not isinstance(name, str) or not name or "\x00" in name:
            raise RegistryError("world.database.tables 表名不合法")
        folded = name.casefold()
        if folded.startswith("sqlite_") or folded in seen:
            raise RegistryError(f"world.database.tables 表名保留或重复: {name!r}")
        seen.add(folded)
        if not isinstance(table, dict) or set(table) - {"read_by", "write_by", "version_column"}:
            raise RegistryError(f"world.database.tables.{name} 字段不合法")
        entry = {}
        for key in ("read_by", "write_by"):
            selectors = table.get(key, [])
            label = f"world.database.tables.{name}.{key}"
            if not isinstance(selectors, list):
                raise RegistryError(f"{label} 必须是选择器列表")
            entry[key] = _validate_allowed_by(
                selectors, groups=groups, agent_names=agent_names, label=label,
            ) if selectors else []
        if "version_column" in table:
            col = table["version_column"]
            if not isinstance(col, str) or not col or "\x00" in col:
                raise RegistryError(f"world.database.tables.{name}.version_column 列名不合法")
            entry["version_column"] = col
        normalized[name] = entry
    return {"engine": "sqlite", source: rel.as_posix(), "tables": normalized}


def validate_world_config(
    world_cfg,
    template: Path,
    *,
    groups: set[str] | None = None,
    agent_names: set[str] | None = None,
) -> dict | None:
    """Validate optional ``config.world`` declaration in a scenario template."""
    if world_cfg is None:
        return None
    if not isinstance(world_cfg, dict) or set(world_cfg) - ALLOWED_WORLD_KEYS:
        raise RegistryError("config.world 字段不合法")

    handler_rel = None
    if world_cfg.get("handler") is not None:
        handler_rel = _safe_world_rel(world_cfg.get("handler"), "world.handler")
        handler_file = template / handler_rel
        _check_under(handler_file, template / WORLD_DIR)
        if not handler_file.is_file():
            raise RegistryError(f"world.handler 文件不存在: {handler_rel}")

    db_rel = None
    if world_cfg.get("db") is not None:
        if handler_rel is None:
            raise RegistryError("声明 world.db 时必须同时声明 world.handler")
        db_rel = _safe_world_rel(world_cfg.get("db"), "world.db")
        db_file = template / db_rel
        _check_under(db_file, template / WORLD_DIR)
        if not db_file.is_file():
            raise RegistryError(f"world.db 文件不存在: {db_rel}")

    mounts = validate_mounts_config(world_cfg.get("mounts"), groups=groups, agent_names=agent_names)
    database = None
    if world_cfg.get("database") is not None:
        if handler_rel is not None or db_rel is not None or "db" in mounts:
            raise RegistryError("world.database 不能与手写 handler、顶层 db 或名为 db 的挂载同时使用")
        database = _database_config(world_cfg["database"], template, groups=groups, agent_names=agent_names)
    if handler_rel is None and database is None and not mounts:
        raise RegistryError("config.world 至少需要声明 handler、database 或 mounts")

    description = world_cfg.get("description", "")
    if not isinstance(description, str):
        raise RegistryError("world.description 必须是字符串")
    settings = world_cfg.get("settings", {})
    if not isinstance(settings, dict):
        raise RegistryError("world.settings 必须是对象")
    expose_to_agents = world_cfg.get("expose_to_agents", True)
    if not isinstance(expose_to_agents, bool):
        raise RegistryError("world.expose_to_agents 必须是布尔值")

    result = {
        "handler": handler_rel.as_posix() if handler_rel else None,
        "db": db_rel.as_posix() if db_rel else None,
        "description": description,
        "settings": settings,
        "expose_to_agents": expose_to_agents,
    }
    if database is not None:
        result["database"] = database
    if mounts:
        result["mounts"] = mounts
    return result
