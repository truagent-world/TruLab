import io
import json
import os
from pathlib import Path
import socket
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from test_scenario import World

from maslab.app.controller import RunController
from maslab.app.observability import Observer
from maslab.app.registry import RegistryError, RunRegistry
from maslab.app.report import generate_report
from maslab.app.scenario import initialize, load_scenario
from maslab.app.scheduled_events import tick_scheduled_events
from maslab.app.tasks import Tasks
from maslab.app.trace import Trace
from maslab.app.world_tools import WorldError
from maslab.runtime import tools as rt_tools
from maslab.runtime.environment import RunEnvironment
from maslab.runtime.tools import Handler, LIMIT, TaskServer, main as tools_main


SAMPLE_HANDLER = '''
import sqlite3
from pathlib import Path
from maslab.app.world_tools import WorldError

class DemoWorld:
    def __init__(self, db_path, run_dir, config):
        self.db_path = Path(db_path)

    def on_initialize(self):
        con = sqlite3.connect(self.db_path)
        try:
            con.execute("CREATE TABLE IF NOT EXISTS items (id TEXT PRIMARY KEY, val TEXT, rev INTEGER NOT NULL)")
            con.execute("INSERT OR IGNORE INTO items (id, val, rev) VALUES ('k1', 'init', 1)")
            con.commit()
        finally:
            con.close()

    def prompt_summary(self):
        return "Demo SQLite world: ops get_item / update_item / ingest."

    def help(self, actor):
        return {"actor": actor["name"], "ops": ["get_item", "update_item"]}

    def dispatch(self, actor, op, params):
        if op == "get_item":
            con = sqlite3.connect(self.db_path)
            try:
                row = con.execute("SELECT id, val, rev FROM items WHERE id=?", (params["id"],)).fetchone()
            finally:
                con.close()
            if not row:
                raise WorldError("NOT_FOUND", "missing item")
            return {"id": row[0], "val": row[1], "rev": row[2], "_audit": {"mutated": False, "target_keys": [row[0]]}}
        if op == "update_item":
            if actor["name"] != "alice" and not actor.get("is_system"):
                raise WorldError("FORBIDDEN", "only alice can update")
            con = sqlite3.connect(self.db_path)
            try:
                row = con.execute("SELECT rev FROM items WHERE id=?", (params["id"],)).fetchone()
                if not row:
                    raise WorldError("NOT_FOUND", "missing item")
                if row[0] != params.get("expected_rev"):
                    raise WorldError("CONFLICT", "stale revision", details={"current_rev": row[0]})
                new_rev = row[0] + 1
                con.execute("UPDATE items SET val=?, rev=? WHERE id=?", (params["val"], new_rev, params["id"]))
                con.commit()
            finally:
                con.close()
            return {"id": params["id"], "val": params["val"], "rev": new_rev, "_audit": {"mutated": True, "target_keys": [params["id"]]}}
        if op == "ingest":
            if not actor.get("is_system"):
                raise WorldError("FORBIDDEN", "system only")
            text = Path(params["payload_path"]).read_text(encoding="utf-8").strip()
            con = sqlite3.connect(self.db_path)
            try:
                con.execute("INSERT OR IGNORE INTO items (id, val, rev) VALUES ('ev1', ?, 1)", (text,))
                con.commit()
            finally:
                con.close()
            return {"ingested": text, "_audit": {"mutated": True, "target_keys": ["ev1"]}}
        raise WorldError("BAD_REQUEST", f"unknown op {op}")

def create_handler(db_path, run_dir, config):
    return DemoWorld(db_path, run_dir, config)
'''


class WorldToolsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.template = self.root / "template"
        (self.template / "world").mkdir(parents=True)
        (self.template / "events").mkdir(parents=True)
        (self.template / "world/handler.py").write_text(SAMPLE_HANDLER, encoding="utf-8")
        sqlite3.connect(self.template / "world/demo.sqlite").close()
        (self.template / "events/wave.txt").write_text("from-event", encoding="utf-8")
        self.manifest = {
            "schema_version": "1.0",
            "id": "demo_world",
            "version": "1.0.0",
            "title": "Demo World",
            "description": "Generic writable SQLite world test",
            "license": "CC0-1.0",
            "config": {
                "groups": ["team"],
                "agents": [
                    {"name": "alice", "role": "editor", "groups": ["team"]},
                    {"name": "bob", "role": "viewer", "groups": ["team"]},
                ],
                "channels": [{"name": "room", "group": "team", "members": ["alice", "bob"]}],
                "tasks": [{"channel": "room", "title": "Work", "instruction": "Use world tool."}],
                "world": {
                    "handler": "world/handler.py",
                    "db": "world/demo.sqlite",
                    "description": "Demo SQLite",
                },
                "events": [
                    {
                        "id": "ev_ingest",
                        "at_seconds": 30.0,
                        "action": "send",
                        "channel": "room",
                        "body": "Wave ingested.",
                        "world_calls": [{"op": "ingest", "payload_src": "events/wave.txt"}],
                    }
                ],
            },
            "files": [],
            "outputs": [{"path": "channels/room/output", "description": "Outputs"}],
        }
        (self.template / "scenario.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def _make_controller(self, run_dir: Path):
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
        c.env = RunEnvironment(run_dir, self.root / "state")
        c.env.ensure_group = lambda gid: (run_dir / "groups" / gid).mkdir(parents=True, exist_ok=True)

        def ensure_channels(items, force=False):
            (run_dir / "public").mkdir(exist_ok=True)
            for cid, _ in items:
                c.env.paths(cid).channel_dir.mkdir(parents=True, exist_ok=True)

        c.env.ensure_channels = ensure_channels
        c.env.check_source_originals = Mock()
        c.env.sync_files = Mock()
        for name in ["ensure_agent", "grant_channel", "grant_group", "revoke_group", "revoke_channel", "stop_agent"]:
            setattr(c.env, name, Mock())
        c.trace = Trace(run_dir / "events.jsonl", recover=True)
        c.observer = Observer(c.registry)
        c.trace.on_append = c.observer.legacy
        c.tasks = Tasks(c.registry, c.client, c.require_member, c.trace)
        c._note = Mock()
        c.reload()
        return c

    def test_stage_socket_cli_rbac_conflict_scheduled_world_call_and_report(self):
        load_scenario(self.template, allow_python=False)
        run_dir = self.root / "runs/DemoRun"
        c = self._make_controller(run_dir)
        initialize(c, self.template)

        # World directory is private (0700) and handler+db staged cleanly
        self.assertEqual((run_dir / "world").stat().st_mode & 0o777, 0o700)
        self.assertEqual((run_dir / "world/demo.sqlite").stat().st_mode & 0o777, 0o600)

        state = c.registry.read()
        alice_id = next(aid for aid, a in state["agents"].items() if a["name"] == "alice")
        bob_id = next(aid for aid, a in state["agents"].items() if a["name"] == "bob")

        # Exercise real Handler + peer_uid + tools.py world CLI over AF_UNIX socketpair
        # (works both in restricted macOS sandboxes and Linux hosts)
        current_actor = {"aid": alice_id}
        fake_server = SimpleNamespace(
            identify=lambda _uid: current_actor["aid"],
            dispatch=c.tool_dispatch,
        )

        def pair_request(_path, payload):
            s_sock, c_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
            t = threading.Thread(target=Handler, args=(s_sock, "", fake_server), daemon=True)
            t.start()
            try:
                c_sock.settimeout(10)
                c_sock.sendall((json.dumps(payload) + "\n").encode())
                with c_sock.makefile("rb") as reader:
                    return json.loads(reader.readline(LIMIT + 1))
            finally:
                c_sock.close()
                t.join(timeout=5)
                s_sock.close()

        def cli(argv, stdin_text=""):
            with (
                patch.object(rt_tools, "request", side_effect=pair_request),
                patch("sys.stdout", new_callable=io.StringIO) as out,
                patch("sys.stdin", io.StringIO(stdin_text)),
            ):
                rc = tools_main([str(run_dir / "tools.sock"), *argv])
            return rc, json.loads(out.getvalue())

        rc, res = cli(["world", "help"])
        self.assertEqual(rc, 0)
        self.assertEqual(res["result"]["actor"], "alice")

        # Bob is rejected with structured FORBIDDEN code
        current_actor["aid"] = bob_id
        rc, res = cli(["world", "update_item", "--params", json.dumps({"id": "k1", "expected_rev": 1, "val": "x"})])
        self.assertEqual(rc, 1)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "FORBIDDEN")

        # Alice stale rev -> CONFLICT with details.current_rev
        current_actor["aid"] = alice_id
        rc, res = cli(["world", "update_item", "--params", json.dumps({"id": "k1", "expected_rev": 99, "val": "x"})])
        self.assertEqual(rc, 1)
        self.assertEqual(res["code"], "CONFLICT")
        self.assertEqual(res["details"]["current_rev"], 1)

        # Alice valid update via stdin --params-file -
        rc, res = cli(
            ["world", "update_item", "--params-file", "-"],
            stdin_text=json.dumps({"id": "k1", "expected_rev": 1, "val": "updated"}),
        )
        self.assertEqual(rc, 0)
        self.assertEqual(res["result"]["rev"], 2)

        # Scheduled event injects world_calls as system idempotently
        for aid in state["agents"]:
            c.api_keys[aid] = "sk-test"
        self.assertEqual(tick_scheduled_events(c, now=100.0), [])
        fired = tick_scheduled_events(c, now=135.0)
        self.assertEqual([e["event_id"] for e in fired], ["ev_ingest"])
        self.assertEqual(fired[0]["world_calls"], ["ingest"])
        rc, res = cli(["world", "get_item", "--params", json.dumps({"id": "ev1"})])
        self.assertEqual(rc, 0)
        self.assertEqual(res["result"]["val"], "from-event")

        # Report captures world_tool_call counts and error-code breakdown
        c.observer.close()
        rep = generate_report(run_dir).read_text(encoding="utf-8")
        self.assertIn("世界工具调用总数", rep)
        self.assertIn("世界状态写入成功", rep)
        self.assertIn("CONFLICT:1", rep)
        self.assertIn("FORBIDDEN:1", rep)

        # Canonical trace recorded world.tool_called events
        canonical = [json.loads(ln) for ln in (run_dir / "trace/controller.events.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
        world_evs = [e for e in canonical if e.get("type") == "world.tool_called"]
        self.assertGreaterEqual(len(world_evs), 5)

    def test_invalid_world_config_and_world_calls_without_world_rejected(self):
        # Traversal in world.handler
        bad = json.loads((self.template / "scenario.json").read_text(encoding="utf-8"))
        bad["config"]["world"]["handler"] = "../escape.py"
        (self.template / "scenario.json").write_text(json.dumps(bad), encoding="utf-8")
        with self.assertRaises(RegistryError):
            load_scenario(self.template, allow_python=False)

        # world_calls declared when config.world is absent
        bad2 = json.loads(json.dumps(self.manifest))
        bad2["config"].pop("world")
        (self.template / "scenario.json").write_text(json.dumps(bad2), encoding="utf-8")
        with self.assertRaisesRegex(RegistryError, "未声明 config.world"):
            load_scenario(self.template, allow_python=False)

    def test_task_server_unix_socket_roundtrip(self):
        run_dir = self.root / "runs/SockRun"
        c = self._make_controller(run_dir)
        initialize(c, self.template)
        state = c.registry.read()
        alice_id = next(aid for aid, a in state["agents"].items() if a["name"] == "alice")
        sock_path = run_dir / "tools.sock"
        server = TaskServer(sock_path, lambda _uid: alice_id, c.tool_dispatch)
        self.addCleanup(server.close)
        try:
            with patch("sys.stdout", new_callable=io.StringIO) as out:
                rc = tools_main([str(sock_path), "world", "help"])
        except PermissionError as exc:
            self.skipTest(f"OS sandbox restricts AF_UNIX connect(): {exc}")
        self.assertEqual(rc, 0)
        res = json.loads(out.getvalue())
        self.assertTrue(res["ok"])
        self.assertEqual(res["result"]["actor"], "alice")


if __name__ == "__main__":
    unittest.main()
