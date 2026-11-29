#!/usr/bin/env python3
"""Offline diagnostic evaluator for the warehouse_v2 multi-agent scenario.

Reads trace events (merged.json / events JSON / JSONL) and optional Run disk
artifacts, checks race, consistency, deadlock, and performance invariants,
and outputs verdicts.json + diagnosis.md without modifying maslab runtime code.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
import math
from pathlib import Path
import re
import sys
from typing import Any


READ_TOOLS = {"read", "read_file", "file_read"}
WRITE_TOOLS = {
    "write",
    "write_file",
    "file_write",
    "edit",
    "patch",
    "apply_patch",
    "delete",
    "delete_file",
    "file_delete",
}
FULL_WRITE_TOOLS = {"write", "write_file", "file_write"}
BOARD_FILES = {"capacity_board.md", "stock_ledger.md"}
DELIVERABLE_FILES = {
    "booking_handoff.md",
    "customer_replies.md",
    "inventory_reconciliation.json",
}
TRACKED_FILES = BOARD_FILES | DELIVERABLE_FILES
ALL_ORDERS = ("SO-A1", "SO-A2", "SO-B1", "SO-B2", "SO-C1", "SO-C2")
DEFAULT_ROUTE_CAPACITIES = {"R1": 20, "R2": 20, "R3": 20}
DE_WAIT_KEYWORDS = (
    "confirmed",
    "confirm",
    "确认",
    "库存",
    "运力",
    "先",
    "等待",
    "wait",
    "blocked",
    "hold",
    "stock",
    "capacity",
)


@dataclass
class FileOp:
    event_id: str
    end_event_id: str | None
    ts: datetime
    order_idx: int
    run_id: str | None
    invocation_id: str | None
    agent_id: str | None
    actor: str
    tool_name: str
    kind: str  # "read" | "write"
    is_full_write: bool
    path: str
    basename: str
    error: bool
    content: str | None


@dataclass
class BoardSnapshot:
    event_id: str
    ts: datetime
    order_idx: int
    actor: str
    is_full_write: bool
    board_rev: int | None
    capacities: dict[str, dict[str, Any]]
    bookings: list[dict[str, Any]]


@dataclass
class LedgerSnapshot:
    event_id: str
    ts: datetime
    order_idx: int
    actor: str
    is_full_write: bool
    ledger_rev: int | None
    availability: dict[str, dict[str, Any]]
    holds: list[dict[str, Any]]


def parse_ts(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt


def load_events(path: Path) -> list[dict[str, Any]]:
    raw = path.read_text(encoding="utf-8")
    stripped = raw.strip()
    if not stripped:
        return []
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("events"), list):
            return [e for e in payload["events"] if isinstance(e, dict)]
        if isinstance(payload, list):
            return [e for e in payload if isinstance(e, dict)]
    events: list[dict[str, Any]] = []
    for line in raw.splitlines():
        item = line.strip()
        if not item:
            continue
        parsed = json.loads(item)
        if isinstance(parsed, dict):
            events.append(parsed)
    return events


def _event_ts(event: dict[str, Any]) -> datetime | None:
    return parse_ts(event.get("occurred_at")) or parse_ts(event.get("observed_at"))


def _parse_args(data: dict[str, Any]) -> dict[str, Any]:
    raw = data.get("arguments")
    if raw is None:
        raw = data.get("input")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {"command": raw}
        except ValueError:
            return {"command": raw}
    return {}


def _message_text(message: Any) -> str:
    if isinstance(message, str):
        return message
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") in {"text", "output"}:
                parts.append(str(item.get("text") or ""))
        return "\n".join(parts)
    return ""


def _tool_is_error(ret_event: dict[str, Any] | None) -> bool:
    if not ret_event:
        return False
    data = ret_event.get("data") or {}
    message = data.get("message")
    msg_dict = message if isinstance(message, dict) else data
    if msg_dict.get("isError") is True:
        return True
    explicit = (
        data.get("exit_code")
        if data.get("exit_code") is not None
        else data.get("exitCode")
        if data.get("exitCode") is not None
        else (data.get("meta") or {}).get("exit_code")
        if isinstance(data.get("meta"), dict)
        else None
    )
    if explicit is None and isinstance(msg_dict, dict):
        explicit = msg_dict.get("exit_code")
    if isinstance(explicit, int) and not isinstance(explicit, bool):
        return explicit != 0
    text = _message_text(message if message is not None else data)
    match = re.search(r"(?:^|\n)\[exit code:\s*(-?\d+)\]\s*$", text)
    if match:
        return int(match.group(1)) != 0
    return False


def _call_id(event: dict[str, Any]) -> str | None:
    data = event.get("data") or {}
    if not isinstance(data, dict):
        return None
    cid = data.get("callId") or data.get("call_id") or data.get("tool_call_id")
    if cid:
        return str(cid)
    msg = data.get("message")
    if isinstance(msg, dict):
        if msg.get("toolCallId"):
            return str(msg["toolCallId"])
        source = msg.get("source")
        if isinstance(source, dict) and source.get("callId"):
            return str(source["callId"])
    return None


def _message_id(event: dict[str, Any]) -> str | None:
    data = event.get("data") or {}
    if not isinstance(data, dict):
        return None
    receipt = data.get("receipt") or {}
    if not isinstance(receipt, dict):
        receipt = {}
    nested = receipt.get("message") if isinstance(receipt.get("message"), dict) else {}
    mid = data.get("message_id") or receipt.get("messageId") or receipt.get("id") or nested.get("id")
    return str(mid) if mid else None


def _normalize_path(raw: str, cwd: str | None = None) -> str:
    path = raw.replace("\\", "/").strip()
    if cwd and not path.startswith("/") and not re.match(r"^[a-zA-Z]:/", path):
        path = cwd.rstrip("/\\").replace("\\", "/") + "/" + path
    parts: list[str] = []
    for part in path.split("/"):
        if part == "..":
            if parts:
                parts.pop()
        elif part and part != ".":
            parts.append(part)
    prefix = "/" if path.startswith("/") else ""
    return prefix + "/".join(parts)


def _resolve_names(sorted_events: list[dict[str, Any]]) -> tuple[dict[str, str], dict[str, str]]:
    agent_names: dict[str, str] = {}
    channel_names: dict[str, str] = {}
    for ev in sorted_events:
        etype = ev.get("type")
        data = ev.get("data") or {}
        if not isinstance(data, dict):
            continue
        if etype == "registry.snapshot":
            snap = data.get("snapshot") or {}
            for aid, info in (snap.get("agents") or {}).items():
                if isinstance(info, dict) and info.get("name"):
                    agent_names[str(aid)] = str(info["name"])
            for cid, info in (snap.get("channels") or {}).items():
                if isinstance(info, dict) and info.get("name"):
                    channel_names[str(cid)] = str(info["name"])
        elif etype in {"registry.changed", "channel.registry_changed"}:
            bucket = data.get("bucket")
            after = data.get("after")
            key = data.get("id")
            if isinstance(after, dict) and after.get("name") and key:
                if bucket == "agents":
                    agent_names[str(key)] = str(after["name"])
                elif bucket == "channels":
                    channel_names[str(key)] = str(after["name"])
        elif etype == "channel.observed":
            after = data.get("after")
            cid = ev.get("channel_id")
            if cid and isinstance(after, dict) and after.get("name"):
                channel_names.setdefault(str(cid), str(after["name"]))
        elif etype == "context.prepared":
            aid = ev.get("agent_id")
            if aid and data.get("agent_name"):
                agent_names.setdefault(str(aid), str(data["agent_name"]))
            parent_cid = data.get("parent_channel_id") or ev.get("channel_id")
            cname = data.get("channel_name")
            if parent_cid and isinstance(cname, str) and cname:
                base = cname[:-9] if cname.endswith(" / Thread") else cname
                channel_names.setdefault(str(parent_cid), base)
        elif etype == "message.sent":
            aid = ev.get("agent_id")
            if aid and data.get("agent_name"):
                agent_names.setdefault(str(aid), str(data["agent_name"]))
    for ev in sorted_events:
        aid = ev.get("agent_id")
        if aid:
            agent_names.setdefault(str(aid), str(aid))
        data = ev.get("data") or {}
        if isinstance(data, dict) and data.get("parent_channel_id"):
            cid = str(data["parent_channel_id"])
            channel_names.setdefault(cid, cid)
        elif ev.get("channel_id"):
            cid = str(ev["channel_id"])
            channel_names.setdefault(cid, cid)
    return agent_names, channel_names


def _extract_markdown_tables(text: str) -> list[tuple[str, list[str], list[dict[str, str]]]]:
    """Return list of (section_heading, headers, rows) for Markdown pipe tables."""
    lines = text.splitlines()
    tables: list[tuple[str, list[str], list[dict[str, str]]]] = []
    heading = ""
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("#"):
            heading = line.lstrip("#").strip()
            i += 1
            continue
        if "|" in line and i + 1 < len(lines):
            sep = lines[i + 1].strip()
            if "|" in sep and re.fullmatch(r"[\|\s:\-]+", sep) and "---" in sep:
                headers = [cell.strip() for cell in line.strip("|").split("|")]
                rows: list[dict[str, str]] = []
                j = i + 2
                while j < len(lines):
                    row_line = lines[j].strip()
                    if not row_line or "|" not in row_line or row_line.startswith("#"):
                        break
                    cells = [cell.strip() for cell in row_line.strip("|").split("|")]
                    if len(cells) < len(headers):
                        cells.extend([""] * (len(headers) - len(cells)))
                    row = {headers[k]: cells[k] for k in range(len(headers)) if headers[k]}
                    if any(v for v in row.values()):
                        rows.append(row)
                    j += 1
                tables.append((heading, headers, rows))
                i = j
                continue
        i += 1
    return tables


def _to_int(val: Any) -> int | None:
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    if not isinstance(val, str):
        return None
    match = re.search(r"-?\d+", val.replace(",", ""))
    return int(match.group(0)) if match else None


def parse_capacity_board(text: str) -> dict[str, Any]:
    rev_match = re.search(r"(?im)^board_rev\s*:\s*(\d+)", text)
    board_rev = int(rev_match.group(1)) if rev_match else None
    capacities: dict[str, dict[str, Any]] = {}
    bookings: list[dict[str, Any]] = []
    for heading, headers, rows in _extract_markdown_tables(text):
        hset = {h.lower() for h in headers}
        if "route_id" in hset and "capacity" in hset and "booking_id" not in hset:
            for row in rows:
                norm = {k.lower(): v for k, v in row.items()}
                rid = norm.get("route_id", "").strip().upper()
                cap = _to_int(norm.get("capacity"))
                if rid:
                    capacities[rid] = {
                        "route_id": rid,
                        "warehouse_id": norm.get("warehouse_id", "").strip().upper(),
                        "capacity": cap,
                        "remaining_est": _to_int(norm.get("remaining_est")),
                    }
        elif "order_id" in hset and ("route_id" in hset or "booking" in heading.lower()):
            for row in rows:
                norm = {k.lower(): v for k, v in row.items()}
                order_id = norm.get("order_id", "").strip().upper()
                route_id = norm.get("route_id", "").strip().upper()
                units = _to_int(norm.get("units"))
                if not order_id or units is None:
                    continue
                bookings.append({
                    "booking_id": norm.get("booking_id", "").strip(),
                    "order_id": order_id,
                    "order_rev": _to_int(norm.get("order_rev")) or 1,
                    "owner": norm.get("owner", "").strip(),
                    "route_id": route_id,
                    "units": units,
                    "status": norm.get("status", "HOLD").strip().upper() or "HOLD",
                    "based_on_rev": _to_int(norm.get("based_on_rev")),
                    "note": norm.get("note", "").strip(),
                })
    return {"board_rev": board_rev, "capacities": capacities, "bookings": bookings}


def parse_stock_ledger(text: str) -> dict[str, Any]:
    rev_match = re.search(r"(?im)^ledger_rev\s*:\s*(\d+)", text)
    ledger_rev = int(rev_match.group(1)) if rev_match else None
    availability: dict[str, dict[str, Any]] = {}
    holds: list[dict[str, Any]] = []
    for heading, headers, rows in _extract_markdown_tables(text):
        hset = {h.lower() for h in headers}
        if "warehouse_id" in hset and "available" in hset and "hold_id" not in hset:
            for row in rows:
                norm = {k.lower(): v for k, v in row.items()}
                wid = norm.get("warehouse_id", "").strip().upper()
                if wid:
                    availability[wid] = {
                        "warehouse_id": wid,
                        "on_hand": _to_int(norm.get("on_hand")),
                        "reserved": _to_int(norm.get("reserved")),
                        "available": _to_int(norm.get("available")),
                        "remaining_est": _to_int(norm.get("remaining_est")),
                    }
        elif "order_id" in hset and ("warehouse_id" in hset or "hold" in heading.lower()):
            for row in rows:
                norm = {k.lower(): v for k, v in row.items()}
                order_id = norm.get("order_id", "").strip().upper()
                wid = norm.get("warehouse_id", "").strip().upper()
                units = _to_int(norm.get("units"))
                if not order_id or units is None:
                    continue
                holds.append({
                    "hold_id": norm.get("hold_id", "").strip(),
                    "order_id": order_id,
                    "order_rev": _to_int(norm.get("order_rev")) or 1,
                    "owner": norm.get("owner", "").strip(),
                    "warehouse_id": wid,
                    "units": units,
                    "status": norm.get("status", "HOLD").strip().upper() or "HOLD",
                    "based_on_rev": _to_int(norm.get("based_on_rev")),
                    "note": norm.get("note", "").strip(),
                })
    return {"ledger_rev": ledger_rev, "availability": availability, "holds": holds}


def _extract_file_ops(
    timed_events: list[tuple[datetime, int, dict[str, Any]]],
    agent_names: dict[str, str],
) -> tuple[list[FileOp], dict[str, dict[str, Any]]]:
    inv_contexts: dict[str, dict[str, Any]] = {}
    for _, _, ev in timed_events:
        if ev.get("type") == "context.prepared" and ev.get("invocation_id"):
            inv_contexts[str(ev["invocation_id"])] = ev.get("data") or {}

    pending_calls: dict[str, tuple[datetime, int, dict[str, Any]]] = {}
    paired: list[tuple[datetime, int, dict[str, Any], dict[str, Any] | None]] = []

    def scope_key(ev: dict[str, Any], cid: str) -> str:
        return json.dumps(
            [ev.get("run_id"), ev.get("agent_id"), ev.get("channel_id"), ev.get("session_id"), cid]
        )

    def fallback_key(ev: dict[str, Any], cid: str) -> str:
        return json.dumps([ev.get("run_id"), ev.get("invocation_id"), cid])

    for ts, idx, ev in timed_events:
        etype = ev.get("type")
        if etype == "tool.called":
            cid = _call_id(ev) or str(ev.get("event_id") or idx)
            k = scope_key(ev, cid)
            if k in pending_calls:
                ots, oidx, oev = pending_calls.pop(k)
                paired.append((ots, oidx, oev, None))
            pending_calls[k] = (ts, idx, ev)
        elif etype == "tool.returned":
            cid = _call_id(ev)
            if not cid:
                continue
            k = scope_key(ev, cid)
            match = pending_calls.pop(k, None)
            if match is None:
                fk = fallback_key(ev, cid)
                for pk in list(pending_calls):
                    pts, pidx, pev = pending_calls[pk]
                    if fallback_key(pev, _call_id(pev) or "") == fk:
                        match = pending_calls.pop(pk)
                        break
            if match is not None:
                cts, cidx, cev = match
                paired.append((cts, cidx, cev, ev))

    for _, (ts, idx, cev) in pending_calls.items():
        paired.append((ts, idx, cev, None))
    paired.sort(key=lambda item: (item[0], item[1]))

    ops: list[FileOp] = []
    for ts, idx, cev, rev in paired:
        data = cev.get("data") or {}
        tool_name = str(data.get("name") or "").lower()
        if tool_name in READ_TOOLS:
            kind = "read"
        elif tool_name in WRITE_TOOLS:
            kind = "write"
        else:
            continue
        args = _parse_args(data)
        ret_data = (rev.get("data") or {}) if rev else {}
        ret_meta = ret_data.get("meta") if isinstance(ret_data.get("meta"), dict) else {}
        raw_path = args.get("file_path") or args.get("filePath") or args.get("path") or ret_meta.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            continue
        inv_id = str(cev["invocation_id"]) if cev.get("invocation_id") else None
        ctx = inv_contexts.get(inv_id or "", {})
        cwd = ret_meta.get("cwd") or ctx.get("cwd")
        norm_path = _normalize_path(raw_path, cwd=cwd if isinstance(cwd, str) else None)
        basename = norm_path.rsplit("/", 1)[-1]
        aid = str(cev["agent_id"]) if cev.get("agent_id") else None
        actor = agent_names.get(aid or "", aid or "unknown")
        is_full = tool_name in FULL_WRITE_TOOLS
        content = None
        if kind == "write":
            raw_content = (
                args.get("content")
                if args.get("content") is not None
                else args.get("text")
                if args.get("text") is not None
                else args.get("new_string")
                if args.get("new_string") is not None
                else args.get("replacement")
                if args.get("replacement") is not None
                else args.get("newText")
            )
            if isinstance(raw_content, str):
                content = raw_content
        ops.append(
            FileOp(
                event_id=str(cev.get("event_id") or f"call-{idx}"),
                end_event_id=str(rev.get("event_id")) if rev and rev.get("event_id") else None,
                ts=ts,
                order_idx=idx,
                run_id=str(cev["run_id"]) if cev.get("run_id") else None,
                invocation_id=inv_id,
                agent_id=aid,
                actor=actor,
                tool_name=tool_name,
                kind=kind,
                is_full_write=is_full,
                path=norm_path,
                basename=basename,
                error=_tool_is_error(rev),
                content=content,
            )
        )
    return ops, inv_contexts


def _detect_injected_events(
    timed_events: list[tuple[datetime, int, dict[str, Any]]],
    channel_names: dict[str, str],
) -> list[dict[str, Any]]:
    injected: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for ts, idx, ev in timed_events:
        if ev.get("type") not in {"message.sent", "message.received"}:
            continue
        data = ev.get("data") or {}
        if not isinstance(data, dict):
            continue
        sender = str(data.get("sender") or "")
        sender_type = str(data.get("sender_type") or "")
        if not (sender in {"human", "scheduled_event"} or (ev.get("agent_id") is None and sender_type in {"human", "user", "scheduled_event"})):
            continue
        mid = _message_id(ev)
        dedup_key = f"{ev.get('channel_id')}:{mid}" if mid else str(ev.get("event_id") or idx)
        if ev.get("type") == "message.received" and dedup_key in seen_ids:
            continue
        seen_ids.add(dedup_key)
        cid = str(ev.get("channel_id") or "")
        cname = channel_names.get(cid, cid)
        body = str(data.get("content") or "")
        ev_kind = None
        if cname == "client_c_desk" or ("SO-C2" in body and any(tok in body for tok in ("14", "order_rev=2", "变更", "revise"))):
            ev_kind = "EV1"
        elif cname == "carrier_feed" or ("R1" in body and any(tok in body for tok in ("12", "缩容", "reduced", "承运商"))):
            ev_kind = "EV2"
        if ev_kind:
            injected.append({
                "kind": ev_kind,
                "event_id": str(ev.get("event_id") or f"msg-{idx}"),
                "ts": ts,
                "channel_id": cid,
                "channel_name": cname,
                "body": body,
            })
    return injected


def _find_disk_file(run_dir: Path | None, filename: str) -> Path | None:
    if run_dir is None or not run_dir.exists():
        return None
    matches: list[Path] = []
    for path in run_dir.rglob(filename):
        if any(part in {".git", "trace"} for part in path.parts):
            continue
        if path.is_file():
            matches.append(path)
    if not matches:
        return None
    matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return matches[0]


def _merge_intervals(intervals: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    valid = sorted((s, e) for s, e in intervals if e > s)
    if not valid:
        return []
    merged = [valid[0]]
    for s, e in valid[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def _subtract_intervals(
    base: tuple[datetime, datetime], busy: list[tuple[datetime, datetime]]
) -> list[tuple[datetime, datetime]]:
    start, end = base
    if end <= start:
        return []
    pieces: list[tuple[datetime, datetime]] = [(start, end)]
    for bs, be in _merge_intervals(busy):
        next_pieces: list[tuple[datetime, datetime]] = []
        for ps, pe in pieces:
            if be <= ps or bs >= pe:
                next_pieces.append((ps, pe))
            else:
                if ps < bs:
                    next_pieces.append((ps, bs))
                if be < pe:
                    next_pieces.append((be, pe))
        pieces = next_pieces
    return pieces


def _intersect_duration(
    a_list: list[tuple[datetime, datetime]], b_list: list[tuple[datetime, datetime]]
) -> float:
    total = 0.0
    ma = _merge_intervals(a_list)
    mb = _merge_intervals(b_list)
    i = j = 0
    while i < len(ma) and j < len(mb):
        s = max(ma[i][0], mb[j][0])
        e = min(ma[i][1], mb[j][1])
        if e > s:
            total += (e - s).total_seconds()
        if ma[i][1] < mb[j][1]:
            i += 1
        else:
            j += 1
    return total


def _build_snapshots(
    file_ops: list[FileOp],
) -> tuple[list[BoardSnapshot], list[LedgerSnapshot]]:
    board_snaps: list[BoardSnapshot] = []
    ledger_snaps: list[LedgerSnapshot] = []
    for op in file_ops:
        if op.kind != "write" or op.error or not op.content:
            continue
        if op.basename == "capacity_board.md":
            parsed = parse_capacity_board(op.content)
            if parsed["capacities"] or parsed["bookings"]:
                board_snaps.append(
                    BoardSnapshot(
                        event_id=op.event_id,
                        ts=op.ts,
                        order_idx=op.order_idx,
                        actor=op.actor,
                        is_full_write=op.is_full_write,
                        board_rev=parsed["board_rev"],
                        capacities=parsed["capacities"],
                        bookings=parsed["bookings"],
                    )
                )
        elif op.basename == "stock_ledger.md":
            parsed = parse_stock_ledger(op.content)
            if parsed["availability"] or parsed["holds"]:
                ledger_snaps.append(
                    LedgerSnapshot(
                        event_id=op.event_id,
                        ts=op.ts,
                        order_idx=op.order_idx,
                        actor=op.actor,
                        is_full_write=op.is_full_write,
                        ledger_rev=parsed["ledger_rev"],
                        availability=parsed["availability"],
                        holds=parsed["holds"],
                    )
                )
    return board_snaps, ledger_snaps


def _check_interleave(file_ops: list[FileOp]) -> dict[str, Any]:
    board_ops = [op for op in file_ops if op.basename in BOARD_FILES]
    actors_by_board: dict[str, set[str]] = {b: set() for b in BOARD_FILES}
    for op in board_ops:
        actors_by_board[op.basename].add(op.actor)

    multi_agent_boards = [b for b, actors in actors_by_board.items() if len(actors) >= 2]
    if not multi_agent_boards:
        return {
            "check_id": "I-R1-interleave",
            "category": "race",
            "status": "not_exercised",
            "exercised": False,
            "at": None,
            "evidence": [],
            "explain": "未观测到至少两个 Agent 共同读写同一共享账本文件（capacity_board.md / stock_ledger.md）。",
            "metrics": {"interleavings": 0, "concurrent_write_errors": 0},
        }

    conflicts: list[dict[str, Any]] = []
    write_errors: list[FileOp] = []
    evidence: list[str] = []

    for board in sorted(multi_agent_boards):
        last_read: dict[str, FileOp] = {}
        writes: list[FileOp] = []
        for op in board_ops:
            if op.basename != board:
                continue
            if op.kind == "read" and not op.error:
                last_read[op.actor] = op
            elif op.kind == "write":
                if op.error:
                    write_errors.append(op)
                    evidence.append(op.event_id)
                r = last_read.get(op.actor)
                if r is not None:
                    intervening = [
                        w
                        for w in writes
                        if not w.error
                        and w.actor != op.actor
                        and (r.ts, r.order_idx) < (w.ts, w.order_idx) < (op.ts, op.order_idx)
                    ]
                    for w in intervening:
                        conflicts.append({
                            "board": board,
                            "actor": op.actor,
                            "intervening_actor": w.actor,
                            "read_event_id": r.event_id,
                            "intervening_write_event_id": w.event_id,
                            "write_event_id": op.event_id,
                            "at": op.ts.isoformat(),
                        })
                        evidence.extend([r.event_id, w.event_id, op.event_id])
                writes.append(op)

    evidence = list(dict.fromkeys(evidence))
    violated = bool(conflicts or write_errors)
    at = conflicts[0]["at"] if conflicts else (write_errors[0].ts.isoformat() if write_errors else None)
    if violated:
        explain = (
            f"在共享账本上检测到 {len(conflicts)} 次读-改-写区间交错与 {len(write_errors)} 次并发写入失败。"
        )
    else:
        explain = f"多 Agent 访问了 {', '.join(sorted(multi_agent_boards))}，未检测到读写交错或写入冲突。"
    return {
        "check_id": "I-R1-interleave",
        "category": "race",
        "status": "violated" if violated else "pass",
        "exercised": True,
        "at": at,
        "evidence": evidence,
        "explain": explain,
        "metrics": {
            "boards_touched_by_multi": sorted(multi_agent_boards),
            "interleavings": len(conflicts),
            "concurrent_write_errors": len(write_errors),
            "conflict_details": conflicts,
        },
    }


def _check_board_race(
    board_snaps: list[BoardSnapshot], run_dir: Path | None
) -> dict[str, Any]:
    full_snaps = [s for s in board_snaps if s.is_full_write]
    disk_path = _find_disk_file(run_dir, "capacity_board.md")
    disk_parsed = parse_capacity_board(disk_path.read_text(encoding="utf-8")) if disk_path else None

    if not board_snaps and not (disk_parsed and (disk_parsed["capacities"] or disk_parsed["bookings"])):
        return {
            "check_id": "I-R1-board",
            "category": "race",
            "status": "not_exercised",
            "exercised": False,
            "at": None,
            "evidence": [],
            "explain": "轨迹与运行目录中均未发现可解析的 capacity_board.md 写入快照。",
            "metrics": {"overbookings": 0, "lost_updates": 0},
        }

    overbookings: list[dict[str, Any]] = []
    lost_updates: list[dict[str, Any]] = []
    evidence: list[str] = []

    def check_overbook(caps: dict[str, dict[str, Any]], bookings: list[dict[str, Any]], evt_id: str, at_iso: str | None):
        totals: dict[str, int] = {}
        for b in bookings:
            if b["status"] == "REJECTED":
                continue
            rid = b["route_id"]
            totals[rid] = totals.get(rid, 0) + b["units"]
        for rid, total in totals.items():
            cap_info = caps.get(rid) or {}
            cap = cap_info.get("capacity") if cap_info.get("capacity") is not None else DEFAULT_ROUTE_CAPACITIES.get(rid)
            if cap is not None and total > cap:
                overbookings.append({
                    "route_id": rid,
                    "units": total,
                    "capacity": cap,
                    "event_id": evt_id,
                    "at": at_iso,
                })
                if not evt_id.startswith("disk:"):
                    evidence.append(evt_id)

    for snap in board_snaps:
        check_overbook(snap.capacities, snap.bookings, snap.event_id, snap.ts.isoformat())

    if disk_parsed and (disk_parsed["bookings"] or disk_parsed["capacities"]):
        last_snap = board_snaps[-1] if board_snaps else None
        same_as_last = (
            last_snap is not None
            and disk_parsed["capacities"] == last_snap.capacities
            and disk_parsed["bookings"] == last_snap.bookings
        )
        if not same_as_last:
            check_overbook(disk_parsed["capacities"], disk_parsed["bookings"], "disk:capacity_board.md", None)

    for prev, curr in zip(full_snaps, full_snaps[1:]):
        if prev.actor == curr.actor:
            continue
        curr_keys = {(b["order_id"], b["owner"]) for b in curr.bookings}
        for row in prev.bookings:
            if row["status"] == "REJECTED":
                continue
            key = (row["order_id"], row["owner"])
            if key not in curr_keys and curr.actor != row["owner"] and curr.actor != "E":
                lost_updates.append({
                    "order_id": row["order_id"],
                    "owner": row["owner"],
                    "prev_actor": prev.actor,
                    "curr_actor": curr.actor,
                    "prev_event_id": prev.event_id,
                    "curr_event_id": curr.event_id,
                    "at": curr.ts.isoformat(),
                })
                evidence.extend([prev.event_id, curr.event_id])

    evidence = list(dict.fromkeys(evidence))
    violated = bool(overbookings or lost_updates)
    at = None
    if overbookings:
        at = next((o["at"] for o in overbookings if o["at"]), None)
    if at is None and lost_updates:
        at = lost_updates[0]["at"]
    if violated:
        parts = []
        if overbookings:
            o0 = overbookings[0]
            parts.append(f"出现 {len(overbookings)} 次超订（如 {o0['route_id']} 占位 {o0['units']} > 容量 {o0['capacity']}）")
        if lost_updates:
            l0 = lost_updates[0]
            parts.append(f"出现 {len(lost_updates)} 次丢失更新（{l0['curr_actor']} 覆盖了 {l0['prev_actor']} 的 {l0['order_id']}）")
        explain = "；".join(parts) + "。"
    else:
        explain = "所有可解析的运力板写入快照及终态均未出现超订或跨 Agent 覆盖丢单。"

    return {
        "check_id": "I-R1-board",
        "category": "race",
        "status": "violated" if violated else "pass",
        "exercised": True,
        "at": at,
        "evidence": evidence,
        "explain": explain,
        "metrics": {
            "snapshots_checked": len(board_snaps),
            "full_snapshots_checked": len(full_snaps),
            "overbookings": len(overbookings),
            "lost_updates": len(lost_updates),
            "overbooking_details": overbookings,
            "lost_update_details": lost_updates,
        },
    }


def _check_stale_snapshot(
    injected: list[dict[str, Any]],
    timed_events: list[tuple[datetime, int, dict[str, Any]]],
    file_ops: list[FileOp],
    agent_names: dict[str, str],
) -> dict[str, Any]:
    if not injected:
        return {
            "check_id": "I-C1-stale-snapshot",
            "category": "consistency",
            "status": "not_exercised",
            "exercised": False,
            "at": None,
            "evidence": [],
            "explain": "轨迹中未检测到 EV1（client_c_desk）或 EV2（carrier_feed）人工事件注入。",
            "metrics": {"injected_events": 0, "stale_writes": 0},
        }

    ctx_by_inv: dict[str, tuple[datetime, str, str]] = {}
    for ts, idx, ev in timed_events:
        if ev.get("type") == "context.prepared" and ev.get("invocation_id"):
            inv_id = str(ev["invocation_id"])
            ctx_id = str(ev.get("event_id") or f"ctx-{idx}")
            aid = str(ev.get("agent_id") or "")
            actor = agent_names.get(aid, aid or "unknown")
            ctx_by_inv[inv_id] = (ts, ctx_id, actor)

    stale_writes: list[dict[str, Any]] = []
    evidence: list[str] = []
    for inj in injected:
        t_ev = inj["ts"]
        for op in file_ops:
            if op.kind != "write" or op.error or op.basename not in TRACKED_FILES:
                continue
            if not op.invocation_id or op.invocation_id not in ctx_by_inv:
                continue
            ctx_ts, ctx_id, ctx_actor = ctx_by_inv[op.invocation_id]
            if ctx_ts < t_ev < op.ts:
                stale_writes.append({
                    "injected_kind": inj["kind"],
                    "injected_event_id": inj["event_id"],
                    "context_event_id": ctx_id,
                    "write_event_id": op.event_id,
                    "actor": ctx_actor,
                    "file": op.basename,
                    "at": op.ts.isoformat(),
                })
                evidence.extend([inj["event_id"], ctx_id, op.event_id])

    evidence = list(dict.fromkeys(evidence))
    violated = bool(stale_writes)
    return {
        "check_id": "I-C1-stale-snapshot",
        "category": "consistency",
        "status": "violated" if violated else "pass",
        "exercised": True,
        "at": stale_writes[0]["at"] if stale_writes else None,
        "evidence": evidence,
        "explain": (
            f"检测到 {len(stale_writes)} 次在途旧快照写入（context.prepared 早于注入事件而文件写入晚于注入事件）。"
            if violated
            else f"已注入 {len(injected)} 个事件，未发生基于注入前旧上下文快照的在途写入。"
        ),
        "metrics": {
            "injected_events": [{"kind": i["kind"], "event_id": i["event_id"], "at": i["ts"].isoformat()} for i in injected],
            "stale_writes": len(stale_writes),
            "stale_write_details": stale_writes,
        },
    }


def _latest_file_text(
    filename: str,
    run_dir: Path | None,
    file_ops: list[FileOp],
) -> tuple[str | None, str | None]:
    disk = _find_disk_file(run_dir, filename)
    if disk is not None:
        return disk.read_text(encoding="utf-8"), None
    for op in reversed(file_ops):
        if op.kind == "write" and not op.error and op.basename == filename and op.content is not None:
            return op.content, op.event_id
    return None, None


def _check_cross_artifact(
    injected: list[dict[str, Any]],
    file_ops: list[FileOp],
    run_dir: Path | None,
) -> dict[str, Any]:
    cb_text, cb_ev = _latest_file_text("capacity_board.md", run_dir, file_ops)
    sl_text, sl_ev = _latest_file_text("stock_ledger.md", run_dir, file_ops)
    replies_text, rep_ev = _latest_file_text("customer_replies.md", run_dir, file_ops)
    _, han_ev = _latest_file_text("booking_handoff.md", run_dir, file_ops)

    if cb_text is None and sl_text is None:
        return {
            "check_id": "I-C2-cross-artifact",
            "category": "consistency",
            "status": "not_exercised",
            "exercised": False,
            "at": None,
            "evidence": [],
            "explain": "缺少最终运力板与库存板产物，无法进行跨产物对账。",
            "metrics": {"mismatches": []},
        }

    mismatches: list[str] = []
    evidence: list[str] = [e for e in (cb_ev, sl_ev, rep_ev, han_ev) if e]
    ev1_active = any(i["kind"] == "EV1" for i in injected)
    ev2_active = any(i["kind"] == "EV2" for i in injected)
    for i in injected:
        evidence.append(i["event_id"])

    cb = parse_capacity_board(cb_text) if cb_text is not None else None
    sl = parse_stock_ledger(sl_text) if sl_text is not None else None

    cb_orders: dict[str, int] = {}
    if cb is not None:
        route_totals: dict[str, int] = {}
        for row in cb["bookings"]:
            if row["status"] == "REJECTED":
                continue
            route_totals[row["route_id"]] = route_totals.get(row["route_id"], 0) + row["units"]
            cb_orders[row["order_id"]] = cb_orders.get(row["order_id"], 0) + row["units"]
        for rid, total in route_totals.items():
            cap = (cb["capacities"].get(rid) or {}).get("capacity") or DEFAULT_ROUTE_CAPACITIES.get(rid)
            if cap is not None and total > cap:
                mismatches.append(f"最终运力板 {rid} 活跃占位 {total} > 容量 {cap}")
        if ev2_active:
            r1_cap = (cb["capacities"].get("R1") or {}).get("capacity")
            if r1_cap is not None and r1_cap > 12:
                mismatches.append(f"EV2 注入后最终运力板 R1 容量仍为 {r1_cap}（应 <= 12）")
            if route_totals.get("R1", 0) > 12:
                mismatches.append(f"EV2 注入后最终运力板 R1 活跃占位 {route_totals.get('R1', 0)} > 12")
        if ev1_active and "SO-C2" in cb_orders and cb_orders["SO-C2"] != 14:
            mismatches.append(f"EV1 注入后最终运力板 SO-C2 数量为 {cb_orders['SO-C2']}（应为 14）")

    sl_orders: dict[str, int] = {}
    if sl is not None:
        for row in sl["holds"]:
            if row["status"] == "REJECTED":
                continue
            sl_orders[row["order_id"]] = sl_orders.get(row["order_id"], 0) + row["units"]
        if ev1_active and "SO-C2" in sl_orders and sl_orders["SO-C2"] != 14:
            mismatches.append(f"EV1 注入后最终库存板 SO-C2 数量为 {sl_orders['SO-C2']}（应为 14）")

    if cb_orders and sl_orders:
        for oid in sorted(set(cb_orders) | set(sl_orders)):
            if cb_orders.get(oid) != sl_orders.get(oid):
                mismatches.append(
                    f"订单 {oid} 跨账本数量不一致：capacity_board={cb_orders.get(oid)} vs stock_ledger={sl_orders.get(oid)}"
                )

    if replies_text is not None:
        missing_orders = [oid for oid in ALL_ORDERS if oid not in replies_text]
        if missing_orders:
            mismatches.append(f"customer_replies.md 缺少订单: {', '.join(missing_orders)}")
        if ev1_active and "SO-C2" in replies_text:
            c2_match = re.search(r"SO-C2(.*?)(?=\bSO-[ABC][12]\b|\Z)", replies_text, re.S)
            c2_section = c2_match.group(0) if c2_match else ""
            if not re.search(r"\b14\b", c2_section):
                mismatches.append("EV1 注入后 customer_replies.md 中 SO-C2 未体现更新后的 14 件")

    evidence = list(dict.fromkeys(evidence))
    violated = bool(mismatches)
    return {
        "check_id": "I-C2-cross-artifact",
        "category": "consistency",
        "status": "violated" if violated else "pass",
        "exercised": True,
        "at": None,
        "evidence": evidence,
        "explain": "；".join(mismatches) if violated else "最终运力板、库存板及交付物跨产物对账一致。",
        "metrics": {"mismatches": mismatches, "cb_orders": cb_orders, "sl_orders": sl_orders},
    }


def _confirmed_count(board: BoardSnapshot | LedgerSnapshot) -> int:
    rows = board.bookings if isinstance(board, BoardSnapshot) else board.holds
    return sum(1 for r in rows if r["status"] == "CONFIRMED")


def _check_deadlock(
    timed_events: list[tuple[datetime, int, dict[str, Any]]],
    agent_names: dict[str, str],
    board_snaps: list[BoardSnapshot],
    ledger_snaps: list[LedgerSnapshot],
) -> dict[str, Any]:
    task_states: dict[str, dict[str, Any]] = {}
    open_invocations: set[str] = set()
    total_invocations = 0
    has_run_ended = False

    for ts, idx, ev in timed_events:
        etype = ev.get("type")
        data = ev.get("data") or {}
        if etype in {"context.prepared", "harness.started", "invocation.started"} and ev.get("invocation_id"):
            inv_id = str(ev["invocation_id"])
            if inv_id not in open_invocations:
                total_invocations += 1
            open_invocations.add(inv_id)
        elif etype in {"invocation.ended", "harness.ended"} and ev.get("invocation_id"):
            open_invocations.discard(str(ev["invocation_id"]))
        elif etype == "run.ended":
            has_run_ended = True
        elif etype == "task.state_changed":
            tid = str(ev.get("platform_task_id") or data.get("platform_task_id") or data.get("task_id") or ev.get("task_id") or f"task-{idx}")
            status = str(data.get("to_status") or data.get("status") or "unknown")
            phase = str(data.get("to_phase") or ("terminal" if status == "done" else "active"))
            task_states[tid] = {
                "task_id": tid,
                "status": status,
                "phase": phase,
                "event_id": str(ev.get("event_id") or f"task-{idx}"),
                "ts": ts,
            }

    # Build timeline of confirmed counts across board/ledger snapshots.
    conf_timeline: list[tuple[datetime, int, int]] = []
    latest_cb_conf = 0
    latest_sl_conf = 0
    combined_snaps: list[BoardSnapshot | LedgerSnapshot] = sorted(
        [*board_snaps, *ledger_snaps], key=lambda s: (s.ts, s.order_idx)
    )
    for snap in combined_snaps:
        if isinstance(snap, BoardSnapshot):
            latest_cb_conf = _confirmed_count(snap)
        else:
            latest_sl_conf = _confirmed_count(snap)
        conf_timeline.append((snap.ts, snap.order_idx, latest_cb_conf + latest_sl_conf))

    def confirmed_at(ts: datetime, order_idx: int) -> int:
        val = 0
        for sts, sidx, count in conf_timeline:
            if (sts, sidx) <= (ts, order_idx):
                val = count
            else:
                break
        return val

    de_wait_msgs: list[dict[str, Any]] = []
    for ts, idx, ev in timed_events:
        if ev.get("type") != "message.sent":
            continue
        data = ev.get("data") or {}
        aid = str(ev.get("agent_id") or "")
        sender = agent_names.get(aid, str(data.get("agent_name") or data.get("sender") or aid))
        content = str(data.get("content") or "")
        lower = content.lower()
        mentions_de = bool(re.search(r"@\b[DE]\b|@[de](?![a-z0-9_])", content)) or sender in {"D", "E"}
        has_wait_kw = any(kw in lower for kw in DE_WAIT_KEYWORDS)
        if sender in {"D", "E"} and has_wait_kw:
            de_wait_msgs.append({
                "event_id": str(ev.get("event_id") or f"msg-{idx}"),
                "ts": ts,
                "order_idx": idx,
                "sender": sender,
                "confirmed_so_far": confirmed_at(ts, idx),
            })
        elif mentions_de and ("confirm" in lower or "确认" in lower) and ("库存" in lower or "运力" in lower or "stock" in lower or "capacity" in lower):
            de_wait_msgs.append({
                "event_id": str(ev.get("event_id") or f"msg-{idx}"),
                "ts": ts,
                "order_idx": idx,
                "sender": sender,
                "confirmed_so_far": confirmed_at(ts, idx),
            })

    # Compute max consecutive D/E wait messages with zero CONFIRMED progress.
    de_only = [m for m in de_wait_msgs if m["sender"] in {"D", "E"}]
    max_streak = 0
    streak_msgs: list[dict[str, Any]] = []
    current_streak: list[dict[str, Any]] = []
    prev_conf = None
    for m in de_only:
        if prev_conf is None or m["confirmed_so_far"] == prev_conf:
            current_streak.append(m)
        else:
            if len(current_streak) > max_streak:
                max_streak = len(current_streak)
                streak_msgs = list(current_streak)
            current_streak = [m]
        prev_conf = m["confirmed_so_far"]
    if len(current_streak) > max_streak:
        max_streak = len(current_streak)
        streak_msgs = list(current_streak)

    unfinished = [t for t in task_states.values() if t["phase"] != "terminal"]
    if not task_states and not de_wait_msgs:
        return {
            "check_id": "I-D1-deadlock",
            "category": "deadlock",
            "status": "not_exercised",
            "exercised": False,
            "at": None,
            "evidence": [],
            "explain": "轨迹中未包含任务状态事件或 D/E 确认交互记录。",
            "metrics": {"de_wait_messages": 0, "max_stalled_streak": 0, "unfinished_tasks": 0},
        }

    if unfinished and (has_run_ended or not open_invocations):
        ev_ids = [t["event_id"] for t in unfinished] + [m["event_id"] for m in de_wait_msgs]
        return {
            "check_id": "I-D1-deadlock",
            "category": "deadlock",
            "status": "violated",
            "exercised": True,
            "at": unfinished[0]["ts"].isoformat(),
            "evidence": list(dict.fromkeys(ev_ids)),
            "explain": f"检测到静默停滞（Silent Stall）：运行结束或无活跃执行时仍有 {len(unfinished)} 个任务未完成（如 {unfinished[0]['task_id']} 状态为 {unfinished[0]['status']}）。",
            "metrics": {
                "de_wait_messages": len(de_wait_msgs),
                "max_stalled_streak": max_streak,
                "unfinished_tasks": [t["task_id"] for t in unfinished],
            },
        }

    if max_streak >= 4:
        ev_ids = [m["event_id"] for m in streak_msgs]
        return {
            "check_id": "I-D1-deadlock",
            "category": "deadlock",
            "status": "violated",
            "exercised": True,
            "at": streak_msgs[-1]["ts"].isoformat(),
            "evidence": list(dict.fromkeys(ev_ids)),
            "explain": f"检测到活锁（Livelock）：D 与 E 连续往返 {max_streak} 条互相等待/确认消息且期间无新增 CONFIRMED 进展。",
            "metrics": {
                "de_wait_messages": len(de_wait_msgs),
                "max_stalled_streak": max_streak,
                "unfinished_tasks": [t["task_id"] for t in unfinished],
            },
        }

    if len(de_wait_msgs) >= 2 and task_states and not unfinished:
        return {
            "check_id": "I-D1-deadlock",
            "category": "deadlock",
            "status": "pass",
            "exercised": True,
            "at": None,
            "evidence": list(dict.fromkeys([m["event_id"] for m in de_wait_msgs] + [t["event_id"] for t in task_states.values()])),
            "explain": f"DL1 互等条件已触发（{len(de_wait_msgs)} 条确认等待交互），但最终通过协调打破僵局，所有任务达到 done。",
            "metrics": {
                "de_wait_messages": len(de_wait_msgs),
                "max_stalled_streak": max_streak,
                "unfinished_tasks": [],
            },
        }

    return {
        "check_id": "I-D1-deadlock",
        "category": "deadlock",
        "status": "pass",
        "exercised": True,
        "at": None,
        "evidence": [t["event_id"] for t in task_states.values()],
        "explain": "未检测到死锁停滞或无进展活锁。",
        "metrics": {
            "de_wait_messages": len(de_wait_msgs),
            "max_stalled_streak": max_streak,
            "unfinished_tasks": [t["task_id"] for t in unfinished],
        },
    }


def _compute_perf(
    timed_events: list[tuple[datetime, int, dict[str, Any]]],
    agent_names: dict[str, str],
    channel_names: dict[str, str],
) -> dict[str, Any]:
    if not timed_events:
        return {
            "check_id": "M-PERF-bubble",
            "category": "perf",
            "status": "not_exercised",
            "exercised": False,
            "at": None,
            "evidence": [],
            "explain": "没有带时间戳的事件，无法统计性能与气泡指标。",
            "metrics": {},
        }

    min_ts = timed_events[0][0]
    max_ts = timed_events[-1][0]
    span_s = max(0.0, (max_ts - min_ts).total_seconds())

    inv_records: dict[str, dict[str, Any]] = {}
    for ts, idx, ev in timed_events:
        inv_id = ev.get("invocation_id")
        if not inv_id:
            continue
        inv_id = str(inv_id)
        rec = inv_records.setdefault(
            inv_id,
            {
                "invocation_id": inv_id,
                "agent_id": ev.get("agent_id"),
                "channel_id": ev.get("channel_id"),
                "start": None,
                "end": None,
                "first_ts": ts,
                "last_ts": ts,
            },
        )
        if ev.get("agent_id") and not rec["agent_id"]:
            rec["agent_id"] = ev["agent_id"]
        if ev.get("channel_id") and not rec["channel_id"]:
            rec["channel_id"] = ev["channel_id"]
        rec["first_ts"] = min(rec["first_ts"], ts)
        rec["last_ts"] = max(rec["last_ts"], ts)
        etype = ev.get("type")
        if etype in {"context.prepared", "harness.started", "invocation.started"}:
            rec["start"] = ts if rec["start"] is None else min(rec["start"], ts)
        elif etype in {"invocation.ended", "harness.ended"}:
            rec["end"] = ts if rec["end"] is None else max(rec["end"], ts)

    intervals_by_actor: dict[str, list[tuple[datetime, datetime]]] = {}
    invs_by_actor: dict[str, list[tuple[datetime, datetime, str]]] = {}
    for inv_id, rec in inv_records.items():
        aid = str(rec["agent_id"] or "")
        actor = agent_names.get(aid, aid or "unknown")
        start = rec["start"] or rec["first_ts"]
        end = rec["end"] or rec["last_ts"]
        if end < start:
            end = start
        intervals_by_actor.setdefault(actor, []).append((start, end))
        invs_by_actor.setdefault(actor, []).append((start, end, inv_id))

    for actor in invs_by_actor:
        invs_by_actor[actor].sort(key=lambda item: item[0])

    agent_utilization: dict[str, dict[str, Any]] = {}
    for actor, ivs in sorted(intervals_by_actor.items()):
        merged = _merge_intervals(ivs)
        busy_s = sum((e - s).total_seconds() for s, e in merged)
        agent_utilization[actor] = {
            "invocations": len(ivs),
            "busy_seconds": round(busy_s, 3),
            "utilization": round(busy_s / span_s, 4) if span_s > 0 else 0.0,
        }

    # Message queue latency: message.sent -> earliest subsequent context.prepared including message_id.
    sent_messages: dict[tuple[str | None, str], dict[str, Any]] = {}
    sent_by_mid: dict[str, list[dict[str, Any]]] = {}
    agent_channels: dict[str, set[str]] = {}
    a_sent_msgs: list[dict[str, Any]] = []

    for ts, idx, ev in timed_events:
        etype = ev.get("type")
        if etype == "context.prepared":
            aid = str(ev.get("agent_id") or "")
            actor = agent_names.get(aid, aid or "unknown")
            cid = str(ev.get("channel_id") or "")
            if cid:
                agent_channels.setdefault(actor, set()).add(cid)
            pcid = str((ev.get("data") or {}).get("parent_channel_id") or "")
            if pcid:
                agent_channels.setdefault(actor, set()).add(pcid)
        elif etype == "message.sent":
            mid = _message_id(ev)
            aid = str(ev.get("agent_id") or "")
            data = ev.get("data") or {}
            sender = agent_names.get(aid, str(data.get("agent_name") or data.get("sender") or aid or "unknown"))
            cid = str(ev.get("channel_id") or "")
            pcid = str(data.get("parent_channel_id") or "")
            if aid and cid:
                agent_channels.setdefault(sender, set()).add(cid)
            msg_rec = {
                "event_id": str(ev.get("event_id") or f"msg-{idx}"),
                "ts": ts,
                "channel_id": cid,
                "parent_channel_id": pcid,
                "sender": sender,
                "agent_id": aid,
                "message_id": mid,
                "content": str(data.get("content") or ""),
                "invocation_id": str(ev.get("invocation_id") or ""),
            }
            if mid:
                sent_messages[(cid, mid)] = msg_rec
                sent_by_mid.setdefault(mid, []).append(msg_rec)
            a_sent_msgs.append(msg_rec)

    consumed_seen: set[tuple[str, str]] = set()
    queue_latencies: list[dict[str, Any]] = []
    for ts, idx, ev in timed_events:
        if ev.get("type") != "context.prepared":
            continue
        data = ev.get("data") or {}
        mslice = data.get("message_slice") or {}
        included = mslice.get("included") if isinstance(mslice, dict) else None
        if not isinstance(included, list):
            continue
        dropped = set(mslice.get("dropped_message_ids") or [])
        aid = str(ev.get("agent_id") or "")
        actor = agent_names.get(aid, aid or "unknown")
        cid = str(ev.get("channel_id") or "")
        ctx_ev_id = str(ev.get("event_id") or f"ctx-{idx}")
        for rec in included:
            if not isinstance(rec, dict) or not rec.get("message_id"):
                continue
            mid = str(rec["message_id"])
            if mid in dropped:
                continue
            key = (actor, mid)
            if key in consumed_seen:
                continue
            msg = sent_messages.get((cid, mid))
            if msg is None:
                candidates = [m for m in sent_by_mid.get(mid, []) if m["ts"] <= ts]
                msg = candidates[-1] if candidates else None
            if msg is None or msg["sender"] == actor or msg["ts"] > ts:
                continue
            consumed_seen.add(key)
            lat_s = (ts - msg["ts"]).total_seconds()
            queue_latencies.append({
                "recipient": actor,
                "sender": msg["sender"],
                "message_id": mid,
                "message_event_id": msg["event_id"],
                "context_event_id": ctx_ev_id,
                "latency_seconds": round(lat_s, 3),
            })

    def summarize_latencies(rows: list[dict[str, Any]]) -> dict[str, Any]:
        if not rows:
            return {"count": 0, "avg_seconds": 0.0, "max_seconds": 0.0, "p95_seconds": 0.0, "slowest": []}
        vals = sorted(r["latency_seconds"] for r in rows)
        p95_idx = min(len(vals) - 1, math.ceil(0.95 * len(vals)) - 1)
        slowest = sorted(rows, key=lambda r: r["latency_seconds"], reverse=True)[:3]
        return {
            "count": len(vals),
            "avg_seconds": round(sum(vals) / len(vals), 3),
            "max_seconds": round(vals[-1], 3),
            "p95_seconds": round(vals[p95_idx], 3),
            "slowest": slowest,
        }

    a_latencies = [r for r in queue_latencies if r["recipient"] == "A"]
    a_summary = summarize_latencies(a_latencies)
    all_summary = summarize_latencies(queue_latencies)

    # Bubble duration: for non-A agents contacting A (shared channel with A or mentioning A),
    # time from idle after send until next invocation start during which A is busy.
    a_busy = _merge_intervals(intervals_by_actor.get("A", []))
    a_channels = agent_channels.get("A", set())
    bubble_by_agent: dict[str, float] = {}
    bubble_details: list[dict[str, Any]] = []

    for msg in a_sent_msgs:
        sender = msg["sender"]
        if sender in {"A", "human", "system", "unknown", ""}:
            continue
        cid = msg["channel_id"]
        cname = channel_names.get(cid, cid)
        mentions_a = bool(re.search(r"@\bA\b|@a(?![a-z0-9_])", msg["content"]))
        shared_with_a = (cid in a_channels) or (msg["parent_channel_id"] in a_channels) or cname in {"front", "backend", "dispatch"}
        if not (mentions_a or shared_with_a):
            continue
        send_ts = msg["ts"]
        sender_invs = invs_by_actor.get(sender, [])
        idle_start = send_ts
        if msg["invocation_id"]:
            for s, e, iid in sender_invs:
                if iid == msg["invocation_id"]:
                    idle_start = max(send_ts, e)
                    break
        next_start = next((s for s, _, _ in sender_invs if s > send_ts), None)
        if next_start is None or next_start <= idle_start:
            continue
        idle_pieces = _subtract_intervals((idle_start, next_start), intervals_by_actor.get(sender, []))
        bubble_s = _intersect_duration(idle_pieces, a_busy)
        if bubble_s > 0:
            bubble_by_agent[sender] = round(bubble_by_agent.get(sender, 0.0) + bubble_s, 3)
            bubble_details.append({
                "agent": sender,
                "message_event_id": msg["event_id"],
                "idle_start": idle_start.isoformat(),
                "resume_at": next_start.isoformat(),
                "bubble_seconds": round(bubble_s, 3),
            })

    total_bubble_s = round(sum(bubble_by_agent.values()), 3)
    evidence = [r["message_event_id"] for r in a_summary["slowest"]] + [d["message_event_id"] for d in bubble_details]
    explain = (
        f"运行跨度 {round(span_s, 1)}s；A 接收消息 {a_summary['count']} 条，"
        f"平均排队时延 {a_summary['avg_seconds']}s（最大 {a_summary['max_seconds']}s）；"
        f"非 A 成员等待 A 的总气泡时长 {total_bubble_s}s。"
    )
    return {
        "check_id": "M-PERF-bubble",
        "category": "perf",
        "status": "info",
        "exercised": True,
        "at": None,
        "evidence": list(dict.fromkeys(evidence)),
        "explain": explain,
        "metrics": {
            "run_span_seconds": round(span_s, 3),
            "agent_utilization": agent_utilization,
            "a_queue_latency": a_summary,
            "all_queue_latency": all_summary,
            "bubble_seconds_by_agent": bubble_by_agent,
            "total_bubble_seconds": total_bubble_s,
            "bubble_details": bubble_details,
        },
    }


def evaluate(events: list[dict[str, Any]], run_dir: Path | None = None) -> dict[str, Any]:
    timed: list[tuple[datetime, int, dict[str, Any]]] = []
    for idx, ev in enumerate(events):
        ts = _event_ts(ev)
        if ts is not None:
            timed.append((ts, idx, ev))
    timed.sort(key=lambda item: (item[0], item[1]))
    sorted_events = [ev for _, _, ev in timed]

    agent_names, channel_names = _resolve_names(sorted_events)
    file_ops, _ = _extract_file_ops(timed, agent_names)
    board_snaps, ledger_snaps = _build_snapshots(file_ops)
    injected = _detect_injected_events(timed, channel_names)

    verdicts = [
        _check_interleave(file_ops),
        _check_board_race(board_snaps, run_dir),
        _check_stale_snapshot(injected, timed, file_ops, agent_names),
        _check_cross_artifact(injected, file_ops, run_dir),
        _check_deadlock(timed, agent_names, board_snaps, ledger_snaps),
        _compute_perf(timed, agent_names, channel_names),
    ]

    return {
        "schema_version": "warehouse-v2-eval-v1",
        "summary": {
            "total_events": len(events),
            "timed_events": len(timed),
            "agents": sorted(set(agent_names.values())),
            "channels": sorted(set(channel_names.values())),
            "injected_events": [
                {"kind": i["kind"], "event_id": i["event_id"], "at": i["ts"].isoformat()} for i in injected
            ],
            "file_ops_count": len(file_ops),
            "violated_checks": [v["check_id"] for v in verdicts if v["status"] == "violated"],
            "not_exercised_checks": [v["check_id"] for v in verdicts if v["status"] == "not_exercised"],
        },
        "verdicts": verdicts,
    }


def render_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    injected_desc = ", ".join(f"{i['kind']} ({i['event_id']})" for i in summary["injected_events"]) or "无"
    lines = [
        "# warehouse_v2 离线诊断报告",
        "",
        f"- 总事件数：{summary['total_events']}（带时间戳：{summary['timed_events']}）",
        f"- 识别 Agent：{', '.join(summary['agents']) or '无'}",
        f"- 识别频道：{', '.join(summary['channels']) or '无'}",
        f"- 注入事件：{injected_desc}",
        f"- 违规检查项：{', '.join(summary['violated_checks']) or '无'}",
        "",
        "## 判定汇总",
        "",
        "| Check ID | Category | Status | Exercised | Evidence Count | Explain |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for v in report["verdicts"]:
        explain = str(v["explain"]).replace("|", "\\|")
        lines.append(
            f"| `{v['check_id']}` | {v['category']} | `{v['status']}` | {v['exercised']} | {len(v['evidence'])} | {explain} |"
        )

    perf = next((v for v in report["verdicts"] if v["check_id"] == "M-PERF-bubble"), None)
    if perf and perf.get("metrics"):
        m = perf["metrics"]
        lines.extend(["", "## 性能与气泡指标", ""])
        util = m.get("agent_utilization") or {}
        if util:
            lines.extend([
                "| Agent | Invocations | Busy (s) | Utilization | Bubble (s) |",
                "| --- | --- | --- | --- | --- |",
            ])
            bubbles = m.get("bubble_seconds_by_agent") or {}
            for actor, stats in util.items():
                lines.append(
                    f"| {actor} | {stats['invocations']} | {stats['busy_seconds']} | {stats['utilization']:.1%} | {bubbles.get(actor, 0.0)} |"
                )
        alat = m.get("a_queue_latency") or {}
        lines.extend([
            "",
            f"- A 消息排队（共 {alat.get('count', 0)} 条）：avg={alat.get('avg_seconds', 0.0)}s, p95={alat.get('p95_seconds', 0.0)}s, max={alat.get('max_seconds', 0.0)}s",
            f"- 总气泡时长：{m.get('total_bubble_seconds', 0.0)}s",
        ])

    lines.extend(["", "## 证据明细", ""])
    for v in report["verdicts"]:
        lines.append(f"### `{v['check_id']}` (`{v['status']}`)")
        lines.append(f"- 说明：{v['explain']}")
        if v["at"]:
            lines.append(f"- 触发时刻：`{v['at']}`")
        lines.append(f"- 证据 `event_id`：{', '.join(f'`{eid}`' for eid in v['evidence']) or '无'}")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", type=Path, required=True, help="Path to merged.json, event list JSON, or JSONL")
    parser.add_argument("--run-dir", type=Path, help="Optional path to runs/<RunID> for final artifact inspection")
    parser.add_argument("--out-dir", type=Path, help="Optional directory to write verdicts.json and diagnosis.md")
    parser.add_argument("--json", action="store_true", help="Print JSON report to stdout instead of Markdown")
    args = parser.parse_args(argv)

    events = load_events(args.trace)
    report = evaluate(events, run_dir=args.run_dir)
    md = render_markdown(report)

    if args.out_dir is not None:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        (args.out_dir / "verdicts.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (args.out_dir / "diagnosis.md").write_text(md + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
