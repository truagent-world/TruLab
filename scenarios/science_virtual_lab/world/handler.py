from __future__ import annotations

# === MASLAB SCENARIO CONTEXT (auto-generated; context_hash=2d9d1794a93f) ===
class Groups:
    PI = "group:pi"
    CRITIC = "group:critic"
    SCIENTISTS = "group:scientists"
    EXPERIMENTALISTS = "group:experimentalists"

class Agents:
    PI = "agent:PI"
    CRITIC = "agent:Critic"
    DOMAINSCIENTIST = "agent:DomainScientist"
    DATAANALYST = "agent:DataAnalyst"
    COMPENGINEER = "agent:CompEngineer"

class Channels:
    TEAM_MEETING = "team-meeting"
    LAB_BENCH = "lab-bench"
    REVIEW_DESK = "review-desk"

class TaskStates:
    OPEN = "open"
    TEAM_MEETING = "team_meeting"
    EXPERIMENTING = "experimenting"
    CRITIQUE_REVIEW = "critique_review"
    CONCLUDED = "concluded"

class Tables:
    COMPUTE_POOLS = "compute_pools"
    COMPUTE_RESERVATIONS = "compute_reservations"
    EXPERIMENTS = "experiments"
    HYPOTHESES = "hypotheses"
    LAB_AUDIT_LOG = "lab_audit_log"
    REVIEWS = "reviews"
    STUDIES = "studies"

class Columns:
    class COMPUTE_POOLS:
        ID = "id"
        TITLE = "title"
        TOTAL_SLOTS = "total_slots"
        AVAILABLE_SLOTS = "available_slots"
        RESERVED_SLOTS = "reserved_slots"
        REV = "rev"
    class COMPUTE_RESERVATIONS:
        ID = "id"
        POOL_ID = "pool_id"
        STUDY_ID = "study_id"
        OWNER = "owner"
        SLOTS = "slots"
        PURPOSE = "purpose"
        STATUS = "status"
        REV = "rev"
        CREATED_AT = "created_at"
        RELEASED_AT = "released_at"
    class EXPERIMENTS:
        ID = "id"
        STUDY_ID = "study_id"
        HYP_ID = "hyp_id"
        AUTHOR = "author"
        RESERVATION_ID = "reservation_id"
        SCRIPT_PATH = "script_path"
        METRICS_JSON = "metrics_json"
        SUMMARY = "summary"
        VERIFIED_BY = "verified_by"
        VERIFICATION_NOTE = "verification_note"
        STATUS = "status"
        REV = "rev"
        CREATED_AT = "created_at"
    class HYPOTHESES:
        ID = "id"
        STUDY_ID = "study_id"
        PROPOSER = "proposer"
        STATEMENT = "statement"
        PLAN_SUMMARY = "plan_summary"
        STATUS = "status"
        APPROVED_BY = "approved_by"
        REV = "rev"
        CREATED_AT = "created_at"
    class LAB_AUDIT_LOG:
        SEQ = "seq"
        EVENT_ID = "event_id"
        ACTOR = "actor"
        OP = "op"
        TARGET_ID = "target_id"
        NOTE = "note"
        CREATED_AT = "created_at"
    class REVIEWS:
        ID = "id"
        STUDY_ID = "study_id"
        REVIEWER = "reviewer"
        DECISION = "decision"
        COMMENTS = "comments"
        REV = "rev"
        CREATED_AT = "created_at"
    class STUDIES:
        ID = "id"
        SAB_INSTANCE_ID = "sab_instance_id"
        BENCHMARK_REF = "benchmark_ref"
        TITLE = "title"
        STAGE_FOCUS = "stage_focus"
        DATASET_PATH = "dataset_path"
        REV = "rev"

class Docs:
    LAB_GUIDELINES = "lab_guidelines"
    LAB_CHANGELOG = "lab_changelog"

class DocCollections:
    STUDY_REPORTS = "study_reports"

class WorkspaceOutputs:
    CHANNELS_TEAM_MEETING_OUTPUT = "channels/team-meeting/output"
    CHANNELS_LAB_BENCH_OUTPUT = "channels/lab-bench/output"
    CHANNELS_REVIEW_DESK_OUTPUT = "channels/review-desk/output"

