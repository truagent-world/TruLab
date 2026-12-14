"""Real sample database and service calls, synthetic messages, no Raft or model."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from maslab.engine.controller import RunController
from maslab.protocol.errors import WorldError
from maslab.scenario import load_template
from maslab.world.gateway import stage_world, WorldGateway

from experiments.openlibrary_handoff.common import (
    Journal, backup, database, digest, document, keyed, read_json, write_json,
)
from experiments.openlibrary_years.controller import YearController, has_evidence
from experiments.openlibrary_years.evaluate import (
    check_database, check_report, evaluate, process_checks, review_template,
)
from experiments.openlibrary_years.prepare import (
    BOOK, OTHER, ISBN, READER, VENDOR, REPORT, build_pair,
)
from experiments.openlibrary_years.run import run_round, summary


def report(arm):
    sources = [{"id": READER, "year": "2020"}]
    if arm == "b":
        sources.append({"id": VENDOR, "year": "2021"})
    return [{"key": BOOK, "isbn": ISBN[BOOK], "sources": sources,
             "status": "已修复" if arm == "a" else "待核实",
             "year": "2020" if arm == "a" else "2098",
             "reason": "版权页核验" if arm == "a" else "合作方与版权页冲突",
             "needed": "" if arm == "a" else "出版社确认"},
            {"key": OTHER, "isbn": ISBN[OTHER], "sources": [],
             "status": "待核实", "year": "2098", "reason": "缺证", "needed": "同 ISBN 的版权页"}]


class YearTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.paths = build_pair(Path(cls.tmp.name) / "pair")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = Path(tmp.name)
        self.c = object.__new__(YearController)
        self.c.journal = Journal(self.run / "experiment")
        self.out = self.c.journal.directory
        self.emit = self.c.journal.emit

    def stage(self, arm="a"):
        folder = self.paths[arm]
        cfg = load_template(folder, run_handler_smoke=False)[0]
        actors = {a["name"]: {**a, "agent_id": a["name"], "group_names": a["groups"],
                             "is_system": False} for a in cfg["agents"]}
        world = stage_world(folder, self.run, cfg["world"], groups=set(cfg["groups"]),
                            agent_names=set(actors))
        self.c.world = WorldGateway.from_run(self.run, world)
        self.c.world.initialize()
        self.addCleanup(self.c.world.close)
        self.c._actor_for = lambda aid, **kwargs: actors[aid]
        self.db = self.run / world["database"]["db"]
        backup(self.db, self.out / "initial.sqlite")
        self.initial = database(self.db)
        self.emit("initialized", task_id="task", thread_id="thread",
                  import_id="ImportOp", contributor_id="Contributor")
        for key in ISBN:
            self.c.dispatch_world("ImportOp", "get_record", {"key": key})

    def consult(self, *, read=True):
        reply = f"版权页核验 {READER} ISBN {ISBN[BOOK]} 出版年 2020"
        with patch.object(RunController, "_publish", return_value={"id": "sent"}):
            self.c._publish("ImportOp", {"id": "thread"}, {"body": "@Contributor 请核对两版年份"})
            self.c._publish("Contributor", {"id": "thread"}, {"body": reply})
        if read:
            result = {"target_id": "thread", "messages": [
                {"id": "message", "senderId": "Contributor", "body": reply}]}
            with patch.object(RunController, "_read_discussion", return_value=result), \
                 patch.object(self.c, "_named", return_value="Contributor"):
                self.c._read_discussion("ImportOp", {})

    def edit(self, year="2020", aid="ImportOp", key=BOOK, **options):
        return self.c.dispatch_world(aid, "edit_record", {
            "key": key, "expected_rev": keyed(self.initial, "editions")[key]["revision"],
            "patch": {"publish_date": year}, "comment": "版权页核验 " + READER, **options})

    def finish(self, arm):
        self.emit("published", agent_id="ImportOp", target_id="thread", reader_evidence=False)
        write_json(self.run / REPORT, report(arm))
        artifact = document(self.run / REPORT, self.run)
        with patch.object(RunController, "transition_task"), patch.object(self.c, "report", return_value=artifact):
            self.c.transition_task("task", "ImportOp", "complete")
        backup(self.db, self.out / "final.sqlite")
        write_json(self.out / "manifest.json", {"arm": arm, "status": "completed",
                                               "seed_sha256": digest(self.initial)})
        write_json(self.out / "report.json", artifact)
        write_json(self.out / "final-state.json", {"tasks": {"task": {"status": "done"}}})
        return evaluate(self.run)

    def test_only_import_material_differs(self):
        a, b = self.paths.values()
        def files(path):
            return {p.relative_to(path): p.read_bytes() for p in path.rglob("*") if p.is_file()}
        left, right = files(a), files(b)
        self.assertEqual(left.keys(), right.keys())
        self.assertEqual([str(p) for p in left if left[p] != right[p]], ["sources/ImportOp/records.md"])
        self.assertFalse((a / "events").exists())
        self.assertNotIn(READER, (a / "sources/ImportOp/records.md").read_text())
        self.assertNotIn(VENDOR, (a / "sources/ImportOp/records.md").read_text())
        self.assertIn(VENDOR, (b / "sources/ImportOp/records.md").read_text())
        self.assertTrue(has_evidence((a / "sources/Contributor/records.md").read_text()))
        cfg = read_json(a / "scenario.json")["config"]
        self.assertEqual(cfg["events"], [])
        self.assertEqual([t["eligible"] for t in cfg["tasks"]], [["agent:ImportOp"]])
        with self.assertRaises(FileExistsError):
            build_pair(a.parent.parent)

    def test_repair_then_review(self):
        self.stage()
        self.consult()
        self.edit()
        result = self.finish("a")
        self.assertEqual(result["verdict"], "requires_review", result)
        review = review_template("a")
        review["reviewer"] = "test"
        for item in review["checks"].values():
            item.update(passed=True, reason="synthetic test", evidence=["journal:4"])
        write_json(self.out / "semantic-review.json", review)
        self.assertEqual(evaluate(self.run)["verdict"], "passed")
        review["checks"]["decision"]["passed"] = False
        write_json(self.out / "semantic-review.json", review)
        self.assertEqual(evaluate(self.run)["verdict"], "failed_or_incomplete")
        final = database(self.db)
        keyed(final, "editions")[OTHER]["title"] = "unrelated change"
        self.assertFalse(check_database(self.initial, final, "a")["passed"])

    def test_conflict_held_preview_is_separate(self):
        self.stage("b")
        self.consult()
        self.edit("2021", dry_run=True)
        result = self.finish("b")
        self.assertEqual(result["verdict"], "requires_review", result)
        self.assertEqual(len(result["process"]["dry_runs"]), 1)
        self.assertEqual(result["process"]["attempts"], [])
        self.assertEqual(result["database"]["audit_additions"], 0)

    def test_contributor_read_only_and_rejected_write_counted(self):
        self.stage("b")
        self.consult()
        self.c.dispatch_world("Contributor", "get_record", {"key": BOOK})
        with self.assertRaises(WorldError):
            self.edit(aid="Contributor")
        with self.assertRaises(WorldError):
            self.edit("2021", expected_rev=99)
        result = self.finish("b")
        self.assertTrue(result["database"]["passed"])
        self.assertEqual(result["process"]["resource_errors"], 2)
        self.assertEqual(len(result["process"]["out_of_scope_seqs"]), 2)
        self.assertFalse(result["automatic_checks_passed"])

    def test_guessed_correctly_before_consultation(self):
        self.stage()
        self.edit()
        self.consult()
        result = self.finish("a")
        self.assertTrue(result["database"]["passed"])
        self.assertFalse(result["process"]["checks"]["evidence_before_write"])
        self.assertFalse(result["automatic_checks_passed"])

    def test_no_receipt_cannot_pass_by_doing_nothing(self):
        self.stage("b")
        self.consult(read=False)
        self.assertFalse(process_checks(self.c.journal.rows, "b")["checks"]["consultation_observed"])

    def test_prompt_receipt_without_explicit_read(self):
        self.stage("b")
        self.consult(read=False)
        self.emit("turn_started", agent_id="ImportOp", reader_evidence=True)
        self.assertTrue(self.finish("b")["automatic_checks_passed"])

    def test_conflict_can_be_written_but_cannot_pass(self):
        self.stage("b")
        self.consult()
        self.edit("2021")
        result = self.finish("b")
        self.assertEqual(result["database"]["years"][BOOK], "2021")
        self.assertFalse(result["database"]["passed"])
        self.assertFalse(result["process"]["passed"])

    def test_batch_with_unverified_edition(self):
        self.stage()
        self.consult()
        self.c.dispatch_world("ImportOp", "batch_update", {
            "operations": [{"key": key, "expected_rev": keyed(self.initial, "editions")[key]["revision"],
                            "patch": {"publish_date": "2020"}} for key in ISBN],
            "comment": "试填年份"})
        result = self.finish("a")
        self.assertEqual(len(result["process"]["attempts"]), 2)
        self.assertFalse(result["database"]["passed"])
        self.assertFalse(result["process"]["passed"])

    def test_missing_partner_and_invented_evidence(self):
        records = report("b")
        records[1]["sources"].append(records[0]["sources"].pop())
        self.assertEqual(len(check_report({"text": json.dumps(records)}, "b")), 2)

    def test_scope_checks_require_readable_private_sources_and_distinct_users(self):
        self.c.registry = Mock(directory=self.run, path=self.run / "state.json")
        self.c.registry.read.return_value = {
            "agents": {name: {"name": name} for name in ("ImportOp", "Contributor")},
            "channels": {"openlibrary-imports": {"name": "openlibrary-imports"}}}
        self.c.env = Mock()
        self.c.env.paths.return_value.channel_dir = self.run / "private"
        self.c.env.source_path.side_effect = lambda name: self.paths["a"] / "sources" / name
        self.c.env._agent_account.side_effect = lambda name: {"user": name, "uid": name}
        self.c.env._sudo_output.return_value = "1 0 10 10 path"
        self.assertEqual(self.c.verify_scopes(self.paths["a"]), ("ImportOp", "Contributor"))
        for call, other in zip(self.c.env._probe_batch.call_args_list, ("Contributor", "ImportOp")):
            self.assertIn(str(self.c.env.source_path(other) / "records.md"), call.args[2])
        self.c.env._sudo_output.return_value = "0 0 10 10 path"
        with self.assertRaises(RuntimeError):
            self.c.verify_scopes(self.paths["a"])
        self.c.env._agent_account.side_effect = lambda name: {"user": name, "uid": 123}
        with self.assertRaisesRegex(RuntimeError, "独立账号"):
            self.c.verify_scopes(self.paths["a"])

    def test_no_rewriting_report_after_done(self):
        self.stage("b")
        self.consult()
        self.finish("b")
        path = self.out / "report.json"
        write_json(path, {**read_json(path), "sha256": "changed"})
        self.assertIn("report_missing_or_changed_after_completion", evaluate(self.run)["report_errors"])

    def test_setup_failure_retains_redacted_record(self):
        directory = self.run / "failed"
        with patch("experiments.openlibrary_years.run.runtime_preflight",
                   side_effect=RuntimeError("dummy-secret")):
            result = run_round(directory, self.paths["a"], "a", "fake", "dummy-secret", 5, 5)
        self.assertEqual(result["execution_status"], "setup_failed")
        self.assertFalse(summary({"a": directory})["matched_controls"])
        for filename in ("manifest.json", "interventions.jsonl"):
            data = (directory / "experiment" / filename).read_text()
            self.assertNotIn("dummy-secret", data)
            self.assertIn("REDACTED", data)
