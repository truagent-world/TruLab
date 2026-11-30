"""Fixed-origin REST operations for controller-owned world services."""
from __future__ import annotations

import base64
import binascii
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from maslab.app.registry import RegistryError
from maslab.app.task_machine import actor_matches_selector
from maslab.app.world_mounts import MOUNT_NAME_RE, WorldError, _validate_allowed_by


_CONFIG_KEYS = {
    "type", "base_url", "description", "timeout_seconds", "max_response_bytes",
    "ops", "role_credentials",
}
_OP_KEYS = {"name", "method", "path_template", "mutating", "allowed_by"}
_METHODS = {"GET", "HEAD", "POST", "PATCH", "PUT", "DELETE"}
_READ_METHODS = {"GET", "HEAD"}
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_SEGMENT = re.compile(r"[A-Za-z0-9_.~-]+")
_SECRET_REF = re.compile(r"(?:env:[A-Za-z_][A-Za-z0-9_]{0,127}|key:[A-Za-z0-9_][A-Za-z0-9_-]{0,127})")
_HEADER_NAMES = {"authorization": "Authorization", "cookie": "Cookie", "x-api-key": "X-API-Key"}
_PRIVATE_FIELDS = re.compile(r"authorization|cookie|password|passwd|secret|token|api[_-]?key|session[_-]?id", re.I)


def _valid_path(path, *, template=False):
    if not path or path == "/":
        return True
    if not path.startswith("/") or "//" in path:
        return False
    segments = path.strip("/").split("/")
    return all(
        part not in {".", ".."} and
        (_SEGMENT.fullmatch(part) or (template and _PLACEHOLDER.fullmatch(part)))
        for part in segments
    )


def _base_url(value, *, authenticated):
    if not isinstance(value, str) or not value.isascii() or any(c.isspace() or ord(c) < 32 for c in value):
        raise RegistryError("Invalid http_api base_url")
    try:
        parts = urlsplit(value)
        host, port = parts.hostname, parts.port
        if parts.scheme not in {"http", "https"} or not host or port == 0:
            raise ValueError
        if any(c in value for c in ("@", "#", "?", "\\", "%")) or not _valid_path(parts.path):
            raise ValueError
        authority = f"[{host}]" if ":" in host else host
        if port is not None:
            authority += f":{port}"
        if parts.netloc.lower() != authority:
            raise ValueError
        if ":" in host:
            ipaddress.IPv6Address(host)
        elif not re.fullmatch(r"[A-Za-z0-9.-]+", host):
            raise ValueError
        if authenticated and parts.scheme == "http" and host != "localhost":
            if not ipaddress.ip_address(host).is_loopback:
                raise ValueError
    except ValueError:
        raise RegistryError("Invalid http_api base_url or insecure credential transport") from None
    return value.rstrip("/")


def validate_http(config, *, groups=None, agent_names=None):
    """Validate all request capabilities before the package is accepted."""
    if not isinstance(config, dict) or config.keys() - _CONFIG_KEYS or config.get("type") != "http_api":
        raise RegistryError("Invalid http_api service configuration")
    credentials = config.get("role_credentials", {})
    if not isinstance(credentials, dict):
        raise RegistryError("role_credentials must be a selector mapping")
    bindings = {}
    for selector, headers in credentials.items():
        try:
            _validate_allowed_by([selector], groups=groups, agent_names=agent_names, label="role_credentials")
        except RegistryError:
            raise RegistryError("Invalid HTTP credential role selector") from None
        if not isinstance(headers, dict) or not headers:
            raise RegistryError("role_credentials requires header references")
        binding = {}
        for header, ref in headers.items():
            canonical = _HEADER_NAMES.get(str(header).lower())
            if (not canonical or canonical in binding or not isinstance(ref, str)
                    or not _SECRET_REF.fullmatch(ref)):
                raise RegistryError("Invalid credential header or secret reference")
            binding[canonical] = ref
        bindings[selector] = binding

    ops = config.get("ops")
    if not isinstance(ops, list) or not ops:
        raise RegistryError("http_api ops must be a non-empty list")
    names = set()
    normalized = []
    for op in ops:
        if not isinstance(op, dict) or op.keys() != _OP_KEYS:
            raise RegistryError("Invalid http_api operation fields")
        name, method, path = op["name"], op["method"], op["path_template"]
        if not isinstance(name, str) or not MOUNT_NAME_RE.fullmatch(name) or name in names:
            raise RegistryError("Invalid or duplicate http_api operation name")
        if not isinstance(method, str) or method not in _METHODS or type(op["mutating"]) is not bool:
            raise RegistryError("Invalid http_api method or mutating flag")
        if not op["mutating"] and method not in _READ_METHODS:
            raise RegistryError("Unsafe HTTP method cannot be declared read-only")
        if not isinstance(path, str) or not path.startswith("/") or not _valid_path(path, template=True):
            raise RegistryError("Invalid http_api path_template")
        allowed = _validate_allowed_by(op["allowed_by"], groups=groups, agent_names=agent_names,
                                       label="http_api allowed_by")
        if not allowed:
            raise RegistryError("http_api operation requires allowed_by selectors")
        names.add(name)
        normalized.append({**op, "allowed_by": allowed})

    timeout = config.get("timeout_seconds", 15)
    limit = config.get("max_response_bytes", 65536)
    if type(timeout) not in (int, float) or not 0 < timeout <= 120:
        raise RegistryError("http_api timeout_seconds must be between 0 and 120 seconds")
    if type(limit) is not int or not 0 < limit <= 262144:
        raise RegistryError("http_api max_response_bytes must be between 1 and 262144")
    description = config.get("description", "")
    if not isinstance(description, str):
        raise RegistryError("http_api description must be a string")
    return {
        "type": "http_api", "base_url": _base_url(config.get("base_url"), authenticated=bool(bindings)),
        "description": description, "timeout_seconds": timeout, "max_response_bytes": limit,
        "ops": normalized, "role_credentials": bindings,
    }