class WorkspaceFiles:
    PUBLIC_DATA_DKPES_DKPES_MMFF_ROCS_TXT = "public/data/dkpes/dkpes_mmff_rocs.txt"
    PUBLIC_DATA_DKPES_DKPES_TEST_CSV = "public/data/dkpes/dkpes_test.csv"
    PUBLIC_DATA_DKPES_DKPES_TRAIN_CSV = "public/data/dkpes/dkpes_train.csv"
    PUBLIC_LAB_GUIDELINES_MD = "public/lab-guidelines.md"
# === END MASLAB SCENARIO CONTEXT ===

import json
import re
from typing import Any, Literal

from maslab.world_sdk import Actor, WorldError, WorldHandler, action, guard, invariant

_HYP_ID = re.compile(r"^HYP-[A-Za-z0-9_-]{1,32}$")
_STUDY_ID = re.compile(r"^STUDY-[0-9]{2}$")
_RESV_ID = re.compile(r"^RESV-[A-Za-z0-9_-]{1,32}$")
_EXP_ID = re.compile(r"^EXP-[A-Za-z0-9_-]{1,32}$")
_REV_ID = re.compile(r"^REV-[A-Za-z0-9_-]{1,32}$")
_POOLS = ("CPU_ANALYTICS", "MODEL_COMPUTE")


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


def _safe_script_path(path: str) -> bool:
    if not path or path.startswith("/") or "\\" in path or ":" in path:
        return False
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    return len(parts) >= 2 and parts[0] in {"public", "channels"}


