from __future__ import annotations

import argparse
from pathlib import Path

from maslab.raft_session import run_raft_chat


def main() -> None:
    parser = argparse.ArgumentParser(description="Shared-context session on the local Raft server")
    sub = parser.add_subparsers(dest="command", required=True)
    chat = sub.add_parser("chat", help="Create channels and agents on the local Raft server")
    chat.add_argument("--trace", type=Path, default=Path("traces/chat.jsonl"))
    chat.add_argument("--timeout", type=float, default=None, help="Per-harness seconds; omit for no limit")
    args = parser.parse_args()
    if args.command == "chat":
        run_raft_chat(args.trace, args.timeout)


if __name__ == "__main__":
    main()
