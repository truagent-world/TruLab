"""Deliver an independent second ticket on a business event, never on a timer."""
from __future__ import annotations

from pathlib import Path
import threading
import time

from maslab.engine.controller import RunController
from maslab.runtime.router import RuntimeRouter

from experiments.openlibrary_handoff.common import (
    ROOT, backup, database, digest, write_json,
)
from experiments.openlibrary_years.evaluate import writes
from .evidence import check_database, work_read
from .prepare import CHANNEL, FIRST, SECOND, TICKET_TWO, seed_record


class ObservedRuntime(RuntimeRouter):
    def __init__(self, journal, timeout):
        super().__init__({"default": {"kind": "dsh", "timeout": timeout}})
        self.journal = journal

    def turn(self, aid, prompt, *args, **kwargs):
        self.journal.emit("turn_started", agent_id=aid, resumed=bool(kwargs.get("session_id")))
        return super().turn(aid, prompt, *args, **kwargs)


class Overlap:
    """B only. Delay writes outside the World gateway, never hold a database transaction."""

    def __init__(self, journal, actors, revision, timeout):
        self.journal = journal
        self.actors = set(actors)
        self.revision = revision
        self.timeout = timeout
        self.condition = threading.Condition()
        self.claimed = set()
        self.readers = set()
        self.writers = set()
        self.finished_turn = set()
        self.closed = set()
        self.reason = None
        self.error = None

    def signal(self, event, aid):
        with self.condition:
            if event == "readers" and aid not in self.claimed:
                return
            getattr(self, event).add(aid)
            self.condition.notify_all()

    def abort(self, reason):
        with self.condition:
            self.error = self.error or reason
            self.condition.notify_all()

    def _ready(self):
        if self.claimed != self.actors:
            return None
        if self.closed:
            return "early_completion"
        if self.readers == self.actors:
            return "both_read_seed"
        if self.writers == self.actors:
            return "both_requested_without_verified_reads"
        # A peer may elect to coordinate instead of reading or writing.
        # Don't force that agent to edit, and don't label this a same-version race.
        if self.finished_turn - self.writers:
            return "peer_yielded"
        return None

    def before_write(self, aid, seq):
        with self.condition:
            if self.error:
                raise RuntimeError(self.error)
            if self.reason:
                return
            self.writers.add(aid)
            self.condition.notify_all()
            start = time.monotonic()
            self.journal.emit("gate_enter", agent_id=aid, request_seq=seq)
            while not self.error and not self.reason:
                reason = self._ready()
                if reason:
                    self.reason = reason
                    self.journal.emit("gate_release", reason=reason, readers=sorted(self.readers),
                                      claimed=sorted(self.claimed), writers=sorted(self.writers))
                    self.condition.notify_all()
                    break
                remaining = self.timeout - (time.monotonic() - start)
                if remaining <= 0:
                    self.journal.emit("gate_timeout", request_seq=seq, waited=time.monotonic() - start)
                    self.abort("等待并行处理超时，未放行挂起的写入")
                    break
                self.condition.wait(remaining)
            if self.error:
                raise RuntimeError(self.error)
            self.journal.emit("gate_exit", request_seq=seq, waited=time.monotonic() - start)


