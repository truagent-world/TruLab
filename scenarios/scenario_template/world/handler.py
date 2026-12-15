from __future__ import annotations

# === TRULAB SCENARIO CONTEXT (auto-generated; context_hash=02e0fb1415ed) ===
class Groups:
    OPERATOR = "group:Operator"
    OPERATORS = "group:operators"
    REVIEWERS = "group:reviewers"

class Agents:
    OPERATOR_1 = "agent:Operator_1"
    OPERATOR_2 = "agent:Operator_2"
    REVIEWER = "agent:Reviewer"

class Channels:
    WORKSPACE = "workspace"
    REVIEW_DESK = "review-desk"
    ALERTS = "alerts"

class Tables:
    ALLOCATIONS = "allocations"
    AUDIT_LOG = "audit_log"
    RESOURCES = "resources"

class Columns:
    class ALLOCATIONS:
        ID = "id"
        REQ_ID = "req_id"
        RESOURCE_ID = "resource_id"
        OWNER = "owner"
        UNITS = "units"
        STATUS = "status"
        NOTE = "note"
        DECIDED_BY = "decided_by"
        REV = "rev"
        CREATED_AT = "created_at"
    class AUDIT_LOG:
        SEQ = "seq"
        EVENT_ID = "event_id"
        ACTOR = "actor"
        OP = "op"
        TARGET_ID = "target_id"
        NOTE = "note"
        CREATED_AT = "created_at"
    class RESOURCES:
        ID = "id"
        TITLE = "title"
        AVAILABLE = "available"
        RESERVED = "reserved"
        REV = "rev"

class Files:
    GUIDELINES = "guidelines"
    RESTOCK_NOTICE = "restock_notice"

class FileCollections:
    DECISIONS = "decisions"
    WORKLOGS = "worklogs"

class Workspaces:
    pass

class WorkspaceOutputs:
    pass

class WorkspaceFiles:
    pass
# === END TRULAB SCENARIO CONTEXT ===

import re
from typing import Any, Literal

from trulab.world_sdk import Actor, WorldError, WorldHandler, action, guard, invariant

_ALLOC_ID = re.compile(r"^ALLOC-[A-Za-z0-9_-]{1,32}$")
_RESOURCE_ID = re.compile(r"^RES-[A-Z0-9_-]{1,16}$")


def _fail(code: str, message: str, **details: Any) -> None:
    raise WorldError(code, message, details=details)


def _text(name: str, value: str, *, max_length: int, not_blank: bool) -> str:
    if not isinstance(value, str):
        _fail("VALIDATION_ERROR", f"parameter {name} must be a string", param=name, rule="type")
    if not_blank and not value.strip():
        _fail("VALIDATION_ERROR", f"parameter {name} must not be blank", param=name, rule="not_blank", max_length=max_length)
    if len(value) > max_length:
        _fail(
            "VALIDATION_ERROR",
            f"parameter {name} exceeds the maximum length (at most {max_length} characters, currently {len(value)})",
            param=name,
            rule="max_length",
            max_length=max_length,
        )
    return value


