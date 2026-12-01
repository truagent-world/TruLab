from copy import deepcopy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock
import zipfile

from test_scenario import World

from maslab.app.controller import RunController
from maslab.app.events import (
    STAGING_DIR,
    close_event_observers,
    format_events,
    has_pending_blocking_events,
    persist_clock,
    tick_events,
)
from maslab.app.registry import RegistryError, RunRegistry
from maslab.app.scenario import initialize, load_scenario
from maslab.app.scenario_package import import_zip
from maslab.app.tasks import Tasks
from maslab.runtime.environment import RunEnvironment


WORLD_OBSERVER_SRC = '''
class EventProbeWorld:
    def __init__(self, run_dir):
        self.run_dir = run_dir
        self.ready = False

    def dispatch(self, actor, op, params):
        if op == "is_ready":
            return {"matched": self.ready}
        if op == "set_ready":
            if not actor.get("is_system"):
                raise RuntimeError("forbidden")
            self.ready = bool(params.get("value", True))
            return {"ready": self.ready, "_audit": {"mutated": True, "target_keys": ["ready"]}}
        raise RuntimeError("unknown op")

def create_handler(store=None, run_dir=None, config=None):
    return EventProbeWorld(run_dir)
'''


class EventsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.pkg = self.root / "pkg"
        self.pkg.mkdir()
        (self.pkg / "public").mkdir()
        (self.pkg / "events").mkdir()
        (self.pkg / "world").mkdir()
        (self.pkg / "sources/alice").mkdir(parents=True)
        (self.pkg / "public/recentchanges.jsonl").write_bytes(b'{"id": 1}\n')
        (self.pkg / "sources/alice/inbox.md").write_bytes(b"# Initial\n")
        (self.pkg / "events/rc_wave2.jsonl").write_bytes(b'{"id": 2}\n')
        (self.pkg / "events/patron_02.md").write_bytes(b"# Wave 2 Patron\n")
        (self.pkg / "events/batch_02.jsonl").write_bytes(b'{"isbn": "9780141439518"}\n')
        (self.pkg / "world/handler.py").write_text(WORLD_OBSERVER_SRC, encoding="utf-8")
        self.manifest = {
            "schema_version": "2.0",
            "id": "events_demo",
            "version": "2.0.0",
            "title": "Unified Events Demo",
            "description": "Tests declarative Trigger x Action[] events",
            "license": "CC0-1.0",
            "config": {
                "world": {
                    "handler": "world/handler.py",
                    "description": "Event probe world",
                },
                "groups": ["librarians"],
                "agents": [{"name": "alice", "role": "librarian", "groups": ["librarians"]}],
                "channels": [
                    {"name": "general", "groups": ["librarians"], "wake_mode": "all"},
                    {"name": "librarians", "groups": ["librarians"], "wake_mode": "all"},
                ],
                "tasks": [{"channel": "general", "title": "Initial task", "instruction": "Start work."}],
                "events": [
                    {
                        "id": "ev_rc",
                        "trigger": {"type": "at", "seconds": 30},
                        "actions": [
                            {"type": "file_write", "src": "events/rc_wave2.jsonl", "dst": "public/recentchanges.jsonl", "mode": "append"},
                            {"type": "task_create", "channel": "librarians", "title": "Inspect wave 2", "instruction": "Check recentchanges.jsonl"},
                        ],
                    },
                    {
                        "id": "ev_patron",
                        "trigger": {"type": "at", "seconds": 60},
                        "actions": [
                            {"type": "file_write", "src": "events/patron_02.md", "dst": "sources/alice/patron_02.md", "mode": "copy"},
                            {"type": "file_write", "src": "events/batch_02.jsonl", "dst": "channels/general/batch_02.jsonl", "mode": "copy"},
                            {"type": "message_send", "channel": "general", "body": "New patron feedback and batch arrived."},
                        ],
                    },
                ],
            },
            "outputs": [{"path": "channels/librarians/output", "description": "Librarian outputs"}],
        }
        self._write_manifest()

    def _write_manifest(self):
        (self.pkg / "scenario.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def _make_controller(self, run_name="Run1"):
        run_dir = self.root / "runs" / run_name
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
        c._last_activity_at = 0.0
        c.env = RunEnvironment(run_dir, self.root / "state")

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
        for name in ["ensure_agent", "grant_channel", "revoke_channel", "stop_agent"]:
            setattr(c.env, name, Mock())
        c.tasks = Tasks(c.registry, c.client, c.require_member, actor_resolver=c._actor_for, world_checker=c.check_world)
        c.trace = Mock()
        c.observer = Mock()
        c._note = Mock()
        c.reload()
        return c

    def test_package_validation_and_import_with_events(self):
        config, _ = load_scenario(self.pkg)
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
        m = deepcopy(base); m["config"]["events"][0]["trigger"]["seconds"] = -1; bad_cases.append(m)
        # unknown channel in task_create
        m = deepcopy(base); m["config"]["events"][0]["actions"][1]["channel"] = "ghost"; bad_cases.append(m)
        # forbidden credential filename in dst
        m = deepcopy(base); m["config"]["events"][1]["actions"][0]["dst"] = "public/.env"; bad_cases.append(m)
        # missing payload file
        m = deepcopy(base); m["config"]["events"][0]["actions"][0]["src"] = "events/missing.jsonl"; bad_cases.append(m)
        # src outside events/
        m = deepcopy(base); m["config"]["events"][0]["actions"][0]["src"] = "public/recentchanges.jsonl"; bad_cases.append(m)
        # unknown target agent in sources/
        m = deepcopy(base); m["config"]["events"][1]["actions"][0]["dst"] = "sources/ghost/x.md"; bad_cases.append(m)
        # world trigger without world configured
        m = deepcopy(base); m["config"].pop("world"); m["config"]["events"][0]["trigger"] = {"type": "world", "op": "is_ready"}; bad_cases.append(m)
        # task trigger without declared state or phase
        m = deepcopy(base); m["config"]["events"][0]["trigger"] = {"type": "task", "channel": "general"}; bad_cases.append(m)
        # task trigger with undeclared state
        m = deepcopy(base); m["config"]["events"][0]["trigger"] = {"type": "task", "state": "archived"}; bad_cases.append(m)
        for idx, m in enumerate(bad_cases):
            with self.subTest(case=idx):
                (self.pkg / "scenario.json").write_text(json.dumps(m), encoding="utf-8")
                with self.assertRaises(RegistryError):
                    load_scenario(self.pkg)

    def test_staging_isolation_active_clock_and_idempotent_firing(self):
        c = self._make_controller()
        initialize(c, self.pkg)
        state = c.registry.read()
        aid = next(iter(state["agents"]))
        gen_cid = next(cid for cid, ch in state["channels"].items() if ch["name"] == "general")

        staging = c.registry.directory / STAGING_DIR
        self.assertTrue(staging.is_dir())
        self.assertEqual(staging.stat().st_mode & 0o777, 0o700)
        self.assertEqual((c.registry.directory / "public/recentchanges.jsonl").read_text(), '{"id": 1}\n')
        self.assertFalse((c.env.source_path(aid) / "patron_02.md").exists())
        self.assertFalse((c.env.paths(gen_cid).channel_dir / "batch_02.jsonl").exists())
        self.assertTrue(has_pending_blocking_events(state))

        # Clock does NOT advance until API keys are bound
        self.assertEqual(tick_events(c, now=100.0), [])
        self.assertEqual(tick_events(c, now=200.0), [])
        self.assertEqual(c._schedule_elapsed, 0.0)

        # Bind key -> T=0 starts at now=1000.0
        c.api_keys[aid] = "sk-test"
        self.assertEqual(tick_events(c, now=1000.0), [])
        self.assertEqual(tick_events(c, now=1025.0), [])
        self.assertAlmostEqual(c._schedule_elapsed, 25.0)

        # Pause with auto off: wall-clock jumps 500s, active clock stays at 25s
        c.auto_run = False
        self.assertEqual(tick_events(c, now=1525.0), [])
        self.assertAlmostEqual(c._schedule_elapsed, 25.0)

        # Resume auto on: first tick anchors clock, +5s triggers ev_rc at T+30s
        c.auto_run = True
        self.assertEqual(tick_events(c, now=2000.0), [])
        fired_1 = tick_events(c, now=2005.0)
        self.assertEqual([f["event_id"] for f in fired_1], ["ev_rc"])
        self.assertEqual(
            (c.registry.directory / "public/recentchanges.jsonl").read_text(),
            '{"id": 1}\n{"id": 2}\n',
        )
        self.assertEqual(len(c.registry.read()["tasks"]), 2)
        c.observer.event_fired.assert_called_once()

        # Persist & simulate restart: elapsed=30s preserved, ev_rc never re-fires
        persist_clock(c)
        c._schedule_elapsed = None
        c._schedule_last_tick = None
        self.assertEqual(tick_events(c, now=3000.0), [])
        self.assertAlmostEqual(c._schedule_elapsed, 30.0)

        # Advance +30s -> T+60s triggers ev_patron (copy to source + channel, send message)
        fired_2 = tick_events(c, now=3030.0)
        self.assertEqual([f["event_id"] for f in fired_2], ["ev_patron"])
        self.assertEqual((c.env.source_path(aid) / "patron_02.md").read_text(), "# Wave 2 Patron\n")
        self.assertEqual(
            (c.env.paths(gen_cid).channel_dir / "batch_02.jsonl").read_text(),
            '{"isbn": "9780141439518"}\n',
        )
        c.observer.event_message.assert_called_once()
        self.assertFalse(has_pending_blocking_events(c.registry.read()))

        # Subsequent ticks do nothing (idempotent)
        self.assertEqual(tick_events(c, now=4000.0), [])
        self.assertEqual(
            (c.registry.directory / "public/recentchanges.jsonl").read_text(),
            '{"id": 1}\n{"id": 2}\n',
        )
        summary = format_events(c)
        self.assertIn("fired x1 @T+30.0s", summary)
        self.assertIn("fired x1 @T+60.0s", summary)

    def test_world_and_task_triggers_non_blocking_silent_polling_and_step_checkpoint(self):
        self.manifest["config"]["events"] = [
            {
                "id": "ev_world_cond",
                "trigger": {"type": "world", "op": "is_ready"},
                "actions": [
                    {"type": "file_write", "src": "events/patron_02.md", "dst": "channels/general/patron.md"},
                    {"type": "message_send", "channel": "general", "body": "World predicate matched."},
                ],
            },
            {
                "id": "ev_task_done",
                "trigger": {"type": "task", "channel": "general", "phase": "terminal"},
                "max_fires": 2,
                "cooldown_seconds": 5.0,
                "actions": [
                    {"type": "world_call", "op": "set_ready", "params": {"value": True}},
                    {"type": "message_send", "channel": "librarians", "body": "Task completed -> ready set."},
                ],
            },
        ]
        self._write_manifest()
        c = self._make_controller("Run2")
        initialize(c, self.pkg)
        state = c.registry.read()
        aid = next(iter(state["agents"]))
        c.api_keys[aid] = "sk-test"

        # world & task triggers default to blocking=False
        self.assertFalse(has_pending_blocking_events(state))

        # Silent polling of world trigger must NOT update _last_activity_at or emit service_resource_call
        c._last_activity_at = 42.0
        self.assertEqual(tick_events(c, now=100.0), [])
        self.assertEqual(tick_events(c, now=110.0), [])
        self.assertEqual(c._last_activity_at, 42.0)
        c.observer.service_resource_call.assert_not_called()

        # Simulate crash between step 0 (world_call) and step 1 (message_send) when task completes
        tid = next(iter(state["tasks"]))
        c.transition_task(tid, aid, "claim")
        c.transition_task(tid, aid, "complete")

        orig_post = c.client.post_message
        c.client.post_message = Mock(side_effect=RuntimeError("transient net error"))
        try:
            with self.assertRaises(RuntimeError):
                tick_events(c, now=115.0)
        finally:
            c.client.post_message = orig_post
        # Step 0 already persisted in operations & mutated world.ready=True
        self.assertTrue(c.check_world("is_ready"))
        op_entry = c.registry.read()["operations"]["event:ev_task_done:1"]
        self.assertEqual(op_entry["completed_steps"], 1)

        # Resume tick: finishes ev_task_done without re-running step 0, and triggers ev_world_cond!
        c.observer.service_resource_call.reset_mock()
        resumed = tick_events(c, now=116.0)
        self.assertEqual([e["event_id"] for e in resumed], ["ev_world_cond", "ev_task_done"])
        # Only ev_task_done step 0 wasn't re-run, so service_resource_call stayed 0 during resume!
        c.observer.service_resource_call.assert_not_called()
        gen_cid = next(cid for cid, ch in state["channels"].items() if ch["name"] == "general")
        self.assertTrue((c.env.paths(gen_cid).channel_dir / "patron.md").is_file())

    def test_declarative_file_triggers_and_validation(self):
        # 1. Validation rejects unsafe / invalid file trigger configurations
        bad_triggers = [
            {"type": "file", "path": "../secret.txt"},
            {"type": "file", "path": "world/openlibrary.sqlite"},
            {"type": "file", "path": "channels/ghost/file.md"},
            {"type": "file", "path": "sources/ghost/file.md"},
            {"type": "file", "path": "public/a.txt", "exists": "yes"},
            {"type": "file", "path": "public/a.txt", "contains": ""},
            {"type": "file", "path": "public/a.txt", "regex": "["},
            {"type": "file", "path": "public/a.txt", "regex_flags": ["ignorecase"]},
            {"type": "file", "path": "public/a.txt", "regex": "ok", "regex_flags": ["unknown"]},
            {"type": "file", "path": "public/a.txt", "min_bytes": -1},
            {"type": "file", "path": "public/a.txt", "count_gte": 2},
            {"type": "file", "path": "public/a.txt", "exists": False, "contains": "abc"},
        ]
        for idx, trig in enumerate(bad_triggers):
            with self.subTest(bad_trigger=idx):
                m = deepcopy(self.manifest)
                m["config"].pop("world")
                m["config"]["events"] = [{
                    "id": "ev_bad_file",
                    "trigger": trig,
                    "actions": [{"type": "message_send", "channel": "general", "body": "hi"}],
                }]
                (self.pkg / "scenario.json").write_text(json.dumps(m), encoding="utf-8")
                with self.assertRaises(RegistryError):
                    load_scenario(self.pkg)

        # 2. Runtime checks across public/, channels/, and sources/ (no config.world)
        m = deepcopy(self.manifest)
        m["config"].pop("world")
        m["config"]["events"] = [
            {
                "id": "ev_pub_exists",
                "trigger": {"type": "file", "path": "public/ready.flag"},
                "actions": [{"type": "message_send", "channel": "general", "body": "ready.flag created"}],
            },
            {
                "id": "ev_ch_regex",
                "trigger": {
                    "type": "file",
                    "path": "channels/general/board.md",
                    "contains": "REQ-3B",
                    "regex": r"status\s*:\s*hold",
                    "regex_flags": ["ignorecase", "multiline"],
                    "count_gte": 2,
                    "min_bytes": 20,
                },
                "actions": [{"type": "message_send", "channel": "general", "body": "board matched"}],
            },
            {
                "id": "ev_src_absent",
                "trigger": {"type": "file", "path": "sources/alice/lock.txt", "exists": False},
                "actions": [{"type": "message_send", "channel": "librarians", "body": "lock absent"}],
            },
        ]
        (self.pkg / "scenario.json").write_text(json.dumps(m), encoding="utf-8")
        c = self._make_controller("RunFileTrig")
        # Use a separate source dir path that does NOT exist for alice initially to ensure polling is side-effect free
        orig_prepare = c.env.prepare_sources
        c.env.prepare_sources = Mock(side_effect=orig_prepare)
        initialize(c, self.pkg)
        c.env.prepare_sources.reset_mock()
        state = c.registry.read()
        aid = next(iter(state["agents"]))
        gen_cid = next(cid for cid, ch in state["channels"].items() if ch["name"] == "general")
        c.api_keys[aid] = "sk-test"
        self.assertFalse(has_pending_blocking_events(state))

        # Remove lock.txt? It wasn't created; ev_src_absent fires immediately while others wait
        c._last_activity_at = 99.0
        fired_0 = tick_events(c, now=100.0)
        self.assertEqual([e["event_id"] for e in fired_0], ["ev_src_absent"])
        # Polling did not call prepare_sources for absent file checks and did not touch _last_activity_at
        c.env.prepare_sources.assert_not_called()
        self.assertEqual(c._last_activity_at, 99.0)

        # Symlink target must be safely ignored (not followed)
        secret_outside = self.root / "outside.txt"
        secret_outside.write_text("secret", encoding="utf-8")
        (c.registry.directory / "public/ready.flag").symlink_to(secret_outside)
        self.assertEqual(tick_events(c, now=101.0), [])
        (c.registry.directory / "public/ready.flag").unlink()

        # Partial content (count_gte=1 < 2, or missing contains) does not fire ev_ch_regex
        board = c.env.paths(gen_cid).channel_dir / "board.md"
        board.write_text("REQ-3B status: HOLD\n", encoding="utf-8")
        self.assertEqual(tick_events(c, now=102.0), [])

        # Satisfy both ev_pub_exists and ev_ch_regex
        (c.registry.directory / "public/ready.flag").write_text("ok", encoding="utf-8")
        board.write_text("REQ-3B\nStatus: HOLD\nREQ-3B\nstatus: hold\n", encoding="utf-8")
        fired_1 = tick_events(c, now=103.0)
        self.assertEqual([e["event_id"] for e in fired_1], ["ev_pub_exists", "ev_ch_regex"])
        summary = format_events(c)
        self.assertIn("file(public/ready.flag)", summary)

    def test_event_observer_script_without_world_and_lifecycle(self):
        # Validation rejects invalid observer scripts
        bad_scripts = [
            "events/missing.py",
            "events/notes.txt",
            "public/recentchanges.jsonl",
            "../outside.py",
        ]
        for idx, script in enumerate(bad_scripts):
            with self.subTest(bad_script=idx):
                m = deepcopy(self.manifest)
                m["config"].pop("world")
                m["config"]["events"] = [{
                    "id": "ev_bad_obs",
                    "trigger": {"type": "observer", "script": script, "op": "check_x"},
                    "actions": [{"type": "message_send", "channel": "general", "body": "hi"}],
                }]
                (self.pkg / "scenario.json").write_text(json.dumps(m), encoding="utf-8")
                with self.assertRaises(RegistryError):
                    load_scenario(self.pkg)

        # Test all 3 observer interfaces: create_observer, EventObserver class, and module-level check()
        obs_factory = '''
from pathlib import Path
class _FactoryObs:
    closed = False
    def __init__(self, run_dir):
        self.run_dir = Path(run_dir)
    def check(self, op, params):
        if op == "flag_ready":
            return {"matched": (self.run_dir / "public" / params["name"]).is_file()}
        return {"matched": False}
    def close(self):
        (self.run_dir / "public/obs_closed.txt").write_text("closed", encoding="utf-8")
def create_observer(run_dir=None, config=None):
    return _FactoryObs(run_dir)
'''
        obs_class = '''
from pathlib import Path
class EventObserver:
    def __init__(self, run_dir=None, config=None):
        self.run_dir = Path(run_dir)
    def check(self, op, params):
        return (self.run_dir / "public" / params["name"]).is_file()
'''
        obs_fn = '''
from pathlib import Path
def check(run_dir, op, params):
    return {"ok": (Path(run_dir) / "public" / params["name"]).is_file()}
'''
        (self.pkg / "events/obs_factory.py").write_text(obs_factory, encoding="utf-8")
        (self.pkg / "events/obs_class.py").write_text(obs_class, encoding="utf-8")
        (self.pkg / "events/obs_fn.py").write_text(obs_fn, encoding="utf-8")

        m = deepcopy(self.manifest)
        m["config"].pop("world")
        m["config"]["events"] = [
            {
                "id": "ev_factory",
                "trigger": {"type": "observer", "script": "events/obs_factory.py", "op": "flag_ready", "params": {"name": "go.flag"}},
                "actions": [{"type": "message_send", "channel": "general", "body": "factory matched"}],
            },
            {
                "id": "ev_class",
                "trigger": {"type": "observer", "script": "events/obs_class.py", "op": "check", "params": {"name": "go.flag"}},
                "actions": [{"type": "message_send", "channel": "general", "body": "class matched"}],
            },
            {
                "id": "ev_fn",
                "trigger": {"type": "observer", "script": "events/obs_fn.py", "op": "check", "params": {"name": "go.flag"}},
                "actions": [{"type": "message_send", "channel": "general", "body": "fn matched"}],
            },
        ]
        (self.pkg / "scenario.json").write_text(json.dumps(m), encoding="utf-8")

        c = self._make_controller("RunObs")
        initialize(c, self.pkg)
        state = c.registry.read()
        aid = next(iter(state["agents"]))
        c.api_keys[aid] = "sk-test"

        # No world/ staged; observer scripts staged inside 0700 .events/ with 0600 mode
        self.assertFalse((c.registry.directory / "world").exists())
        staged_obs = c.registry.directory / STAGING_DIR / "obs_factory.py"
        self.assertTrue(staged_obs.is_file())
        self.assertEqual(staged_obs.stat().st_mode & 0o777, 0o600)
        self.assertFalse(has_pending_blocking_events(state))

        # Silent polling before flag exists
        c._last_activity_at = 77.0
        self.assertEqual(tick_events(c, now=100.0), [])
        self.assertEqual(c._last_activity_at, 77.0)
        c.observer.service_resource_call.assert_not_called()

        # Create trigger file -> all 3 observer types match
        (c.registry.directory / "public/go.flag").write_text("1", encoding="utf-8")
        fired = tick_events(c, now=105.0)
        self.assertEqual([e["event_id"] for e in fired], ["ev_factory", "ev_class", "ev_fn"])
        self.assertIn("observer(flag_ready)", format_events(c))

        # Cleanup closes cached observers
        close_event_observers(c)
        self.assertEqual((c.registry.directory / "public/obs_closed.txt").read_text(), "closed")


if __name__ == "__main__":
    unittest.main()
