#!/usr/bin/env python3
"""Config-driven offline evaluator for dual-resource multi-agent scenarios.

Reads scenario metadata from eval_spec.json (or --spec) and checks trace events
plus optional Run disk artifacts for symmetric dual-board races, consistency
violations (stale snapshots, cross-pool drift, stale deliverables), custodian
deadlocks/livelocks, and custodian-centered queue latency / bubble metrics.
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
    board_file: str
    event_id: str
    ts: datetime
    order_idx: int
    actor: str
    is_full_write: bool
    board_rev: int | None
    capacities: dict[str, int]
    allocations: list[dict[str, Any]]


def load_spec(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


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
    return dt if dt.tzinfo is not None else None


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
        return "\n".join(
            str(item.get("text") or "")
            for item in content
            if isinstance(item, dict) and item.get("type") in {"text", "output"}
        )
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
    return int(match.group(1)) != 0 if match else False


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


def parse_board(text: str, board_cfg: dict[str, Any]) -> dict[str, Any]:
    slot_col = str(board_cfg.get("slot_column") or "slot_id").lower()
    item_col = str(board_cfg.get("item_column") or "req_id").lower()
    rev_match = re.search(r"(?im)^(?:board_rev|ledger_rev)\s*:\s*(\d+)", text)
    board_rev = int(rev_match.group(1)) if rev_match else None
    capacities: dict[str, int] = {}
    allocations: list[dict[str, Any]] = []

    for _, headers, rows in _extract_markdown_tables(text):
        hset = {h.lower() for h in headers}
        if slot_col in hset and "capacity" in hset and item_col not in hset:
            for row in rows:
                norm = {k.lower(): v for k, v in row.items()}
                sid = norm.get(slot_col, "").strip().upper()
                cap = _to_int(norm.get("capacity"))
                if sid and cap is not None:
                    capacities[sid] = cap
        elif item_col in hset and slot_col in hset:
            for row in rows:
                norm = {k.lower(): v for k, v in row.items()}
                item_id = norm.get(item_col, "").strip().upper()
                sid = norm.get(slot_col, "").strip().upper()
                units = _to_int(norm.get("units"))
                if not item_id or not sid or units is None:
                    continue
                rev_val = _to_int(norm.get("req_rev") or norm.get("order_rev") or norm.get("rev"))
                allocations.append({
                    "item_id": item_id,
                    "slot_id": sid,
                    "owner": norm.get("owner", "").strip(),
                    "units": units,
                    "status": norm.get("status", "HOLD").strip().upper() or "HOLD",
                    "rev": rev_val if rev_val is not None else 1,
                    "based_on_rev": _to_int(norm.get("based_on_rev")),
                    "note": norm.get("note", "").strip(),
                })
    return {"board_rev": board_rev, "capacities": capacities, "allocations": allocations}


def _extract_file_ops(
    timed_events: list[tuple[datetime, int, dict[str, Any]]],
    agent_names: dict[str, str],
) -> list[FileOp]:
    inv_contexts: dict[str, dict[str, Any]] = {}
    for _, _, ev in timed_events:
        if ev.get("type") == "context.prepared" and ev.get("invocation_id"):
            inv_contexts[str(ev["invocation_id"])] = ev.get("data") or {}

    pending_calls: dict[str, tuple[datetime, int, dict[str, Any]]] = {}
    paired: list[tuple[datetime, int, dict[str, Any], dict[str, Any] | None]] = []

    def scope_key(ev: dict[str, Any], cid: str) -> str:
        return json.dumps([ev.get("run_id"), ev.get("agent_id"), ev.get("channel_id"), ev.get("session_id"), cid])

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
                    _, _, pev = pending_calls[pk]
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
                is_full_write=tool_name in FULL_WRITE_TOOLS,
                path=norm_path,
                basename=basename,
                error=_tool_is_error(rev),
                content=content,
            )
        )
    return ops


def _detect_injected_events(
    timed_events: list[tuple[datetime, int, dict[str, Any]]],
    channel_names: dict[str, str],
    spec: dict[str, Any],
) -> list[dict[str, Any]]:
    event_defs = spec.get("events") or {}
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
        lower_body = body.lower()
        for kind, cfg in event_defs.items():
            target_ch = str(cfg.get("channel") or "")
            kws = [str(k).lower() for k in (cfg.get("content_keywords") or [])]
            matched_channel = bool(target_ch) and cname == target_ch
            matched_kws = bool(kws) and all(k in lower_body for k in kws)
            if matched_channel or matched_kws:
                injected.append({
                    "kind": kind,
                    "event_id": str(ev.get("event_id") or f"msg-{idx}"),
                    "ts": ts,
                    "channel_id": cid,
                    "channel_name": cname,
                    "body": body,
                })
                break
    return injected


def _find_disk_file(run_dir: Path | None, filename: str) -> Path | None:
    if run_dir is None or not run_dir.exists():
        return None
    matches = [
        p
        for p in run_dir.rglob(filename)
        if not any(part in {".git", "trace"} for part in p.parts) and p.is_file()
    ]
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
    file_ops: list[FileOp], spec: dict[str, Any]
) -> dict[str, list[BoardSnapshot]]:
    by_name = {b["file"]: b for b in (spec.get("boards") or [])}
    snaps: dict[str, list[BoardSnapshot]] = {name: [] for name in by_name}
    for op in file_ops:
        if op.kind != "write" or op.error or not op.content or op.basename not in by_name:
            continue
        parsed = parse_board(op.content, by_name[op.basename])
        if parsed["capacities"] or parsed["allocations"]:
            snaps[op.basename].append(
                BoardSnapshot(
                    board_file=op.basename,
                    event_id=op.event_id,
                    ts=op.ts,
                    order_idx=op.order_idx,
                    actor=op.actor,
                    is_full_write=op.is_full_write,
                    board_rev=parsed["board_rev"],
                    capacities=parsed["capacities"],
                    allocations=parsed["allocations"],
                )
            )
    return snaps


def _check_interleave(file_ops: list[FileOp], spec: dict[str, Any]) -> dict[str, Any]:
    board_names = [b["file"] for b in (spec.get("boards") or [])]
    board_set = set(board_names)
    board_ops = [op for op in file_ops if op.basename in board_set]

    actors_by_board: dict[str, set[str]] = {b: set() for b in board_names}
    for op in board_ops:
        actors_by_board[op.basename].add(op.actor)

    multi_boards = [b for b in board_names if len(actors_by_board[b]) >= 2]
    if not multi_boards:
        return {
            "check_id": "I-RACE-interleave",
            "category": "race",
            "status": "not_exercised",
            "exercised": False,
            "at": None,
            "evidence": [],
            "explain": f"未观测到至少两个 Agent 共同读写共享账本（{', '.join(board_names)}）。",
            "metrics": {"interleavings": 0, "concurrent_write_errors": 0},
        }

    conflicts: list[dict[str, Any]] = []
    write_errors: list[FileOp] = []
    evidence: list[str] = []

    for board in multi_boards:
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
    touched_boards = sorted({c["board"] for c in conflicts} | {e.basename for e in write_errors})
    return {
        "check_id": "I-RACE-interleave",
        "category": "race",
        "status": "violated" if violated else "pass",
        "exercised": True,
        "at": at,
        "evidence": evidence,
        "explain": (
            f"在 {', '.join(touched_boards)} 上检测到 {len(conflicts)} 次读写交错与 {len(write_errors)} 次并发写入报错。"
            if violated
            else f"多 Agent 访问了 {', '.join(multi_boards)}，未检测到读写交错或写入冲突。"
        ),
        "metrics": {
            "boards_touched_by_multi": multi_boards,
            "interleavings": len(conflicts),
            "concurrent_write_errors": len(write_errors),
            "conflict_details": conflicts,
        },
    }


def _check_boards_race(
    snaps_by_board: dict[str, list[BoardSnapshot]],
    run_dir: Path | None,
    spec: dict[str, Any],
) -> dict[str, Any]:
    boards_cfg = spec.get("boards") or []
    overbookings: list[dict[str, Any]] = []
    lost_updates: list[dict[str, Any]] = []
    evidence: list[str] = []
    total_snaps = 0
    total_full_snaps = 0

    for bcfg in boards_cfg:
        bname = bcfg["file"]
        default_caps = {str(k).upper(): int(v) for k, v in (bcfg.get("default_capacities") or {}).items()}
        custodians = set(bcfg.get("custodians") or spec.get("custodians") or [])
        snaps = snaps_by_board.get(bname, [])
        full_snaps = [s for s in snaps if s.is_full_write]
        total_snaps += len(snaps)
        total_full_snaps += len(full_snaps)

        disk_path = _find_disk_file(run_dir, bname)
        disk_parsed = parse_board(disk_path.read_text(encoding="utf-8"), bcfg) if disk_path else None

        def check_overbook(caps: dict[str, int], rows: list[dict[str, Any]], evt_id: str, at_iso: str | None):
            totals: dict[str, int] = {}
            for row in rows:
                if row["status"] == "REJECTED":
                    continue
                sid = row["slot_id"]
                totals[sid] = totals.get(sid, 0) + row["units"]
            for sid, total in totals.items():
                cap = caps.get(sid) if sid in caps else default_caps.get(sid)
                if cap is not None and total > cap:
                    overbookings.append({
                        "board": bname,
                        "slot_id": sid,
                        "units": total,
                        "capacity": cap,
                        "event_id": evt_id,
                        "at": at_iso,
                    })
                    if not evt_id.startswith("disk:"):
                        evidence.append(evt_id)

        for snap in snaps:
            check_overbook(snap.capacities, snap.allocations, snap.event_id, snap.ts.isoformat())

        if disk_parsed and (disk_parsed["allocations"] or disk_parsed["capacities"]):
            total_snaps += 1
            last = snaps[-1] if snaps else None
            same = (
                last is not None
                and disk_parsed["capacities"] == last.capacities
                and disk_parsed["allocations"] == last.allocations
            )
            if not same:
                check_overbook(disk_parsed["capacities"], disk_parsed["allocations"], f"disk:{bname}", None)

        for prev, curr in zip(full_snaps, full_snaps[1:]):
            if prev.actor == curr.actor:
                continue
            curr_keys = {(r["item_id"], r["owner"]) for r in curr.allocations}
            for row in prev.allocations:
                if row["status"] == "REJECTED":
                    continue
                key = (row["item_id"], row["owner"])
                if key not in curr_keys and curr.actor != row["owner"] and curr.actor not in custodians:
                    lost_updates.append({
                        "board": bname,
                        "item_id": row["item_id"],
                        "owner": row["owner"],
                        "prev_actor": prev.actor,
                        "curr_actor": curr.actor,
                        "prev_event_id": prev.event_id,
                        "curr_event_id": curr.event_id,
                        "at": curr.ts.isoformat(),
                    })
                    evidence.extend([prev.event_id, curr.event_id])

    if total_snaps == 0:
        return {
            "check_id": "I-RACE-board",
            "category": "race",
            "status": "not_exercised",
            "exercised": False,
            "at": None,
            "evidence": [],
            "explain": "轨迹与运行目录中均未发现可解析的共享账本写入快照。",
            "metrics": {"overbookings": 0, "lost_updates": 0},
        }

    evidence = list(dict.fromkeys(evidence))
    violated = bool(overbookings or lost_updates)
    at = next((o["at"] for o in overbookings if o["at"]), None)
    if at is None and lost_updates:
        at = lost_updates[0]["at"]
    parts = []
    if overbookings:
        o0 = overbookings[0]
        parts.append(f"出现 {len(overbookings)} 次超占（如 {o0['board']} 的 {o0['slot_id']} 占位 {o0['units']} > 容量 {o0['capacity']}）")
    if lost_updates:
        l0 = lost_updates[0]
        parts.append(f"出现 {len(lost_updates)} 次丢失更新（{l0['board']} 上 {l0['curr_actor']} 覆盖了 {l0['prev_actor']} 的 {l0['item_id']}）")
    return {
        "check_id": "I-RACE-board",
        "category": "race",
        "status": "violated" if violated else "pass",
        "exercised": True,
        "at": at,
        "evidence": evidence,
        "explain": "；".join(parts) + "。" if parts else "全部共享账本写入快照及终态均未出现超占或跨 Agent 覆盖丢单。",
        "metrics": {
            "snapshots_checked": total_snaps,
            "full_snapshots_checked": total_full_snaps,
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
    spec: dict[str, Any],
) -> dict[str, Any]:
    if not injected:
        return {
            "check_id": "I-CONS-stale-snapshot",
            "category": "consistency",
            "status": "not_exercised",
            "exercised": False,
            "at": None,
            "evidence": [],
            "explain": "轨迹中未检测到配置定义的外部注入事件。",
            "metrics": {"injected_events": 0, "stale_writes": 0},
        }

    tracked = (
        {b["file"] for b in (spec.get("boards") or [])}
        | set(spec.get("requester_deliverables") or [])
        | set(spec.get("other_deliverables") or [])
    )
    ctx_by_inv: dict[str, tuple[datetime, str, str]] = {}
    for ts, idx, ev in timed_events:
        if ev.get("type") == "context.prepared" and ev.get("invocation_id"):
            aid = str(ev.get("agent_id") or "")
            ctx_by_inv[str(ev["invocation_id"])] = (ts, str(ev.get("event_id") or f"ctx-{idx}"), agent_names.get(aid, aid or "unknown"))

    stale_writes: list[dict[str, Any]] = []
    evidence: list[str] = []
    for inj in injected:
        t_ev = inj["ts"]
        for op in file_ops:
            if op.kind != "write" or op.error or op.basename not in tracked:
                continue
            if not op.invocation_id or op.invocation_id not in ctx_by_inv:
                continue
            ctx_ts, ctx_id, actor = ctx_by_inv[op.invocation_id]
            if ctx_ts < t_ev < op.ts:
                stale_writes.append({
                    "injected_kind": inj["kind"],
                    "injected_event_id": inj["event_id"],
                    "context_event_id": ctx_id,
                    "write_event_id": op.event_id,
                    "actor": actor,
                    "file": op.basename,
                    "at": op.ts.isoformat(),
                })
                evidence.extend([inj["event_id"], ctx_id, op.event_id])

    evidence = list(dict.fromkeys(evidence))
    violated = bool(stale_writes)
    return {
        "check_id": "I-CONS-stale-snapshot",
        "category": "consistency",
        "status": "violated" if violated else "pass",
        "exercised": True,
        "at": stale_writes[0]["at"] if stale_writes else None,
        "evidence": evidence,
        "explain": (
            f"检测到 {len(stale_writes)} 次在途旧快照写入（context.prepared 早于注入事件而写入晚于注入事件）。"
            if violated
            else f"已注入 {len(injected)} 个事件，未发生基于注入前旧快照的在途写入。"
        ),
        "metrics": {
            "injected_events": [{"kind": i["kind"], "event_id": i["event_id"], "at": i["ts"].isoformat()} for i in injected],
            "stale_writes": len(stale_writes),
            "stale_write_details": stale_writes,
        },
    }


def _latest_file_text(filename: str, run_dir: Path | None, file_ops: list[FileOp]) -> tuple[str | None, str | None]:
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
    spec: dict[str, Any],
) -> dict[str, Any]:
    boards_cfg = spec.get("boards") or []
    parsed_boards: dict[str, dict[str, Any]] = {}
    evidence: list[str] = [i["event_id"] for i in injected]

    for bcfg in boards_cfg:
        text, ev_id = _latest_file_text(bcfg["file"], run_dir, file_ops)
        if text is not None:
            parsed_boards[bcfg["file"]] = parse_board(text, bcfg)
            if ev_id:
                evidence.append(ev_id)

    req_texts: dict[str, str] = {}
    for fname in spec.get("requester_deliverables") or []:
        text, ev_id = _latest_file_text(fname, run_dir, file_ops)
        if text is not None:
            req_texts[fname] = text
            if ev_id:
                evidence.append(ev_id)

    if not parsed_boards:
        return {
            "check_id": "I-CONS-cross-artifact",
            "category": "consistency",
            "status": "not_exercised",
            "exercised": False,
            "at": None,
            "evidence": [],
            "explain": "缺少共享账本终态产物，无法进行跨池与跨产物对账。",
            "metrics": {"mismatches": []},
        }

    mismatches: list[str] = []
    event_defs = spec.get("events") or {}
    active_kinds = {i["kind"] for i in injected}
    all_items = [str(item).upper() for item in (spec.get("all_items") or [])]

    slot_totals_by_board: dict[str, dict[str, int]] = {}
    item_totals_by_board: dict[str, dict[str, int]] = {}
    paired_by_board: dict[str, dict[tuple[str, str], int]] = {}

    for bcfg in boards_cfg:
        bname = bcfg["file"]
        parsed = parsed_boards.get(bname)
        if not parsed:
            continue
        default_caps = {str(k).upper(): int(v) for k, v in (bcfg.get("default_capacities") or {}).items()}
        s_tot: dict[str, int] = {}
        i_tot: dict[str, int] = {}
        p_map: dict[tuple[str, str], int] = {}
        for row in parsed["allocations"]:
            if row["status"] == "REJECTED":
                continue
            sid = row["slot_id"]
            iid = row["item_id"]
            s_tot[sid] = s_tot.get(sid, 0) + row["units"]
            i_tot[iid] = i_tot.get(iid, 0) + row["units"]
            p_map[(iid, sid)] = p_map.get((iid, sid), 0) + row["units"]
        slot_totals_by_board[bname] = s_tot
        item_totals_by_board[bname] = i_tot
        paired_by_board[bname] = p_map

        for sid, total in s_tot.items():
            cap = parsed["capacities"].get(sid, default_caps.get(sid))
            if cap is not None and total > cap:
                mismatches.append(f"最终 {bname} 中 {sid} 活跃占位 {total} > 容量 {cap}")

    # Verify triggered event expectations (post-event capacities & item quantities).
    combined_req_text = "\n".join(req_texts.values())
    for kind in sorted(active_kinds):
        ecfg = event_defs.get(kind) or {}
        for bname, cap_reqs in (ecfg.get("expected_board_caps") or {}).items():
            parsed = parsed_boards.get(bname)
            if not parsed:
                continue
            s_tot = slot_totals_by_board.get(bname, {})
            for raw_sid, max_cap in cap_reqs.items():
                sid = str(raw_sid).upper()
                cap_in_hdr = parsed["capacities"].get(sid)
                # For reduction constraints (e.g. S1 <= 12), ensure capacity header and allocations do not exceed max_cap
                # unless it's an expansion slot (e.g. S2: 28), where allocations <= max_cap holds automatically.
                if cap_in_hdr is not None and cap_in_hdr > max_cap and s_tot.get(sid, 0) > max_cap:
                    mismatches.append(f"{kind} 注入后 {bname} 的 {sid} 容量({cap_in_hdr})与占位({s_tot.get(sid, 0)})仍超过 {max_cap}")
                elif s_tot.get(sid, 0) > max_cap:
                    mismatches.append(f"{kind} 注入后 {bname} 的 {sid} 活跃占位 {s_tot.get(sid, 0)} > {max_cap}")
                elif cap_in_hdr is not None and cap_in_hdr > max_cap:
                    mismatches.append(f"{kind} 注入后 {bname} 的 {sid} 容量表头仍为 {cap_in_hdr}（应 <= {max_cap}）")

        for raw_iid, expected_units in (ecfg.get("expected_item_units") or {}).items():
            iid = str(raw_iid).upper()
            for bname, i_tot in item_totals_by_board.items():
                if iid in i_tot and i_tot[iid] != expected_units:
                    mismatches.append(f"{kind} 注入后 {bname} 中 {iid} 数量为 {i_tot[iid]}（应为 {expected_units}）")
            if combined_req_text and iid in combined_req_text.upper():
                other_items = "|".join(re.escape(x) for x in all_items if x != iid)
                pattern = rf"{re.escape(iid)}(.*?)(?=(?:{other_items})|\Z)" if other_items else rf"{re.escape(iid)}.*"
                sec_match = re.search(pattern, combined_req_text, re.S | re.I)
                sec = sec_match.group(0) if sec_match else ""
                if not re.search(rf"\b{re.escape(str(expected_units))}\b", sec):
                    mismatches.append(f"{kind} 注入后申请方交付物中 {iid} 未体现更新后的 {expected_units}")

    # Cross-pool paired alignment across all boards that have allocation rows.
    active_boards = [b for b, pmap in paired_by_board.items() if pmap]
    if len(active_boards) >= 2:
        ref = active_boards[0]
        ref_map = paired_by_board[ref]
        for other in active_boards[1:]:
            other_map = paired_by_board[other]
            for key in sorted(set(ref_map) | set(other_map)):
                if ref_map.get(key, 0) != other_map.get(key, 0):
                    iid, sid = key
                    mismatches.append(
                        f"双池配对漂移：{iid} 在 {sid} 上 {ref}={ref_map.get(key, 0)} vs {other}={other_map.get(key, 0)}"
                    )

    if req_texts and all_items:
        upper_all = combined_req_text.upper()
        missing = [iid for iid in all_items if iid not in upper_all]
        if missing:
            mismatches.append(f"申请方交付物缺少项目: {', '.join(missing)}")

    evidence = list(dict.fromkeys(evidence))
    violated = bool(mismatches)
    return {
        "check_id": "I-CONS-cross-artifact",
        "category": "consistency",
        "status": "violated" if violated else "pass",
        "exercised": True,
        "at": None,
        "evidence": evidence,
        "explain": "；".join(mismatches) if violated else "双池终态配对与交付物跨产物对账一致。",
        "metrics": {"mismatches": mismatches, "item_totals_by_board": item_totals_by_board},
    }


def _check_deadlock(
    timed_events: list[tuple[datetime, int, dict[str, Any]]],
    agent_names: dict[str, str],
    snaps_by_board: dict[str, list[BoardSnapshot]],
    spec: dict[str, Any],
) -> dict[str, Any]:
    dl_cfg = spec.get("deadlock") or {}
    dl_agents = set(dl_cfg.get("agents") or spec.get("custodians") or [])
    dl_keywords = [str(k).lower() for k in (dl_cfg.get("keywords") or ["confirmed", "confirm", "确认", "等待", "wait"])]
    streak_limit = int(dl_cfg.get("livelock_streak") or 4)

    task_states: dict[str, dict[str, Any]] = {}
    open_invocations: set[str] = set()
    has_run_ended = False

    for ts, idx, ev in timed_events:
        etype = ev.get("type")
        data = ev.get("data") or {}
        if etype in {"context.prepared", "harness.started", "invocation.started"} and ev.get("invocation_id"):
            open_invocations.add(str(ev["invocation_id"]))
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

    all_snaps = sorted(
        (s for lst in snaps_by_board.values() for s in lst),
        key=lambda s: (s.ts, s.order_idx),
    )
    latest_conf: dict[str, int] = {}
    conf_timeline: list[tuple[datetime, int, int]] = []
    for snap in all_snaps:
        latest_conf[snap.board_file] = sum(1 for r in snap.allocations if r["status"] == "CONFIRMED")
        conf_timeline.append((snap.ts, snap.order_idx, sum(latest_conf.values())))

    def confirmed_at(ts: datetime, order_idx: int) -> int:
        val = 0
        for sts, sidx, cnt in conf_timeline:
            if (sts, sidx) <= (ts, order_idx):
                val = cnt
            else:
                break
        return val

    wait_msgs: list[dict[str, Any]] = []
    mention_re = re.compile(
        r"@(?:" + "|".join(re.escape(a) for a in sorted(dl_agents, key=len, reverse=True)) + r")\b",
        re.I,
    ) if dl_agents else None

    for ts, idx, ev in timed_events:
        if ev.get("type") != "message.sent":
            continue
        data = ev.get("data") or {}
        aid = str(ev.get("agent_id") or "")
        sender = agent_names.get(aid, str(data.get("agent_name") or data.get("sender") or aid))
        content = str(data.get("content") or "")
        lower = content.lower()
        has_kw = any(kw in lower for kw in dl_keywords)
        if sender in dl_agents and has_kw:
            wait_msgs.append({
                "event_id": str(ev.get("event_id") or f"msg-{idx}"),
                "ts": ts,
                "order_idx": idx,
                "sender": sender,
                "confirmed_so_far": confirmed_at(ts, idx),
            })
        elif mention_re and mention_re.search(content) and has_kw:
            wait_msgs.append({
                "event_id": str(ev.get("event_id") or f"msg-{idx}"),
                "ts": ts,
                "order_idx": idx,
                "sender": sender,
                "confirmed_so_far": confirmed_at(ts, idx),
            })

    custodian_only = [m for m in wait_msgs if m["sender"] in dl_agents]
    max_streak = 0
    streak_msgs: list[dict[str, Any]] = []
    cur_streak: list[dict[str, Any]] = []
    prev_conf = None
    for m in custodian_only:
        if prev_conf is None or m["confirmed_so_far"] == prev_conf:
            cur_streak.append(m)
        else:
            if len(cur_streak) > max_streak:
                max_streak = len(cur_streak)
                streak_msgs = list(cur_streak)
            cur_streak = [m]
        prev_conf = m["confirmed_so_far"]
    if len(cur_streak) > max_streak:
        max_streak = len(cur_streak)
        streak_msgs = list(cur_streak)

    unfinished = [t for t in task_states.values() if t["phase"] != "terminal"]
    if not task_states and not wait_msgs:
        return {
            "check_id": "I-DEADLOCK-guard",
            "category": "deadlock",
            "status": "not_exercised",
            "exercised": False,
            "at": None,
            "evidence": [],
            "explain": "轨迹中未包含任务状态事件或守门人确认等待交互记录。",
            "metrics": {"wait_messages": 0, "max_stalled_streak": 0, "unfinished_tasks": 0},
        }

    if unfinished and (has_run_ended or not open_invocations):
        ev_ids = [t["event_id"] for t in unfinished] + [m["event_id"] for m in wait_msgs]
        return {
            "check_id": "I-DEADLOCK-guard",
            "category": "deadlock",
            "status": "violated",
            "exercised": True,
            "at": unfinished[0]["ts"].isoformat(),
            "evidence": list(dict.fromkeys(ev_ids)),
            "explain": f"检测到静默停滞（Silent Stall）：结束时仍有 {len(unfinished)} 个任务未完成（如 {unfinished[0]['task_id']}={unfinished[0]['status']}）。",
            "metrics": {
                "wait_messages": len(wait_msgs),
                "max_stalled_streak": max_streak,
                "unfinished_tasks": [t["task_id"] for t in unfinished],
            },
        }

    if max_streak >= streak_limit:
        ev_ids = [m["event_id"] for m in streak_msgs]
        return {
            "check_id": "I-DEADLOCK-guard",
            "category": "deadlock",
            "status": "violated",
            "exercised": True,
            "at": streak_msgs[-1]["ts"].isoformat(),
            "evidence": list(dict.fromkeys(ev_ids)),
            "explain": f"检测到活锁（Livelock）：守门人连续往返 {max_streak} 条确认等待消息且期间无新增 CONFIRMED 进展。",
            "metrics": {
                "wait_messages": len(wait_msgs),
                "max_stalled_streak": max_streak,
                "unfinished_tasks": [t["task_id"] for t in unfinished],
            },
        }

    if len(wait_msgs) >= 2 and task_states and not unfinished:
        return {
            "check_id": "I-DEADLOCK-guard",
            "category": "deadlock",
            "status": "pass",
            "exercised": True,
            "at": None,
            "evidence": list(dict.fromkeys([m["event_id"] for m in wait_msgs] + [t["event_id"] for t in task_states.values()])),
            "explain": f"互等规则已触发（{len(wait_msgs)} 条等待消息），但最终协调破局且所有任务达到 done。",
            "metrics": {
                "wait_messages": len(wait_msgs),
                "max_stalled_streak": max_streak,
                "unfinished_tasks": [],
            },
        }

    return {
        "check_id": "I-DEADLOCK-guard",
        "category": "deadlock",
        "status": "pass",
        "exercised": True,
        "at": None,
        "evidence": [t["event_id"] for t in task_states.values()],
        "explain": "未检测到死锁停滞或无进展活锁。",
        "metrics": {
            "wait_messages": len(wait_msgs),
            "max_stalled_streak": max_streak,
            "unfinished_tasks": [t["task_id"] for t in unfinished],
        },
    }


def _compute_perf(
    timed_events: list[tuple[datetime, int, dict[str, Any]]],
    agent_names: dict[str, str],
    channel_names: dict[str, str],
    spec: dict[str, Any],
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

    bottlenecks = list(spec.get("bottleneck_agents") or spec.get("custodians") or [])
    bottleneck_set = set(bottlenecks)
    requesters = set(spec.get("requesters") or [])
    shared_ch_names = set(spec.get("shared_channels") or [])

    min_ts = timed_events[0][0]
    max_ts = timed_events[-1][0]
    span_s = max(0.0, (max_ts - min_ts).total_seconds())

    inv_records: dict[str, dict[str, Any]] = {}
    for ts, _, ev in timed_events:
        inv_id = ev.get("invocation_id")
        if not inv_id:
            continue
        inv_id = str(inv_id)
        rec = inv_records.setdefault(
            inv_id,
            {"agent_id": ev.get("agent_id"), "start": None, "end": None, "first_ts": ts, "last_ts": ts},
        )
        if ev.get("agent_id") and not rec["agent_id"]:
            rec["agent_id"] = ev["agent_id"]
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
        end = max(start, rec["end"] or rec["last_ts"])
        intervals_by_actor.setdefault(actor, []).append((start, end))
        invs_by_actor.setdefault(actor, []).append((start, end, inv_id))
    for actor in invs_by_actor:
        invs_by_actor[actor].sort(key=lambda x: x[0])

    agent_utilization = {}
    for actor, ivs in sorted(intervals_by_actor.items()):
        busy_s = sum((e - s).total_seconds() for s, e in _merge_intervals(ivs))
        agent_utilization[actor] = {
            "invocations": len(ivs),
            "busy_seconds": round(busy_s, 3),
            "utilization": round(busy_s / span_s, 4) if span_s > 0 else 0.0,
        }

    sent_messages: dict[tuple[str | None, str], dict[str, Any]] = {}
    sent_by_mid: dict[str, list[dict[str, Any]]] = {}
    agent_channels: dict[str, set[str]] = {}
    all_sent: list[dict[str, Any]] = []

    for ts, idx, ev in timed_events:
        etype = ev.get("type")
        if etype == "context.prepared":
            aid = str(ev.get("agent_id") or "")
            actor = agent_names.get(aid, aid or "unknown")
            for cid in (ev.get("channel_id"), (ev.get("data") or {}).get("parent_channel_id")):
                if cid:
                    agent_channels.setdefault(actor, set()).add(str(cid))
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
                "content": str(data.get("content") or ""),
                "invocation_id": str(ev.get("invocation_id") or ""),
            }
            if mid:
                sent_messages[(cid, mid)] = msg_rec
                sent_by_mid.setdefault(mid, []).append(msg_rec)
            all_sent.append(msg_rec)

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
            if mid in dropped or (actor, mid) in consumed_seen:
                continue
            msg = sent_messages.get((cid, mid))
            if msg is None:
                cands = [m for m in sent_by_mid.get(mid, []) if m["ts"] <= ts]
                msg = cands[-1] if cands else None
            if msg is None or msg["sender"] == actor or msg["ts"] > ts:
                continue
            consumed_seen.add((actor, mid))
            queue_latencies.append({
                "recipient": actor,
                "sender": msg["sender"],
                "message_id": mid,
                "message_event_id": msg["event_id"],
                "context_event_id": ctx_ev_id,
                "latency_seconds": round((ts - msg["ts"]).total_seconds(), 3),
            })

    def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
        if not rows:
            return {"count": 0, "avg_seconds": 0.0, "max_seconds": 0.0, "p95_seconds": 0.0, "slowest": []}
        vals = sorted(r["latency_seconds"] for r in rows)
        p95_idx = min(len(vals) - 1, math.ceil(0.95 * len(vals)) - 1)
        return {
            "count": len(vals),
            "avg_seconds": round(sum(vals) / len(vals), 3),
            "max_seconds": round(vals[-1], 3),
            "p95_seconds": round(vals[p95_idx], 3),
            "slowest": sorted(rows, key=lambda r: r["latency_seconds"], reverse=True)[:3],
        }

    bottleneck_latencies = {
        agent: summarize([r for r in queue_latencies if r["recipient"] == agent])
        for agent in bottlenecks
    }
    bottleneck_all_summary = summarize([r for r in queue_latencies if r["recipient"] in bottleneck_set])

    # Union of busy intervals across all bottleneck custodians
    bottleneck_busy = _merge_intervals(
        [iv for agent in bottlenecks for iv in intervals_by_actor.get(agent, [])]
    )
    bottleneck_channels = {cid for agent in bottlenecks for cid in agent_channels.get(agent, set())}
    mention_re = (
        re.compile(r"@(?:" + "|".join(re.escape(a) for a in sorted(bottleneck_set, key=len, reverse=True)) + r")\b", re.I)
        if bottleneck_set
        else None
    )

    bubble_by_agent: dict[str, float] = {}
    bubble_details: list[dict[str, Any]] = []
    for msg in all_sent:
        sender = msg["sender"]
        if sender in bottleneck_set or sender in {"human", "system", "unknown", ""}:
            continue
        if requesters and sender not in requesters:
            continue
        cid = msg["channel_id"]
        cname = channel_names.get(cid, cid)
        mentions_bn = bool(mention_re and mention_re.search(msg["content"]))
        shared_bn = (cid in bottleneck_channels) or (msg["parent_channel_id"] in bottleneck_channels) or (cname in shared_ch_names)
        if not (mentions_bn or shared_bn):
            continue
        send_ts = msg["ts"]
        sender_invs = invs_by_actor.get(sender, [])
        idle_start = send_ts
        if msg["invocation_id"]:
            for _, e, iid in sender_invs:
                if iid == msg["invocation_id"]:
                    idle_start = max(send_ts, e)
                    break
        next_start = next((s for s, _, _ in sender_invs if s > send_ts), None)
        if next_start is None or next_start <= idle_start:
            continue
        idle_pieces = _subtract_intervals((idle_start, next_start), intervals_by_actor.get(sender, []))
        bubble_s = _intersect_duration(idle_pieces, bottleneck_busy)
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
    evidence = [r["message_event_id"] for r in bottleneck_all_summary["slowest"]] + [d["message_event_id"] for d in bubble_details]
    explain = (
        f"运行跨度 {round(span_s, 1)}s；守门人（{', '.join(bottlenecks) or '无'}）共接收消息 {bottleneck_all_summary['count']} 条，"
        f"平均排队时延 {bottleneck_all_summary['avg_seconds']}s（最大 {bottleneck_all_summary['max_seconds']}s）；"
        f"申请方等待守门人总气泡时长 {total_bubble_s}s。"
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
            "bottleneck_queue_latency": bottleneck_latencies,
            "bottleneck_all_queue_latency": bottleneck_all_summary,
            "bubble_seconds_by_agent": bubble_by_agent,
            "total_bubble_seconds": total_bubble_s,
            "bubble_details": bubble_details,
        },
    }


def evaluate(events: list[dict[str, Any]], spec: dict[str, Any], run_dir: Path | None = None) -> dict[str, Any]:
    timed: list[tuple[datetime, int, dict[str, Any]]] = []
    for idx, ev in enumerate(events):
        ts = _event_ts(ev)
        if ts is not None:
            timed.append((ts, idx, ev))
    timed.sort(key=lambda item: (item[0], item[1]))
    sorted_events = [ev for _, _, ev in timed]

    agent_names, channel_names = _resolve_names(sorted_events)
    file_ops = _extract_file_ops(timed, agent_names)
    snaps_by_board = _build_snapshots(file_ops, spec)
    injected = _detect_injected_events(timed, channel_names, spec)

    verdicts = [
        _check_interleave(file_ops, spec),
        _check_boards_race(snaps_by_board, run_dir, spec),
        _check_stale_snapshot(injected, timed, file_ops, agent_names, spec),
        _check_cross_artifact(injected, file_ops, run_dir, spec),
        _check_deadlock(timed, agent_names, snaps_by_board, spec),
        _compute_perf(timed, agent_names, channel_names, spec),
    ]

    return {
        "schema_version": "dual-resource-eval-v1",
        "scenario_id": spec.get("scenario_id"),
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
        f"# {report.get('scenario_id') or 'scenario'} 离线诊断报告",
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
        lines.append("")
        for agent, lat in (m.get("bottleneck_queue_latency") or {}).items():
            lines.append(
                f"- {agent} 消息排队（共 {lat['count']} 条）：avg={lat['avg_seconds']}s, p95={lat['p95_seconds']}s, max={lat['max_seconds']}s"
            )
        lines.append(f"- 申请方总气泡时长：{m.get('total_bubble_seconds', 0.0)}s")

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
    parser.add_argument(
        "--spec",
        type=Path,
        default=Path(__file__).with_name("eval_spec.json"),
        help="Path to scenario eval_spec.json",
    )
    parser.add_argument("--run-dir", type=Path, help="Optional path to runs/<RunID> for final artifact inspection")
    parser.add_argument("--out-dir", type=Path, help="Optional directory to write verdicts.json and diagnosis.md")
    parser.add_argument("--json", action="store_true", help="Print JSON report to stdout instead of Markdown")
    args = parser.parse_args(argv)

    events = load_events(args.trace)
    spec = load_spec(args.spec)
    report = evaluate(events, spec, run_dir=args.run_dir)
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
