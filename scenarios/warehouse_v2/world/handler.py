"""Read-only system-level observer World for warehouse_v2 (db=None)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from maslab.app.world_tools import WorldError


class WarehouseObserverWorld:
    """Inspect markdown ledgers in `dispatch` Channel for declarative EV1/EV2 triggers."""

    def __init__(self, run_dir: Path, config: dict[str, Any] | None = None) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.config = dict(config or {})

    def _dispatch_dir(self) -> Path:
        state_file = self.run_dir / "state.json"
        if state_file.is_file():
            try:
                state = json.loads(state_file.read_text(encoding="utf-8"))
                for cid, ch in (state.get("channels") or {}).items():
                    if isinstance(ch, dict) and ch.get("name") == "dispatch":
                        return self.run_dir / "channels" / cid
            except (OSError, json.JSONDecodeError):
                pass
        return self.run_dir / "channels" / "dispatch"

    @staticmethod
    def _parse_table(text: str, *, key_col: str) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []
        headers: list[str] | None = None
        for raw in text.splitlines():
            line = raw.strip()
            if not (line.startswith("|") and line.endswith("|")):
                headers = None
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            if all(set(c) <= {"-", ":"} and c for c in cells):
                continue
            lowered = [c.lower() for c in cells]
            if "order_id" in lowered and key_col in lowered:
                headers = lowered
                continue
            if headers and len(cells) >= len(headers):
                rows.append(dict(zip(headers, cells)))
        return rows

    def _load_boards(self) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        ddir = self._dispatch_dir()
        cb_path = ddir / "capacity_board.md"
        sl_path = ddir / "stock_ledger.md"
        cb_rows = (
            [r for r in self._parse_table(cb_path.read_text(encoding="utf-8"), key_col="route_id")
             if (r.get("status") or "").strip().upper() != "REJECTED"]
            if cb_path.is_file() else []
        )
        sl_rows = (
            [r for r in self._parse_table(sl_path.read_text(encoding="utf-8"), key_col="warehouse_id")
             if (r.get("status") or "").strip().upper() != "REJECTED"]
            if sl_path.is_file() else []
        )
        return cb_rows, sl_rows

    def prompt_summary(self) -> str:
        return "Read-only markdown dispatch board observer (system triggers only; not exposed to agents)."

    def dispatch(self, actor: dict[str, Any], op: str, params: dict[str, Any]) -> dict[str, Any]:
        if not actor.get("is_system"):
            raise WorldError("FORBIDDEN", "该 World 仅限平台事件规则以 system 身份只读观测")
        cb_rows, sl_rows = self._load_boards()
        if op == "check_order_present":
            order_id = str(params.get("order_id") or "").strip().upper()
            if not order_id:
                raise WorldError("BAD_REQUEST", "check_order_present 需要 order_id 参数")
            matched = any((r.get("order_id") or "").strip().upper() == order_id for r in (*cb_rows, *sl_rows))
            return {"matched": matched}
        if op == "check_route_load":
            route_id = str(params.get("route_id") or "").strip().upper()
            if not route_id:
                raise WorldError("BAD_REQUEST", "check_route_load 需要 route_id 参数")
            min_units = int(params.get("min_units", 1))
            load = 0
            for row in cb_rows:
                if (row.get("route_id") or "").strip().upper() != route_id:
                    continue
                try:
                    load += int(float(row.get("units") or 0))
                except ValueError:
                    continue
            return {"matched": load >= min_units, "load": load}
        raise WorldError("BAD_REQUEST", f"未知观察操作: {op}")


def create_handler(db_path=None, run_dir=None, config=None) -> WarehouseObserverWorld:
    return WarehouseObserverWorld(Path(run_dir), config=config)
