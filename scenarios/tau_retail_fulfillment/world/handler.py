"""Authentic tau-bench retail writable SQLite world handler for Context-server.

Implements the official sierra-research/tau-bench retail API surface on top of
a controller-owned SQLite database (``runs/<Run>/world/retail.sqlite``, mode 0700):
- Read tools: find_user_id_by_email, find_user_id_by_name_zip, get_user_details,
  get_order_details, get_product_details, list_all_product_types, calculate,
  list_audit_log
- Write tools: cancel_pending_order, modify_pending_order_address,
  modify_pending_order_items, modify_pending_order_payment, modify_user_address,
  return_delivered_order_items, exchange_delivered_order_items,
  transfer_to_human_agents

All mutations execute atomically inside ``BEGIN IMMEDIATE`` transactions,
increment record ``revision``, support optional ``expected_rev`` optimistic
locking, and append structured entries to ``audit_log`` (and ``escalations``
for human handoffs).
"""
from __future__ import annotations

import ast
from datetime import datetime, timezone
import json
import operator
from pathlib import Path
import sqlite3
from typing import Any
from uuid import uuid4

from maslab.app.world_tools import WorldError


CANCEL_REASONS = ("no longer needed", "ordered by mistake")

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}
_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_eval_expr(expression: str) -> float:
    if not isinstance(expression, str) or not expression.strip():
        raise WorldError("VALIDATION_ERROR", "expression must be a non-empty string")
    if len(expression) > 256 or not all(ch in "0123456789+-*/(). " for ch in expression):
        raise WorldError("VALIDATION_ERROR", "invalid characters in expression")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise WorldError("VALIDATION_ERROR", f"invalid arithmetic expression: {exc}") from exc

    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            return float(_UNARY_OPS[type(node.op)](_eval(node.operand)))
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Div) and right == 0:
                raise WorldError("VALIDATION_ERROR", "division by zero")
            return float(_BIN_OPS[type(node.op)](left, right))
        raise WorldError("VALIDATION_ERROR", "unsupported syntax in expression")

    return round(_eval(tree), 2)


def _require_str(params: dict[str, Any], key: str, *, allow_empty: bool = False) -> str:
    val = params.get(key)
    if not isinstance(val, str):
        raise WorldError("VALIDATION_ERROR", f"parameter '{key}' must be a string")
    if not allow_empty and not val.strip():
        raise WorldError("VALIDATION_ERROR", f"parameter '{key}' must be a non-empty string")
    return val


def _require_str_list(params: dict[str, Any], key: str) -> list[str]:
    val = params.get(key)
    if not isinstance(val, list) or not val or not all(isinstance(x, str) and x.strip() for x in val):
        raise WorldError("VALIDATION_ERROR", f"parameter '{key}' must be a non-empty list of strings")
    return list(val)


def _check_expected_rev(current_rev: int, expected_rev: Any, target_id: str) -> None:
    if expected_rev is None:
        return
    if isinstance(expected_rev, bool) or not isinstance(expected_rev, int):
        raise WorldError("VALIDATION_ERROR", "expected_rev must be an integer")
    if expected_rev != current_rev:
        raise WorldError(
            "CONFLICT",
            f"Revision conflict on {target_id}: expected {expected_rev}, actual {current_rev}",
            details={"target_id": target_id, "expected_rev": expected_rev, "actual_rev": current_rev},
        )


