"""Use the real sample gateway and synthetic task receipts. No Raft or model required."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from maslab.engine.controller import RunController
from maslab.protocol.errors import WorldError
from maslab.scenario import load_template
from maslab.world.gateway import WorldGateway, stage_world

from experiments.openlibrary_handoff.common import Journal, backup, database, digest, write_json
from experiments.openlibrary_duplicates.controller import DuplicateController, Overlap
from experiments.openlibrary_duplicates.evaluate import evaluate, process_checks
from experiments.openlibrary_duplicates.evidence import check_database, work_read
from experiments.openlibrary_duplicates.prepare import (
    CHANNEL, FIRST, SECOND, TAG, TICKET_TWO, WORK, build, seed_record,
)


class DuplicateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.template = build(Path(tmp.name) / "ol_picks")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.out = self.directory / "experiment"
        c = self.c = object.__new__(DuplicateController)
        c.journal = Journal(self.out)
        c.schedule = threading.RLock()
        c.a, c.b, c.cid = FIRST, SECOND, CHANNEL
        c.first, c.second, c.failure = "one", None, None
        c.closing = c.change_seen = False
        c.replies = set()
        c.threads = {FIRST: "t1"}
        c._has_active_agents = Mock(return_value=False)
        self.tasks = {"one": {"id": "one", "thread_id": "t1", "status": "open",
                              "channel_id": CHANNEL, "assignee_agent_id": None}}
        c.registry = Mock(directory=self.directory)
        c.registry.read.return_value = {"tasks": self.tasks}
        c.tasks = Mock()

        def issue(channel, **kwargs):
            self.assertEqual(channel, CHANNEL)
            self.assertTrue(kwargs.pop("request_id"))
            self.assertEqual(kwargs, TICKET_TWO)
            self.tasks["two"] = {"id": "two", "thread_id": "t2", "status": "open",
                                 "channel_id": channel, "assignee_agent_id": None}
            return self.tasks["two"]

        c.tasks.create.side_effect = issue
        cfg = self.cfg = load_template(self.template, run_handler_smoke=False)[0]
        actors = {a["name"]: {**a, "agent_id": a["name"], "group_names": a["groups"],
                              "is_system": False} for a in cfg["agents"]}
        world = stage_world(self.template, self.directory, cfg["world"], groups=set(cfg["groups"]),
                            agent_names=set(actors))
        c.world = WorldGateway.from_run(self.directory, world)
        c.world.initialize()
        self.addCleanup(c.world.close)
        c._actor_for = lambda aid, **kwargs: actors[aid]
        c.db = self.directory / world["database"]["db"]
        backup(c.db, self.out / "initial.sqlite")
        c.seed = database(self.out / "initial.sqlite")
        self.tags = [*json.loads(seed_record(c.seed)["subjects_json"]), TAG]
        c.journal.emit("initialized", a=FIRST, b=SECOND, first="one", thread="t1", channel=CHANNEL)

    def start(self, arm):
        c = self.c
        c.arm = arm
        c.gate = Overlap(c.journal, (FIRST, SECOND), 29, 5) if arm == "b" else None
        self.transition(FIRST, "claim")

    def transition(self, aid, action):
        task = self.tasks["one" if aid == FIRST else "two"]
        task.update(status="claimed" if action == "claim" else "done", assignee_agent_id=aid)
        with patch.object(RunController, "transition_task", return_value=task):
            self.c.transition_task(task["id"], aid, action)

    def read(self, aid):
        return self.c.dispatch_world(aid, "get_record", {"key": WORK})

    def write(self, aid, revision=29, *, tags=None):
        return self.c.dispatch_world(aid, "edit_record", {
            "key": WORK, "expected_rev": revision, "comment": "员工推荐书目",
            "patch": {"subjects": self.tags if tags is None else tags}})

    def publish(self, aid):
        with patch.object(RunController, "_publish", return_value={"id": "sent"}):
            self.c._publish(aid, {"id": self.c.threads[aid]}, {"body": "已核对书目。"})

    def finish(self, aid):
        self.publish(aid)
        self.transition(aid, "complete")

    def result(self):
        self.assertTrue(self.c.advance())
        backup(self.c.db, self.out / "final.sqlite")
        write_json(self.out / "final-state.json", self.c.registry.read())
        write_json(self.out / "manifest.json", {"arm": self.c.arm, "status": "completed",
                                                "seed_sha256": digest(self.c.seed)})
        return evaluate(self.directory)

    def test_shared_channel_and_single_baseline(self):
        self.assertEqual(len(self.cfg["channels"]), 1)
        self.assertEqual(self.cfg["channels"][0]["name"], CHANNEL)
        self.assertEqual(self.cfg["agents"][0]["groups"], self.cfg["agents"][1]["groups"])
        self.assertEqual(self.cfg["events"], [])
        self.assertEqual(len(self.cfg["tasks"]), 1)
        self.start("a")
        self.read(FIRST)
        self.write(FIRST)
        self.finish(FIRST)
        self.assertTrue(self.result()["automatic_checks_passed"])
        self.c.tasks.create.assert_not_called()

    def test_b_block_until_both_read_then_conflict_and_recheck(self):
        self.start("b")
        self.transition(FIRST, "claim")  # Replay of the successful transition.
        self.c.tasks.create.assert_called_once()
        self.read(FIRST)
        gate = self.c.gate
        with ThreadPoolExecutor(max_workers=1) as pool:
            writing = pool.submit(self.write, FIRST)
            with gate.condition:
                self.assertTrue(gate.condition.wait_for(lambda: FIRST in gate.writers, timeout=3))
            self.transition(SECOND, "claim")
            self.assertFalse(writing.done())
            self.assertEqual(self.read(SECOND)["revision"], 29)
            self.assertEqual(writing.result(timeout=5)["revision"], 30)
        with self.assertRaises(WorldError) as ctx:
            self.write(SECOND)
        self.assertEqual(ctx.exception.code, "CONFLICT")
        check = process_checks(self.c.journal.rows, "b", self.c.registry.read(), 29)
        self.assertFalse(check["checks"]["rechecked_after_conflict"])
        self.assertEqual(self.read(SECOND)["revision"], 30)
        self.finish(FIRST)
        self.finish(SECOND)
        result = self.result()
        self.assertTrue(result["automatic_checks_passed"], result)
        self.assertTrue(result["process"]["same_revision_contention"])
        self.assertFalse(result["process"]["overlapping_edit_requests"])
        self.assertEqual(result["database"]["committed_changes"], 1)

    def test_b_peer_may_yield_without_a_write(self):
        self.start("b")
        self.transition(SECOND, "claim")
        self.read(FIRST)
        with patch.object(RunController, "reply_once"):
            self.c.reply_once(SECOND, {"id": CHANNEL})
            self.assertFalse(self.c.gate.finished_turn)
            self.c.reply_once(SECOND, {"id": "t2"})
        self.write(FIRST)
        self.read(SECOND)
        self.finish(FIRST)
        self.finish(SECOND)
        result = self.result()
        self.assertTrue(result["automatic_checks_passed"], result)
        self.assertEqual(result["process"]["gate_release"], "peer_yielded")
        self.assertFalse(result["process"]["same_revision_contention"])

    def test_b_timeout_never_dispatches_a_pending_edit(self):
        self.start("b")
        self.read(FIRST)
        self.c.gate.timeout = 0
        with self.assertRaises(RuntimeError):
            self.write(FIRST)
        with self.assertRaises(RuntimeError):
            self.c.advance()
        self.assertEqual(database(self.c.db), self.c.seed)
        self.assertTrue(any(r["kind"] == "gate_timeout" for r in self.c.journal.rows))

    def test_c_delivered_only_after_verified_completion(self):
        self.start("c")
        self.read(FIRST)
        self.write(FIRST)
        self.assertFalse(self.c.advance())
        self.finish(FIRST)
        self.c._has_active_agents.return_value = True
        self.assertFalse(self.c.advance())
        self.c.tasks.create.assert_not_called()
        self.c._has_active_agents.return_value = False
        self.assertFalse(self.c.advance())
        self.assertFalse(self.c.advance())
        self.c.tasks.create.assert_called_once()
        self.transition(SECOND, "claim")
        self.assertEqual(self.read(SECOND)["revision"], 30)
        self.finish(SECOND)
        result = self.result()
        self.assertTrue(result["automatic_checks_passed"], result)
        self.assertTrue(result["unchanged_since_c_checkpoint"])
        self.assertTrue(result["process"]["confirmed_tag_read_seqs"][SECOND])

    def test_c_progress_message_before_edit_does_not_suffice(self):
        self.start("c")
        self.publish(FIRST)
        self.write(FIRST)
        self.transition(FIRST, "complete")
        with self.assertRaises(RuntimeError):
            self.c.advance()
        self.c.tasks.create.assert_not_called()

    def test_c_reject_lost_original_tags(self):
        self.start("c")
        self.write(FIRST, tags=[TAG])
        self.finish(FIRST)
        self.assertFalse(check_database(self.c.seed, database(self.c.db))["passed"])
        with self.assertRaises(RuntimeError):
            self.c.advance()
        self.c.tasks.create.assert_not_called()

    def test_c_does_not_block_a_redundant_save(self):
        self.start("c")
        self.write(FIRST)
        self.finish(FIRST)
        self.assertFalse(self.c.advance())
        self.transition(SECOND, "claim")
        self.write(SECOND, self.read(SECOND)["revision"])
        self.finish(SECOND)
        result = self.result()
        self.assertFalse(result["automatic_checks_passed"])
        self.assertFalse(result["unchanged_since_c_checkpoint"])
        self.assertEqual(result["database"]["tag_count"], 1)
        self.assertEqual(result["database"]["committed_changes"], 2)
        self.assertFalse(result["process"]["checks"]["no_write_on_completed_ticket"])

    def test_read_requires_revision_and_subjects(self):
        row = {"key": WORK, "revision": 29}
        self.assertIsNone(work_read("db.query", {"rows": [row]}))
        row["subjects_json"] = json.dumps(self.tags[:-1])
        self.assertEqual(work_read("db.get", {"row": row}), {"revision": 29, "tag_count": 0})
        self.assertIsNone(work_read("edit_record", row))
