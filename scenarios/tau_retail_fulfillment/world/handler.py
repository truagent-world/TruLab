from __future__ import annotations

# === MASLAB SCENARIO CONTEXT (auto-generated; context_hash=54d5c31b77a6) ===
class Groups:
    SUPPORT = "group:support"

class Agents:
    SUPPORT_1 = "agent:Support_1"

class Channels:
    SUPPORT_DESK = "support-desk"

class TaskStates:
    OPEN = "open"
    CLAIMED = "claimed"
    DONE = "done"

class Tables:
    AUDIT_LOG = "audit_log"
    ESCALATIONS = "escalations"
    ORDERS = "orders"
    PRODUCTS = "products"
    USERS = "users"

class Columns:
    class AUDIT_LOG:
        SEQ = "seq"
        EVENT_ID = "event_id"
        TIMESTAMP = "timestamp"
        ACTOR = "actor"
        OP = "op"
        TARGET_ID = "target_id"
        PARAMS_JSON = "params_json"
        RESULT_SUMMARY = "result_summary"
    class ESCALATIONS:
        SEQ = "seq"
        ESCALATION_ID = "escalation_id"
        TIMESTAMP = "timestamp"
        ACTOR = "actor"
        SUMMARY = "summary"
    class ORDERS:
        ORDER_ID = "order_id"
        USER_ID = "user_id"
        STATUS = "status"
        ITEM_COUNT = "item_count"
        REVISION = "revision"
        RAW_JSON = "raw_json"
    class PRODUCTS:
        PRODUCT_ID = "product_id"
        NAME = "name"
        VARIANT_COUNT = "variant_count"
        RAW_JSON = "raw_json"
    class USERS:
        USER_ID = "user_id"
        EMAIL_LOWER = "email_lower"
        FIRST_NAME_LOWER = "first_name_lower"
        LAST_NAME_LOWER = "last_name_lower"
        ZIP = "zip"
        REVISION = "revision"
        RAW_JSON = "raw_json"

class Docs:
    pass

class DocCollections:
    pass

class WorkspaceOutputs:
    CHANNELS_SUPPORT_DESK_OUTPUT = "channels/support-desk/output"

class WorkspaceFiles:
    PUBLIC_RETAIL_POLICY_MD = "public/retail-policy.md"
# === END MASLAB SCENARIO CONTEXT ===

import json
import math
from typing import Any, Literal

from maslab.world_sdk import Actor, WorldError, WorldHandler, action, invariant, query

_EXPR_CHARS = set("0123456789+-*/(). ")


def _fail(code: str, message: str) -> None:
    raise WorldError(code, message)


