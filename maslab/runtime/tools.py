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

LIMIT = 65536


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
            if not isinstance(request, dict) or set(request) - {"action", "task", "channel", "title", "instruction", "request_id", "target", "body", "after", "limit", "reply_to", "assignee"}:
                raise ValueError("不支持的请求字段（身份由进程 UID 决定）")
            result = self.server.dispatch(agent_id, request)
            response = {"ok": True, "result": result}
        except Exception as exc:
            response = {"ok": False, "error": str(exc)}
        try:
            self.wfile.write((json.dumps(response, ensure_ascii=False) + "\n").encode())
        except (BrokenPipeError, ConnectionResetError):
            return


def request(path, payload):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(60)
        client.connect(str(path))
        client.sendall((json.dumps(payload) + "\n").encode())
        with client.makefile("rb") as reader:
            return json.loads(reader.readline(LIMIT + 1))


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
    parser = argparse.ArgumentParser(description="Run collaboration tools (identity from process UID)")
    parser.add_argument("socket")
    parser.add_argument("action", choices=["channels", "read", "send", "list", "claim", "release", "complete", "create"])
    parser.add_argument("target", nargs="?", help="Channel name/ID, Thread ID for read/send, Task ID for task changes")
    parser.add_argument("--title")
    parser.add_argument("--instruction")
    parser.add_argument("--instruction-file", dest="instruction_file")
    parser.add_argument("--request-id")
    parser.add_argument("--message", dest="body")
    parser.add_argument("--message-file", dest="body_file")
    parser.add_argument("--after", type=int, default=0)
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--reply-to")
    parser.add_argument("--assignee")
    args = parser.parse_args(argv)
    if args.action != "channels" and not args.target:
        parser.error("this action requires a target")
    field = "target" if args.action in {"read", "send"} else "channel" if args.action in {"list", "create"} else "task"
    payload = {"action": args.action}
    if args.action != "channels":
        payload[field] = args.target
    if args.action == "create":
        instruction = _read_text_arg(args.instruction, args.instruction_file, "instruction", parser)
        payload.update(title=args.title, instruction=instruction, request_id=args.request_id,
                       reply_to=args.reply_to, assignee=args.assignee)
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
