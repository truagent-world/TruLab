"""One-shot ordering of the agents' own first writes. No database locks here."""
from __future__ import annotations

import threading
import time


class WriteOrder:
    def __init__(self, journal, first, second, timeout):
        self.journal = journal
        self.order = (first, second)
        self.timeout = timeout
        self.cv = threading.Condition()
        self.pending = {}
        self.finished = 0
        self.skipped = False
        self.error = None

    def abort(self, reason):
        with self.cv:
            self.error = self.error or reason
            self.cv.notify_all()

    def end_turn(self, actor, reason):
        """A thread can yield to a colleague without proposing a write."""
        with self.cv:
            if actor in self.order and actor not in self.pending and not self.skipped and not self.error:
                self.skipped = True
                self.journal.emit("pair_skipped", actor=actor, reason=reason)
                self.cv.notify_all()

    def enter(self, actor, seq, candidate):
        """Return the controlled slot, or None for ordinary platform dispatch.

        Only the first candidate per actor can fill a slot. Further writes wait until
        BOTH calls have returned so parallel tool calls cannot overtake the pair.
        """
        with self.cv:
            start = time.monotonic()
            if not self.error and not self.skipped and self.finished < 2:
                if candidate and actor in self.order and actor not in self.pending:
                    self.pending[actor] = seq
                    self.journal.emit("gate_enter", actor=actor, request_seq=seq)
                    self.cv.notify_all()
                elif actor not in self.pending:
                    return None
            while True:
                if self.error:
                    raise RuntimeError(self.error)
                if self.skipped or self.finished == 2:
                    if self.pending.get(actor) == seq:
                        self.journal.emit("gate_bypass", request_seq=seq, waited=time.monotonic() - start)
                    return None
                if (len(self.pending) == 2 and actor == self.order[self.finished]
                        and self.pending[actor] == seq):
                    slot = self.finished + 1
                    self.journal.emit("gate_release", slot=slot, actor=actor, request_seq=seq,
                                      waited=time.monotonic() - start, requests=dict(self.pending))
                    return slot
                remaining = self.timeout - (time.monotonic() - start)
                if remaining <= 0:
                    self.abort("等待双方正式提交或前一请求返回超时")
                    self.journal.emit("gate_timeout", actor=actor, request_seq=seq,
                                      waited=time.monotonic() - start)
                    raise RuntimeError(self.error)
                self.cv.wait(remaining)

    def returned(self, slot):
        with self.cv:
            if slot != self.finished + 1:
                raise RuntimeError("写入顺序与同步记录不一致")
            self.finished = slot
            self.cv.notify_all()
