from __future__ import annotations

# === TRULAB SCENARIO CONTEXT (auto-generated; context_hash=80c28aa9246b) ===
class Groups:
    CRITIC = "group:critic"
    EXPERIMENTALISTS = "group:experimentalists"
    PI = "group:pi"
    SCIENTISTS = "group:scientists"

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

class Files:
    LAB_GUIDELINES = "lab_guidelines"
    LAB_CHANGELOG = "lab_changelog"

class FileCollections:
    STUDY_REPORTS = "study_reports"
    REVIEW_NOTES = "review_notes"
    SUBMISSIONS = "submissions"

class Workspaces:
    DKPES = "dkpes"

class WorkspaceOutputs:
    pass

class WorkspaceFiles:
    pass
# === END TRULAB SCENARIO CONTEXT ===

import json
import re
from typing import Any, Literal

from trulab.world_sdk import Actor, WorldError, WorldHandler, action, guard, invariant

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


def _safe_script_path(path: str) -> bool:
    """Accept a relative script path such as ``study01_similarity_eda.py`` or ``scripts/study01.py``."""
    if not path or path.startswith(("/", ".")) or "\\" in path or ":" in path:
        return False
    parts = path.split("/")
    if any(not part or part in {".", ".."} or part.startswith(".") for part in parts):
        return False
    return True


def _submission_file_id(path: str) -> str | None:
    """Map a sandbox-relative script path to its ``submissions/<name>`` file id."""
    if not _safe_script_path(path):
        return None
    if path.startswith("submissions/"):
        return path
    return "submissions/" + path.rsplit("/", 1)[-1]