def _local_secret(name):
    """Read an owner-only platform secret without following any filesystem links."""
    if not isinstance(name, str) or not _SECRET_REF.fullmatch("key:" + name):
        raise ValueError("Invalid local secret name")
    directory = Path.home() / ".config" / "maslab" / "service-secrets"
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for component in directory.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError
        secret_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(secret_fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (info.st_uid != os.geteuid() or info.st_mode & 0o077 or not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1 or info.st_size > 8192):
                raise ValueError
            return stream.read(8193).decode("ascii").removesuffix("\n")
    finally:
        os.close(fd)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _protected_values(headers):
    values = set(headers.values())
    for key, value in headers.items():
        if key == "Cookie":
            for item in value.split(";"):
                token = item.partition("=")[2].strip()
                values.update((token, token.strip('"')))
        if key == "Authorization":
            scheme, _, token = value.partition(" ")
            if token:
                values.add(token)
                if scheme.lower() == "basic":
                    try:
                        decoded = base64.b64decode(token, validate=True).decode()
                        values.update((decoded, decoded.partition(":")[2]))
                    except (ValueError, binascii.Error):
                        pass
    return {value for value in values if value}


def _response_body(raw, headers):
    text = raw.decode("utf-8", "replace")
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        if _PRIVATE_FIELDS.search(text):
            return "[redacted]"
        data = text
    # Compare decoded strings as well as raw text so JSON escaping cannot reveal a header.
    sensitive = _protected_values(headers)

    def scrub(value):
        if isinstance(value, dict):
            return {str(scrub(k)): "[redacted]" if _PRIVATE_FIELDS.search(k) else scrub(v)
                    for k, v in value.items()}
        if isinstance(value, list):
            return [scrub(v) for v in value]
        if any(secret in str(value) for secret in sensitive):
            return "[redacted]"
        return value

    try:
        return scrub(data)
    except RecursionError:
        return "[redacted]"


class HttpApiService:
    def __init__(self, name, config, *, run_dir, opener=None, secret_resolver=None):
        if not isinstance(name, str) or not MOUNT_NAME_RE.fullmatch(name):
            raise RegistryError("Invalid HTTP service name")
        self.name = name
        self.config = validate_http(config)
        self.ops = {op["name"]: op for op in self.config["ops"]}
        self.opener = opener
        self.secret_resolver = secret_resolver or _local_secret

    def initialize(self):
        pass

    def close(self):
        pass

    def teardown(self):
        pass

    def snapshot(self):
        return {"type": "http_api", "operations": len(self.ops)}

    def is_mutating(self, op):
        if op not in self.ops:
            raise WorldError("UNKNOWN_OP", "Unknown HTTP operation")
        return self.ops[op]["mutating"]

    def _allowed(self, actor, op):
        return bool(actor.get("is_system") or any(actor_matches_selector(s, actor=actor)
                                                  for s in op["allowed_by"]))

    def _binding(self, actor):
        if actor.get("is_system"):
            return {}
        bindings = self.config["role_credentials"]
        direct = f"agent:{actor.get('name')}"
        if direct in bindings:
            return bindings[direct]
        matches = [headers for sel, headers in bindings.items()
                   if sel.startswith("group:") and actor_matches_selector(sel, actor=actor)]
        if matches and any(headers != matches[0] for headers in matches[1:]):
            raise WorldError("FORBIDDEN", "Ambiguous HTTP credential binding")
        return matches[0] if matches else {}

    def help(self, actor):
        try:
            self._binding(actor)
            visible = [op for op in self.ops.values() if self._allowed(actor, op)]
        except WorldError:
            visible = []
        return {
            "type": "http_api", "description": self.config["description"],
            "ops": [f"{self.name}.{op['name']}" for op in visible],
            "parameters": {f"{self.name}.{op['name']}": {
                "path": _PLACEHOLDER.findall(op["path_template"]), "query": "optional object",
                **({"body": "optional JSON"} if op["method"] not in _READ_METHODS else {}),
                "mutating": op["mutating"],
            } for op in visible},
        }

    def _headers(self, actor):
        refs = self._binding(actor)
        headers = {}
        try:
            for header, ref in refs.items():
                kind, name = ref.split(":", 1)
                value = os.environ[name] if kind == "env" else self.secret_resolver(name)
                if not isinstance(value, str) or not value or len(value) > 8192 or not all(
                    32 <= ord(c) < 127 for c in value
                ):
                    raise ValueError
                headers[header] = value
        except Exception:
            raise WorldError("CREDENTIAL_UNAVAILABLE", "HTTP service credential unavailable") from None
        return headers

    def _request(self, op, params, headers):
        if not isinstance(params, dict) or params.keys() - {"path", "query", "body"}:
            raise WorldError("BAD_REQUEST", "Unexpected HTTP parameters")
        path = op["path_template"]
        values = params.get("path", {})
        if not isinstance(values, dict) or set(_PLACEHOLDER.findall(path)) != values.keys():
            raise WorldError("BAD_REQUEST", "HTTP path parameters do not match the operation")
        for key, value in values.items():
            if type(value) not in (int, str):
                raise WorldError("BAD_REQUEST", "Invalid HTTP path segment")
            value = str(value)
            if (not value or value in {".", ".."} or any(c in "/\\%" or ord(c) < 32 for c in value)
                    or not value.isprintable()):
                raise WorldError("BAD_REQUEST", "Invalid HTTP path segment")
            path = path.replace("{" + key + "}", quote(value, safe=""))
        url = self.config["base_url"] + path
        query = params.get("query", {})
        if not isinstance(query, dict) or not all(isinstance(k, str) and type(v) in (str, int, float, bool)
                                                  for k, v in query.items()):
            raise WorldError("BAD_REQUEST", "HTTP query must contain scalar values")
        if query:
            url += "?" + urlencode(query)
        data = None
        req_headers = {"Accept": "application/json", **headers}
        if "body" in params:
            if op["method"] in _READ_METHODS:
                raise WorldError("BAD_REQUEST", "Read operations cannot include a request body")
            try:
                data = json.dumps(params["body"], allow_nan=False).encode("utf-8")
            except (TypeError, ValueError, RecursionError):
                raise WorldError("BAD_REQUEST", "Invalid JSON request body") from None
            req_headers["Content-Type"] = "application/json"
        return Request(url, data=data, headers=req_headers, method=op["method"])

    def call(self, actor, op, params):
        mutated = self.is_mutating(op)
        operation = self.ops[op]
        if not self._allowed(actor, operation):
            raise WorldError("FORBIDDEN", "HTTP operation unavailable")
        headers = self._headers(actor)
        try:
            request = self._request(operation, params, headers)
        except UnicodeError:
            raise WorldError("BAD_REQUEST", "Invalid encoding in HTTP parameters") from None
        open_request = self.opener or build_opener(ProxyHandler({}), _NoRedirect()).open
        limit = self.config["max_response_bytes"]
        try:
            with open_request(request, timeout=self.config["timeout_seconds"]) as reply:
                if hasattr(reply, "geturl") and reply.geturl() != request.full_url:
                    raise WorldError("HTTP_ERROR", "HTTP redirects are disabled")
                status = reply.status
                if not 200 <= status < 300:
                    raise WorldError("HTTP_ERROR", "HTTP operation failed", details={"status": status})
                raw = reply.read(limit + 1)
        except WorldError:
            raise
        except HTTPError as exc:
            exc.close()
            raise WorldError("HTTP_ERROR", "HTTP operation failed", details={"status": exc.code}) from None
        except Exception:
            raise WorldError("HTTP_ERROR", "HTTP service request failed") from None
        # An upstream write may have succeeded even when its reply exceeds the limit.
        oversized = len(raw) > limit
        result = {"status": status, "body": None if oversized else _response_body(raw, headers)}
        if oversized:
            result["truncated"] = True
        return result, {"mutated": mutated, "target_keys": [f"{self.name}.{op}"] if mutated else []}