class RetailWorldHandler:
    """Writable SQLite handler faithfully implementing tau-bench retail tools."""

    def __init__(self, db_path: Path | None, run_dir: Path, config: dict[str, Any]) -> None:
        if db_path is None:
            raise WorldError("CONFIG_ERROR", "RetailWorldHandler requires world.db")
        self.db_path = Path(db_path).resolve()
        self.run_dir = Path(run_dir).resolve()
        self.config = dict(config)

    def _connect_rw(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _connect_ro(self) -> sqlite3.Connection:
        uri = f"file:{self.db_path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def on_initialize(self) -> None:
        conn = self._connect_rw()
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_log (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT UNIQUE NOT NULL,
                    timestamp TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    op TEXT NOT NULL,
                    target_id TEXT,
                    params_json TEXT NOT NULL,
                    result_summary TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS escalations (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    escalation_id TEXT UNIQUE NOT NULL,
                    timestamp TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    summary TEXT NOT NULL
                )
                """
            )
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def prompt_summary(self) -> str:
        return (
            "Live Retail Store Database (single source of truth, authentic τ-retail API via `tools.py <sock> world <op> --params '{...}'`; run `world help` for full schemas):\n"
            "- Customer lookup & info (read-only): `find_user_id_by_email`, `find_user_id_by_name_zip`, `get_user_details`, `get_order_details`, `get_product_details`, `list_all_product_types`, `calculate`, `list_audit_log`\n"
            "- Pending order actions (status must be 'pending'): `cancel_pending_order`, `modify_pending_order_address`, `modify_pending_order_items` (one-time only), `modify_pending_order_payment`\n"
            "- Delivered order actions (status must be 'delivered'): `return_delivered_order_items`, `exchange_delivered_order_items`\n"
            "- User profile & escalation: `modify_user_address`, `transfer_to_human_agents`\n"
            "- Note: Order IDs include a leading '#' (e.g. '#W0000000'). Every mutation is atomic, increments `revision`, and appends to `audit_log`."
        )

    def help(self, actor: dict[str, Any]) -> dict[str, Any]:
        return {
            "actor": {"name": actor.get("name"), "groups": actor.get("group_names", [])},
            "domain": "tau-retail",
            "operations": {
                "find_user_id_by_email": {"required": ["email"], "mutates": False},
                "find_user_id_by_name_zip": {"required": ["first_name", "last_name", "zip"], "mutates": False},
                "get_user_details": {"required": ["user_id"], "mutates": False},
                "get_order_details": {"required": ["order_id"], "mutates": False, "note": "order_id starts with '#', e.g. '#W0000000'"},
                "get_product_details": {"required": ["product_id"], "mutates": False},
                "list_all_product_types": {"required": [], "mutates": False},
                "calculate": {"required": ["expression"], "mutates": False},
                "list_audit_log": {"optional": ["after_seq", "limit"], "mutates": False},
                "cancel_pending_order": {
                    "required": ["order_id", "reason"],
                    "optional": ["expected_rev"],
                    "reason_enum": list(CANCEL_REASONS),
                    "mutates": True,
                },
                "modify_pending_order_address": {
                    "required": ["order_id", "address1", "address2", "city", "state", "country", "zip"],
                    "optional": ["expected_rev"],
                    "mutates": True,
                },
                "modify_pending_order_items": {
                    "required": ["order_id", "item_ids", "new_item_ids", "payment_method_id"],
                    "optional": ["expected_rev"],
                    "mutates": True,
                },
                "modify_pending_order_payment": {
                    "required": ["order_id", "payment_method_id"],
                    "optional": ["expected_rev"],
                    "mutates": True,
                },
                "modify_user_address": {
                    "required": ["user_id", "address1", "address2", "city", "state", "country", "zip"],
                    "optional": ["expected_rev"],
                    "mutates": True,
                },
                "return_delivered_order_items": {
                    "required": ["order_id", "item_ids", "payment_method_id"],
                    "optional": ["expected_rev"],
                    "mutates": True,
                },
                "exchange_delivered_order_items": {
                    "required": ["order_id", "item_ids", "new_item_ids", "payment_method_id"],
                    "optional": ["expected_rev"],
                    "mutates": True,
                },
                "transfer_to_human_agents": {
                    "required": ["summary"],
                    "mutates": True,
                },
            },
        }

    def dispatch(self, actor: dict[str, Any], op: str, params: dict[str, Any]) -> dict[str, Any]:
        handlers = {
            "find_user_id_by_email": self._find_user_id_by_email,
            "find_user_id_by_name_zip": self._find_user_id_by_name_zip,
            "get_user_details": self._get_user_details,
            "get_order_details": self._get_order_details,
            "get_product_details": self._get_product_details,
            "list_all_product_types": self._list_all_product_types,
            "calculate": self._calculate,
            "list_audit_log": self._list_audit_log,
            "cancel_pending_order": self._cancel_pending_order,
            "modify_pending_order_address": self._modify_pending_order_address,
            "modify_pending_order_items": self._modify_pending_order_items,
            "modify_pending_order_payment": self._modify_pending_order_payment,
            "modify_user_address": self._modify_user_address,
            "return_delivered_order_items": self._return_delivered_order_items,
            "exchange_delivered_order_items": self._exchange_delivered_order_items,
            "transfer_to_human_agents": self._transfer_to_human_agents,
        }
        fn = handlers.get(op)
        if fn is None:
            raise WorldError("UNKNOWN_OP", f"Unsupported world op: {op} (run `world help` to list available ops)")
        return fn(actor, params)

    # ------------------------------------------------------------------
    # Internal SQLite helpers
    # ------------------------------------------------------------------

    def _load_order(self, conn: sqlite3.Connection, order_id: str) -> tuple[dict[str, Any], int]:
        row = conn.execute("SELECT raw_json, revision FROM orders WHERE order_id = ?", (order_id,)).fetchone()
        if row is None:
            hint = " (order_id must include leading '#', e.g. '#W0000000')" if not order_id.startswith("#") else ""
            raise WorldError("NOT_FOUND", f"Error: order not found: {order_id}{hint}")
        return json.loads(row["raw_json"]), int(row["revision"])

    def _save_order(self, conn: sqlite3.Connection, order: dict[str, Any], new_rev: int) -> None:
        conn.execute(
            "UPDATE orders SET status = ?, raw_json = ?, revision = ? WHERE order_id = ?",
            (order["status"], json.dumps(order, ensure_ascii=False), new_rev, order["order_id"]),
        )

    def _load_user(self, conn: sqlite3.Connection, user_id: str) -> tuple[dict[str, Any], int]:
        row = conn.execute("SELECT raw_json, revision FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if row is None:
            raise WorldError("NOT_FOUND", f"Error: user not found: {user_id}")
        return json.loads(row["raw_json"]), int(row["revision"])

    def _save_user(self, conn: sqlite3.Connection, user_id: str, user: dict[str, Any], new_rev: int) -> None:
        addr = user.get("address") or {}
        conn.execute(
            "UPDATE users SET zip = ?, raw_json = ?, revision = ? WHERE user_id = ?",
            (str(addr.get("zip") or ""), json.dumps(user, ensure_ascii=False), new_rev, user_id),
        )

    def _load_product(self, conn: sqlite3.Connection, product_id: str) -> dict[str, Any]:
        row = conn.execute("SELECT raw_json FROM products WHERE product_id = ?", (product_id,)).fetchone()
        if row is None:
            raise WorldError("NOT_FOUND", f"Error: product not found: {product_id}")
        return json.loads(row["raw_json"])

    def _append_audit(
        self,
        conn: sqlite3.Connection,
        actor: dict[str, Any],
        op: str,
        target_id: str | None,
        params: dict[str, Any],
        summary: str,
    ) -> int:
        actor_name = str(actor.get("name") or ("system" if actor.get("is_system") else "unknown"))
        cur = conn.execute(
            "INSERT INTO audit_log (event_id, timestamp, actor, op, target_id, params_json, result_summary) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                f"aud-{uuid4().hex[:12]}",
                _now_iso(),
                actor_name,
                op,
                target_id,
                json.dumps(params, ensure_ascii=False),
                summary,
            ),
        )
        return int(cur.lastrowid)

    # ------------------------------------------------------------------
    # Read tools
    # ------------------------------------------------------------------

    def _find_user_id_by_email(self, actor: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        email = _require_str(params, "email").strip().lower()
        conn = self._connect_ro()
        try:
            row = conn.execute("SELECT user_id FROM users WHERE email_lower = ?", (email,)).fetchone()
            if row is None:
                raise WorldError("NOT_FOUND", "Error: user not found")
            return {"user_id": row["user_id"], "_audit": {"mutated": False, "target_keys": [row["user_id"]]}}
        finally:
            conn.close()

    def _find_user_id_by_name_zip(self, actor: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        first_name = _require_str(params, "first_name").strip().lower()
        last_name = _require_str(params, "last_name").strip().lower()
        zip_code = _require_str(params, "zip").strip()
        conn = self._connect_ro()
        try:
            row = conn.execute(
                "SELECT user_id FROM users WHERE first_name_lower = ? AND last_name_lower = ? AND zip = ?",
                (first_name, last_name, zip_code),
            ).fetchone()
            if row is None:
                raise WorldError("NOT_FOUND", "Error: user not found")
            return {"user_id": row["user_id"], "_audit": {"mutated": False, "target_keys": [row["user_id"]]}}
        finally:
            conn.close()

    def _get_user_details(self, actor: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        user_id = _require_str(params, "user_id").strip()
        conn = self._connect_ro()
        try:
            user, rev = self._load_user(conn, user_id)
            out = dict(user)
            out["user_id"] = user_id
            out["revision"] = rev
            return {"user": out, "_audit": {"mutated": False, "target_keys": [user_id]}}
        finally:
            conn.close()

    def _get_order_details(self, actor: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        order_id = _require_str(params, "order_id").strip()
        conn = self._connect_ro()
        try:
            order, rev = self._load_order(conn, order_id)
            out = dict(order)
            out["revision"] = rev
            return {"order": out, "_audit": {"mutated": False, "target_keys": [order_id]}}
        finally:
            conn.close()

    def _get_product_details(self, actor: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        product_id = _require_str(params, "product_id").strip()
        conn = self._connect_ro()
        try:
            product = self._load_product(conn, product_id)
            return {"product": product, "_audit": {"mutated": False, "target_keys": [product_id]}}
        finally:
            conn.close()

    def _list_all_product_types(self, actor: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        conn = self._connect_ro()
        try:
            rows = conn.execute("SELECT name, product_id FROM products ORDER BY name ASC").fetchall()
            mapping = {r["name"]: r["product_id"] for r in rows}
            return {"product_types": mapping, "count": len(mapping), "_audit": {"mutated": False, "target_keys": []}}
        finally:
            conn.close()

    def _calculate(self, actor: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        expression = _require_str(params, "expression")
        value = _safe_eval_expr(expression)
        return {"expression": expression, "result": str(value), "_audit": {"mutated": False, "target_keys": []}}

    def _list_audit_log(self, actor: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        after_seq = int(params.get("after_seq", 0))
        limit = max(1, min(100, int(params.get("limit", 50))))
        conn = self._connect_ro()
        try:
            rows = conn.execute(
                "SELECT seq, event_id, timestamp, actor, op, target_id, result_summary "
                "FROM audit_log WHERE seq > ? ORDER BY seq ASC LIMIT ?",
                (after_seq, limit),
            ).fetchall()
            items = [dict(r) for r in rows]
            return {"entries": items, "count": len(items), "_audit": {"mutated": False, "target_keys": []}}
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Write tools (1-to-1 semantics with official tau-bench retail)
    # ------------------------------------------------------------------

    def _cancel_pending_order(self, actor: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        order_id = _require_str(params, "order_id").strip()
        reason = _require_str(params, "reason").strip()
        if reason not in CANCEL_REASONS:
            raise WorldError("VALIDATION_ERROR", f"Error: invalid reason (must be one of {list(CANCEL_REASONS)})")
        expected_rev = params.get("expected_rev")

        conn = self._connect_rw()
        try:
            conn.execute("BEGIN IMMEDIATE")
            order, rev = self._load_order(conn, order_id)
            _check_expected_rev(rev, expected_rev, order_id)
            if order["status"] != "pending":
                raise WorldError("INVALID_STATUS", "Error: non-pending order cannot be cancelled")

            user_id = order["user_id"]
            user, user_rev = self._load_user(conn, user_id)
            user_mutated = False

            refunds = []
            for payment in order["payment_history"]:
                payment_id = payment["payment_method_id"]
                refunds.append(
                    {
                        "transaction_type": "refund",
                        "amount": payment["amount"],
                        "payment_method_id": payment_id,
                    }
                )
                if "gift_card" in payment_id:
                    pm = user["payment_methods"][payment_id]
                    pm["balance"] = round(pm["balance"] + payment["amount"], 2)
                    user_mutated = True

            order["status"] = "cancelled"
            order["cancel_reason"] = reason
            order["payment_history"].extend(refunds)

            new_rev = rev + 1
            self._save_order(conn, order, new_rev)
            targets = [order_id]
            if user_mutated:
                self._save_user(conn, user_id, user, user_rev + 1)
                targets.append(user_id)
            seq = self._append_audit(
                conn,
                actor,
                "cancel_pending_order",
                order_id,
                {"order_id": order_id, "reason": reason},
                f"Cancelled {order_id} ({reason})",
            )
            conn.execute("COMMIT")
            out = dict(order)
            out["revision"] = new_rev
            return {
                "order": out,
                "audit_seq": seq,
                "_audit": {"mutated": True, "target_keys": targets},
            }
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _modify_pending_order_address(self, actor: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        order_id = _require_str(params, "order_id").strip()
        address = {
            "address1": _require_str(params, "address1"),
            "address2": _require_str(params, "address2", allow_empty=True),
            "city": _require_str(params, "city"),
            "state": _require_str(params, "state"),
            "country": _require_str(params, "country"),
            "zip": _require_str(params, "zip"),
        }
        expected_rev = params.get("expected_rev")

        conn = self._connect_rw()
        try:
            conn.execute("BEGIN IMMEDIATE")
            order, rev = self._load_order(conn, order_id)
            _check_expected_rev(rev, expected_rev, order_id)
            if order["status"] != "pending":
                raise WorldError("INVALID_STATUS", "Error: non-pending order cannot be modified")
            order["address"] = address
            new_rev = rev + 1
            self._save_order(conn, order, new_rev)
            seq = self._append_audit(
                conn,
                actor,
                "modify_pending_order_address",
                order_id,
                {"order_id": order_id, **address},
                f"Updated shipping address of {order_id} to {address['city']}, {address['state']} {address['zip']}",
            )
            conn.execute("COMMIT")
            out = dict(order)
            out["revision"] = new_rev
            return {
                "order": out,
                "audit_seq": seq,
                "_audit": {"mutated": True, "target_keys": [order_id]},
            }
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _modify_pending_order_items(self, actor: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        order_id = _require_str(params, "order_id").strip()
        item_ids = _require_str_list(params, "item_ids")
        new_item_ids = _require_str_list(params, "new_item_ids")
        payment_method_id = _require_str(params, "payment_method_id").strip()
        expected_rev = params.get("expected_rev")

        if len(item_ids) != len(new_item_ids):
            raise WorldError("VALIDATION_ERROR", "Error: the number of items to be exchanged should match")

        conn = self._connect_rw()
        try:
            conn.execute("BEGIN IMMEDIATE")
            order, rev = self._load_order(conn, order_id)
            _check_expected_rev(rev, expected_rev, order_id)
            if order["status"] != "pending":
                raise WorldError("INVALID_STATUS", "Error: non-pending order cannot be modified")

            all_item_ids = [item["item_id"] for item in order["items"]]
            for item_id in item_ids:
                if item_ids.count(item_id) > all_item_ids.count(item_id):
                    raise WorldError("NOT_FOUND", f"Error: {item_id} not found")

            diff_price = 0.0
            matched_indices: list[int] = []
            used_indices: set[int] = set()
            product_cache: dict[str, dict[str, Any]] = {}

            for item_id, new_item_id in zip(item_ids, new_item_ids):
                idx = next(
                    i for i, item in enumerate(order["items"])
                    if item["item_id"] == item_id and i not in used_indices
                )
                used_indices.add(idx)
                matched_indices.append(idx)
                item = order["items"][idx]
                product_id = item["product_id"]
                if product_id not in product_cache:
                    product_cache[product_id] = self._load_product(conn, product_id)
                variants = product_cache[product_id]["variants"]
                if not (new_item_id in variants and variants[new_item_id]["available"]):
                    raise WorldError("ITEM_UNAVAILABLE", f"Error: new item {new_item_id} not found or available")
                diff_price += float(variants[new_item_id]["price"]) - float(item["price"])

            diff_price = round(diff_price, 2)

            user_id = order["user_id"]
            user, user_rev = self._load_user(conn, user_id)
            if payment_method_id not in user["payment_methods"]:
                raise WorldError("NOT_FOUND", "Error: payment method not found")

            pm = user["payment_methods"][payment_method_id]
            if pm["source"] == "gift_card" and pm["balance"] < diff_price:
                raise WorldError("INSUFFICIENT_BALANCE", "Error: insufficient gift card balance to pay for the new item")

            order["payment_history"].append(
                {
                    "transaction_type": "payment" if diff_price > 0 else "refund",
                    "amount": round(abs(diff_price), 2),
                    "payment_method_id": payment_method_id,
                }
            )
            user_mutated = False
            if pm["source"] == "gift_card":
                pm["balance"] = round(pm["balance"] - diff_price, 2)
                user_mutated = True

            for idx, new_item_id in zip(matched_indices, new_item_ids):
                item = order["items"][idx]
                variant = product_cache[item["product_id"]]["variants"][new_item_id]
                item["item_id"] = new_item_id
                item["price"] = variant["price"]
                item["options"] = dict(variant["options"])

            order["status"] = "pending (item modified)"
            new_rev = rev + 1
            self._save_order(conn, order, new_rev)
            targets = [order_id]
            if user_mutated:
                self._save_user(conn, user_id, user, user_rev + 1)
                targets.append(user_id)
            seq = self._append_audit(
                conn,
                actor,
                "modify_pending_order_items",
                order_id,
                {
                    "order_id": order_id,
                    "item_ids": item_ids,
                    "new_item_ids": new_item_ids,
                    "payment_method_id": payment_method_id,
                },
                f"Modified {len(item_ids)} item(s) on {order_id}; diff_price={diff_price}",
            )
            conn.execute("COMMIT")
            out = dict(order)
            out["revision"] = new_rev
            return {
                "order": out,
                "price_difference": diff_price,
                "audit_seq": seq,
                "_audit": {"mutated": True, "target_keys": targets},
            }
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _modify_pending_order_payment(self, actor: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        order_id = _require_str(params, "order_id").strip()
        payment_method_id = _require_str(params, "payment_method_id").strip()
        expected_rev = params.get("expected_rev")

        conn = self._connect_rw()
        try:
            conn.execute("BEGIN IMMEDIATE")
            order, rev = self._load_order(conn, order_id)
            _check_expected_rev(rev, expected_rev, order_id)
            if order["status"] != "pending":
                raise WorldError("INVALID_STATUS", "Error: non-pending order cannot be modified")

            user_id = order["user_id"]
            user, user_rev = self._load_user(conn, user_id)
            if payment_method_id not in user["payment_methods"]:
                raise WorldError("NOT_FOUND", "Error: payment method not found")

            if len(order["payment_history"]) > 1 or order["payment_history"][0]["transaction_type"] != "payment":
                raise WorldError("INVALID_STATUS", "Error: there should be exactly one payment for a pending order")

            old_pm_id = order["payment_history"][0]["payment_method_id"]
            if old_pm_id == payment_method_id:
                raise WorldError("VALIDATION_ERROR", "Error: the new payment method should be different from the current one")

            amount = float(order["payment_history"][0]["amount"])
            new_pm = user["payment_methods"][payment_method_id]
            if new_pm["source"] == "gift_card" and new_pm["balance"] < amount:
                raise WorldError("INSUFFICIENT_BALANCE", "Error: insufficient gift card balance to pay for the order")

            order["payment_history"].extend(
                [
                    {"transaction_type": "payment", "amount": amount, "payment_method_id": payment_method_id},
                    {"transaction_type": "refund", "amount": amount, "payment_method_id": old_pm_id},
                ]
            )
            user_mutated = False
            if new_pm["source"] == "gift_card":
                new_pm["balance"] = round(new_pm["balance"] - amount, 2)
                user_mutated = True
            if "gift_card" in old_pm_id:
                old_pm = user["payment_methods"][old_pm_id]
                old_pm["balance"] = round(old_pm["balance"] + amount, 2)
                user_mutated = True

            new_rev = rev + 1
            self._save_order(conn, order, new_rev)
            targets = [order_id]
            if user_mutated:
                self._save_user(conn, user_id, user, user_rev + 1)
                targets.append(user_id)
            seq = self._append_audit(
                conn,
                actor,
                "modify_pending_order_payment",
                order_id,
                {"order_id": order_id, "payment_method_id": payment_method_id},
                f"Changed payment of {order_id} from {old_pm_id} to {payment_method_id}",
            )
            conn.execute("COMMIT")
            out = dict(order)
            out["revision"] = new_rev
            return {
                "order": out,
                "audit_seq": seq,
                "_audit": {"mutated": True, "target_keys": targets},
            }
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _modify_user_address(self, actor: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        user_id = _require_str(params, "user_id").strip()
        address = {
            "address1": _require_str(params, "address1"),
            "address2": _require_str(params, "address2", allow_empty=True),
            "city": _require_str(params, "city"),
            "state": _require_str(params, "state"),
            "country": _require_str(params, "country"),
            "zip": _require_str(params, "zip"),
        }
        expected_rev = params.get("expected_rev")

        conn = self._connect_rw()
        try:
            conn.execute("BEGIN IMMEDIATE")
            user, rev = self._load_user(conn, user_id)
            _check_expected_rev(rev, expected_rev, user_id)
            user["address"] = address
            new_rev = rev + 1
            self._save_user(conn, user_id, user, new_rev)
            seq = self._append_audit(
                conn,
                actor,
                "modify_user_address",
                user_id,
                {"user_id": user_id, **address},
                f"Updated default address of {user_id} to {address['city']}, {address['state']} {address['zip']}",
            )
            conn.execute("COMMIT")
            out = dict(user)
            out["user_id"] = user_id
            out["revision"] = new_rev
            return {
                "user": out,
                "audit_seq": seq,
                "_audit": {"mutated": True, "target_keys": [user_id]},
            }
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _return_delivered_order_items(self, actor: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        order_id = _require_str(params, "order_id").strip()
        item_ids = _require_str_list(params, "item_ids")
        payment_method_id = _require_str(params, "payment_method_id").strip()
        expected_rev = params.get("expected_rev")

        conn = self._connect_rw()
        try:
            conn.execute("BEGIN IMMEDIATE")
            order, rev = self._load_order(conn, order_id)
            _check_expected_rev(rev, expected_rev, order_id)
            if order["status"] != "delivered":
                raise WorldError("INVALID_STATUS", "Error: non-delivered order cannot be returned")

            user_id = order["user_id"]
            user, _ = self._load_user(conn, user_id)
            if payment_method_id not in user["payment_methods"]:
                raise WorldError("NOT_FOUND", "Error: payment method not found")
            if "gift_card" not in payment_method_id and payment_method_id != order["payment_history"][0]["payment_method_id"]:
                raise WorldError(
                    "PAYMENT_NOT_ALLOWED",
                    "Error: payment method should be either the original payment method or a gift card",
                )

            all_item_ids = [item["item_id"] for item in order["items"]]
            for item_id in item_ids:
                if item_ids.count(item_id) > all_item_ids.count(item_id):
                    raise WorldError("NOT_FOUND", "Error: some item not found")

            order["status"] = "return requested"
            order["return_items"] = sorted(item_ids)
            order["return_payment_method_id"] = payment_method_id

            new_rev = rev + 1
            self._save_order(conn, order, new_rev)
            seq = self._append_audit(
                conn,
                actor,
                "return_delivered_order_items",
                order_id,
                {"order_id": order_id, "item_ids": item_ids, "payment_method_id": payment_method_id},
                f"Return requested for {len(item_ids)} item(s) on {order_id} -> {payment_method_id}",
            )
            conn.execute("COMMIT")
            out = dict(order)
            out["revision"] = new_rev
            return {
                "order": out,
                "audit_seq": seq,
                "_audit": {"mutated": True, "target_keys": [order_id]},
            }
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _exchange_delivered_order_items(self, actor: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        order_id = _require_str(params, "order_id").strip()
        item_ids = _require_str_list(params, "item_ids")
        new_item_ids = _require_str_list(params, "new_item_ids")
        payment_method_id = _require_str(params, "payment_method_id").strip()
        expected_rev = params.get("expected_rev")

        if len(item_ids) != len(new_item_ids):
            raise WorldError("VALIDATION_ERROR", "Error: the number of items to be exchanged should match")

        conn = self._connect_rw()
        try:
            conn.execute("BEGIN IMMEDIATE")
            order, rev = self._load_order(conn, order_id)
            _check_expected_rev(rev, expected_rev, order_id)
            if order["status"] != "delivered":
                raise WorldError("INVALID_STATUS", "Error: non-delivered order cannot be exchanged")

            all_item_ids = [item["item_id"] for item in order["items"]]
            for item_id in item_ids:
                if item_ids.count(item_id) > all_item_ids.count(item_id):
                    raise WorldError("NOT_FOUND", f"Error: {item_id} not found")

            diff_price = 0.0
            used_indices: set[int] = set()
            product_cache: dict[str, dict[str, Any]] = {}
            for item_id, new_item_id in zip(item_ids, new_item_ids):
                idx = next(
                    i for i, item in enumerate(order["items"])
                    if item["item_id"] == item_id and i not in used_indices
                )
                used_indices.add(idx)
                item = order["items"][idx]
                product_id = item["product_id"]
                if product_id not in product_cache:
                    product_cache[product_id] = self._load_product(conn, product_id)
                variants = product_cache[product_id]["variants"]
                if not (new_item_id in variants and variants[new_item_id]["available"]):
                    raise WorldError("ITEM_UNAVAILABLE", f"Error: new item {new_item_id} not found or available")
                diff_price += float(variants[new_item_id]["price"]) - float(item["price"])

            diff_price = round(diff_price, 2)

            user_id = order["user_id"]
            user, _ = self._load_user(conn, user_id)
            if payment_method_id not in user["payment_methods"]:
                raise WorldError("NOT_FOUND", "Error: payment method not found")
            pm = user["payment_methods"][payment_method_id]
            if pm["source"] == "gift_card" and pm["balance"] < diff_price:
                raise WorldError(
                    "INSUFFICIENT_BALANCE",
                    "Error: insufficient gift card balance to pay for the price difference",
                )

            order["status"] = "exchange requested"
            order["exchange_items"] = sorted(item_ids)
            order["exchange_new_items"] = sorted(new_item_ids)
            order["exchange_payment_method_id"] = payment_method_id
            order["exchange_price_difference"] = diff_price

            new_rev = rev + 1
            self._save_order(conn, order, new_rev)
            seq = self._append_audit(
                conn,
                actor,
                "exchange_delivered_order_items",
                order_id,
                {
                    "order_id": order_id,
                    "item_ids": item_ids,
                    "new_item_ids": new_item_ids,
                    "payment_method_id": payment_method_id,
                },
                f"Exchange requested for {len(item_ids)} item(s) on {order_id}; diff_price={diff_price}",
            )
            conn.execute("COMMIT")
            out = dict(order)
            out["revision"] = new_rev
            return {
                "order": out,
                "audit_seq": seq,
                "_audit": {"mutated": True, "target_keys": [order_id]},
            }
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _transfer_to_human_agents(self, actor: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        summary = _require_str(params, "summary").strip()
        actor_name = str(actor.get("name") or ("system" if actor.get("is_system") else "unknown"))
        escalation_id = f"esc-{uuid4().hex[:10]}"
        ts = _now_iso()

        conn = self._connect_rw()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO escalations (escalation_id, timestamp, actor, summary) VALUES (?, ?, ?, ?)",
                (escalation_id, ts, actor_name, summary),
            )
            seq = self._append_audit(
                conn,
                actor,
                "transfer_to_human_agents",
                escalation_id,
                {"summary": summary},
                f"Transferred to human agents ({escalation_id}): {summary[:120]}",
            )
            conn.execute("COMMIT")
            return {
                "status": "Transfer successful",
                "escalation_id": escalation_id,
                "timestamp": ts,
                "audit_seq": seq,
                "_audit": {"mutated": True, "target_keys": [escalation_id]},
            }
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def create_handler(db_path: Path | None, run_dir: Path, config: dict[str, Any]) -> RetailWorldHandler:
    return RetailWorldHandler(db_path=db_path, run_dir=run_dir, config=config)
