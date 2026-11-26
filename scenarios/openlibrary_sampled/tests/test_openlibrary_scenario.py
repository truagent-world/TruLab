from pathlib import Path
import sqlite3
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

from maslab.app.controller import RunController
from maslab.app.registry import RunRegistry
from maslab.app.scenario import initialize, load_scenario
from maslab.app.scheduled_events import tick_scheduled_events
from maslab.app.tasks import Tasks
from maslab.runtime.environment import RunEnvironment


SCENARIO_DIR = Path(__file__).resolve().parents[1]


class OpenLibrarySampledScenarioTests(unittest.TestCase):
    def test_validate_initialize_and_fire_all_scheduled_events(self):
        config, fingerprint = load_scenario(SCENARIO_DIR, allow_python=False)
        self.assertTrue(fingerprint)
        self.assertEqual(len(config["agents"]), 5)
        self.assertEqual(len(config["groups"]), 3)
        self.assertEqual(len(config["channels"]), 3)
        self.assertEqual(len(config["tasks"]), 2)
        self.assertEqual(len(config["events"]), 3)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            run_dir = root / "runs/OLSampledTest"
            c = object.__new__(RunController)
            c.registry = RunRegistry(run_dir, create=True)
            c.client = World()
            c.lock = threading.RLock()
            c.stop_runs = threading.Event()
            c.auto_run = True
            c.api_keys = {}
            c._schedule_elapsed = None
            c._schedule_last_tick = None
            c._schedule_last_saved = 0.0
            c.env = RunEnvironment(run_dir, root / "state")
            c.env.ensure_group = lambda gid: (run_dir / "groups" / gid).mkdir(parents=True, exist_ok=True)

            def ensure_channels(items, force=False):
                (run_dir / "public").mkdir(exist_ok=True)
                for cid, _ in items:
                    c.env.paths(cid).channel_dir.mkdir(parents=True, exist_ok=True)

            c.env.ensure_channels = ensure_channels
            c.env.check_source_originals = Mock()

            def prepare_sources(aid):
                p = c.env.source_path(aid)
                p.mkdir(parents=True, exist_ok=True)
                return p

            c.env.prepare_sources = prepare_sources
            c.env.sync_files = Mock()
            for name in ["ensure_agent", "grant_channel", "grant_group", "revoke_group", "revoke_channel", "stop_agent"]:
                setattr(c.env, name, Mock())
            c.tasks = Tasks(c.registry, c.client, c.require_member)
            c.trace = Mock()
            c.observer = Mock()
            c._note = Mock()
            c.reload()

            initialize(c, SCENARIO_DIR)
            state = c.registry.read()
            self.assertEqual(len(state["tasks"]), 2)
            self.assertEqual(len(state["config"]["scheduled_events"]), 3)

            # Verify sampled SQLite catalog loaded cleanly
            conn = sqlite3.connect(run_dir / "public/catalog/openlibrary.sqlite")
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM authors").fetchone()[0], 11)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM works").fetchone()[0], 11)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM editions").fetchone()[0], 22)
            finally:
                conn.close()

            imports_cid = next(cid for cid, ch in state["channels"].items() if ch["name"] == "openlibrary-imports")
            rc_path = run_dir / "public/recentchanges.jsonl"
            self.assertEqual(len(rc_path.read_text(encoding="utf-8").splitlines()), 8)
            imports_dir = c.env.paths(imports_cid).channel_dir
            self.assertFalse((imports_dir / "issue_14666.md").exists())
            self.assertFalse((imports_dir / "issue_14670.md").exists())

            # Bind keys for all 5 agents and advance active clock through all 3 waves
            for aid in state["agents"]:
                c.api_keys[aid] = "sk-test"
            self.assertEqual(tick_scheduled_events(c, now=1000.0), [])
            self.assertEqual(tick_scheduled_events(c, now=1059.0), [])

            w1 = tick_scheduled_events(c, now=1060.0)
            self.assertEqual([e["event_id"] for e in w1], ["ev_issue_14666"])
            self.assertTrue((imports_dir / "issue_14666.md").is_file())
            self.assertEqual(len(c.registry.read()["tasks"]), 3)

            w2 = tick_scheduled_events(c, now=1117.0)
            self.assertEqual([e["event_id"] for e in w2], ["ev_issue_14670"])
            self.assertTrue((imports_dir / "issue_14670.md").is_file())
            self.assertEqual(len(c.registry.read()["tasks"]), 4)

            w3 = tick_scheduled_events(c, now=1180.0)
            self.assertEqual([e["event_id"] for e in w3], ["ev_recentchanges_stream"])
            self.assertEqual(len(rc_path.read_text(encoding="utf-8").splitlines()), 20)
            self.assertEqual(len(c.registry.read()["tasks"]), 5)

            # Idempotency check
            self.assertEqual(tick_scheduled_events(c, now=1500.0), [])
            self.assertEqual(len(c.registry.read()["tasks"]), 5)
            self.assertEqual(len(rc_path.read_text(encoding="utf-8").splitlines()), 20)


if __name__ == "__main__":
    unittest.main()
