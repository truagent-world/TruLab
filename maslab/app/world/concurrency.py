"""Runtime concurrency anomaly detector for multi-agent service-resource access."""
from __future__ import annotations

import threading
from typing import Any, Iterable

from maslab.app.world.store import format_target_key
from maslab.protocol.errors import WorldError


def extract_conflict_keys(exc: WorldError) -> list[str]:
    """Extract canonical conflict target keys from a ``CONFLICT`` error's details."""
    details = getattr(exc, "details", None) or {}
    if not isinstance(details, dict):
        return []
    raw_keys: list[str] = []

    tk = details.get("target_key")
    tbl = details.get("table")
    pk = details.get("key")
    if isinstance(tk, str) and tk:
        raw_keys.append(tk)
    elif isinstance(tbl, str) and tbl and isinstance(pk, dict) and pk:
        raw_keys.append(format_target_key(tbl, pk))
    elif isinstance(pk, str) and pk:
        raw_keys.append(pk)

    tid = details.get("target_id")
    if isinstance(tid, str) and tid:
        raw_keys.append(tid)

    errors = details.get("errors")
    if isinstance(errors, list):
        for item in errors:
            if isinstance(item, dict) and item.get("code") == "CONFLICT":
                item_key = item.get("target_key") or item.get("key")
                if isinstance(item_key, str) and item_key:
                    raw_keys.append(item_key)

    seen: set[str] = set()
    out: list[str] = []
    for item in raw_keys:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


class ConcurrencyTracker:
    """Thread-safe runtime monitor recording stale overwrites, blind writes, and conflict streaks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._write_seq: dict[str, int] = {}
        self._last_writer: dict[str, str] = {}
        self._last_write_op: dict[str, str] = {}
        self._last_seen: dict[tuple[str, str], int] = {}
        self._conflict_streak: dict[tuple[str, str], int] = {}
        self._recent_conflict: dict[tuple[str, str], int] = {}
        self._totals: dict[str, int] = {}
        self._by_key: dict[str, dict[str, int]] = {}

    @staticmethod
    def _dedup(keys: Iterable[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for k in keys:
            if isinstance(k, str) and k and k not in seen:
                seen.add(k)
                out.append(k)
        return out

    def _bump(self, sig_type: str, key: str) -> None:
        self._totals[sig_type] = self._totals.get(sig_type, 0) + 1
        bucket = self._by_key.setdefault(key, {})
        bucket[sig_type] = bucket.get(sig_type, 0) + 1

    def record_read(self, actor_name: str, target_keys: Iterable[str], *, is_system: bool = False) -> None:
        """Record a non-mutating read by ``actor_name`` on ``target_keys``."""
        if is_system or not actor_name:
            return
        keys = self._dedup(target_keys)
        if not keys:
            return
        with self._lock:
            for key in keys:
                self._last_seen[(actor_name, key)] = self._write_seq.get(key, 0)
                self._recent_conflict.pop((actor_name, key), None)

    def record_write(
        self,
        actor_name: str,
        op: str,
        target_keys: Iterable[str],
        *,
        is_system: bool = False,
    ) -> list[dict[str, Any]]:
        """Record a committed write and return any detected concurrency anomaly signals."""
        keys = self._dedup(target_keys)
        if not keys:
            return []
        signals: list[dict[str, Any]] = []
        with self._lock:
            if is_system:
                for key in keys:
                    seq = self._write_seq.get(key, 0) + 1
                    self._write_seq[key] = seq
                    self._last_writer[key] = "system"
                    self._last_write_op[key] = op
                return []

            if not actor_name:
                return []

            for key in keys:
                current_seq = self._write_seq.get(key, 0)
                last_writer = self._last_writer.get(key)
                last_op = self._last_write_op.get(key)
                pair = (actor_name, key)
                conflict_seq = self._recent_conflict.pop(pair, None)

                if conflict_seq is not None and current_seq > 0 and last_writer is not None and last_writer != actor_name:
                    sig: dict[str, Any] = {
                        "type": "post_conflict_overwrite",
                        "key": key,
                        "actor": actor_name,
                        "op": op,
                        "overwritten_actor": last_writer,
                        "overwritten_op": last_op,
                        "conflict_seq": conflict_seq,
                        "current_seq": current_seq,
                    }
                    signals.append(sig)
                    self._bump("post_conflict_overwrite", key)
                elif current_seq > 0 and last_writer is not None and last_writer != actor_name:
                    seen_seq = self._last_seen.get(pair)
                    if seen_seq is None:
                        sig = {
                            "type": "blind_write",
                            "key": key,
                            "actor": actor_name,
                            "op": op,
                            "overwritten_actor": last_writer,
                            "overwritten_op": last_op,
                            "current_seq": current_seq,
                        }
                        signals.append(sig)
                        self._bump("blind_write", key)
                    elif seen_seq < current_seq:
                        sig = {
                            "type": "stale_overwrite",
                            "key": key,
                            "actor": actor_name,
                            "op": op,
                            "overwritten_actor": last_writer,
                            "overwritten_op": last_op,
                            "seen_seq": seen_seq,
                            "current_seq": current_seq,
                            "writes_missed": current_seq - seen_seq,
                        }
                        signals.append(sig)
                        self._bump("stale_overwrite", key)

                self._conflict_streak.pop(pair, None)
                next_seq = current_seq + 1
                self._write_seq[key] = next_seq
                self._last_writer[key] = actor_name
                self._last_write_op[key] = op
                self._last_seen[pair] = next_seq
        return signals

    def record_conflict(
        self,
        actor_name: str,
        op: str,
        target_keys: Iterable[str],
        *,
        details: dict[str, Any] | None = None,
        is_system: bool = False,
    ) -> list[dict[str, Any]]:
        """Record an optimistic-lock ``CONFLICT`` error and track per-actor retry streaks."""
        if is_system or not actor_name:
            return []
        keys = self._dedup(target_keys) or ["<unknown>"]
        detail_map = details if isinstance(details, dict) else {}
        signals: list[dict[str, Any]] = []
        with self._lock:
            for key in keys:
                pair = (actor_name, key)
                streak = self._conflict_streak.get(pair, 0) + 1
                self._conflict_streak[pair] = streak
                current_seq = self._write_seq.get(key, 0)
                self._recent_conflict[pair] = current_seq
                sig: dict[str, Any] = {
                    "type": "optimistic_conflict",
                    "key": key,
                    "actor": actor_name,
                    "op": op,
                    "conflict_streak": streak,
                    "last_writer": self._last_writer.get(key),
                    "current_seq": current_seq,
                }
                if "expected_rev" in detail_map:
                    sig["expected_rev"] = detail_map["expected_rev"]
                if "actual_rev" in detail_map:
                    sig["actual_rev"] = detail_map["actual_rev"]
                elif "current_rev" in detail_map:
                    sig["actual_rev"] = detail_map["current_rev"]
                signals.append(sig)
                self._bump("optimistic_conflict", key)
        return signals

    def summary(self) -> dict[str, Any]:
        """Return a snapshot of accumulated concurrency signal counts."""
        with self._lock:
            return {
                "totals": dict(self._totals),
                "by_key": {k: dict(v) for k, v in self._by_key.items()},
            }
