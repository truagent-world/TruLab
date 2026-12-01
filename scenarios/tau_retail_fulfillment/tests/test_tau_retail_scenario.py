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
from maslab.app.events import tick_events
from maslab.app.observability import Observer
from maslab.app.registry import RunRegistry
from maslab.app.scenario import initialize, load_scenario
from maslab.app.tasks import Tasks
from maslab.app.trace import Trace
from maslab.protocol.errors import WorldError
from maslab.runtime.environment import RunEnvironment


SCENARIO_DIR = Path(__file__).resolve().parents[1]


class TauRetailScenarioTests(unittest.TestCase):
    def test_validate_initialize_count_expansion_and_world_tools(self):
        config, fingerprint = load_scenario(SCENARIO_DIR)
        self.assertTrue(fingerprint)
        self.assertEqual([a["name"] for a in config["expanded_agents"]], ["Support_1"])
        self.assertEqual(config["groups"], ["support"])
        self.assertEqual(config["task_machine"]["max_claims_per_turn"], 1)
        self.assertIn("support_ticket", config["task_templates"])
        self.assertEqual(
            [i["id"] for i in config["world"]["database"]["invariants"]],
            ["valid_order_status", "orders_reference_existing_users", "positive_revisions"],
        )
        self.assertEqual(len(config["tasks"]), 1)
        self.assertEqual(len(config["events"]), 5)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            run_dir = root / "runs/TauRetailTest"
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
            for name in ["ensure_agent", "grant_channel", "revoke_channel", "stop_agent"]:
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
                support_id = next(aid for aid, a in state["agents"].items() if a["name"] == "Support_1")
                desk_cid = next(cid for cid, ch in state["channels"].items() if ch["name"] == "support-desk")
                self.assertTrue((c.env.paths(desk_cid).channel_dir / "output").is_dir())

                user = c.dispatch_world(
                    support_id,
                    "find_user_id_by_name_zip",
                    {"first_name": "Yusuf", "last_name": "Gonzalez", "zip": "91455"},
                )
                self.assertEqual(user["user_id"], "yusuf_gonzalez_8900")
                with self.assertRaises(WorldError):
                    c.dispatch_world(support_id, "get_order_details", {"order_id": "invalid"})

                t0 = next(iter(state["tasks"].values()))
                c.transition_task(t0["id"], support_id, "claim")
                c.transition_task(t0["id"], support_id, "complete")

                for aid in state["agents"]:
                    c.api_keys[aid] = "sk-test"
                self.assertEqual(tick_events(c, now=1000.0), [])
                self.assertEqual([e["event_id"] for e in tick_events(c, now=1045.0)], ["ev_ticket_02_T057"])
                self.assertTrue((c.env.paths(desk_cid).channel_dir / "tickets/ticket_02_T057.md").is_file())
                self.assertEqual(len(c.registry.read()["tasks"]), 2)

                if c.world:
                    c.world.close()
                    c.world = None
                c.observer.close()
                observer_closed = True
                merged, _ = export_snapshot(run_dir, collector=lambda *a, **k: {})
                event_types = {ev["type"] for ev in merged["events"]}
                self.assertTrue(
                    {"registry.snapshot", "task.state_changed", "resource.service_called", "scenario.event_fired"} <= event_types
                )
            finally:
                if c.world:
                    c.world.close()
                    c.world = None
                if not observer_closed:
                    c.observer.close()
                c.registry.close()


if __name__ == "__main__":
    unittest.main()
