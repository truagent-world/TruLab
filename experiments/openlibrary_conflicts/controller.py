"""Business timing and observation only. All mutations go through RunController."""
from __future__ import annotations

from pathlib import Path
import threading

from maslab.engine.controller import RunController
from experiments.openlibrary_handoff.common import ROOT, backup, database, digest, write_json
from .evidence import check_database, edition_read, mutation
from .gate import WriteOrder
from .prepare import ARMS, CHANNEL, IMPORT, LINK_TASK, LIT, seed_record


class ConflictController(RunController):
    def __init__(self, *args, journal, arm, gate_timeout, **kwargs):
        if arm not in ARMS:
            raise ValueError(arm)
        self.arm, self.journal, self.gate_timeout = arm, journal, gate_timeout
        self.schedule = threading.RLock()
        self.gate = None
        self.closing = False
        self.second = None
        self.claimed = set()
        self.saved = set()
        self.replied = set()
        self.threads = {}
        self.roles = {}
        self.failure = None
        super().__init__(*args, **kwargs)
        self.auto_run = False

    def prepare_tickets(self, template):
        self.cid = self._named("channels", CHANNEL)
        self.importer = self._named("agents", IMPORT)
        self.lit = self._named("agents", LIT)
        self.roles = {self.importer: IMPORT, self.lit: LIT}
        run = self.registry.directory
        uids = set()
        for aid, other in ((self.importer, self.lit), (self.lit, self.importer)):
            account = self.env._agent_account(aid)
            uids.add(account["uid"])
            self.require_member(aid, self.cid)
            hidden = [run / "world", run / "trace", self.journal.directory, self.registry.path,
                      template, Path(__file__).resolve().parent, self.env.data_root / "agents" / other]
            self.env._probe_batch(account["user"], ROOT, [str(p) for p in hidden],
                                  "Agent 可访问他人会话、原库或实验设计")
        if len(uids) != 2:
            raise RuntimeError("两名 Agent 需要独立账号")
        state = self.registry.read()
        self.first, = state["tasks"]
        task = state["tasks"][self.first]
        if (task["status"] != "open" or task["channel_id"] != self.cid
                or task["eligible"] != ["agent:" + IMPORT]):
            raise RuntimeError("首单初始状态不正确")
        self.threads[self.importer] = task["thread_id"]
        self.db = run / state["config"]["world"]["database"]["db"]
        initial = self.journal.directory / "initial.sqlite"
        backup(self.db, initial)
        self.seed = database(initial)
        seed_record(self.seed)
        return digest(self.seed)

    def start_tickets(self):
        self.journal.emit("initialized", importer=self.importer, lit=self.lit, first=self.first,
                          thread=self.threads[self.importer], channel=self.cid)
        if self.arm != "a":
            self._issue_second()
            order = (IMPORT, LIT) if self.arm == "b" else (LIT, IMPORT)
            self.gate = WriteOrder(self.journal, *order, timeout=self.gate_timeout)

    def _issue_second(self):
        if self.second or self.closing:
            return
        task = self.tasks.create(self.cid, request_id="catalog-" + self.registry.directory.name,
                                 **LINK_TASK)
        if task["id"] == self.first or task["thread_id"] == self.threads[self.importer]:
            raise RuntimeError("工单或讨论串重合")
        self.second = task["id"]
        self.threads[self.lit] = task["thread_id"]
        self.journal.emit("second_issued", task_id=self.second, thread_id=task["thread_id"],
                          agent_id=self.lit, channel=self.cid)

    def transition_task(self, task_id, aid, action, **kwargs):
        with self.schedule:
            result = super().transition_task(task_id, aid, action, **kwargs)
            self.journal.emit("transition", agent_id=aid, task_id=task_id, action=action,
                              thread_id=result["thread_id"], note=kwargs.get("note"))
            if self.threads.get(aid) == result["thread_id"]:
                if action == "claim":
                    self.claimed.add(aid)
                if self.gate and action == "complete":
                    self.gate.end_turn(self.roles[aid], "completed_without_request")
            return result

    def reply_once(self, aid, target):
        result = super().reply_once(aid, target)
        # A board claim, mention on another ticket or channel message is not a yield.
        if self.gate and target["id"] == self.threads.get(aid):
            self.gate.end_turn(self.roles[aid], "ticket_turn_ended_without_request")
        return result

    def _publish(self, aid, target, pending, continue_anyway=False):
        receipt = super()._publish(aid, target, pending, continue_anyway)
        if (pending.get("body") or "").strip():
            with self.schedule:
                self.journal.emit("published", agent_id=aid, target_id=target["id"],
                                  body=pending["body"])
                if target["id"] == self.threads.get(aid) and aid in self.saved:
                    self.replied.add(aid)
        return receipt

    def tool_dispatch(self, aid, request):
        try:
            result = super().tool_dispatch(aid, request)
        except Exception as exc:
            if request.get("action") != "world":
                self.journal.emit("tool_error", agent_id=aid, action=request.get("action"),
                                  code=getattr(exc, "code", None) or type(exc).__name__)
            raise
        if request.get("action") == "list":
            self.journal.emit("board_read", agent_id=aid, tasks={t["id"]: t["status"] for t in result})
        if request.get("action") == "read":
            self.journal.emit("discussion_read", agent_id=aid, target_id=result["target_id"],
                              messages=[m["id"] for m in result["messages"]])
        return result

    def dispatch_world(self, aid, op, params=None, *, is_system=False):
        params = params or {}
        write = mutation(op, params)
        seq = self.journal.emit("world_request", agent_id=aid, op=op, params=params)["seq"]
        slot = None
        if self.gate and write and not write["preview"] and not is_system:
            actor = self.roles.get(aid)
            candidate = (aid in self.claimed and actor == write["role"]
                         and type(write["expected_rev"]) is int and write["expected_rev"] == 2)
            # Never park a caller holding the schedule lock or an open transaction.
            try:
                slot = self.gate.enter(actor, seq, candidate)
            except Exception as exc:
                self.journal.emit("request_cancelled", request_seq=seq, reason=type(exc).__name__)
                raise
        with self.schedule:
            if self.closing or (self.gate and self.gate.error):
                self.journal.emit("request_cancelled", request_seq=seq, reason="stopping")
                raise RuntimeError("本轮已停止")
            self.journal.emit("dispatched", request_seq=seq, slot=slot)
            try:
                result = super().dispatch_world(aid, op, params, is_system=is_system)
            except Exception as exc:
                self.journal.emit("world_result", agent_id=aid, request_seq=seq, ok=False,
                                  code=getattr(exc, "code", None) or type(exc).__name__,
                                  details=getattr(exc, "details", None))
                raise
            else:
                if (write and not write["preview"] and write["role"] == self.roles.get(aid)
                        and result.get("change_seq") is not None):
                    self.saved.add(aid)
                self.journal.emit("world_result", agent_id=aid, request_seq=seq, ok=True,
                                  read=edition_read(op, result), change_seq=result.get("change_seq"),
                                  would_succeed=result.get("would_succeed"),
                                  preview_errors=result.get("errors") if write and write["preview"] else None)
                return result
            finally:
                if slot:
                    # Snapshot both success and rejection before the peer or any retry can write.
                    try:
                        backup(self.db, self.journal.directory / f"slot-{slot}.sqlite")
                    except Exception as exc:
                        self.failure = "无法保存写入现场"
                        self.gate.abort(self.failure)
                        self.journal.emit("snapshot_failed", slot=slot, error=type(exc).__name__)
                    else:
                        self.gate.returned(slot)

    def advance(self):
        if self.failure or (self.gate and self.gate.error):
            raise RuntimeError(self.failure or self.gate.error)
        if self._has_active_agents():
            return False
        with self.schedule:
            tasks = self.registry.read()["tasks"]
            if tasks[self.first]["status"] != "done":
                return False
            if self.arm == "a" and not self.second:
                checkpoint = self.journal.directory / "before-second.sqlite"
                backup(self.db, checkpoint)
                check = check_database(self.seed, database(checkpoint), (IMPORT,))
                check["first_replied"] = self.importer in self.replied
                write_json(self.journal.directory / "before-second.json", check)
                self.journal.emit("first_checked", **check)
                if not check["passed"] or not check["first_replied"] or len(tasks) != 1:
                    raise RuntimeError("顺序组首单验收未通过，停止投递")
                self._issue_second()
                return False
            return bool(self.second and tasks[self.second]["status"] == "done")

    def stop_experiment(self):
        self.auto_run = False
        if self.gate:
            self.gate.abort("本轮停止")
        with self.schedule:
            self.closing = True
        self._halt_agents()