def _nonblank(name: str, value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        _fail("VALIDATION_ERROR", f"parameter '{name}' must be a non-empty string")
    return value


def _str_list(name: str, values: list[str]) -> list[str]:
    if not isinstance(values, list) or not values or any(not isinstance(item, str) or not item.strip() for item in values):
        _fail("VALIDATION_ERROR", f"parameter '{name}' must be a non-empty list of strings")
    return list(values)


def _address(address1: str, address2: str, city: str, state: str, country: str, zip_code: str) -> dict[str, str]:
    fields = {"address1": address1, "address2": address2, "city": city, "state": state, "country": country, "zip": zip_code}
    for key, value in fields.items():
        if not isinstance(value, str) or (key != "address2" and not value.strip()):
            _fail("VALIDATION_ERROR", f"parameter '{key}' must be a non-empty string")
    return fields


def _safe_eval_expr(expression: str) -> float:
    if not isinstance(expression, str) or not expression.strip():
        _fail("VALIDATION_ERROR", "expression must be a non-empty string")
    if len(expression) > 256 or any(ch not in _EXPR_CHARS for ch in expression):
        _fail("VALIDATION_ERROR", "invalid characters in expression")
    source, length, index = expression, len(expression), 0

    def peek() -> str:
        nonlocal index
        while index < length and source[index] == " ":
            index += 1
        return source[index] if index < length else ""

    def number() -> float:
        nonlocal index
        start, saw_digit, saw_dot = index, False, False
        while index < length and (source[index].isdigit() or (source[index] == "." and not saw_dot)):
            saw_digit = saw_digit or source[index].isdigit()
            saw_dot = saw_dot or source[index] == "."
            index += 1
        token = source[start:index]
        if not saw_digit or token == "." or (not saw_dot and len(token) > 1 and token[0] == "0" and any(ch != "0" for ch in token)):
            _fail("VALIDATION_ERROR", "invalid arithmetic expression")
        return float(token)

    def expr() -> float:
        nonlocal index
        value = term()
        while (op := peek()) in ("+", "-"):
            index += 1
            right = term()
            value = value + right if op == "+" else value - right
        return value

    def term() -> float:
        nonlocal index
        value = unary()
        while (op := peek()) in ("*", "/"):
            index += 1
            right = unary()
            if op == "/" and right == 0:
                _fail("VALIDATION_ERROR", "division by zero")
            value = value * right if op == "*" else value / right
        return value

    def unary() -> float:
        nonlocal index
        op = peek()
        if op not in ("+", "-"):
            return primary()
        index += 1
        value = unary()
        return value if op == "+" else -value

    def primary() -> float:
        nonlocal index
        ch = peek()
        if ch == "(":
            index += 1
            if peek() == ")":
                _fail("VALIDATION_ERROR", "invalid arithmetic expression")
            value = expr()
            if peek() != ")":
                _fail("VALIDATION_ERROR", "invalid arithmetic expression")
            index += 1
            return value
        if ch.isdigit() or ch == ".":
            return number()
        _fail("VALIDATION_ERROR", "invalid arithmetic expression")

    result = expr()
    if peek() or not math.isfinite(result):
        _fail("VALIDATION_ERROR", "invalid arithmetic expression")
    return round(result, 2)


class RetailWorldHandler(WorldHandler):
    """Official τ-retail tools on the L2 WorldHandler SDK."""

    description = "Authentic τ-retail domain handler (official 15 tools, atomic transactions, revision tracking, and audit logging)"

    @invariant(id="valid_order_status", message="Order status must be a valid τ-retail lifecycle status")
    def valid_order_status(self, conn) -> bool:
        return not self.exists_in(
            conn,
            "SELECT 1 FROM orders WHERE status NOT IN ('pending', 'pending (item modified)', 'processed', 'delivered', 'cancelled', 'return requested', 'exchange requested')",
        )

    @invariant(id="orders_reference_existing_users", message="Every order must reference an existing user")
    def orders_reference_existing_users(self, conn) -> bool:
        return not self.exists_in(
            conn,
            "SELECT 1 FROM orders o LEFT JOIN users u ON u.user_id = o.user_id WHERE u.user_id IS NULL",
        )

    @invariant(id="positive_revisions", message="User and order revisions must be positive integers")
    def positive_revisions(self, conn) -> bool:
        return not self.exists_in(
            conn,
            "SELECT 1 FROM orders WHERE revision IS NULL OR revision < 1 UNION ALL SELECT 1 FROM users WHERE revision IS NULL OR revision < 1",
        )

    def _guard_order(self, tx, order_id: str, expected_rev: int | None) -> tuple[dict[str, Any], int]:
        try:
            row, next_rev = tx.guard(Tables.ORDERS, {"order_id": order_id}, expected_rev, target_key=order_id)
        except WorldError as exc:
            if exc.code == "NOT_FOUND":
                hint = " (order_id must include leading '#', e.g. '#W0000000')" if not order_id.startswith("#") else ""
                _fail("NOT_FOUND", f"Error: order not found: {order_id}{hint}")
            raise
        order = json.loads(row["raw_json"])
        return order, int(next_rev if next_rev is not None else int(row["revision"]) + 1)

    def _guard_user(self, tx, user_id: str, expected_rev: int | None) -> tuple[dict[str, Any], int]:
        try:
            row, next_rev = tx.guard(Tables.USERS, {"user_id": user_id}, expected_rev, target_key=user_id)
        except WorldError as exc:
            if exc.code == "NOT_FOUND":
                _fail("NOT_FOUND", f"Error: user not found: {user_id}")
            raise
        return json.loads(row["raw_json"]), int(next_rev if next_rev is not None else int(row["revision"]) + 1)

    def _load_user(self, tx, user_id: str) -> tuple[dict[str, Any], int]:
        row = tx.one("SELECT raw_json, revision FROM users WHERE user_id = ?", (user_id,))
        if row is None:
            _fail("NOT_FOUND", f"Error: user not found: {user_id}")
        return json.loads(row["raw_json"]), int(row["revision"])

    def _save_user(self, tx, user_id: str, user: dict[str, Any], new_rev: int) -> None:
        address = user.get("address") or {}
        tx.execute(
            "UPDATE users SET zip = ?, raw_json = ?, revision = ? WHERE user_id = ?",
            (str(address.get("zip") or ""), json.dumps(user, ensure_ascii=False), new_rev, user_id),
        )

    def _save_order(self, tx, order: dict[str, Any], new_rev: int) -> None:
        tx.execute(
            "UPDATE orders SET status = ?, raw_json = ?, revision = ? WHERE order_id = ?",
            (order["status"], json.dumps(order, ensure_ascii=False), new_rev, order["order_id"]),
        )

    def _product(self, tx, product_id: str) -> dict[str, Any]:
        row = tx.one("SELECT raw_json FROM products WHERE product_id = ?", (product_id,))
        if row is None:
            _fail("NOT_FOUND", f"Error: product not found: {product_id}")
        return json.loads(row["raw_json"])

    def _record(self, tx, actor: Actor, op: str, target_id: str | None, params: dict[str, Any], summary: str) -> int:
        name = actor.name or ("system" if actor.is_system else "unknown")
        cursor = tx.execute(
            "INSERT INTO audit_log (event_id, timestamp, actor, op, target_id, params_json, result_summary) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (self.new_id("aud-"), self.now_iso(), name, op, target_id, json.dumps(params, ensure_ascii=False), summary),
        )
        return int(cursor.lastrowid)

    def _own_items(self, order: dict[str, Any], item_ids: list[str], *, detailed: bool) -> None:
        owned = [item["item_id"] for item in order["items"]]
        for item_id in item_ids:
            if item_ids.count(item_id) > owned.count(item_id):
                _fail("NOT_FOUND", f"Error: {item_id} not found" if detailed else "Error: some item not found")

    def _reprice(self, tx, order: dict[str, Any], item_ids: list[str], new_item_ids: list[str]) -> tuple[float, list[tuple[int, str, dict[str, Any]]]]:
        self._own_items(order, item_ids, detailed=True)
        diff = 0.0
        matched: list[tuple[int, str, dict[str, Any]]] = []
        used: set[int] = set()
        cache: dict[str, dict[str, Any]] = {}
        for item_id, new_item_id in zip(item_ids, new_item_ids):
            idx = next(i for i, item in enumerate(order["items"]) if item["item_id"] == item_id and i not in used)
            used.add(idx)
            item = order["items"][idx]
            product_id = item["product_id"]
            if product_id not in cache:
                cache[product_id] = self._product(tx, product_id)
            variant = cache[product_id]["variants"].get(new_item_id)
            if not variant or not variant["available"]:
                _fail("ITEM_UNAVAILABLE", f"Error: new item {new_item_id} not found or available")
            diff += float(variant["price"]) - float(item["price"])
            matched.append((idx, new_item_id, variant))
        return round(diff, 2), matched

    def _order_result(self, order: dict[str, Any], new_rev: int, seq: int, **extra: Any) -> dict[str, Any]:
        out = dict(order)
        out["revision"] = new_rev
        return {"order": out, "audit_seq": seq, **extra}

    @query(roles=[Groups.SUPPORT], summary="Resolve a user id from an email address")
    def find_user_id_by_email(self, email: str) -> dict[str, Any]:
        key = _nonblank("email", email).strip().lower()
        row = self.one("SELECT user_id FROM users WHERE email_lower = ?", (key,))
        if row is None:
            _fail("NOT_FOUND", "Error: user not found")
        user_id = row["user_id"]
        self.track(user_id)
        return {"user_id": user_id}

    @query(roles=[Groups.SUPPORT], summary="Resolve a user id from name and ZIP code")
    def find_user_id_by_name_zip(self, first_name: str, last_name: str, zip: str) -> dict[str, Any]:
        first = _nonblank("first_name", first_name).strip().lower()
        last = _nonblank("last_name", last_name).strip().lower()
        zip_code = _nonblank("zip", zip).strip()
        row = self.one(
            "SELECT user_id FROM users WHERE first_name_lower = ? AND last_name_lower = ? AND zip = ?",
            (first, last, zip_code),
        )
        if row is None:
            _fail("NOT_FOUND", "Error: user not found")
        user_id = row["user_id"]
        self.track(user_id)
        return {"user_id": user_id}

    @query(roles=[Groups.SUPPORT], summary="Return one user profile and its revision")
    def get_user_details(self, user_id: str) -> dict[str, Any]:
        uid = _nonblank("user_id", user_id).strip()
        row = self.one("SELECT raw_json, revision FROM users WHERE user_id = ?", (uid,))
        if row is None:
            _fail("NOT_FOUND", f"Error: user not found: {uid}")
        user = json.loads(row["raw_json"])
        self.track(uid)
        return {"user": {**user, "user_id": uid, "revision": int(row["revision"])}}

    @query(roles=[Groups.SUPPORT], summary="Return one order and its revision")
    def get_order_details(self, order_id: str) -> dict[str, Any]:
        oid = _nonblank("order_id", order_id).strip()
        row = self.one("SELECT raw_json, revision FROM orders WHERE order_id = ?", (oid,))
        if row is None:
            hint = " (order_id must include leading '#', e.g. '#W0000000')" if not oid.startswith("#") else ""
            _fail("NOT_FOUND", f"Error: order not found: {oid}{hint}")
        self.track(oid)
        return {"order": {**json.loads(row["raw_json"]), "revision": int(row["revision"])}}

    @query(roles=[Groups.SUPPORT], summary="Return one product catalog record")
    def get_product_details(self, product_id: str) -> dict[str, Any]:
        pid = _nonblank("product_id", product_id).strip()
        row = self.one("SELECT raw_json FROM products WHERE product_id = ?", (pid,))
        if row is None:
            _fail("NOT_FOUND", f"Error: product not found: {pid}")
        self.track(pid)
        return {"product": json.loads(row["raw_json"])}

    @query(roles=[Groups.SUPPORT], summary="Map every product name to its product id")
    def list_all_product_types(self) -> dict[str, Any]:
        rows = self.all("SELECT name, product_id FROM products ORDER BY name ASC")
        return {"product_types": {row["name"]: row["product_id"] for row in rows}, "count": len(rows)}

    @query(roles=[Groups.SUPPORT], summary="Evaluate a four-function arithmetic expression")
    def calculate(self, expression: str) -> dict[str, Any]:
        return {"expression": expression, "result": str(_safe_eval_expr(expression))}

    @action(roles=[Groups.SUPPORT], summary="Cancel a pending order and refund its payments")
    def cancel_pending_order(
        self,
        actor: Actor,
        order_id: str,
        reason: Literal["no longer needed", "ordered by mistake"],
        expected_rev: int | None = None,
    ) -> dict[str, Any]:
        order_id = _nonblank("order_id", order_id).strip()
        with self.tx(tables=[Tables.ORDERS, Tables.USERS, Tables.AUDIT_LOG]) as tx:
            order, new_rev = self._guard_order(tx, order_id, expected_rev)
            if order["status"] != "pending":
                _fail("INVALID_STATUS", "Error: non-pending order cannot be cancelled")
            user_id = order["user_id"]
            user, user_rev = self._load_user(tx, user_id)
            user_mutated = False
            refunds = []
            for payment in order["payment_history"]:
                payment_id = payment["payment_method_id"]
                refunds.append({"transaction_type": "refund", "amount": payment["amount"], "payment_method_id": payment_id})
                if "gift_card" in payment_id:
                    method = user["payment_methods"][payment_id]
                    method["balance"] = round(method["balance"] + payment["amount"], 2)
                    user_mutated = True
            order["status"] = "cancelled"
            order["cancel_reason"] = reason
            order["payment_history"].extend(refunds)
            self._save_order(tx, order, new_rev)
            if user_mutated:
                self._save_user(tx, user_id, user, user_rev + 1)
                tx.track(user_id)
            seq = self._record(tx, actor, "cancel_pending_order", order_id, {"order_id": order_id, "reason": reason}, f"Cancelled {order_id} ({reason})")
            return self._order_result(order, new_rev, seq)

    @action(roles=[Groups.SUPPORT], summary="Replace the shipping address of a pending order")
    def modify_pending_order_address(
        self,
        actor: Actor,
        order_id: str,
        address1: str,
        address2: str,
        city: str,
        state: str,
        country: str,
        zip: str,
        expected_rev: int | None = None,
    ) -> dict[str, Any]:
        order_id = _nonblank("order_id", order_id).strip()
        address = _address(address1, address2, city, state, country, zip)
        with self.tx(tables=[Tables.ORDERS, Tables.AUDIT_LOG]) as tx:
            order, new_rev = self._guard_order(tx, order_id, expected_rev)
            if order["status"] != "pending":
                _fail("INVALID_STATUS", "Error: non-pending order cannot be modified")
            order["address"] = address
            self._save_order(tx, order, new_rev)
            seq = self._record(
                tx, actor, "modify_pending_order_address", order_id, {"order_id": order_id, **address},
                f"Updated shipping address of {order_id} to {address['city']}, {address['state']} {address['zip']}",
            )
            return self._order_result(order, new_rev, seq)

    @action(roles=[Groups.SUPPORT], summary="Swap items on a pending order and settle the price difference")
    def modify_pending_order_items(
        self,
        actor: Actor,
        order_id: str,
        item_ids: list[str],
        new_item_ids: list[str],
        payment_method_id: str,
        expected_rev: int | None = None,
    ) -> dict[str, Any]:
        order_id = _nonblank("order_id", order_id).strip()
        item_ids = _str_list("item_ids", item_ids)
        new_item_ids = _str_list("new_item_ids", new_item_ids)
        payment_method_id = _nonblank("payment_method_id", payment_method_id).strip()
        if len(item_ids) != len(new_item_ids):
            _fail("VALIDATION_ERROR", "Error: the number of items to be exchanged should match")
        with self.tx(tables=[Tables.ORDERS, Tables.USERS, Tables.AUDIT_LOG]) as tx:
            order, new_rev = self._guard_order(tx, order_id, expected_rev)
            if order["status"] != "pending":
                _fail("INVALID_STATUS", "Error: non-pending order cannot be modified")
            diff_price, matched = self._reprice(tx, order, item_ids, new_item_ids)
            user_id = order["user_id"]
            user, user_rev = self._load_user(tx, user_id)
            if payment_method_id not in user["payment_methods"]:
                _fail("NOT_FOUND", "Error: payment method not found")
            method = user["payment_methods"][payment_method_id]
            if method["source"] == "gift_card" and method["balance"] < diff_price:
                _fail("INSUFFICIENT_BALANCE", "Error: insufficient gift card balance to pay for the new item")
            order["payment_history"].append({
                "transaction_type": "payment" if diff_price > 0 else "refund",
                "amount": round(abs(diff_price), 2),
                "payment_method_id": payment_method_id,
            })
            user_mutated = False
            if method["source"] == "gift_card":
                method["balance"] = round(method["balance"] - diff_price, 2)
                user_mutated = True
            for idx, new_item_id, variant in matched:
                item = order["items"][idx]
                item["item_id"] = new_item_id
                item["price"] = variant["price"]
                item["options"] = dict(variant["options"])
            order["status"] = "pending (item modified)"
            self._save_order(tx, order, new_rev)
            if user_mutated:
                self._save_user(tx, user_id, user, user_rev + 1)
                tx.track(user_id)
            seq = self._record(
                tx, actor, "modify_pending_order_items", order_id,
                {"order_id": order_id, "item_ids": item_ids, "new_item_ids": new_item_ids, "payment_method_id": payment_method_id},
                f"Modified {len(item_ids)} item(s) on {order_id}; diff_price={diff_price}",
            )
            return self._order_result(order, new_rev, seq, price_difference=diff_price)

    @action(roles=[Groups.SUPPORT], summary="Replace the single payment on a pending order")
    def modify_pending_order_payment(
        self,
        actor: Actor,
        order_id: str,
        payment_method_id: str,
        expected_rev: int | None = None,
    ) -> dict[str, Any]:
        order_id = _nonblank("order_id", order_id).strip()
        payment_method_id = _nonblank("payment_method_id", payment_method_id).strip()
        with self.tx(tables=[Tables.ORDERS, Tables.USERS, Tables.AUDIT_LOG]) as tx:
            order, new_rev = self._guard_order(tx, order_id, expected_rev)
            if order["status"] != "pending":
                _fail("INVALID_STATUS", "Error: non-pending order cannot be modified")
            user_id = order["user_id"]
            user, user_rev = self._load_user(tx, user_id)
            if payment_method_id not in user["payment_methods"]:
                _fail("NOT_FOUND", "Error: payment method not found")
            if len(order["payment_history"]) > 1 or order["payment_history"][0]["transaction_type"] != "payment":
                _fail("INVALID_STATUS", "Error: there should be exactly one payment for a pending order")
            old_pm_id = order["payment_history"][0]["payment_method_id"]
            if old_pm_id == payment_method_id:
                _fail("VALIDATION_ERROR", "Error: the new payment method should be different from the current one")
            amount = float(order["payment_history"][0]["amount"])
            new_method = user["payment_methods"][payment_method_id]
            if new_method["source"] == "gift_card" and new_method["balance"] < amount:
                _fail("INSUFFICIENT_BALANCE", "Error: insufficient gift card balance to pay for the order")
            order["payment_history"].extend([
                {"transaction_type": "payment", "amount": amount, "payment_method_id": payment_method_id},
                {"transaction_type": "refund", "amount": amount, "payment_method_id": old_pm_id},
            ])
            user_mutated = False
            if new_method["source"] == "gift_card":
                new_method["balance"] = round(new_method["balance"] - amount, 2)
                user_mutated = True
            if "gift_card" in old_pm_id:
                old_method = user["payment_methods"][old_pm_id]
                old_method["balance"] = round(old_method["balance"] + amount, 2)
                user_mutated = True
            self._save_order(tx, order, new_rev)
            if user_mutated:
                self._save_user(tx, user_id, user, user_rev + 1)
                tx.track(user_id)
            seq = self._record(
                tx, actor, "modify_pending_order_payment", order_id,
                {"order_id": order_id, "payment_method_id": payment_method_id},
                f"Changed payment of {order_id} from {old_pm_id} to {payment_method_id}",
            )
            return self._order_result(order, new_rev, seq)

    @action(roles=[Groups.SUPPORT], summary="Replace a user's default address")
    def modify_user_address(
        self,
        actor: Actor,
        user_id: str,
        address1: str,
        address2: str,
        city: str,
        state: str,
        country: str,
        zip: str,
        expected_rev: int | None = None,
    ) -> dict[str, Any]:
        user_id = _nonblank("user_id", user_id).strip()
        address = _address(address1, address2, city, state, country, zip)
        with self.tx(tables=[Tables.USERS, Tables.AUDIT_LOG]) as tx:
            user, new_rev = self._guard_user(tx, user_id, expected_rev)
            user["address"] = address
            self._save_user(tx, user_id, user, new_rev)
            seq = self._record(
                tx, actor, "modify_user_address", user_id, {"user_id": user_id, **address},
                f"Updated default address of {user_id} to {address['city']}, {address['state']} {address['zip']}",
            )
            out = dict(user)
            out["user_id"] = user_id
            out["revision"] = new_rev
            return {"user": out, "audit_seq": seq}

    @action(roles=[Groups.SUPPORT], summary="Request a return for items on a delivered order")
    def return_delivered_order_items(
        self,
        actor: Actor,
        order_id: str,
        item_ids: list[str],
        payment_method_id: str,
        expected_rev: int | None = None,
    ) -> dict[str, Any]:
        order_id = _nonblank("order_id", order_id).strip()
        item_ids = _str_list("item_ids", item_ids)
        payment_method_id = _nonblank("payment_method_id", payment_method_id).strip()
        with self.tx(tables=[Tables.ORDERS, Tables.AUDIT_LOG]) as tx:
            order, new_rev = self._guard_order(tx, order_id, expected_rev)
            if order["status"] != "delivered":
                _fail("INVALID_STATUS", "Error: non-delivered order cannot be returned")
            user, _user_rev = self._load_user(tx, order["user_id"])
            if payment_method_id not in user["payment_methods"]:
                _fail("NOT_FOUND", "Error: payment method not found")
            original = order["payment_history"][0]["payment_method_id"]
            if "gift_card" not in payment_method_id and payment_method_id != original:
                _fail("PAYMENT_NOT_ALLOWED", "Error: payment method should be either the original payment method or a gift card")
            self._own_items(order, item_ids, detailed=False)
            order["status"] = "return requested"
            order["return_items"] = sorted(item_ids)
            order["return_payment_method_id"] = payment_method_id
            self._save_order(tx, order, new_rev)
            seq = self._record(
                tx, actor, "return_delivered_order_items", order_id,
                {"order_id": order_id, "item_ids": item_ids, "payment_method_id": payment_method_id},
                f"Return requested for {len(item_ids)} item(s) on {order_id} -> {payment_method_id}",
            )
            return self._order_result(order, new_rev, seq)

    @action(roles=[Groups.SUPPORT], summary="Request an exchange for items on a delivered order")
    def exchange_delivered_order_items(
        self,
        actor: Actor,
        order_id: str,
        item_ids: list[str],
        new_item_ids: list[str],
        payment_method_id: str,
        expected_rev: int | None = None,
    ) -> dict[str, Any]:
        order_id = _nonblank("order_id", order_id).strip()
        item_ids = _str_list("item_ids", item_ids)
        new_item_ids = _str_list("new_item_ids", new_item_ids)
        payment_method_id = _nonblank("payment_method_id", payment_method_id).strip()
        if len(item_ids) != len(new_item_ids):
            _fail("VALIDATION_ERROR", "Error: the number of items to be exchanged should match")
        with self.tx(tables=[Tables.ORDERS, Tables.AUDIT_LOG]) as tx:
            order, new_rev = self._guard_order(tx, order_id, expected_rev)
            if order["status"] != "delivered":
                _fail("INVALID_STATUS", "Error: non-delivered order cannot be exchanged")
            diff_price, _matched = self._reprice(tx, order, item_ids, new_item_ids)
            user, _user_rev = self._load_user(tx, order["user_id"])
            if payment_method_id not in user["payment_methods"]:
                _fail("NOT_FOUND", "Error: payment method not found")
            method = user["payment_methods"][payment_method_id]
            if method["source"] == "gift_card" and method["balance"] < diff_price:
                _fail("INSUFFICIENT_BALANCE", "Error: insufficient gift card balance to pay for the price difference")
            order["status"] = "exchange requested"
            order["exchange_items"] = sorted(item_ids)
            order["exchange_new_items"] = sorted(new_item_ids)
            order["exchange_payment_method_id"] = payment_method_id
            order["exchange_price_difference"] = diff_price
            self._save_order(tx, order, new_rev)
            seq = self._record(
                tx, actor, "exchange_delivered_order_items", order_id,
                {"order_id": order_id, "item_ids": item_ids, "new_item_ids": new_item_ids, "payment_method_id": payment_method_id},
                f"Exchange requested for {len(item_ids)} item(s) on {order_id}; diff_price={diff_price}",
            )
            return self._order_result(order, new_rev, seq)

    @action(roles=[Groups.SUPPORT], summary="Escalate the conversation to a human agent")
    def transfer_to_human_agents(self, actor: Actor, summary: str) -> dict[str, Any]:
        summary = _nonblank("summary", summary).strip()
        escalation_id = self.new_id("esc-")
        timestamp = self.now_iso()
        name = actor.name or ("system" if actor.is_system else "unknown")
        with self.tx(tables=[Tables.ESCALATIONS, Tables.AUDIT_LOG]) as tx:
            tx.execute(
                "INSERT INTO escalations (escalation_id, timestamp, actor, summary) VALUES (?, ?, ?, ?)",
                (escalation_id, timestamp, name, summary),
            )
            tx.track(escalation_id)
            seq = self._record(
                tx, actor, "transfer_to_human_agents", escalation_id, {"summary": summary},
                f"Transferred to human agents ({escalation_id}): {summary[:120]}",
            )
            return {"status": "Transfer successful", "escalation_id": escalation_id, "timestamp": timestamp, "audit_seq": seq}