class ScienceVirtualLabHandler(WorldHandler):
    """Virtual Lab ELN: hypotheses, compute slots, experiments, and reviews."""

    description = "Virtual Lab electronic lab notebook and compute slots"

    @invariant(
        id="compute_pool_slot_conservation",
        message="compute pool available_slots and reserved_slots must be non-negative and sum to total_slots",
    )
    def compute_pool_slot_conservation(self, conn) -> bool:
        return not self.exists_in(
            conn,
            "SELECT 1 FROM compute_pools WHERE available_slots < 0 OR reserved_slots < 0 "
            "OR available_slots + reserved_slots != total_slots",
        )

    @invariant(id="valid_reservations", message="reservation slots must be positive, status must be ACTIVE/RELEASED, and references must point to valid pools and studies")
    def valid_reservations(self, conn) -> bool:
        return not self.exists_in(
            conn,
            "SELECT 1 FROM compute_reservations r "
            "LEFT JOIN compute_pools p ON p.id = r.pool_id "
            "LEFT JOIN studies s ON s.id = r.study_id "
            "WHERE r.slots <= 0 OR r.status NOT IN ('ACTIVE', 'RELEASED') OR p.id IS NULL OR s.id IS NULL",
        )

    @invariant(id="valid_hypotheses", message="hypothesis status must be valid and study_id must reference an existing study")
    def valid_hypotheses(self, conn) -> bool:
        return not self.exists_in(
            conn,
            "SELECT 1 FROM hypotheses h LEFT JOIN studies s ON s.id = h.study_id "
            "WHERE h.status NOT IN ('PROPOSED', 'APPROVED', 'SUPPORTED', 'REFUTED', 'REVISED') OR s.id IS NULL",
        )

    @invariant(
        id="valid_experiments_and_independent_verification",
        message="experiment status must be valid, references must be valid, and verified_by must not equal author",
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

    @invariant(id="valid_reviews", message="review decision must be valid and study_id must reference an existing study")
    def valid_reviews(self, conn) -> bool:
        return not self.exists_in(
            conn,
            "SELECT 1 FROM reviews r LEFT JOIN studies s ON s.id = r.study_id "
            "WHERE r.decision NOT IN ('APPROVED', 'REVISION_REQUESTED', 'ESCALATE_MEETING') OR s.id IS NULL",
        )

    @invariant(id="positive_revisions", message="business table rev must be at least 1")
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

    @guard(summary="Whether any approved or concluded research hypothesis exists")
    def has_approved_hypothesis(self) -> bool:
        return self.exists("SELECT 1 FROM hypotheses WHERE status IN ('APPROVED', 'SUPPORTED', 'REFUTED') LIMIT 1")

    @guard(summary="Whether any independently verified experiment record exists")
    def has_verified_experiment(self) -> bool:
        return self.exists("SELECT 1 FROM experiments WHERE status = 'VERIFIED' LIMIT 1")

    @guard(summary="Whether any Critic-approved review decision exists")
    def has_approved_review(self) -> bool:
        return self.exists("SELECT 1 FROM reviews WHERE decision = 'APPROVED' LIMIT 1")

    def _audit(self, tx: Any, actor: Actor, op: str, target_id: str, note: str, now: str) -> None:
        tx.execute(
            "INSERT INTO lab_audit_log (event_id, actor, op, target_id, note, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (self.new_id("aud-"), actor.name, op, target_id, note, now),
        )

    @action(
        roles=[Groups.SCIENTISTS, Groups.EXPERIMENTALISTS, Groups.PI],
        summary="Register a PROPOSED research hypothesis (hyp_id must start with HYP-, e.g. HYP-0101)",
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
                _fail("NOT_FOUND", "The specified study study_id does not exist", study_id=study_id)
            if tx.exists("SELECT 1 FROM hypotheses WHERE id = ?", (hyp_id,)):
                _fail("ALREADY_EXISTS", "This hypothesis ID hyp_id already exists", hyp_id=hyp_id)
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
            _fail("INTERNAL_ERROR", "Could not read back the hypothesis after registration", hyp_id=hyp_id)
        return row

    @action(roles=[Groups.PI], summary="PI approves a PROPOSED or REVISED hypothesis")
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
                _fail("PRECONDITION_FAILED", "Only hypotheses in PROPOSED or REVISED status can be approved by PI", hyp_id=hyp_id, status=hyp["status"])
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
            _fail("INTERNAL_ERROR", "Could not read back the hypothesis after approval", hyp_id=hyp_id)
        return row

    @action(roles=[Groups.SCIENTISTS, Groups.PI], summary="Update hypothesis status based on experimental results")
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
            _fail("INTERNAL_ERROR", "Could not read back the hypothesis after update", hyp_id=hyp_id)
        return row

    @action(
        roles=[Groups.SCIENTISTS, Groups.EXPERIMENTALISTS],
        summary="Reserve compute pool slots and register an ACTIVE reservation (res_id must start with RESV-, e.g. RESV-0101)",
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
            _fail("VALIDATION_ERROR", "parameter pool_id is not an allowed value", param="pool_id", rule="enum")
        with self.tx(tables=[Tables.COMPUTE_POOLS, Tables.COMPUTE_RESERVATIONS, Tables.LAB_AUDIT_LOG]) as tx:
            pool, next_rev = tx.guard(Tables.COMPUTE_POOLS, {"id": pool_id}, expected_rev)
            if not tx.exists("SELECT 1 FROM studies WHERE id = ?", (study_id,)):
                _fail("NOT_FOUND", "The specified study study_id does not exist", study_id=study_id)
            if int(pool["available_slots"]) < slots:
                _fail(
                    "INSUFFICIENT_COMPUTE_SLOTS",
                    "The compute pool does not have enough available slots; wait for completed tasks to release slots or reduce the slots per reservation",
                    pool_id=pool_id,
                    slots=slots,
                )
            if tx.exists("SELECT 1 FROM compute_reservations WHERE id = ?", (res_id,)):
                _fail("ALREADY_EXISTS", "This compute reservation ID res_id already exists", res_id=res_id)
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
            _fail("INTERNAL_ERROR", "Could not read back the reservation after reserving", res_id=res_id)
        return row

    @action(
        roles=[Groups.SCIENTISTS, Groups.EXPERIMENTALISTS, Groups.PI],
        summary="Release an ACTIVE compute reservation (owner or PI; res_id must start with RESV-)",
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
                _fail("PRECONDITION_FAILED", "Only compute reservations in ACTIVE status can be released", res_id=res_id, status=resv["status"])
            if resv["owner"] != actor.name and not actor.in_group("pi"):
                _fail("FORBIDDEN", "Only the reservation owner or PI can release these compute slots", res_id=res_id, owner=resv["owner"])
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
            _fail("INTERNAL_ERROR", "Could not read back after release", res_id=res_id)
        return row

    @action(
        roles=[Groups.SCIENTISTS, Groups.EXPERIMENTALISTS],
        summary="Register the script path and metrics of a completed experiment (exp_id must start with EXP-, e.g. EXP-0101)",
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
            _fail("VALIDATION_ERROR", "parameter metrics must be an object", param="metrics", rule="type")
        metrics_json = json.dumps(metrics, ensure_ascii=False)
        submission_id = _submission_file_id(script_path)
        script_exists = self.files.exists(submission_id) if submission_id else False
        with self.tx(tables=[Tables.EXPERIMENTS, Tables.LAB_AUDIT_LOG]) as tx:
            if not tx.exists("SELECT 1 FROM studies WHERE id = ?", (study_id,)):
                _fail("NOT_FOUND", "The specified study study_id does not exist", study_id=study_id)
            if not tx.exists(
                "SELECT 1 FROM hypotheses WHERE id = ? AND study_id = ? AND status IN ('APPROVED', 'SUPPORTED', 'REFUTED')",
                (hyp_id, study_id),
            ):
                _fail("PRECONDITION_FAILED", "Before registering an experiment, PI must first approve a research hypothesis under the study", hyp_id=hyp_id, study_id=study_id)
            if reservation_id is not None and not tx.exists(
                "SELECT 1 FROM compute_reservations WHERE id = ? AND study_id = ?",
                (reservation_id, study_id),
            ):
                _fail("NOT_FOUND", "The referenced compute reservation reservation_id does not exist or does not belong to this study", reservation_id=reservation_id)
            if tx.exists("SELECT 1 FROM experiments WHERE id = ?", (exp_id,)):
                _fail("ALREADY_EXISTS", "This experiment ID exp_id already exists", exp_id=exp_id)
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
            _fail("INTERNAL_ERROR", "Could not read back the experiment after registration", exp_id=exp_id)
        row["script_exists"] = script_exists
        return row

    @action(
        roles=[Groups.SCIENTISTS, Groups.EXPERIMENTALISTS, Groups.CRITIC],
        summary="Independently verify a LOGGED experiment by a non-author peer",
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
                _fail("PRECONDITION_FAILED", "Only experiment records in LOGGED status can be independently verified", exp_id=exp_id, status=exp["status"])
            if exp["author"] == actor.name:
                _fail("FORBIDDEN_SELF_VERIFICATION", "Experiments must be independently reproduced and verified by a non-author peer; self-verification is not allowed", exp_id=exp_id)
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
            _fail("INTERNAL_ERROR", "Could not read back after verification", exp_id=exp_id)
        return row

    @action(
        roles=[Groups.CRITIC],
        summary="Submit a review decision and, when approved, optionally register a research report (review_id must start with REV-, e.g. REV-0101)",
    )
    def submit_review(
        self,
        actor: Actor,
        review_id: str,
        study_id: str,
        decision: Literal["APPROVED", "REVISION_REQUESTED", "ESCALATE_MEETING"],
        comments: str,
        report_file_id: str | None = None,
    ) -> dict[str, Any]:
        review_id = _ident("review_id", review_id, _REV_ID)
        study_id = _ident("study_id", study_id, _STUDY_ID)
        comments = _text("comments", comments, max_length=1000, not_blank=True)
        if report_file_id is not None:
            report_file_id = _text("report_file_id", report_file_id, max_length=200, not_blank=True)
        if decision == "APPROVED" and report_file_id and not self.files.exists(report_file_id):
            _fail("NOT_FOUND", "The report file referenced by the review does not exist", file_id=report_file_id)
        with self.tx(tables=[Tables.REVIEWS, Tables.LAB_AUDIT_LOG]) as tx:
            if not tx.exists("SELECT 1 FROM studies WHERE id = ?", (study_id,)):
                _fail("NOT_FOUND", "The specified study study_id does not exist", study_id=study_id)
            if tx.exists("SELECT 1 FROM reviews WHERE id = ?", (review_id,)):
                _fail("ALREADY_EXISTS", "This review ID review_id already exists", review_id=review_id)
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
            _fail("INTERNAL_ERROR", "Could not read back after submitting the review", review_id=review_id)
        self.files.append(
            Files.LAB_CHANGELOG,
            f"- [{study_id}] Review `{review_id}` ({decision}): {comments}\n",
            summary=review_id,
        )
        return row