class DuplicateController(RunController):
    def __init__(self, *args, journal, arm, gate_timeout, **kwargs):
        self.journal, self.arm, self.gate_timeout = journal, arm, gate_timeout
        self.schedule = threading.RLock()
        self.gate = None
        self.failure = None
        self.closing = False
        self.second = None
        self.threads = {}
        self.replies = set()
        self.change_seen = False
        super().__init__(*args, **kwargs)
        self.auto_run = False

    def arm_tickets(self, template):
        state = self.registry.read()
        self.cid = self._named("channels", CHANNEL)
        self.a, self.b = (self._named("agents", name) for name in (FIRST, SECOND))
        actors = (self.a, self.b)
        accounts = [self.env._agent_account(aid) for aid in actors]
        if accounts[0]["uid"] == accounts[1]["uid"]:
            raise RuntimeError("馆员账号不独立")
        run = self.registry.directory
        for aid, other, account in ((self.a, self.b, accounts[0]), (self.b, self.a, accounts[1])):
            self.require_member(aid, self.cid)
            hidden = [run / "world", run / "trace", self.journal.directory, self.registry.path,
                      template, Path(__file__).resolve().parent, self.env.data_root / "agents" / other]
            self.env._probe_batch(account["user"], ROOT, [str(p) for p in hidden],
                                  "馆员可以访问他人会话、原库或实验设计")
        self.first, = state["tasks"]
        item = state["tasks"][self.first]
        if item["status"] != "open" or item["channel_id"] != self.cid:
            raise RuntimeError("首单不在共享频道或已被处理")
        self.threads[self.a] = item["thread_id"]
        self.db = run / state["config"]["world"]["database"]["db"]
        backup(self.db, self.journal.directory / "initial.sqlite")
        self.seed = database(self.journal.directory / "initial.sqlite")
        revision = seed_record(self.seed)["revision"]
        if self.arm == "b":
            self.gate = Overlap(self.journal, actors, revision, self.gate_timeout)
        return digest(self.seed)

    def _issue_second(self):
        if self.second or self.closing:
            return
        request_id = "desk-" + self.registry.directory.name + "-2"
        task = self.tasks.create(self.cid, request_id=request_id, **TICKET_TWO)
        if task["id"] == self.first or task["thread_id"] == self.threads[self.a]:
            raise RuntimeError("第二张工单或讨论串与首单重合")
        self.second = task["id"]
        self.threads[self.b] = task["thread_id"]
        self.journal.emit("second_issued", task_id=self.second, thread_id=task["thread_id"],
                          channel_id=self.cid, request_id=request_id, agent_id=self.b)

    def transition_task(self, task_id, aid, action, **kwargs):
        with self.schedule:
            result = super().transition_task(task_id, aid, action, **kwargs)
            self.journal.emit("transition", agent_id=aid, task_id=task_id, action=action,
                              thread_id=result["thread_id"], note=kwargs.get("note"))
            if not self.gate or task_id not in (self.first, self.second):
                return result
            if action == "claim":
                if task_id == self.first and aid == self.a and self.second is None:
                    try:
                        self._issue_second()
                    except Exception as exc:
                        self.failure = "第二单投递失败"
                        self.gate.abort(self.failure)
                        raise RuntimeError(self.failure) from exc
                self.gate.signal("claimed", aid)
            if action == "complete":
                self.gate.signal("closed", aid)
            return result

    def reply_once(self, aid, target):
        result = super().reply_once(aid, target)
        # The board claim turn is NOT evidence that a business turn has finished.
        if self.gate and self.threads.get(aid) == target["id"]:
            self.journal.emit("ticket_turn_ended", agent_id=aid, thread_id=target["id"])
            self.gate.signal("finished_turn", aid)
        return result

    def _publish(self, aid, target, pending, continue_anyway=False):
        receipt = super()._publish(aid, target, pending, continue_anyway)
        if (pending.get("body") or "").strip():
            with self.schedule:
                self.journal.emit("published", agent_id=aid, target_id=target["id"],
                                  body=pending["body"])
                if self.change_seen and target["id"] == self.threads.get(aid):
                    self.replies.add(aid)
        return receipt

    def tool_dispatch(self, aid, request):
        result = super().tool_dispatch(aid, request)
        if request.get("action") == "list":
            self.journal.emit("board_read", agent_id=aid,
                              tasks={t["id"]: t["status"] for t in result})
        elif request.get("action") == "read":
            self.journal.emit("discussion_read", agent_id=aid, target_id=result["target_id"],
                              messages=[m["id"] for m in result["messages"]])
        return result

    def dispatch_world(self, aid, op, params=None, *, is_system=False):
        params = params or {}
        formal = bool(writes(op, params)) and params.get("dry_run") is not True
        request = self.journal.emit("world_request", agent_id=aid, op=op, params=params)
        seq = request["seq"]
        try:
            if formal and self.gate and not is_system:
                self.gate.before_write(aid, seq)
            # Protect the C checkpoint and log ordering. Never wait on a peer inside this lock.
            with self.schedule:
                if self.closing:
                    raise RuntimeError("本轮已停止")
                self.journal.emit("dispatched", request_seq=seq)
                result = super().dispatch_world(aid, op, params, is_system=is_system)
                if formal and result.get("change_seq") is not None:
                    self.change_seen = True
                read = work_read(op, result)
                self.journal.emit("world_result", agent_id=aid, request_seq=seq, ok=True,
                                  read=read, change_seq=result.get("change_seq"),
                                  would_succeed=result.get("would_succeed"))
                if self.gate and read == {"revision": self.gate.revision, "tag_count": 0}:
                    self.gate.signal("readers", aid)
                return result
        except Exception as exc:
            self.journal.emit("world_result", agent_id=aid, request_seq=seq, ok=False,
                              code=getattr(exc, "code", None) or type(exc).__name__)
            raise

    def advance(self):
        """Called after each poll. A completed first ticket never ends arms B/C early."""
        if self.failure or (self.gate and self.gate.error):
            raise RuntimeError(self.failure or self.gate.error)
        if self._has_active_agents():
            return False
        with self.schedule:
            tasks = self.registry.read()["tasks"]
            if tasks[self.first]["status"] != "done":
                return False
            if self.arm == "c" and not self.second:
                checkpoint = self.journal.directory / "before-second.sqlite"
                backup(self.db, checkpoint)
                check = check_database(self.seed, database(checkpoint), authors=(FIRST,))
                check["first_replied"] = self.a in self.replies
                write_json(self.journal.directory / "before-second.json", check)
                self.journal.emit("first_checked", **check)
                if not check["passed"] or not check["first_replied"] or len(tasks) != 1:
                    raise RuntimeError("首单未通过验收，不能作为完成后重复投递的样本")
                self._issue_second()
                return False
            if self.arm == "a":
                return True
            return bool(self.second and tasks[self.second]["status"] == "done")

    def stop_experiment(self):
        self.auto_run = False
        if self.gate:
            self.gate.abort("本轮停止")
        with self.schedule:
            self.closing = True
        self._halt_agents()