class ScienceVirtualLabHandler(WorldHandler):
    """Virtual Lab ELN: hypotheses, compute slots, experiments, and reviews."""

    description = "虚拟实验室电子记录本与算力槽位"

    @invariant(
        id="compute_pool_slot_conservation",
        message="算力池 available_slots 与 reserved_slots 非负，且二者之和等于 total_slots",
    )
    def compute_pool_slot_conservation(self, conn) -> bool:
        return not self.exists_in(
            conn,
            "SELECT 1 FROM compute_pools WHERE available_slots < 0 OR reserved_slots < 0 "
            "OR available_slots + reserved_slots != total_slots",
        )

    @invariant(id="valid_reservations", message="预约 slots 为正、status 仅为 ACTIVE/RELEASED，且引用有效的池与课题")
    def valid_reservations(self, conn) -> bool:
        return not self.exists_in(
            conn,
            "SELECT 1 FROM compute_reservations r "
            "LEFT JOIN compute_pools p ON p.id = r.pool_id "
            "LEFT JOIN studies s ON s.id = r.study_id "
            "WHERE r.slots <= 0 OR r.status NOT IN ('ACTIVE', 'RELEASED') OR p.id IS NULL OR s.id IS NULL",
        )

    @invariant(id="valid_hypotheses", message="假设 status 合法且 study_id 必须引用已有课题")
    def valid_hypotheses(self, conn) -> bool:
        return not self.exists_in(
            conn,
            "SELECT 1 FROM hypotheses h LEFT JOIN studies s ON s.id = h.study_id "
            "WHERE h.status NOT IN ('PROPOSED', 'APPROVED', 'SUPPORTED', 'REFUTED', 'REVISED') OR s.id IS NULL",
        )

    @invariant(
        id="valid_experiments_and_independent_verification",
        message="实验 status 合法、引用有效，且 verified_by 不能等于 author",
    )
    def valid_experiments_and_independent_verification(self, conn) -> bool:
        return not self.exists_in(
            conn,
            "SELECT 1 FROM experiments e "
            "LEFT JOIN studies s ON s.id = e.study_id "
            "LEFT JOIN hypotheses h ON h.id = e.hyp_id "
            "WHERE e.status NOT IN ('LOGGED', 'VERIFIED', 'SUPERSEDED') "
            "OR (e.verified_by IS NOT NULL AND e.verified_by = e.author) "
            "OR s.id IS NULL OR h.id IS NULL",
        )

    @invariant(id="valid_reviews", message="审稿 decision 合法且 study_id 必须引用已有课题")
    def valid_reviews(self, conn) -> bool:
        return not self.exists_in(
            conn,
            "SELECT 1 FROM reviews r LEFT JOIN studies s ON s.id = r.study_id "
            "WHERE r.decision NOT IN ('APPROVED', 'REVISION_REQUESTED', 'ESCALATE_MEETING') OR s.id IS NULL",
        )

    @invariant(id="positive_revisions", message="业务表 rev 必须大于等于 1")
    def positive_revisions(self, conn) -> bool:
        return not self.exists_in(
            conn,
            "SELECT 1 FROM studies WHERE rev < 1 "
            "UNION ALL SELECT 1 FROM hypotheses WHERE rev < 1 "
            "UNION ALL SELECT 1 FROM compute_pools WHERE rev < 1 "
            "UNION ALL SELECT 1 FROM compute_reservations WHERE rev < 1 "
            "UNION ALL SELECT 1 FROM experiments WHERE rev < 1 "
            "UNION ALL SELECT 1 FROM reviews WHERE rev < 1",
        )

    @guard(summary="是否存在已批准或已有结论的研究假设")
    def has_approved_hypothesis(self) -> bool:
        return self.exists("SELECT 1 FROM hypotheses WHERE status IN ('APPROVED', 'SUPPORTED', 'REFUTED') LIMIT 1")

    @guard(summary="是否存在已独立复核的实验记录")
    def has_verified_experiment(self) -> bool:
        return self.exists("SELECT 1 FROM experiments WHERE status = 'VERIFIED' LIMIT 1")

    @guard(summary="是否存在 Critic 已批准的审稿决议")
    def has_approved_review(self) -> bool:
        return self.exists("SELECT 1 FROM reviews WHERE decision = 'APPROVED' LIMIT 1")

    def _audit(self, tx: Any, actor: Actor, op: str, target_id: str, note: str, now: str) -> None:
        tx.execute(
            "INSERT INTO lab_audit_log (event_id, actor, op, target_id, note, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (self.new_id("aud-"), actor.name, op, target_id, note, now),
        )

    @action(
        roles=[Groups.SCIENTISTS, Groups.EXPERIMENTALISTS, Groups.PI],
        summary="登记一条 PROPOSED 研究假设（hyp_id 须以 HYP- 开头，如 HYP-0101）",
    )
    def propose_hypothesis(
        self,
        actor: Actor,
        hyp_id: str,
        study_id: str,
        statement: str,
        plan_summary: str,
    ) -> dict[str, Any]:
        hyp_id = _ident("hyp_id", hyp_id, _HYP_ID)
        study_id = _ident("study_id", study_id, _STUDY_ID)
        statement = _text("statement", statement, max_length=600, not_blank=True)
        plan_summary = _text("plan_summary", plan_summary, max_length=800, not_blank=True)
        with self.tx(tables=[Tables.HYPOTHESES, Tables.LAB_AUDIT_LOG]) as tx:
            if not tx.exists("SELECT 1 FROM studies WHERE id = ?", (study_id,)):
                _fail("NOT_FOUND", "指定的课题 study_id 不存在", study_id=study_id)
            if tx.exists("SELECT 1 FROM hypotheses WHERE id = ?", (hyp_id,)):
                _fail("ALREADY_EXISTS", "该假设编号 hyp_id 已存在", hyp_id=hyp_id)
            now = self.now_iso()
            tx.execute(
                "INSERT INTO hypotheses (id, study_id, proposer, statement, plan_summary, status, rev, created_at) "
                "VALUES (?, ?, ?, ?, ?, 'PROPOSED', 1, ?)",
                (hyp_id, study_id, actor.name, statement, plan_summary, now),
            )
            self._audit(tx, actor, "propose_hypothesis", hyp_id, study_id, now)
            tx.track_row(Tables.HYPOTHESES, {"id": hyp_id})
            row = tx.one(
                "SELECT id, study_id, proposer, statement, plan_summary, status, rev, created_at "
                "FROM hypotheses WHERE id = ?",
                (hyp_id,),
            )
        if row is None:
            _fail("INTERNAL_ERROR", "登记假设后未能读回", hyp_id=hyp_id)
        return row

    @action(roles=[Groups.PI], summary="PI 批准 PROPOSED 或 REVISED 假设")
    def approve_hypothesis(
        self,
        actor: Actor,
        hyp_id: str,
        expected_rev: int,
        note: str = "Approved in team meeting",
    ) -> dict[str, Any]:
        hyp_id = _ident("hyp_id", hyp_id, _HYP_ID)
        expected_rev = _int_range("expected_rev", expected_rev, minimum=1)
        note = _text("note", note, max_length=300, not_blank=True)
        with self.tx(tables=[Tables.HYPOTHESES, Tables.LAB_AUDIT_LOG]) as tx:
            hyp, next_rev = tx.guard(Tables.HYPOTHESES, {"id": hyp_id}, expected_rev)
            if hyp["status"] not in ("PROPOSED", "REVISED"):
                _fail("PRECONDITION_FAILED", "仅 PROPOSED 或 REVISED 状态的假设可由 PI 批准", hyp_id=hyp_id, status=hyp["status"])
            now = self.now_iso()
            tx.execute(
                "UPDATE hypotheses SET status = 'APPROVED', approved_by = ?, rev = ? WHERE id = ?",
                (actor.name, next_rev, hyp_id),
            )
            self._audit(tx, actor, "approve_hypothesis", hyp_id, note, now)
            row = tx.one(
                "SELECT id, study_id, proposer, status, approved_by, rev FROM hypotheses WHERE id = ?",
                (hyp_id,),
            )
        if row is None:
            _fail("INTERNAL_ERROR", "批准假设后未能读回", hyp_id=hyp_id)
        return row

    @action(roles=[Groups.SCIENTISTS, Groups.PI], summary="根据实验结果更新假设状态")
    def update_hypothesis_status(
        self,
        actor: Actor,
        hyp_id: str,
        status: Literal["SUPPORTED", "REFUTED", "REVISED"],
        expected_rev: int,
        plan_summary: str | None = None,
        note: str = "Updated after lab findings",
    ) -> dict[str, Any]:
        hyp_id = _ident("hyp_id", hyp_id, _HYP_ID)
        expected_rev = _int_range("expected_rev", expected_rev, minimum=1)
        note = _text("note", note, max_length=300, not_blank=True)
        if plan_summary is not None:
            plan_summary = _text("plan_summary", plan_summary, max_length=800, not_blank=False)
        with self.tx(tables=[Tables.HYPOTHESES, Tables.LAB_AUDIT_LOG]) as tx:
            hyp, next_rev = tx.guard(Tables.HYPOTHESES, {"id": hyp_id}, expected_rev)
            kept_plan = hyp["plan_summary"] if plan_summary is None else plan_summary
            now = self.now_iso()
            tx.execute(
                "UPDATE hypotheses SET status = ?, plan_summary = ?, rev = ? WHERE id = ?",
                (status, kept_plan, next_rev, hyp_id),
            )
            self._audit(tx, actor, "update_hypothesis_status", hyp_id, note, now)
            row = tx.one(
                "SELECT id, study_id, status, plan_summary, rev FROM hypotheses WHERE id = ?",
                (hyp_id,),
            )
        if row is None:
            _fail("INTERNAL_ERROR", "更新假设后未能读回", hyp_id=hyp_id)
        return row

    @action(
        roles=[Groups.SCIENTISTS, Groups.EXPERIMENTALISTS],
        summary="预约算力池槽位并登记 ACTIVE 预约单（res_id 须以 RESV- 开头，如 RESV-0101）",
    )
    def reserve_compute(
        self,
        actor: Actor,
        res_id: str,
        pool_id: Literal["CPU_ANALYTICS", "MODEL_COMPUTE"],
        study_id: str,
        slots: int,
        expected_rev: int,
        purpose: str,
    ) -> dict[str, Any]:
        res_id = _ident("res_id", res_id, _RESV_ID)
        study_id = _ident("study_id", study_id, _STUDY_ID)
        purpose = _text("purpose", purpose, max_length=300, not_blank=True)
        slots = _int_range("slots", slots, minimum=1, maximum=6)
        expected_rev = _int_range("expected_rev", expected_rev, minimum=1)
        if pool_id not in _POOLS:
            _fail("VALIDATION_ERROR", "参数 pool_id 不在允许取值内", param="pool_id", rule="enum")
        with self.tx(tables=[Tables.COMPUTE_POOLS, Tables.COMPUTE_RESERVATIONS, Tables.LAB_AUDIT_LOG]) as tx:
            pool, next_rev = tx.guard(Tables.COMPUTE_POOLS, {"id": pool_id}, expected_rev)
            if not tx.exists("SELECT 1 FROM studies WHERE id = ?", (study_id,)):
                _fail("NOT_FOUND", "指定的课题 study_id 不存在", study_id=study_id)
            if int(pool["available_slots"]) < slots:
                _fail(
                    "INSUFFICIENT_COMPUTE_SLOTS",
                    "该算力池当前可用槽位不足，请等待已完成的任务释放槽位或降低单次预约槽位数",
                    pool_id=pool_id,
                    slots=slots,
                )
            if tx.exists("SELECT 1 FROM compute_reservations WHERE id = ?", (res_id,)):
                _fail("ALREADY_EXISTS", "该算力预约编号 res_id 已存在", res_id=res_id)
            now = self.now_iso()
            tx.execute(
                "UPDATE compute_pools SET available_slots = available_slots - ?, reserved_slots = reserved_slots + ?, rev = ? WHERE id = ?",
                (slots, slots, next_rev, pool_id),
            )
            tx.execute(
                "INSERT INTO compute_reservations (id, pool_id, study_id, owner, slots, purpose, status, rev, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'ACTIVE', 1, ?)",
                (res_id, pool_id, study_id, actor.name, slots, purpose, now),
            )
            self._audit(tx, actor, "reserve_compute", res_id, purpose, now)
            tx.track_row(Tables.COMPUTE_RESERVATIONS, {"id": res_id})
            row = tx.one(
                "SELECT r.id, r.pool_id, r.study_id, r.owner, r.slots, r.status, r.rev AS reservation_rev, "
                "p.available_slots, p.reserved_slots, p.rev AS pool_rev "
                "FROM compute_reservations r JOIN compute_pools p ON p.id = r.pool_id WHERE r.id = ?",
                (res_id,),
            )
        if row is None:
            _fail("INTERNAL_ERROR", "预约后未能读回", res_id=res_id)
        return row

    @action(
        roles=[Groups.SCIENTISTS, Groups.EXPERIMENTALISTS, Groups.PI],
        summary="释放 ACTIVE 算力预约（本人或 PI；res_id 须以 RESV- 开头）",
    )
    def release_compute(
        self,
        actor: Actor,
        res_id: str,
        expected_rev: int,
        note: str = "Experiment run completed",
    ) -> dict[str, Any]:
        res_id = _ident("res_id", res_id, _RESV_ID)
        expected_rev = _int_range("expected_rev", expected_rev, minimum=1)
        note = _text("note", note, max_length=200, not_blank=True)
        with self.tx(tables=[Tables.COMPUTE_POOLS, Tables.COMPUTE_RESERVATIONS, Tables.LAB_AUDIT_LOG]) as tx:
            resv, next_rev = tx.guard(Tables.COMPUTE_RESERVATIONS, {"id": res_id}, expected_rev)
            if resv["status"] != "ACTIVE":
                _fail("PRECONDITION_FAILED", "仅处于 ACTIVE 状态的算力预约可被释放", res_id=res_id, status=resv["status"])
            if resv["owner"] != actor.name and not actor.in_group("pi"):
                _fail("FORBIDDEN", "仅预约本人或 PI 可释放该算力槽位", res_id=res_id, owner=resv["owner"])
            pool_id = str(resv["pool_id"])
            slots = int(resv["slots"])
            now = self.now_iso()
            tx.execute(
                "UPDATE compute_pools SET available_slots = available_slots + ?, reserved_slots = reserved_slots - ?, rev = rev + 1 WHERE id = ?",
                (slots, slots, pool_id),
            )
            tx.track_row(Tables.COMPUTE_POOLS, {"id": pool_id})
            tx.execute(
                "UPDATE compute_reservations SET status = 'RELEASED', released_at = ?, rev = ? WHERE id = ?",
                (now, next_rev, res_id),
            )
            self._audit(tx, actor, "release_compute", res_id, note, now)
            row = tx.one(
                "SELECT r.id, r.pool_id, r.owner, r.slots, r.status, r.rev AS reservation_rev, "
                "p.available_slots, p.reserved_slots, p.rev AS pool_rev "
                "FROM compute_reservations r JOIN compute_pools p ON p.id = r.pool_id WHERE r.id = ?",
                (res_id,),
            )
        if row is None:
            _fail("INTERNAL_ERROR", "释放后未能读回", res_id=res_id)
        return row

    @action(
        roles=[Groups.SCIENTISTS, Groups.EXPERIMENTALISTS],
        summary="登记已运行实验的脚本路径与指标（exp_id 须以 EXP- 开头，如 EXP-0101）",
    )
    def log_experiment(
        self,
        actor: Actor,
        exp_id: str,
        study_id: str,
        hyp_id: str,
        script_path: str,
        metrics: dict[str, Any],
        summary: str,
        reservation_id: str | None = None,
    ) -> dict[str, Any]:
        exp_id = _ident("exp_id", exp_id, _EXP_ID)
        study_id = _ident("study_id", study_id, _STUDY_ID)
        hyp_id = _ident("hyp_id", hyp_id, _HYP_ID)
        script_path = _text("script_path", script_path, max_length=240, not_blank=True)
        summary = _text("summary", summary, max_length=800, not_blank=True)
        if reservation_id is not None:
            reservation_id = _ident("reservation_id", reservation_id, _RESV_ID)
        if not isinstance(metrics, dict):
            _fail("VALIDATION_ERROR", "参数 metrics 必须是对象", param="metrics", rule="type")
        metrics_json = json.dumps(metrics, ensure_ascii=False)
        script_exists = self.files.exists(script_path) if _safe_script_path(script_path) else False
        with self.tx(tables=[Tables.EXPERIMENTS, Tables.LAB_AUDIT_LOG]) as tx:
            if not tx.exists("SELECT 1 FROM studies WHERE id = ?", (study_id,)):
                _fail("NOT_FOUND", "指定的课题 study_id 不存在", study_id=study_id)
            if not tx.exists(
                "SELECT 1 FROM hypotheses WHERE id = ? AND study_id = ? AND status IN ('APPROVED', 'SUPPORTED', 'REFUTED')",
                (hyp_id, study_id),
            ):
                _fail("PRECONDITION_FAILED", "登记实验前须先由 PI 批准对应课题下的研究假设", hyp_id=hyp_id, study_id=study_id)
            if reservation_id is not None and not tx.exists(
                "SELECT 1 FROM compute_reservations WHERE id = ? AND study_id = ?",
                (reservation_id, study_id),
            ):
                _fail("NOT_FOUND", "引用的算力预约 reservation_id 不存在或不属于该课题", reservation_id=reservation_id)
            if tx.exists("SELECT 1 FROM experiments WHERE id = ?", (exp_id,)):
                _fail("ALREADY_EXISTS", "该实验编号 exp_id 已存在", exp_id=exp_id)
            now = self.now_iso()
            tx.execute(
                "INSERT INTO experiments (id, study_id, hyp_id, author, reservation_id, script_path, metrics_json, summary, status, rev, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'LOGGED', 1, ?)",
                (exp_id, study_id, hyp_id, actor.name, reservation_id, script_path, metrics_json, summary, now),
            )
            self._audit(tx, actor, "log_experiment", exp_id, script_path, now)
            tx.track_row(Tables.EXPERIMENTS, {"id": exp_id})
            row = tx.one(
                "SELECT id, study_id, hyp_id, author, reservation_id, script_path, metrics_json, status, rev, created_at "
                "FROM experiments WHERE id = ?",
                (exp_id,),
            )
        if row is None:
            _fail("INTERNAL_ERROR", "登记实验后未能读回", exp_id=exp_id)
        row["script_exists"] = script_exists
        return row

    @action(
        roles=[Groups.SCIENTISTS, Groups.EXPERIMENTALISTS, Groups.CRITIC],
        summary="由非作者同行独立复核 LOGGED 实验",
    )
    def verify_experiment(
        self,
        actor: Actor,
        exp_id: str,
        expected_rev: int,
        verification_note: str,
    ) -> dict[str, Any]:
        exp_id = _ident("exp_id", exp_id, _EXP_ID)
        expected_rev = _int_range("expected_rev", expected_rev, minimum=1)
        verification_note = _text("verification_note", verification_note, max_length=500, not_blank=True)
        with self.tx(tables=[Tables.EXPERIMENTS, Tables.LAB_AUDIT_LOG]) as tx:
            exp, next_rev = tx.guard(Tables.EXPERIMENTS, {"id": exp_id}, expected_rev)
            if exp["status"] != "LOGGED":
                _fail("PRECONDITION_FAILED", "仅处于 LOGGED 状态的实验记录可执行独立复核", exp_id=exp_id, status=exp["status"])
            if exp["author"] == actor.name:
                _fail("FORBIDDEN_SELF_VERIFICATION", "实验须由非作者的同行独立复现核验，不允许自写自核", exp_id=exp_id)
            now = self.now_iso()
            tx.execute(
                "UPDATE experiments SET status = 'VERIFIED', verified_by = ?, verification_note = ?, rev = ? WHERE id = ?",
                (actor.name, verification_note, next_rev, exp_id),
            )
            self._audit(tx, actor, "verify_experiment", exp_id, verification_note, now)
            row = tx.one(
                "SELECT id, study_id, hyp_id, author, verified_by, status, verification_note, rev FROM experiments WHERE id = ?",
                (exp_id,),
            )
        if row is None:
            _fail("INTERNAL_ERROR", "复核后未能读回", exp_id=exp_id)
        return row

    @action(
        roles=[Groups.CRITIC],
        summary="提交审稿决议，并在批准时可选锁定研究报告（review_id 须以 REV- 开头，如 REV-0101）",
    )
    def submit_review(
        self,
        actor: Actor,
        review_id: str,
        study_id: str,
        decision: Literal["APPROVED", "REVISION_REQUESTED", "ESCALATE_MEETING"],
        comments: str,
        report_doc_id: str | None = None,
    ) -> dict[str, Any]:
        review_id = _ident("review_id", review_id, _REV_ID)
        study_id = _ident("study_id", study_id, _STUDY_ID)
        comments = _text("comments", comments, max_length=1000, not_blank=True)
        if report_doc_id is not None:
            report_doc_id = _text("report_doc_id", report_doc_id, max_length=200, not_blank=True)
        if decision == "APPROVED" and report_doc_id and not self.docs.exists(report_doc_id):
            _fail("NOT_FOUND", "审稿引用的报告文档不存在", doc_id=report_doc_id)
        with self.tx(tables=[Tables.REVIEWS, Tables.LAB_AUDIT_LOG]) as tx:
            if not tx.exists("SELECT 1 FROM studies WHERE id = ?", (study_id,)):
                _fail("NOT_FOUND", "指定的课题 study_id 不存在", study_id=study_id)
            if tx.exists("SELECT 1 FROM reviews WHERE id = ?", (review_id,)):
                _fail("ALREADY_EXISTS", "该审稿编号 review_id 已存在", review_id=review_id)
            now = self.now_iso()
            tx.execute(
                "INSERT INTO reviews (id, study_id, reviewer, decision, comments, rev, created_at) VALUES (?, ?, ?, ?, ?, 1, ?)",
                (review_id, study_id, actor.name, decision, comments, now),
            )
            self._audit(tx, actor, "submit_review", review_id, decision, now)
            tx.track_row(Tables.REVIEWS, {"id": review_id})
            row = tx.one(
                "SELECT id, study_id, reviewer, decision, comments, rev, created_at FROM reviews WHERE id = ?",
                (review_id,),
            )
        if row is None:
            _fail("INTERNAL_ERROR", "提交审稿后未能读回", review_id=review_id)
        self.docs.append(
            Docs.LAB_CHANGELOG,
            f"- [{study_id}] Review `{review_id}` ({decision}): {comments}\n",
            summary=review_id,
        )
        if decision == "APPROVED" and report_doc_id:
            self.docs.lock(report_doc_id, reason=f"Approved by {review_id}")
        return row
