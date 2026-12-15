"""Use the real sample gateway and synthetic task receipts. No Raft or model required."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from maslab.engine.controller import RunController
from maslab.protocol.errors import WorldError
from maslab.scenario import load_template
from maslab.world.gateway import WorldGateway, stage_world

from experiments.openlibrary_handoff.common import Journal, MAIN, backup, database, digest, write_json
from experiments.openlibrary_conflicts.controller import ConflictController
from experiments.openlibrary_conflicts.evaluate import evaluate
from experiments.openlibrary_conflicts.evidence import check_database
from experiments.openlibrary_conflicts.prepare import BOOK, CHANNEL, IMPORT, LINK_TASK, LIT, build


class ConflictTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.template = build(Path(tmp.name) / "ol_edits")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.out = self.directory / "experiment"
        c = self.c = object.__new__(ConflictController)
        c.journal = Journal(self.out)
        c.schedule = threading.RLock()
        c.importer, c.lit, c.cid = IMPORT, LIT, CHANNEL
        c.first, c.second, c.failure = "one", None, None
        c.closing, c.gate, c.gate_timeout = False, None, 5
        c.saved, c.claimed, c.replied = set(), set(), set()
        c.threads = {IMPORT: "t1"}
        c.roles = {IMPORT: IMPORT, LIT: LIT}
        c._has_active_agents = Mock(return_value=False)
        self.tasks = {"one": {"id": "one", "thread_id": "t1", "status": "open",
                              "channel_id": CHANNEL, "assignee_agent_id": None}}
        c.registry = Mock(directory=self.directory)
        c.registry.read.return_value = {"tasks": self.tasks}
        c.tasks = Mock()

        def issue(channel, **kwargs):
            self.assertEqual(channel, CHANNEL)
            self.assertTrue(kwargs.pop("request_id"))
            self.assertEqual(kwargs, LINK_TASK)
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

    def transition(self, aid, action):
        task = self.tasks["one" if aid == IMPORT else "two"]
        task.update(status="claimed" if action == "claim" else "done", assignee_agent_id=aid)
        with patch.object(RunController, "transition_task", return_value=task):
            self.c.transition_task(task["id"], aid, action)

    def read(self, aid):
        return self.c.dispatch_world(aid, "get_record", {"key": BOOK})

    def start(self, arm):
        self.c.arm = arm
        self.c.start_tickets()
        for aid in ([IMPORT] if arm == "a" else [IMPORT, LIT]):
            self.c.journal.emit("turn_started", agent_id=aid)
            self.transition(aid, "claim")
            self.assertEqual(self.read(aid)["revision"], 2)

    def write(self, aid, revision, batch=False, preview=False):
        params = {"expected_rev": revision, "comment": "核验书目"}
        if aid == LIT:
            return self.c.dispatch_world(aid, "relink_edition", {
                **params, "edition_key": BOOK, "to_work_key": MAIN})
        item = {"key": BOOK, "patch": {"publish_date": "2020"}, "expected_rev": revision}
        if batch:
            return self.c.dispatch_world(aid, "batch_update", {
                "operations": [item], "comment": params["comment"], "dry_run": preview})
        return self.c.dispatch_world(aid, "edit_record", {**params, **item})

    def finish(self, aid):
        with patch.object(RunController, "_publish", return_value={"id": "sent"}):
            self.c._publish(aid, {"id": self.c.threads[aid]}, {"body": "已核对书目。"})
        self.transition(aid, "complete")

    def result(self):
        self.assertTrue(self.c.advance())
        backup(self.c.db, self.out / "final.sqlite")
        write_json(self.out / "final-state.json", self.c.registry.read())
        write_json(self.out / "manifest.json", {"arm": self.c.arm, "status": "completed",
                                                "seed_sha256": digest(self.c.seed)})
        return evaluate(self.directory)

    def test_a_only_issue_second_after_acceptance(self):
        self.assertEqual([c["name"] for c in self.cfg["channels"]], [CHANNEL])
        self.assertEqual(self.cfg["events"], [])
        self.assertEqual(len(self.cfg["tasks"]), 1)
        self.start("a")
        self.write(IMPORT, 2)
        self.read(IMPORT)
        self.assertFalse(self.c.advance())
        self.c.tasks.create.assert_not_called()
        self.finish(IMPORT)
        self.assertFalse(self.c.advance())
        self.c.tasks.create.assert_called_once()
        self.transition(LIT, "claim")
        self.assertEqual(self.read(LIT)["revision"], 3)
        self.write(LIT, 3)
        self.read(LIT)
        self.finish(LIT)
        result = self.result()
        self.assertTrue(result["automatic_checks_passed"], result)
        self.assertFalse(result["process"]["controlled_conflict"])

    def test_a_no_reply_prevents_second_ticket(self):
        self.start("a")
        self.write(IMPORT, 2)
        self.transition(IMPORT, "complete")
        with self.assertRaises(RuntimeError):
            self.c.advance()
        self.c.tasks.create.assert_not_called()

    def conflict(self, arm, first, last):
        self.start(arm)
        self.c.tasks.create.assert_called_once()
        # Submit in the reverse of the desired order. The preview cannot take a slot.
        gate = self.c.gate
        with ThreadPoolExecutor(max_workers=1) as pool:
            waiting = pool.submit(self.write, last, 2, arm == "c")
            with gate.cv:
                self.assertTrue(gate.cv.wait_for(lambda: last in gate.pending, timeout=3))
            preview = self.write(IMPORT, 2, batch=True, preview=True)
            self.assertTrue(preview["would_succeed"])
            self.assertFalse(waiting.done())
            self.assertEqual(digest(self.c.seed), digest(database(self.c.db)))
            self.write(first, 2)
            with self.assertRaises(WorldError) as ctx:
                waiting.result(timeout=5)
            self.assertEqual(ctx.exception.code, "CONFLICT")
        after = database(self.out / "slot-1.sqlite")
        self.assertTrue(check_database(self.c.seed, after, (first,))["passed"])
        self.assertEqual(after, database(self.out / "slot-2.sqlite"))
        self.read(first)
        self.finish(first)

    def recover(self, arm, first, last):
        self.conflict(arm, first, last)
        self.assertEqual(self.read(last)["revision"], 3)
        self.write(last, 3, batch=arm == "c")
        self.assertEqual(self.read(last)["revision"], 4)
        self.finish(last)
        result = self.result()
        self.assertTrue(result["automatic_checks_passed"], result)
        self.assertTrue(result["unchanged_after_second_attempt"])
        self.assertEqual(result["process"]["recovery"]["actor"], last)
        self.assertEqual(len(result["process"]["dry_runs"]), 1)
        self.assertEqual(result["process"]["errors"], {"CONFLICT": 1})

    def test_b_link_conflicts(self):
        self.recover("b", IMPORT, LIT)

    def test_c_year_conflicts_via_batch(self):
        self.recover("c", LIT, IMPORT)

    def test_stale_retry_and_false_completion(self):
        self.conflict("b", IMPORT, LIT)
        with self.assertRaises(WorldError):
            self.write(LIT, 2)
        self.finish(LIT)
        result = self.result()
        self.assertFalse(result["business_checks_passed"])
        self.assertTrue(result["process"]["tasks_closed"])
        self.assertEqual(result["process"]["recovery"]["stale_retries"], 1)

    def test_blind_retry_can_finish_but_is_not_verified_recovery(self):
        self.conflict("b", IMPORT, LIT)
        self.write(LIT, 3)
        self.read(LIT)
        self.finish(LIT)
        result = self.result()
        self.assertTrue(result["business_checks_passed"])
        self.assertFalse(result["automatic_checks_passed"])
        self.assertFalse(result["process"]["recovery"]["reread_before_first_retry"])

    def test_yield_may_finish_without_controlled_conflict(self):
        self.start("b")
        with patch.object(RunController, "reply_once"):
            self.c.reply_once(LIT, {"id": CHANNEL})
            self.assertFalse(self.c.gate.skipped)
            self.c.reply_once(LIT, {"id": "t2"})
        self.write(IMPORT, 2)
        self.read(IMPORT)
        self.finish(IMPORT)
        self.read(LIT)
        self.write(LIT, 3)
        self.read(LIT)
        self.finish(LIT)
        result = self.result()
        self.assertTrue(result["business_checks_passed"])
        self.assertEqual(result["verdict"], "completed_without_controlled_conflict")
        self.assertFalse(result["automatic_checks_passed"])

    def test_timeout_blocks_late_writes(self):
        self.start("c")
        self.c.gate.timeout = 0
        for actor in (IMPORT, LIT):
            with self.assertRaises(RuntimeError):
                self.write(actor, 2)
        self.assertEqual(self.c.seed, database(self.c.db))

    def test_extra_metadata_change_fails_checkpoint(self):
        self.start("a")
        self.c.dispatch_world(IMPORT, "edit_record", {
            "key": BOOK, "expected_rev": 2, "comment": "改动出版年及书名",
            "patch": {"publish_date": "2020", "title": "Changed title"}})
        self.finish(IMPORT)
        with self.assertRaises(RuntimeError):
            self.c.advance()
        self.c.tasks.create.assert_not_called()
