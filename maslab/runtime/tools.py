"""Task tool transport: Unix peer credentials, never a caller supplied Agent ID."""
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
            if not isinstance(request, dict) or set(request) - {"action", "task", "channel", "title", "instruction", "request_id"}:
                raise ValueError("不支持的请求字段（身份由进程 UID 决定）")
            result = self.server.dispatch(agent_id, request)
            response = {"ok": True, "result": result}
        except Exception as exc:
            response = {"ok": False, "error": str(exc)}
        self.wfile.write((json.dumps(response, ensure_ascii=False) + "\n").encode())


def request(path, payload):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(60)
        client.connect(str(path))
        client.sendall((json.dumps(payload) + "\n").encode())
        with client.makefile("rb") as reader:
            return json.loads(reader.readline(LIMIT + 1))


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Run task tools (identity from Linux UID)")
    parser.add_argument("socket")
    parser.add_argument("action", choices=["list", "claim", "release", "complete", "create"])
    parser.add_argument("target", help="Channel ID for list/create, Task ID otherwise")
    parser.add_argument("--title")
    parser.add_argument("--instruction")
    parser.add_argument("--request-id")
    args = parser.parse_args()
    payload = {"action": args.action, "channel" if args.action in {"list", "create"} else "task": args.target}
    if args.action == "create":
        payload.update(title=args.title, instruction=args.instruction, request_id=args.request_id)
    response = request(args.socket, payload)
    print(json.dumps(response, ensure_ascii=False))
    return 0 if response["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
