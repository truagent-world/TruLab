import hashlib
from pathlib import Path
import stat
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock
import zipfile

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from maslab.analysis.export import export_snapshot
from maslab.app.controller import RunController
from maslab.app.observability import Observer
from maslab.app.registry import RegistryError, RunRegistry
from maslab.app.scenario import initialize, load_template
from maslab.app.scenario_package import import_zip, validate_package
from maslab.app.tasks import Tasks
from maslab.app.trace import Trace
from maslab.runtime.environment import RunEnvironment


PACKAGE = Path(__file__).resolve().parents[1] / "scenarios" / "cooperbench"
BRIEFS = {
    "DevA": "7264ecb0da3ca52aa66edf0ee318b58ecca0fc78365d75f51d476f6db9f40c89",
    "DevB": "bc242f5716a0d4cac71b0120b4ff32f80bc516b1391de11816a1fd54fc60a2e0",
}


class CooperBenchTests(unittest.TestCase):
    def test_roles_tasks_and_sources(self):
        manifest = validate_package(PACKAGE)
        config, _, loaded = load_template(PACKAGE)
        self.assertEqual(loaded, manifest)
        self.assertEqual(manifest["schema_version"], "2.0")
        self.assertEqual(config["groups"], ["dev"])
        self.assertEqual({a["name"]: a["groups"] for a in config["agents"]},
                         {"DevA": ["dev"], "DevB": ["dev"]})
        channel, = config["channels"]
        self.assertEqual((channel["name"], channel["groups"]), ("engineering", ["dev"]))
        self.assertCountEqual([(t["channel"], t["eligible"]) for t in config["tasks"]],
                              [("engineering", ["agent:DevA"]), ("engineering", ["agent:DevB"])])
        self.assertTrue((PACKAGE / "public").is_dir())
        self.assertIn("channels/engineering/output", [o["path"] for o in manifest["outputs"]])
        for name, expected in BRIEFS.items():
            brief, = (PACKAGE / "sources" / name).glob("*.md")
            self.assertEqual(hashlib.sha256(brief.read_bytes()).hexdigest(), expected)

    def test_zip_import_preserves_fingerprint_and_output_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "cooperbench.zip"
            with zipfile.ZipFile(archive, "w") as out:
                for file in PACKAGE.rglob("*"):
                    if file.is_file():
                        out.write(file, file.relative_to(PACKAGE).as_posix())
            imported = import_zip(archive, root / "catalog")
            self.assertEqual(imported.name, "cooperbench-v1_0_0")
            self.assertEqual(stat.S_IMODE(imported.stat().st_mode), 0o700)
            self.assertEqual(load_template(imported), load_template(PACKAGE))
            self.assertTrue((imported / "channels/engineering/output").is_dir())

    def test_initialize_and_trace_export(self):
        from test_scenario import World

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            run_dir = root / "runs/CooperBenchTest"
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
                initialize(c, PACKAGE)
                state = c.registry.read()
                by_name = {a["name"]: aid for aid, a in state["agents"].items()}
                deva, devb = by_name["DevA"], by_name["DevB"]
                eng_cid = next(cid for cid, ch in state["channels"].items() if ch["name"] == "engineering")
                self.assertTrue((c.env.paths(eng_cid).channel_dir / "output").is_dir())

                task_a = next(t for t in state["tasks"].values() if t["eligible"] == ["agent:DevA"])
                task_b = next(t for t in state["tasks"].values() if t["eligible"] == ["agent:DevB"])
                with self.assertRaises(RegistryError):
                    c.transition_task(task_a["id"], devb, "claim")
                c.transition_task(task_a["id"], deva, "claim")
                c.transition_task(task_b["id"], devb, "claim")
                c.transition_task(task_a["id"], deva, "complete")
                c.transition_task(task_b["id"], devb, "complete")

                c.observer.close()
                observer_closed = True
                merged, _ = export_snapshot(run_dir, collector=lambda *a, **k: {})
                event_types = {ev["type"] for ev in merged["events"]}
                self.assertTrue({"registry.snapshot", "task.state_changed"} <= event_types)
            finally:
                if not observer_closed:
                    c.observer.close()
                c.registry.close()
