"""Collaboration tools authenticated by Unix peer credentials, never a caller ID."""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import socketserver
import struct
import sys
import threading

if __package__:
    from trulab.protocol import tool_protocol
else:
    # Isolated Python cannot import the checkout. Load only the exact companion file.
    from runpy import run_path
    from types import SimpleNamespace

    directory = Path(__file__).resolve().parent
    if directory.parts[-2:] == ("trulab", "runtime"):
        contract = directory.parent / "protocol/tool_protocol.py"
    else:
        contract = directory / "tool_protocol.py"
    tool_protocol = SimpleNamespace(**run_path(str(contract)))

LIMIT = tool_protocol.LIMIT
WORLD_REPLY_LIMIT = tool_protocol.WORLD_REPLY_LIMIT


class TaskServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, path: Path, identify, dispatch):
        self.identify = identify
        self.dispatch = dispatch
        self.path = path
        path.unlink(missing_ok=True)  # protected by the Run controller lease
        super().__init__(str(path), Handler)
        os.chmod(path, 0o666)  # SO_PEERCRED is the authorization boundary
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def close(self):
        self.shutdown()
        self.server_close()
        self.path.unlink(missing_ok=True)


def peer_uid(connection):
    if sys.platform == 'darwin':
        import ctypes
        libc=ctypes.CDLL(None,use_errno=True)
        uid,gid=ctypes.c_uint(),ctypes.c_uint()
        getpeer=libc.getpeereid
        getpeer.argtypes=[ctypes.c_int,ctypes.POINTER(ctypes.c_uint),ctypes.POINTER(ctypes.c_uint)]
        getpeer.restype=ctypes.c_int
        if getpeer(connection.fileno(),ctypes.byref(uid),ctypes.byref(gid)) != 0:
            raise OSError(ctypes.get_errno(),'Unable to authenticate Unix peer')
        return uid.value
    if not hasattr(socket,'SO_PEERCRED'):
        raise RuntimeError('Authenticated Unix peer credentials are unavailable on this OS')
    _pid,uid,_gid=struct.unpack('3i',connection.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
    return uid


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(10)
        try:
            uid = peer_uid(self.connection)
            agent_id = self.server.identify(uid)
            raw = self.rfile.readline(LIMIT + 1)
            if len(raw) > LIMIT or not raw.endswith(b"\n"):
                raise ValueError("Request is too long or incomplete")
            request = json.loads(raw)
            if not isinstance(request, dict) or set(request) - tool_protocol.REQUEST_FIELDS:
                raise ValueError("Unsupported request fields (identity is derived from the process UID)")
            result = self.server.dispatch(agent_id, request)
            response = {"ok": True, "result": result}
        except Exception as exc:
            response = {"ok": False, "error": str(exc)}
            if getattr(exc, "code", None):
                response["code"] = exc.code
            if getattr(exc, "details", None):
                response["details"] = exc.details
        try:
            self.wfile.write((json.dumps(response, ensure_ascii=False) + "\n").encode())
        except (BrokenPipeError, ConnectionResetError):
            return


def request(path, payload):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(60)
        client.connect(str(path))
        client.sendall((json.dumps(payload) + "\n").encode())
        limit = LIMIT
        if isinstance(payload, dict) and payload.get("action") == "world":
            # A container command may legitimately take up to 30 minutes, plus startup.
            client.settimeout(40 * 60)
            limit = WORLD_REPLY_LIMIT
        with client.makefile("rb") as reader:
            raw = reader.readline(limit + 1)
            if len(raw) > limit or not raw.endswith(b"\n"):
                raise ValueError("Response is too long or incomplete")
            return json.loads(raw)


def _read_text_arg(inline: str | None, file_path: str | None, label: str, parser) -> str | None:
    if inline is not None and file_path is not None:
        parser.error("cannot combine --%s and --%s-file" % (label, label))
    if file_path is None:
        return inline
    if file_path == "-":
        return sys.stdin.read()
    return Path(file_path).read_text(encoding="utf-8")


def _csv_items(values: list[str]) -> list[str]:
    items = []
    for raw in values or []:
        for item in raw.split(","):
            text = item.strip()
            if text:
                items.append(text)
    return items


def _require(value: str | None, message: str, parser) -> str:
    if value is None or not str(value).strip():
        parser.error(message)
    return str(value)


def parse_invocation(argv=None):
    """Return ``(socket, payload)`` for a v3 tools CLI invocation."""
    import argparse
    parser = argparse.ArgumentParser(description="Run collaboration and world tools (identity from process UID)")
    parser.add_argument("socket")
    parser.add_argument("action", choices=tool_protocol.ACTIONS)
    parser.add_argument("target", nargs="?")
    parser.add_argument("verb", nargs="?")
    parser.add_argument("--title")
    parser.add_argument("--instruction")
    parser.add_argument("--instruction-file", dest="instruction_file")
    parser.add_argument("--request-id")
    parser.add_argument("--message", dest="body")
    parser.add_argument("--message-file", dest="body_file")
    parser.add_argument("--params", dest="params")
    parser.add_argument("--params-file", dest="params_file")
    parser.add_argument("--after", type=int, default=0)
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--assignee")
    parser.add_argument("--note")
    parser.add_argument("--eligible", action="append", default=[])
    parser.add_argument("--topic")
    parser.add_argument("--members", action="append", default=[])
    parser.add_argument("--tags", action="append", default=[])
    parser.add_argument("--template")
    parser.add_argument("--status")
    parser.add_argument("--phase")
    parser.add_argument("--eligible-only", action="store_true")
    args = parser.parse_args(argv)
    no_target = {"channels", "channel-open", "list", "create", "task-schema"}
    if args.action in no_target and (args.target or args.verb):
        parser.error("%s does not take a positional target" % args.action)
    if args.action in {"read", "send", "world"} and not args.target:
        parser.error("this action requires a target")
    if args.action in {"read", "send", "world"} and args.verb:
        parser.error("%s does not take a verb" % args.action)
    if args.action == "world":
        raw_params = _read_text_arg(args.params, args.params_file, "params", parser)
        if raw_params is None or not str(raw_params).strip():
            parsed_params = {}
        else:
            try:
                parsed_params = json.loads(raw_params)
            except ValueError as exc:
                parser.error("invalid JSON for --params/--params-file: %s" % exc)
            if not isinstance(parsed_params, dict):
                parser.error("--params/--params-file must decode to a JSON object")
        payload = {"action": "world", "op": args.target, "params": parsed_params}
    elif args.action == "task-schema":
        payload = {"action": "task-schema"}
    elif args.action == "channels":
        payload = {"action": "channels"}
    elif args.action == "channel-open":
        members = _csv_items(args.members)
        if not members:
            parser.error("channel-open requires --members")
        payload = {
            "action": "channel-open",
            "topic": _require(args.topic, "channel-open requires --topic", parser),
            "members": members,
            "request_id": _require(args.request_id, "channel-open requires --request-id", parser),
        }
    elif args.action == "read":
        payload = {"action": "read", "target": args.target, "after": args.after, "limit": args.limit}
    elif args.action == "send":
        body = _read_text_arg(args.body, args.body_file, "message", parser)
        if body is None:
            parser.error("send requires --message or --message-file")
        payload = {
            "action": "send",
            "target": args.target,
            "body": body,
            "request_id": _require(args.request_id, "send requires --request-id", parser),
        }
    elif args.action == "list":
        payload = {"action": "list"}
        filters = {}
        if args.status:
            filters["status"] = args.status
        if args.phase:
            filters["phase"] = args.phase
        if args.eligible_only:
            filters["eligible_only"] = True
        if filters:
            payload["params"] = filters
    elif args.action == "create":
        eligible = _csv_items(args.eligible)
        if args.assignee and eligible:
            parser.error("--assignee and --eligible are mutually exclusive")
        instruction = _read_text_arg(args.instruction, args.instruction_file, "instruction", parser)
        if instruction is None:
            parser.error("create requires --instruction or --instruction-file")
        payload = {
            "action": "create",
            "title": _require(args.title, "create requires --title", parser),
            "instruction": instruction,
            "request_id": _require(args.request_id, "create requires --request-id", parser),
        }
        if args.assignee:
            payload["assignee"] = args.assignee
        if eligible:
            payload["eligible"] = eligible
        tags = _csv_items(args.tags)
        if tags:
            payload["tags"] = tags
        if args.template:
            payload["template"] = args.template
    elif args.action == "transition":
        if not args.target or not args.verb:
            parser.error("transition requires <task-id> <verb>")
        payload = {"action": "transition", "task": args.target, "transition": args.verb}
        if args.note is not None:
            payload["note"] = args.note
    else:
        parser.error("unsupported action")
    unknown = set(payload) - tool_protocol.REQUEST_FIELDS
    if unknown:
        parser.error("unsupported request fields: %s" % ", ".join(sorted(unknown)))
    return args.socket, payload


def main(argv=None):
    socket_path, payload = parse_invocation(argv)
    response = request(socket_path, payload)
    print(json.dumps(response, ensure_ascii=False))
    return 0 if response["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
