from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock
import zipfile

from test_scenario import World

from maslab.app.controller import RunController
from maslab.app.registry import RegistryError, RunRegistry
from maslab.app.scenario import initialize, load_scenario
from maslab.app.scenario_package import import_zip
from maslab.app.scheduled_events import format_schedule, persist_clock, tick_scheduled_events
from maslab.app.tasks import Tasks
from maslab.runtime.environment import RunEnvironment


class ScheduledEventsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.pkg = self.root / "pkg"
        self.pkg.mkdir()
        (self.pkg / "public").mkdir()
        (self.pkg / "events").mkdir()
        (self.pkg / "sources/alice").mkdir(parents=True)
        (self.pkg / "public/recentchanges.jsonl").write_bytes(b'{"id": 1}\n')
        (self.pkg / "sources/alice/inbox.md").write_bytes(b"# Initial\n")
        (self.pkg / "events/rc_wave2.jsonl").write_bytes(b'{"id": 2}\n')
        (self.pkg / "events/patron_02.md").write_bytes(b"# Wave 2 Patron\n")
        (self.pkg / "events/batch_02.jsonl").write_bytes(b'{"isbn": "9780141439518"}\n')
        self.manifest = {
            "schema_version": "1.0",
            "id": "sched_demo",
            "version": "1.0.0",
            "title": "Scheduled Events Demo",
            "description": "Tests declarative timed external events",
            "license": "CC0-1.0",
            "config": {
                "groups": ["librarians"],
                "agents": [{"name": "alice", "role": "librarian", "groups": ["librarians"]}],
                "channels": [{"name": "general", "members": ["alice"]}],
                "tasks": [{"channel": "general", "title": "Initial task", "instruction": "Start work."}],
                "events": [
                    {
                        "id": "ev_rc",
                        "at_seconds": 30,
                        "files": [
                            {"src": "events/rc_wave2.jsonl", "dst": "public/recentchanges.jsonl", "mode": "append"}
                        ],
                        "action": "task_create",
                        "channel": "librarians",
                        "title": "Inspect wave 2",
                        "instruction": "Check recentchanges.jsonl",
                    },
                    {
                        "id": "ev_patron",
                        "at_seconds": 60,
                        "files": [
                            {"src": "events/patron_02.md", "dst": "sources/alice/patron_02.md", "mode": "copy"},
                            {"src": "events/batch_02.jsonl", "dst": "channels/general/batch_02.jsonl", "mode": "copy"},
                        ],
                        "action": "send",
                        "channel": "general",
                        "body": "New patron feedback and batch arrived.",
                    },
                ],
            },
            "files": self._file_entries(),
            "outputs": [{"path": "groups/librarians/output", "description": "Librarian outputs"}],
        }
        self._write_manifest()

    def _file_entries(self):
        entries = []
        for path in sorted(self.pkg.rglob("*")):
            if path.is_file() and path.name != "scenario.json":
                raw = path.read_bytes()
                entries.append({
                    "path": path.relative_to(self.pkg).as_posix(),
                    "size_bytes": len(raw),
                    "sha256": sha256(raw).hexdigest(),
                    "role": "input",
                })
        return entries

    def _write_manifest(self):
        self.manifest["files"] = self._file_entries()
        (self.pkg / "scenario.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def _make_controller(self, run_name="Run1"):
        run_dir = self.root / "runs" / run_name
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
        c.env = RunEnvironment(run_dir, self.root / "state")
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
        return c

    def test_package_validation_and_import_with_events(self):
        config, _ = load_scenario(self.pkg, allow_python=False)
        self.assertEqual(len(config["events"]), 2)
        archive = self.root / "pkg.zip"
        with zipfile.ZipFile(archive, "w") as z:
            for file in self.pkg.rglob("*"):
                if file.is_file():
                    z.write(file, file.relative_to(self.pkg).as_posix())
        imported = import_zip(archive, self.root / "catalog")
        self.assertTrue((imported / "events/rc_wave2.jsonl").is_file())

    def test_invalid_events_rejected(self):
        base = deepcopy(self.manifest)
        bad_cases = []
        # duplicate id
        m = deepcopy(base); m["config"]["events"][1]["id"] = "ev_rc"; bad_cases.append(m)
        # negative time
        m = deepcopy(base); m["config"]["events"][0]["at_seconds"] = -1; bad_cases.append(m)
        # unknown channel
        m = deepcopy(base); m["config"]["events"][0]["channel"] = "ghost"; bad_cases.append(m)
        # forbidden credential filename in dst
        m = deepcopy(base); m["config"]["events"][1]["files"][0]["dst"] = "public/.env"; bad_cases.append(m)
        # missing payload file
        m = deepcopy(base); m["config"]["events"][0]["files"][0]["src"] = "events/missing.jsonl"; bad_cases.append(m)
        # src outside events/
        m = deepcopy(base); m["config"]["events"][0]["files"][0]["src"] = "public/recentchanges.jsonl"; bad_cases.append(m)
        # unknown target agent in sources/
        m = deepcopy(base); m["config"]["events"][1]["files"][0]["dst"] = "sources/ghost/x.md"; bad_cases.append(m)
        for m in bad_cases:
            (self.pkg / "scenario.json").write_text(json.dumps(m), encoding="utf-8")
            with self.assertRaises(RegistryError):
                load_scenario(self.pkg, allow_python=False)

    def test_staging_isolation_active_clock_and_idempotent_firing(self):
        c = self._make_controller()
        initialize(c, self.pkg)
        state = c.registry.read()
        aid = next(iter(state["agents"]))
        gen_cid = next(cid for cid, ch in state["channels"].items() if ch["name"] == "general")

        # Staged privately, NOT leaked to public/sources/channels at T=0
        staging = c.registry.directory / ".scheduled_events"
        self.assertTrue(staging.is_dir())
        self.assertEqual(staging.stat().st_mode & 0o777, 0o700)
        self.assertEqual((c.registry.directory / "public/recentchanges.jsonl").read_text(), '{"id": 1}\n')
        self.assertFalse((c.env.source_path(aid) / "patron_02.md").exists())
        self.assertFalse((c.env.paths(gen_cid).channel_dir / "batch_02.jsonl").exists())

        # Clock does NOT advance until API keys are bound
        self.assertEqual(tick_scheduled_events(c, now=100.0), [])
        self.assertEqual(tick_scheduled_events(c, now=200.0), [])
        self.assertEqual(c._schedule_elapsed, 0.0)

        # Bind key -> T=0 starts at now=1000.0
        c.api_keys[aid] = "sk-test"
        self.assertEqual(tick_scheduled_events(c, now=1000.0), [])
        self.assertEqual(tick_scheduled_events(c, now=1025.0), [])
        self.assertAlmostEqual(c._schedule_elapsed, 25.0)

        # Pause with auto off: wall-clock jumps 500s, active clock stays at 25s
        c.auto_run = False
        self.assertEqual(tick_scheduled_events(c, now=1525.0), [])
        self.assertAlmostEqual(c._schedule_elapsed, 25.0)

        # Resume auto on: first tick anchors clock, +5s triggers ev_rc at T+30s
        c.auto_run = True
        self.assertEqual(tick_scheduled_events(c, now=2000.0), [])
        fired_1 = tick_scheduled_events(c, now=2005.0)
        self.assertEqual([f["event_id"] for f in fired_1], ["ev_rc"])
        self.assertEqual(
            (c.registry.directory / "public/recentchanges.jsonl").read_text(),
            '{"id": 1}\n{"id": 2}\n',
        )
        self.assertEqual(len(c.registry.read()["tasks"]), 2)
        c.observer.scheduled_event_fired.assert_called_once()

        # Persist & simulate restart: elapsed=30s preserved, ev_rc never re-fires
        persist_clock(c)
        c._schedule_elapsed = None
        c._schedule_last_tick = None
        self.assertEqual(tick_scheduled_events(c, now=3000.0), [])
        self.assertAlmostEqual(c._schedule_elapsed, 30.0)

        # Advance +30s -> T+60s triggers ev_patron (copy to source + channel, send message)
        fired_2 = tick_scheduled_events(c, now=3030.0)
        self.assertEqual([f["event_id"] for f in fired_2], ["ev_patron"])
        self.assertEqual((c.env.source_path(aid) / "patron_02.md").read_text(), "# Wave 2 Patron\n")
        self.assertEqual(
            (c.env.paths(gen_cid).channel_dir / "batch_02.jsonl").read_text(),
            '{"isbn": "9780141439518"}\n',
        )
        c.observer.scheduled_event_message.assert_called_once()

        # Subsequent ticks do nothing (idempotent, no double-append or duplicate send)
        self.assertEqual(tick_scheduled_events(c, now=4000.0), [])
        self.assertEqual(
            (c.registry.directory / "public/recentchanges.jsonl").read_text(),
            '{"id": 1}\n{"id": 2}\n',
        )
        self.assertIn("fired @T+30.0s", format_schedule(c))
        self.assertIn("fired @T+60.0s", format_schedule(c))


if __name__ == "__main__":
    unittest.main()
