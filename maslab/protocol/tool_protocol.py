"""Wire contract for a newline-delimited JSON request and reply on tools.sock."""

LIMIT = 262144
# JSON escaping may use six bytes per byte of world tool output.
WORLD_REPLY_LIMIT = 2 * 1024 * 1024

ACTIONS = ("channels", "read", "send", "list", "create", "transition", "task-schema", "world")
REQUEST_FIELDS = frozenset({
    "action", "task", "transition", "note", "eligible", "channel", "title", "instruction",
    "request_id", "target", "body", "after", "limit", "reply_to", "assignee", "op", "params",
})


def validate_request(request):
    """Peer identity is supplied by the socket transport and cannot appear in a request."""
    if not isinstance(request, dict) or set(request) - REQUEST_FIELDS:
        raise ValueError("不支持的请求字段（身份由进程 UID 决定）")
    if request.get("action") not in ACTIONS:
        raise ValueError(f"不支持的工具动作: {request.get('action')}")
    return request


def success_response(result):
    return {"ok": True, "result": result}


def error_response(exc):
    response = {"ok": False, "error": str(exc)}
    if getattr(exc, "code", None):
        response["code"] = exc.code
    if getattr(exc, "details", None):
        response["details"] = exc.details
    return response
