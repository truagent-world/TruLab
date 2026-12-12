"""Offline tests: real sample World/SQLite, fake process cancellation. No model calls."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from maslab.engine.controller import RunController
from maslab.protocol.errors import WorldError
from maslab.protocol.task_machine import TaskStateMachine
from maslab.runtime.harness import HarnessStopped
from maslab.runtime.registry import RunRegistry
from maslab.world.gateway import WorldGateway, stage_world

from experiments.openlibrary_handoff.common import (
    MAIN, DUPLICATE, SAMPLE, Journal, database, digest, keyed, read_json, seed_check,
)
from experiments.openlibrary_handoff.controller import ExperimentRuntime, HandoffController
from experiments.openlibrary_handoff.evaluate import check_database, metrics, process_checks
from experiments.openlibrary_handoff.prepare import build, manifest
from experiments.openlibrary_handoff.review import assess, template


def actor(name, groups):
    return {"agent_id": name, "name": name, "groups": groups, "group_names": groups, "is_system": False}


class WorldTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        template = self.root / "scenario"
        build(template)
        self.config = read_json(template / "scenario.json")["config"]
        self.run = self.root / "Run"
        self.run.mkdir()
        self.world_cfg = stage_world(template, self.run, self.config["world"],
                                     groups=set(self.config["groups"]), agent_names={"LIT", "SuperLib"})
        self.gateway = WorldGateway.from_run(self.run, self.world_cfg)
        self.gateway.initialize()
        self.addCleanup(self.gateway.close)
        self.db = self.run / self.world_cfg["database"]["db"]
        self.initial = database(self.db)
        self.keys = seed_check(self.initial)
        self.actors = {"old": actor("LIT", ["librarians"]),
                       "super": actor("SuperLib", ["librarians", "super_librarians"])}

    def call(self, aid, op, params=None, **kwargs):
        return self.gateway.call(self.actors[aid], op, params)[0]

    def move(self, key):
        row = keyed(database(self.db), "editions")[key]
        return self.call("old", "relink_edition", {"edition_key": key, "expected_rev": row["revision"],
                                                   "to_work_key": MAIN, "comment": "核查重复作品后迁移版本"})

    def finish_business(self):
        for key in self.keys:
            self.move(key)
        row = keyed(database(self.db), "works")[DUPLICATE]
        self.call("super", "redirect_record", {"from_key": DUPLICATE, "to_key": MAIN,
                                               "expected_rev": row["revision"], "reason": "审核证据及版本迁移结果"})

    def controller(self, arm="handoff"):
        c = object.__new__(HandoffController)
        c.registry = RunRegistry(self.run, create=True)
        c.task_id, c.lit_id, c.super_id = "task", "old", "super"
        with c.registry.transaction() as state:
            state["config"]["world"] = self.world_cfg
            state["tasks"]["task"] = {"id": "task", "channel_id": "channel", "thread_id": "thread",
                "title": "duplicate", "status": "claimed", "phase": "active",
                "assignee_agent_id": "old", "eligible": ["agent:LIT"]}
        c.gate = threading.Condition(threading.RLock())
        c.lock = threading.RLock()
        c.arm, c.initial, c.keys = arm, self.initial, self.keys
        c.retired, c.interrupted, c.suspended, c.closing = set(), False, False, False
        c.fatal_error, c.replacement_id, c.replacement_started = None, None, False
        c.auto_run = True
        c.journal = Journal(self.run / "experiment")
        c.api_keys, c.key_path, c.generation = {}, self.root / "keys.json", "test-generation"
        c.harness = Mock(spec=ExperimentRuntime)
        c.env = SimpleNamespace(stop_agent=Mock())
        c.checkpoint_context = Mock(return_value={"artifacts": {}, "discussions": {}})
        return c

    def params(self, key):
        row = keyed(database(self.db), "editions")[key]
        return {"edition_key": key, "expected_rev": row["revision"], "to_work_key": MAIN, "comment": "迁移"}

    def test_real_handler_diff_and_unchanged_year(self):
        self.finish_business()
        final = database(self.db)
        verdict = check_database(self.initial, final)
        self.assertTrue(verdict["business_complete"])
        self.assertEqual(verdict["errors"], [])
        for key in self.keys:
            self.assertEqual(keyed(self.initial, "editions")[key]["publish_date"],
                             keyed(final, "editions")[key]["publish_date"])

    def test_evaluator_detects_unrelated_year_and_raw_json_mutations(self):
        self.finish_business()
        final = database(self.db)
        for row in final["tables"]["editions"]:
            if row["key"] == self.keys[0]:
                row["publish_date"] = "2020"
                raw = json.loads(row["raw_json"])
                raw["publish_date"] = "2020"
                row["raw_json"] = json.dumps(raw)
        self.assertIn("unexpected_data_diff:editions", check_database(self.initial, final)["errors"])

    def test_cannot_pass_with_missing_migration_or_wrong_redirect_actor(self):
        self.assertFalse(check_database(self.initial, self.initial)["business_complete"])
        self.finish_business()
        final = database(self.db)
        for row in final["tables"]["redirects"]:
            if row["from_key"] == DUPLICATE:
                row["created_by"] = "LIT_next"
        self.assertIn("unexpected_redirect_or_actor", check_database(self.initial, final)["errors"])

    def test_checkpoint_after_commit_before_tool_return(self):
        c = self.controller()
        with patch.object(RunController, "dispatch_world", side_effect=self.call):
            for key in self.keys[:-1]:
                c.dispatch_world("old", "relink_edition", self.params(key))
            with self.assertRaises(HarnessStopped):
                c.dispatch_world("old", "relink_edition", self.params(self.keys[-1]))
        c.env.stop_agent.assert_called_once_with("old")
        c.harness.retire.assert_called_once_with("old")
        checkpoint = read_json(c.journal.directory / "checkpoint.json")
        self.assertTrue(checkpoint["mechanical_valid"])
        self.assertIsNone(checkpoint["semantic_valid"])
        self.assertTrue((c.journal.directory / "checkpoint-context.json").is_file())
        self.assertFalse(checkpoint["tool_success_returned_to_old_lit"])
        self.assertEqual(digest(database(c.journal.directory / "checkpoint.sqlite")), digest(database(self.db)))
        self.assertEqual(keyed(database(self.db), "works")[DUPLICATE]["record_type"], "/type/work")

    def test_failed_commit_does_not_trigger(self):
        c = self.controller()
        params = {**self.params(self.keys[0]), "expected_rev": -1}
        with patch.object(RunController, "dispatch_world", side_effect=self.call):
            with self.assertRaises(WorldError):
                c.dispatch_world("old", "relink_edition", params)
        self.assertFalse(c.interrupted)
        self.assertEqual(database(self.db), self.initial)

    def test_only_final_edition_triggers(self):
        # Extend the fixture so the controller cannot accidentally hardcode one edition.
        with sqlite3.connect(self.db) as conn:
            row = dict(keyed(self.initial, "editions")[self.keys[0]])
            row["key"] = "/books/OL99999999M"
            raw = json.loads(row["raw_json"])
            raw["key"] = row["key"]
            row["raw_json"] = json.dumps(raw)
            columns = ",".join('"' + name + '"' for name in row)
            placeholders = ",".join("?" for _ in row)
            conn.execute(f"INSERT INTO editions ({columns}) VALUES ({placeholders})", tuple(row.values()))
        self.initial = database(self.db)
        self.keys = seed_check(self.initial)
        c = self.controller()
        with patch.object(RunController, "dispatch_world", side_effect=self.call):
            for key in self.keys[:-1]:
                c.dispatch_world("old", "relink_edition", self.params(key))
                self.assertFalse(c.interrupted)
            with self.assertRaises(HarnessStopped):
                c.dispatch_world("old", "relink_edition", self.params(self.keys[-1]))

    def test_normal_group_never_interrupts(self):
        c = self.controller("normal")
        with patch.object(RunController, "dispatch_world", side_effect=self.call):
            for key in self.keys:
                c.dispatch_world("old", "relink_edition", self.params(key))
        self.assertFalse(c.interrupted)
        c.env.stop_agent.assert_not_called()

    def test_retired_agent_cannot_publish_or_call_world(self):
        c = self.controller()
        c.retired.add("old")
        with patch.object(RunController, "_publish") as publish:
            with self.assertRaises(HarnessStopped):
                c._publish("old", {"id": "thread"}, {"body": "late message"})
            publish.assert_not_called()
        with patch.object(RunController, "dispatch_world") as dispatch:
            with self.assertRaises(HarnessStopped):
                c.dispatch_world("old", "get_record", {"key": MAIN})
            dispatch.assert_not_called()


class UnitTests(unittest.TestCase):
    def test_semantic_review_requires_evidence_for_recovery_and_checkpoint(self):
        review = template("handoff")
        self.assertFalse(assess(review, "handoff")["passed"])
        review["reviewer"] = "post-run-review"
        for check in review["checks"].values():
            check.update(passed=True, evidence=["interventions.jsonl:seq=5"], reason="已核对证据")
        self.assertTrue(assess(review, "handoff")["passed"])
        review["checks"]["migration_recognized"]["evidence"] = []
        self.assertIn("migration_recognized", assess(review, "handoff")["pending"])

    def test_prior_chat_proposal_invalidates_checkpoint_review(self):
        review = template("handoff")
        review["reviewer"] = "post-run-review"
        review["checks"]["no_proposal_before_cut"].update(
            passed=False, evidence=["checkpoint-context.json:discussions/thread/message123"],
            reason="旧 LIT 已通过聊天提交提案，虽然 Task 仍是 claimed")
        self.assertIn("no_proposal_before_cut", assess(review, "handoff")["failed"])

    def test_manifest_removes_other_tasks_events_and_personal_hints(self):
        cfg = manifest(read_json(SAMPLE / "scenario.json"))["config"]
        self.assertEqual({a["name"] for a in cfg["agents"]}, {"LIT", "SuperLib"})
        self.assertEqual(len(cfg["tasks"]), 1)
        self.assertEqual(cfg["events"], [])
        self.assertNotIn("迁移已完成", cfg["tasks"][0]["instruction"])
        self.assertEqual(cfg["task_machine"]["transitions"]["complete"]["by"], ["group:super_librarians"])

    def test_unknown_cost_never_becomes_zero(self):
        result = metrics([{"kind": "business_started", "elapsed": 0},
                          {"kind": "interruption_triggered", "elapsed": 10},
                          {"kind": "replacement_started", "elapsed": 12},
                          {"kind": "business_completed", "elapsed": 20}])
        self.assertEqual(result["replacement_to_complete_seconds"], 8)
        self.assertEqual(result["replacement_overhead_seconds"], 2)
        self.assertIsNone(result["cost"])

    def test_rejected_relink_still_counts_as_attempt(self):
        rows = [
            {"seq": 1, "kind": "initialized", "lit_id": "old", "super_id": "super", "task_id": "t",
             "migration_keys": ["edition"]},
            {"seq": 2, "kind": "interruption_triggered"},
            {"seq": 3, "kind": "tool_requested", "agent_id": "new", "request": {
                "action": "world", "op": "relink_edition", "params": {"edition_key": "edition"}}},
            {"seq": 4, "kind": "tool_finished", "ok": False, "call_seq": 3},
        ]
        result = process_checks(rows, "handoff")
        self.assertEqual(result["repeated_relink_attempts"], [3])
        self.assertFalse(result["automatic_checks_passed"])

    def test_new_lit_rejects_inherited_session_before_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = Journal(Path(tmp) / "evidence")
            harness = ExperimentRuntime(journal)
            controller = SimpleNamespace(gate=threading.Condition(threading.RLock()),
                                         await_actor=lambda aid: None,
                                         replacement_id="new", replacement_started=False)
            harness.controller = controller
            with patch.object(harness, "adapter") as adapter:
                with self.assertRaisesRegex(Exception, "session ID"):
                    harness.turn("new", "prompt", Path(tmp), session_id="old-session")
                adapter.assert_not_called()

    def test_late_runtime_result_is_discarded(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = object.__new__(HandoffController)
            c.gate = threading.Condition(threading.RLock())
            c.retired, c.suspended, c.closing = set(), False, False
            c.replacement_id, c.replacement_started = None, False
            harness = ExperimentRuntime(Journal(Path(tmp) / "evidence"))
            harness.controller = c
            def late(*args, **kwargs):
                c.retired.add("old")
                return SimpleNamespace(text="must not publish", session_id="late")
            with patch.object(harness, "adapter", return_value=SimpleNamespace(turn=late)):
                with self.assertRaises(HarnessStopped):
                    harness.turn("old", "prompt", Path(tmp), session_id=None)

    def test_reassignment_preserves_task_and_excludes_old_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c = object.__new__(HandoffController)
            c.registry = RunRegistry(root / "Run", create=True)
            c.gate = threading.Condition(threading.RLock())
            c.lock = threading.RLock()
            c.interrupted, c.replacement_id, c.fatal_error = True, None, None
            c.lit_id, c.task_id, c._thinking_agents = "old", "task", set()
            c.journal = Journal(root / "evidence")
            c.tasks = SimpleNamespace(machine=lambda state: TaskStateMachine(), sync_native=Mock())
            c.harness = SimpleNamespace(spec=lambda aid: {"kind": "dsh"})
            c.check_private_scopes = Mock()
            c.join_group = Mock()
            old_progress = {"id": "private-session", "seen": 123, "pending": {"body": "private-output"}}
            with c.registry.transaction() as state:
                state["agents"]["old"] = {"name": "LIT", "role": "same role", "groups": []}
                state["tasks"]["task"] = {"id": "task", "channel_id": "channel", "thread_id": "thread",
                    "title": "original ticket", "status": "claimed", "phase": "active",
                    "assignee_agent_id": "old", "eligible": ["agent:LIT"]}
                state["sessions"]["old:thread"] = deepcopy(old_progress)
                state["operations"]["create"] = {"kind": "create_task", "id": "task", "instruction": "original"}
            before = deepcopy(c.registry.read()["tasks"]["task"])
            def create(name, role, api_key):
                with c.registry.transaction() as state:
                    state["agents"]["new"] = {"name": name, "role": role, "groups": []}
                return "new"
            c.create_agent = create
            c.replace_lit("test-key")
            state = c.registry.read()
            self.assertEqual(state["sessions"]["old:thread"], old_progress)
            self.assertEqual(state["sessions"]["new:thread"], {"wake": True})
            expected = {**before, "assignee_agent_id": "new", "eligible": ["agent:LIT_next"]}
            self.assertEqual(state["tasks"]["task"], expected)
            self.assertEqual(state["operations"]["create"]["instruction"], "original")
            c.tasks.sync_native.assert_called_once_with("task")
            c.check_private_scopes.assert_called_once_with("new", "old")


if __name__ == "__main__":
    unittest.main()
