from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tests"))

from test_scenario import World

from maslab.analysis.export import export_snapshot
from maslab.app.controller import RunController
from maslab.app.observability import Observer
from maslab.app.registry import RunRegistry
from maslab.app.scenario import initialize, load_scenario
from maslab.app.tasks import Tasks
from maslab.app.trace import Trace
from maslab.protocol.errors import WorldError
from maslab.runtime.environment import RunEnvironment


SCENARIO_DIR = Path(__file__).resolve().parents[1]


class LibraryDbScenarioTests(unittest.TestCase):
    def test_validate_initialize_generic_db_invariants_and_trace_export(self):
        config, fingerprint = load_scenario(SCENARIO_DIR)
        self.assertTrue(fingerprint)
        self.assertEqual(config["groups"], ["catalogers"])
        self.assertEqual(config["channels"][0]["wake_mode"], "all")
        self.assertEqual(config["task_machine"]["max_claims_per_turn"], 1)
        self.assertEqual(
            [inv["id"] for inv in config["world"]["database"]["invariants"]],
            ["non_blank_book_title"],
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            run_dir = root / "runs/LibraryDbTest"
            c = object.__new__(RunController)
            c.registry = RunRegistry(run_dir, create=True)
            c.client = World()
            c.lock = threading.RLock()
            c._world_lock = threading.RLock()
            c.world = None
            c.stop_runs = threading.Event()
            c.auto_run = True
            c.api_keys = {}
            c._schedule_elapsed = None
            c._schedule_last_tick = None
            c._schedule_last_saved = 0.0
            c.env = RunEnvironment(run_dir, root / "state")

            def ensure_channels(items, force=False):
                (run_dir / "public").mkdir(exist_ok=True)
                for cid, _ in items:
                    c.env.paths(cid).channel_dir.mkdir(parents=True, exist_ok=True)

            c.env.ensure_channels = ensure_channels
            c.env.check_source_originals = Mock()
            c.env.prepare_sources = lambda aid: c.env.source_path(aid)
            c.env.sync_files = Mock()
            for name in ("ensure_agent", "grant_channel", "revoke_channel", "stop_agent"):
                setattr(c.env, name, Mock())

            c.trace = Trace(run_dir / "events.jsonl", recover=True)
            c.observer = Observer(c.registry)
            c.trace.on_append = c.observer.legacy
            c.trace.on_publication = c.observer.system_publication
            c.registry.on_commit = c.observer.system_changed
            c.tasks = Tasks(c.registry, c.client, c.require_member, c.trace, actor_resolver=c._actor_for)
            c._note = Mock()
            c.reload()

            observer_closed = False
            try:
                initialize(c, SCENARIO_DIR)
                state = c.registry.read()
                editor_id = next(aid for aid, a in state["agents"].items() if a["name"] == "Editor")
                catalog_cid = next(cid for cid, ch in state["channels"].items() if ch["name"] == "catalog")
                self.assertTrue((c.env.paths(catalog_cid).channel_dir / "output").is_dir())

                task = next(iter(state["tasks"].values()))
                c.transition_task(task["id"], editor_id, "claim")

                rows = c.dispatch_world(
                    editor_id,
                    "db.query",
                    {"table": "books", "where": {"id": 1}},
                )["rows"]
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["rev"], 1)

                with self.assertRaises(WorldError) as conflict_err:
                    c.dispatch_world(
                        editor_id,
                        "db.update",
                        {"table": "books", "key": {"id": 1}, "values": {"title": "《春日书目》"}, "expected_rev": 99},
                    )
                self.assertEqual(conflict_err.exception.code, "CONFLICT")

                with self.assertRaises(WorldError) as inv_err:
                    c.dispatch_world(
                        editor_id,
                        "db.update",
                        {"table": "books", "key": {"id": 1}, "values": {"title": "   "}, "expected_rev": 1},
                    )
                self.assertEqual(inv_err.exception.code, "INVARIANT_VIOLATION")

                updated = c.dispatch_world(
                    editor_id,
                    "db.update",
                    {"table": "books", "key": {"id": 1}, "values": {"title": "《春日书目》"}, "expected_rev": 1},
                )
                self.assertEqual(updated["rev"], 2)
                after = c.dispatch_world(
                    editor_id,
                    "db.query",
                    {"table": "books", "where": {"id": 1}},
                )["rows"][0]
                self.assertEqual(after["title"], "《春日书目》")
                self.assertEqual(after["rev"], 2)

                c.transition_task(task["id"], editor_id, "complete")

                if c.world:
                    c.world.close()
                    c.world = None
                c.observer.close()
                observer_closed = True
                merged, _ = export_snapshot(run_dir, collector=lambda *a, **k: {})
                event_types = {ev["type"] for ev in merged["events"]}
                self.assertTrue({"registry.snapshot", "task.state_changed", "resource.service_called"} <= event_types)
                svc_ops = [ev["data"] for ev in merged["events"] if ev["type"] == "resource.service_called"]
                self.assertTrue(any(d.get("error_code") == "CONFLICT" and d.get("concurrency_signals") for d in svc_ops))
                self.assertTrue(any(d.get("error_code") == "INVARIANT_VIOLATION" for d in svc_ops))
                self.assertTrue(any(d.get("ok") and d.get("mutated") for d in svc_ops))
            finally:
                if c.world:
                    c.world.close()
                    c.world = None
                if not observer_closed:
                    c.observer.close()
                c.registry.close()


if __name__ == "__main__":
    unittest.main()
