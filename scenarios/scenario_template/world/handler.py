from __future__ import annotations

# === MASLAB SCENARIO CONTEXT (auto-generated; context_hash=8b7e67769a1a) ===
class Groups:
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

class TaskStates:
    OPEN = "open"
    CLAIMED = "claimed"
    IN_REVIEW = "in_review"
    DONE = "done"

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

class Docs:
    GUIDELINES = "guidelines"

class DocCollections:
    DECISIONS = "decisions"

class WorkspaceOutputs:
    CHANNELS_WORKSPACE_OUTPUT = "channels/workspace/output"
    CHANNELS_REVIEW_DESK_OUTPUT = "channels/review-desk/output"

class WorkspaceFiles:
    PUBLIC_GUIDELINES_MD = "public/guidelines.md"
# === END MASLAB SCENARIO CONTEXT ===

import re
from typing import Any, Literal

from maslab.world_sdk import Actor, WorldError, WorldHandler, action, guard, invariant

_ALLOC_ID = re.compile(r"^ALLOC-[A-Za-z0-9_-]{1,32}$")
_RESOURCE_ID = re.compile(r"^RES-[A-Z0-9_-]{1,16}$")


def _fail(code: str, message: str, **details: Any) -> None:
    raise WorldError(code, message, details=details)


def _text(name: str, value: str, *, max_length: int, not_blank: bool) -> str:
    if not isinstance(value, str):
        _fail("VALIDATION_ERROR", f"参数 {name} 必须是字符串", param=name, rule="type")
    if not_blank and not value.strip():
        _fail("VALIDATION_ERROR", f"参数 {name} 不能为空", param=name, rule="not_blank", max_length=max_length)
    if len(value) > max_length:
        _fail(
            "VALIDATION_ERROR",
            f"参数 {name} 长度超过上限（最多 {max_length} 字符，当前 {len(value)}）",
            param=name,
            rule="max_length",
            max_length=max_length,
        )
    return value


def _ident(name: str, value: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        _fail(
            "VALIDATION_ERROR",
            f"参数 {name} 格式不合法（须匹配 {pattern.pattern}）",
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
            f"参数 {name} 超出允许范围（允许 {bound}）",
            param=name,
            rule="range",
            minimum=minimum,
            maximum=maximum,
        )
    return value


class ScenarioTemplateHandler(WorldHandler):
    """L2 allocation ledger: reserve, decide, and system restock."""

    description = "资源占位、审签与系统补货"

    @invariant(id="non_negative_balances", message="资源 available 与 reserved 不能为负数")
    def non_negative_balances(self, conn) -> bool:
        return not self.exists_in(conn, "SELECT 1 FROM resources WHERE available < 0 OR reserved < 0")

    @invariant(id="valid_allocations", message="分配记录 units 须为正且 status 仅允许 HOLD/APPROVED/REJECTED")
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

    @guard(summary="检查是否存在待审 HOLD 分配记录")
    def has_pending_holds(self) -> bool:
        return self.exists("SELECT 1 FROM allocations WHERE status = 'HOLD' LIMIT 1")

    @guard(summary="检查是否存在已完成审批（APPROVED 或 REJECTED）的分配记录")
    def has_decided_allocation(self) -> bool:
        return self.exists("SELECT 1 FROM allocations WHERE status IN ('APPROVED', 'REJECTED') LIMIT 1")

    @action(
        roles=[Groups.OPERATORS],
        summary="申请方占位：校验资源 rev 并原子扣减 available、增加 reserved，登记 HOLD 分配单",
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
                _fail("INSUFFICIENT_CAPACITY", "可用资源不足，无法完成本次 HOLD 占位", resource_id=resource_id, units=units)
            if tx.exists("SELECT 1 FROM allocations WHERE id = ?", (alloc_id,)):
                _fail("ALREADY_EXISTS", "该分配单编号已存在", alloc_id=alloc_id)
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
            _fail("INTERNAL_ERROR", "占位后未能读回分配单", alloc_id=alloc_id)
        return row

    @action(
        roles=[Groups.REVIEWERS],
        summary="审签方裁决 HOLD 分配单（APPROVED 保持占位，REJECTED 自动退回资源余量）",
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
                _fail("PRECONDITION_FAILED", "仅处于 HOLD 状态的分配单可被审签裁决", alloc_id=alloc_id, status=alloc["status"])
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
            _fail("INTERNAL_ERROR", "裁决后未能读回分配单", alloc_id=alloc_id)
        return row

    @action(roles=["system"], summary="系统后台定时补货（仅系统事件触发）")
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
            _fail("VALIDATION_ERROR", "参数 delta 必须是整数", param="delta", rule="type")
        with self.tx(tables=[Tables.RESOURCES, Tables.AUDIT_LOG]) as tx:
            current = tx.one("SELECT id FROM resources WHERE id = ?", (resource_id,))
            if current is None:
                _fail("NOT_FOUND", "未找到指定资源池", resource_id=resource_id)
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
            _fail("NOT_FOUND", "未找到指定资源池", resource_id=resource_id)
        return row