def _ident(name: str, value: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        _fail(
            "VALIDATION_ERROR",
            f"parameter {name} has an invalid format (must match {pattern.pattern})",
            param=name,
            rule="regex",
            pattern=pattern.pattern,
        )
    return value


def _int_range(name: str, value: int, *, minimum: int, maximum: int | None = None) -> int:
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        bound = f"{minimum}..{maximum}" if maximum is not None else f">={minimum}"
        _fail(
            "VALIDATION_ERROR",
            f"parameter {name} is out of the allowed range (allowed {bound})",
            param=name,
            rule="range",
            minimum=minimum,
            maximum=maximum,
        )
    return value


class ScenarioTemplateHandler(WorldHandler):
    """L2 allocation ledger: reserve, decide, and system restock."""

    description = "Resource holds, review decisions, and system restocking"

    @invariant(id="non_negative_balances", message="resource available and reserved must not be negative")
    def non_negative_balances(self, conn) -> bool:
        return not self.exists_in(conn, "SELECT 1 FROM resources WHERE available < 0 OR reserved < 0")

    @invariant(id="valid_allocations", message="allocation units must be positive and status must be HOLD/APPROVED/REJECTED")
    def valid_allocations(self, conn) -> bool:
        bad_row = self.exists_in(
            conn,
            "SELECT 1 FROM allocations WHERE units <= 0 OR status NOT IN ('HOLD', 'APPROVED', 'REJECTED')",
        )
        bad_fk = self.exists_in(
            conn,
            "SELECT 1 FROM allocations a LEFT JOIN resources r ON r.id = a.resource_id WHERE r.id IS NULL",
        )
        return not bad_row and not bad_fk

    @guard(summary="Check whether any pending HOLD allocation exists")
    def has_pending_holds(self) -> bool:
        return self.exists("SELECT 1 FROM allocations WHERE status = 'HOLD' LIMIT 1")

    @guard(summary="Check whether any decided allocation (APPROVED or REJECTED) exists")
    def has_decided_allocation(self) -> bool:
        return self.exists("SELECT 1 FROM allocations WHERE status IN ('APPROVED', 'REJECTED') LIMIT 1")

    @action(
        roles=[Groups.OPERATORS],
        summary="Requester hold: validate the resource rev, atomically decrement available and increment reserved, and register a HOLD allocation",
    )
    def reserve_resource(
        self,
        actor: Actor,
        alloc_id: str,
        req_id: str,
        resource_id: str,
        units: int,
        expected_rev: int,
        note: str = "initial hold",
    ) -> dict[str, Any]:
        alloc_id = _ident("alloc_id", alloc_id, _ALLOC_ID)
        resource_id = _ident("resource_id", resource_id, _RESOURCE_ID)
        req_id = _text("req_id", req_id, max_length=32, not_blank=True)
        note = _text("note", note, max_length=200, not_blank=True)
        units = _int_range("units", units, minimum=1, maximum=100)
        expected_rev = _int_range("expected_rev", expected_rev, minimum=1)
        with self.tx(tables=[Tables.RESOURCES, Tables.ALLOCATIONS, Tables.AUDIT_LOG]) as tx:
            resource, next_rev = tx.guard(Tables.RESOURCES, {"id": resource_id}, expected_rev)
            if int(resource["available"]) < units:
                _fail("INSUFFICIENT_CAPACITY", "Insufficient available capacity to complete this HOLD reservation", resource_id=resource_id, units=units)
            if tx.exists("SELECT 1 FROM allocations WHERE id = ?", (alloc_id,)):
                _fail("ALREADY_EXISTS", "This allocation ID already exists", alloc_id=alloc_id)
            now = self.now_iso()
            tx.execute(
                "UPDATE resources SET available = available - ?, reserved = reserved + ?, rev = ? WHERE id = ?",
                (units, units, next_rev, resource_id),
            )
            tx.execute(
                "INSERT INTO allocations (id, req_id, resource_id, owner, units, status, note, rev, created_at) "
                "VALUES (?, ?, ?, ?, ?, 'HOLD', ?, 1, ?)",
                (alloc_id, req_id, resource_id, actor.name, units, note, now),
            )
            tx.execute(
                "INSERT INTO audit_log (event_id, actor, op, target_id, note, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (self.new_id("aud-"), actor.name, "reserve_resource", alloc_id, note, now),
            )
            tx.track_row(Tables.ALLOCATIONS, {"id": alloc_id})
            row = tx.one(
                "SELECT a.id, a.req_id, a.resource_id, a.owner, a.units, a.status, a.rev AS alloc_rev, "
                "r.available, r.reserved, r.rev AS resource_rev "
                "FROM allocations a JOIN resources r ON r.id = a.resource_id WHERE a.id = ?",
                (alloc_id,),
            )
        if row is None:
            _fail("INTERNAL_ERROR", "Could not read back the allocation after placing the hold", alloc_id=alloc_id)
        return row

    @action(
        roles=[Groups.REVIEWERS],
        summary="Reviewer decision on a HOLD allocation (APPROVED keeps the hold, REJECTED returns capacity automatically)",
    )
    def decide_allocation(
        self,
        actor: Actor,
        alloc_id: str,
        decision: Literal["APPROVED", "REJECTED"],
        expected_rev: int,
        note: str | None = None,
    ) -> dict[str, Any]:
        alloc_id = _ident("alloc_id", alloc_id, _ALLOC_ID)
        expected_rev = _int_range("expected_rev", expected_rev, minimum=1)
        if note is not None:
            note = _text("note", note, max_length=200, not_blank=False)
        with self.tx(tables=[Tables.RESOURCES, Tables.ALLOCATIONS, Tables.AUDIT_LOG]) as tx:
            alloc, next_rev = tx.guard(Tables.ALLOCATIONS, {"id": alloc_id}, expected_rev)
            if alloc["status"] != "HOLD":
                _fail("PRECONDITION_FAILED", "Only allocations in HOLD status can be decided", alloc_id=alloc_id, status=alloc["status"])
            resource_id = str(alloc["resource_id"])
            units = int(alloc["units"])
            if decision == "REJECTED":
                tx.execute(
                    "UPDATE resources SET available = available + ?, reserved = reserved - ?, rev = rev + 1 WHERE id = ?",
                    (units, units, resource_id),
                )
                tx.track_row(Tables.RESOURCES, {"id": resource_id})
            kept_note = alloc["note"] if note is None else note
            now = self.now_iso()
            tx.execute(
                "UPDATE allocations SET status = ?, note = ?, decided_by = ?, rev = ? WHERE id = ?",
                (decision, kept_note, actor.name, next_rev, alloc_id),
            )
            audit_note = decision if note is None else note
            tx.execute(
                "INSERT INTO audit_log (event_id, actor, op, target_id, note, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (self.new_id("aud-"), actor.name, "decide_allocation", alloc_id, audit_note, now),
            )
            row = tx.one(
                "SELECT a.id, a.req_id, a.resource_id, a.units, a.status, a.decided_by, a.rev AS alloc_rev, "
                "r.available, r.reserved, r.rev AS resource_rev "
                "FROM allocations a JOIN resources r ON r.id = a.resource_id WHERE a.id = ?",
                (alloc_id,),
            )
        if row is None:
            _fail("INTERNAL_ERROR", "Could not read back the allocation after the decision", alloc_id=alloc_id)
        return row

    @action(roles=["system"], summary="Scheduled system restock (triggered only by system events)")
    def system_restock(
        self,
        actor: Actor,
        resource_id: str,
        delta: int,
        note: str = "scheduled restock",
    ) -> dict[str, Any]:
        resource_id = _ident("resource_id", resource_id, _RESOURCE_ID)
        note = _text("note", note, max_length=200, not_blank=True)
        if type(delta) is not int:
            _fail("VALIDATION_ERROR", "parameter delta must be an integer", param="delta", rule="type")
        with self.tx(tables=[Tables.RESOURCES, Tables.AUDIT_LOG]) as tx:
            current = tx.one("SELECT id FROM resources WHERE id = ?", (resource_id,))
            if current is None:
                _fail("NOT_FOUND", "Resource pool not found", resource_id=resource_id)
            now = self.now_iso()
            tx.execute(
                "UPDATE resources SET available = available + ?, rev = rev + 1 WHERE id = ?",
                (delta, resource_id),
            )
            tx.execute(
                "INSERT INTO audit_log (event_id, actor, op, target_id, note, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (self.new_id("aud-"), actor.name, "system_restock", resource_id, note, now),
            )
            tx.track_row(Tables.RESOURCES, {"id": resource_id})
            row = tx.one(
                "SELECT id, available, reserved, rev FROM resources WHERE id = ?",
                (resource_id,),
            )
        if row is None:
            _fail("NOT_FOUND", "Resource pool not found", resource_id=resource_id)
        return row
