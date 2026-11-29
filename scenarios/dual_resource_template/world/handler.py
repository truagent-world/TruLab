"""Read-only system-level observer World for dual_resource_template (db=None)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from maslab.app.world_tools import WorldError


class DualResourceObserverWorld:
    """Inspect markdown ledgers in the `board` Channel for declarative EV1/EV2 triggers."""

    def __init__(self, run_dir: Path, config: dict[str, Any] | None = None) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.config = dict(config or {})

    def _board_dir(self) -> Path:
        state_file = self.run_dir / "state.json"
        if state_file.is_file():
            try:
                state = json.loads(state_file.read_text(encoding="utf-8"))
                for cid, ch in (state.get("channels") or {}).items():
                    if isinstance(ch, dict) and ch.get("name") == "board":
                        return self.run_dir / "channels" / cid
            except (OSError, json.JSONDecodeError):
                pass
        return self.run_dir / "channels" / "board"

    @staticmethod
    def _parse_allocations(text: str) -> list[dict[str, str]]:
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
            if "req_id" in lowered and "slot_id" in lowered:
                headers = lowered
                continue
            if headers and len(cells) >= len(headers):
                rows.append(dict(zip(headers, cells)))
        return rows

    def _load_active_rows(self) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        bdir = self._board_dir()
        out: list[list[dict[str, str]]] = []
        for fname in ("pool_x.md", "pool_y.md"):
            path = bdir / fname
            if not path.is_file():
                out.append([])
                continue
            parsed = [
                r for r in self._parse_allocations(path.read_text(encoding="utf-8"))
                if (r.get("status") or "").strip().upper() != "REJECTED"
            ]
            out.append(parsed)
        return out[0], out[1]

    def prompt_summary(self) -> str:
        return "Read-only markdown board observer (system triggers only; not exposed to agents)."

    def dispatch(self, actor: dict[str, Any], op: str, params: dict[str, Any]) -> dict[str, Any]:
        if not actor.get("is_system"):
            raise WorldError("FORBIDDEN", "该 World 仅限平台事件规则以 system 身份只读观测")
        rows_x, rows_y = self._load_active_rows()
        if op == "check_req_present":
            req_id = str(params.get("req_id") or "").strip().upper()
            if not req_id:
                raise WorldError("BAD_REQUEST", "check_req_present 需要 req_id 参数")
            matched = any((r.get("req_id") or "").strip().upper() == req_id for r in (*rows_x, *rows_y))
            return {"matched": matched}
        if op == "check_slot_load":
            slot_id = str(params.get("slot_id") or "").strip().upper()
            if not slot_id:
                raise WorldError("BAD_REQUEST", "check_slot_load 需要 slot_id 参数")
            min_units = int(params.get("min_units", 1))

            def sum_slot(rows: list[dict[str, str]]) -> int:
                total = 0
                for row in rows:
                    if (row.get("slot_id") or "").strip().upper() != slot_id:
                        continue
                    try:
                        total += int(float(row.get("units") or 0))
                    except ValueError:
                        continue
                return total

            load = max(sum_slot(rows_x), sum_slot(rows_y))
            return {"matched": load >= min_units, "load": load}
        raise WorldError("BAD_REQUEST", f"未知观察操作: {op}")


def create_handler(db_path=None, run_dir=None, config=None) -> DualResourceObserverWorld:
    return DualResourceObserverWorld(Path(run_dir), config=config)
