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
    from maslab.protocol import tool_protocol
else:
    # Isolated Python cannot import the checkout. Load only the exact companion file.
    from runpy import run_path
    from types import SimpleNamespace

    directory = Path(__file__).resolve().parent
    if directory.parts[-2:] == ("maslab", "runtime"):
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
                raise ValueError("请求过长或不完整")
            request = json.loads(raw)
            if not isinstance(request, dict) or set(request) - tool_protocol.REQUEST_FIELDS:
                raise ValueError("不支持的请求字段（身份由进程 UID 决定）")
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
                raise ValueError("响应过长或不完整")
            return json.loads(raw)


def _read_text_arg(inline: str | None, file_path: str | None, label: str, parser) -> str | None:
    if inline is not None and file_path is not None:
        parser.error(f"cannot combine --{label} and --{label}-file")
    if file_path is None:
        return inline
    if file_path == "-":
        return sys.stdin.read()
    return Path(file_path).read_text(encoding="utf-8")


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Run collaboration and world tools (identity from process UID)")
    parser.add_argument("socket")
    parser.add_argument("action", choices=tool_protocol.ACTIONS)
    parser.add_argument("target", nargs="?", help="Channel name/ID, Thread ID, Task ID, or world op name")
    parser.add_argument("verb", nargs="?", help="Task transition action name (for `transition <task-id> <verb>`)")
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
    parser.add_argument("--reply-to")
    parser.add_argument("--assignee")
    parser.add_argument("--note")
    parser.add_argument("--eligible", action="append", default=[])
    args = parser.parse_args(argv)
    if args.action not in {"channels", "task-schema"} and not args.target:
        parser.error("this action requires a target")
    if args.action == "world":
        raw_params = _read_text_arg(args.params, args.params_file, "params", parser)
        if raw_params is None or not raw_params.strip():
            parsed_params = {}
        else:
            try:
                parsed_params = json.loads(raw_params)
            except ValueError as exc:
                parser.error(f"invalid JSON for --params/--params-file: {exc}")
            if not isinstance(parsed_params, dict):
                parser.error("--params/--params-file must decode to a JSON object")
        payload = {"action": "world", "op": args.target, "params": parsed_params}
    elif args.action == "task-schema":
        payload = {"action": "task-schema"}
    elif args.action == "transition":
        if not args.verb:
            parser.error("transition requires <task-id> <action>")
        if args.assignee is not None:
            parser.error("transition does not accept --assignee")
        payload = {
            "action": "transition",
            "task": args.target,
            "transition": args.verb,
            "note": args.note,
        }
    else:
        field = "target" if args.action in {"read", "send"} else "channel" if args.action in {"list", "create"} else "task"
        payload = {"action": args.action}
        if args.action != "channels":
            payload[field] = args.target
        if args.action == "create":
            instruction = _read_text_arg(args.instruction, args.instruction_file, "instruction", parser)
            eligible = [item.strip() for raw in (args.eligible or []) for item in raw.split(",") if item.strip()]
            payload.update(title=args.title, instruction=instruction, request_id=args.request_id,
                           reply_to=args.reply_to, assignee=args.assignee, eligible=eligible or None)
        elif args.action == "read":
            payload.update(after=args.after, limit=args.limit)
        elif args.action == "send":
            body = _read_text_arg(args.body, args.body_file, "message", parser)
            payload.update(body=body, request_id=args.request_id)
    response = request(args.socket, payload)
    print(json.dumps(response, ensure_ascii=False))
    return 0 if response["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
