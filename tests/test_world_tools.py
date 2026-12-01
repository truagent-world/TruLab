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
from maslab.app.events import tick_events
from maslab.app.observability import Observer
from maslab.app.registry import RegistryError, RunRegistry
from maslab.app.report import generate_report
from maslab.app.scenario import initialize, load_scenario
from maslab.app.tasks import Tasks
from maslab.app.trace import Trace
from maslab.app.world import CustomHandlerProvider, WorldGateway, stage_world
from maslab.app.world.mounts import (
    ReadOnlyMcpMount,
    ReadOnlyWebMount,
    _BoundaryRedirectHandler,
    validate_mounts_config,
)
from maslab.protocol.errors import WorldError
from maslab.runtime import tools as rt_tools
from maslab.runtime.environment import RunEnvironment
from maslab.runtime.tools import Handler, LIMIT, TaskServer, main as tools_main


SAMPLE_HANDLER = '''
from pathlib import Path
from maslab.protocol.errors import WorldError

class DemoWorld:
    def __init__(self, store, run_dir, config):
        self.store = store

    def on_initialize(self):
        with self.store.write_tx() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS items (id TEXT PRIMARY KEY, val TEXT, rev INTEGER NOT NULL)")
            conn.execute("INSERT OR IGNORE INTO items (id, val, rev) VALUES ('k1', 'init', 1)")

    def prompt_summary(self):
        return "Demo SQLite world: ops get_item / update_item / ingest."

    def help(self, actor):
        return {"ops": ["get_item", "update_item"]}

    def dispatch(self, actor, op, params):
        if op == "get_item":
            with self.store.read_tx() as conn:
                row = conn.execute("SELECT id, val, rev FROM items WHERE id=?", (params["id"],)).fetchone()
            if not row:
                raise WorldError("NOT_FOUND", "missing item")
            return {"id": row[0], "val": row[1], "rev": row[2], "_audit": {"mutated": False, "target_keys": [row[0]]}}
        if op == "update_item":
            if actor["name"] != "alice" and not actor.get("is_system"):
                raise WorldError("FORBIDDEN", "only alice can update")
            with self.store.write_tx() as conn:
                _, next_rev = self.store.guard_write(conn, "items", {"id": params["id"]}, params.get("expected_rev"), target_key=params["id"])
                conn.execute("UPDATE items SET val=?, rev=? WHERE id=?", (params["val"], next_rev, params["id"]))
            return {"id": params["id"], "val": params["val"], "rev": next_rev, "_audit": {"mutated": True, "target_keys": [params["id"]]}}
        if op == "ingest":
            if not actor.get("is_system"):
                raise WorldError("FORBIDDEN", "system only")
            text = Path(params["payload_path"]).read_text(encoding="utf-8").strip()
            with self.store.write_tx() as conn:
                conn.execute("INSERT OR IGNORE INTO items (id, val, rev) VALUES ('ev1', ?, 1)", (text,))
            return {"ingested": text, "_audit": {"mutated": True, "target_keys": ["ev1"]}}
        raise WorldError("BAD_REQUEST", f"unknown op {op}")

def create_handler(store, run_dir, config):
    return DemoWorld(store, run_dir, config)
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
        with sqlite3.connect(self.template / "world/demo.sqlite") as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS items (id TEXT PRIMARY KEY, val TEXT, rev INTEGER NOT NULL)")
            conn.execute("INSERT OR IGNORE INTO items (id, val, rev) VALUES ('k1', 'init', 1)")
        (self.template / "events/wave.txt").write_text("from-event", encoding="utf-8")
        self.manifest = {
            "schema_version": "2.0",
            "id": "demo_world",
            "version": "2.0.0",
            "title": "Demo World",
            "description": "Generic writable SQLite world test",
            "license": "CC0-1.0",
            "config": {
                "groups": ["team"],
                "agents": [
                    {"name": "alice", "role": "editor", "groups": ["team"]},
                    {"name": "bob", "role": "viewer", "groups": ["team"]},
                ],
                "channels": [{"name": "room", "groups": ["team"], "agents": ["alice", "bob"], "wake_mode": "all"}],
                "tasks": [{"channel": "room", "title": "Work", "instruction": "Use world tool."}],
                "world": {
                    "handler": "world/handler.py",
                    "database": {
                        "db": "world/demo.sqlite",
                        "tables": {
                            "items": {"concurrency": {"mode": "optimistic", "version_column": "rev"}},
                        },
                    },
                    "description": "Demo SQLite",
                },
                "events": [
                    {
                        "id": "ev_ingest",
                        "trigger": {"type": "at", "seconds": 30.0},
                        "actions": [
                            {"type": "world_call", "op": "ingest", "payload_src": "events/wave.txt"},
                            {"type": "message_send", "channel": "room", "body": "Wave ingested."},
                        ],
                    }
                ],
            },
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

        def ensure_channels(items, force=False):
            (run_dir / "public").mkdir(exist_ok=True)
            for cid, _ in items:
                c.env.paths(cid).channel_dir.mkdir(parents=True, exist_ok=True)

        c.env.ensure_channels = ensure_channels
        c.env.check_source_originals = Mock()
        c.env.sync_files = Mock()
        for name in ["ensure_agent", "grant_channel", "revoke_channel", "stop_agent"]:
            setattr(c.env, name, Mock())
        c.trace = Trace(run_dir / "events.jsonl", recover=True)
        c.observer = Observer(c.registry)
        c.trace.on_append = c.observer.legacy
        c.tasks = Tasks(c.registry, c.client, c.require_member, c.trace, actor_resolver=c._actor_for, world_checker=c.check_world)
        c._note = Mock()
        c.reload()
        return c

    def test_stage_socket_cli_rbac_conflict_scheduled_world_call_and_report(self):
        load_scenario(self.template)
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
        self.assertEqual(res["result"]["actor"]["name"], "alice")
        self.assertEqual(res["result"]["providers"]["handler"], {"ops": ["get_item", "update_item"]})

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
        self.assertEqual(tick_events(c, now=100.0), [])
        fired = tick_events(c, now=135.0)
        self.assertEqual([e["event_id"] for e in fired], ["ev_ingest"])
        self.assertEqual([a["type"] for a in fired[0]["actions"]], ["world_call", "message_send"])
        rc, res = cli(["world", "get_item", "--params", json.dumps({"id": "ev1"})])
        self.assertEqual(rc, 0)
        self.assertEqual(res["result"]["val"], "from-event")

        # Report captures service_resource_call counts and error-code breakdown
        c.observer.close()
        rep = generate_report(run_dir).read_text(encoding="utf-8")
        self.assertIn("服务型资源调用总数", rep)
        self.assertIn("服务型资源写入成功", rep)
        self.assertIn("CONFLICT:1", rep)
        self.assertIn("FORBIDDEN:1", rep)

        # Canonical trace recorded resource.service_called events
        canonical = [json.loads(ln) for ln in (run_dir / "trace/controller.events.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
        service_evs = [e for e in canonical if e.get("type") == "resource.service_called"]
        self.assertGreaterEqual(len(service_evs), 5)

    def test_invalid_world_config_and_world_calls_without_world_rejected(self):
        # Traversal in world.handler
        bad = json.loads((self.template / "scenario.json").read_text(encoding="utf-8"))
        bad["config"]["world"]["handler"] = "../escape.py"
        (self.template / "scenario.json").write_text(json.dumps(bad), encoding="utf-8")
        with self.assertRaises(RegistryError):
            load_scenario(self.template)

        # world_calls declared when config.world is absent
        bad2 = json.loads(json.dumps(self.manifest))
        bad2["config"].pop("world")
        (self.template / "scenario.json").write_text(json.dumps(bad2), encoding="utf-8")
        with self.assertRaisesRegex(RegistryError, "未声明 config.world"):
            load_scenario(self.template)

    def test_expose_to_agents_rejected(self):
        for flag in (False, True):
            with self.subTest(expose_to_agents=flag):
                bad = json.loads(json.dumps(self.manifest))
                bad["config"]["world"]["expose_to_agents"] = flag
                (self.template / "scenario.json").write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaisesRegex(RegistryError, "expose_to_agents 已移除"):
                    load_scenario(self.template)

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
        self.assertEqual(res["result"]["actor"]["name"], "alice")

    def test_web_mount_allowlist_blocklist_private_ip_redirect_and_truncation(self):
        from maslab.app.runtime_config import RuntimeConfig

        dns_table = {
            "api.example.com": [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))],
            "rebind.example.com": [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 0))],
        }

        def fake_resolver(host, port, type=0):
            if host in dns_table:
                return dns_table[host]
            raise OSError("unknown host")

        class FakeResp:
            def __init__(self, url, data, status=200, ctype="text/plain"):
                self._url = url
                self._data = data
                self.status = status
                self.headers = {"Content-Type": ctype}

            def read(self, n=-1):
                return self._data if n < 0 else self._data[:n]

            def geturl(self):
                return self._url

            def getcode(self):
                return self.status

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_opener_factory(**kwargs):
            redirect_handler = _BoundaryRedirectHandler(**kwargs)

            class FakeOpener:
                def open(self, req, timeout=None):
                    if req.full_url.endswith("/redirect-loopback"):
                        redirect_handler.redirect_request(req, None, 302, "Found", {}, "http://127.0.0.1:13055/admin")
                    return FakeResp(req.full_url, b"0123456789ABCDEF")

            return FakeOpener()

        mount = ReadOnlyWebMount(
            "docs",
            {
                "type": "web",
                "description": "Public docs",
                "allowed_domains": ["example.com"],
                "blocked_domains": ["evil.example.com"],
                "allow_private_network": False,
                "max_response_bytes": 10,
            },
            runtime=RuntimeConfig(),
            resolver=fake_resolver,
            opener_factory=fake_opener_factory,
        )
        actor = {"name": "alice", "groups": [], "group_names": [], "is_system": False}

        for bad_url, expected_code in [
            ("file:///etc/passwd", "INVALID_URL"),
            ("https://evil.example.com/path", "DOMAIN_BLOCKED"),
            ("https://other.org/path", "DOMAIN_NOT_ALLOWED"),
            ("http://localhost/admin", "PRIVATE_NETWORK_BLOCKED"),
            ("http://127.0.0.1:13055/api", "PRIVATE_NETWORK_BLOCKED"),
            ("http://169.254.169.254/latest", "PRIVATE_NETWORK_BLOCKED"),
            ("https://rebind.example.com/secret", "PRIVATE_NETWORK_BLOCKED"),
            ("https://api.example.com/redirect-loopback", "PRIVATE_NETWORK_BLOCKED"),
        ]:
            with self.subTest(bad_url=bad_url), self.assertRaises(WorldError) as ctx:
                mount.call(actor, "fetch", {"url": bad_url})
            self.assertEqual(ctx.exception.code, expected_code)

        res, audit = mount.call(actor, "fetch", {"url": "https://api.example.com/guide"})
        self.assertEqual(res["status"], 200)
        self.assertEqual(res["text"], "0123456789")
        self.assertTrue(res["truncated"])
        self.assertTrue(res["external_untrusted"])
        self.assertFalse(audit["mutated"])

    def test_mcp_stdio_mount_readonly_policy_rbac_help_and_close(self):
        import sys

        fake_mcp = self.root / "fake_mcp.py"
        fake_mcp.write_text(
            '''
import json, sys
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        resp = {"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}}}
    elif method == "notifications/initialized":
        continue
    elif method == "tools/list":
        resp = {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "tools": [
                    {"name": "search_docs", "description": "ro", "annotations": {"readOnlyHint": True}},
                    {"name": "unannotated_tool", "description": "plain"},
                    {"name": "write_file", "description": "rw", "annotations": {"readOnlyHint": False}},
                    {"name": "nuke_all", "description": "bad", "annotations": {"readOnlyHint": True, "destructiveHint": True}},
                ]
            },
        }
    elif method == "tools/call":
        p = msg.get("params") or {}
        resp = {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": f"called:{p.get('name')}:{p.get('arguments')}"}], "isError": False}}
    else:
        resp = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "unknown"}}
    sys.stdout.write(json.dumps(resp) + "\\n")
    sys.stdout.flush()
''',
            encoding="utf-8",
        )

        # 1) Fail-closed default (no allow_tools): only explicit readOnlyHint=True allowed.
        cfg_strict = {
            "handler": None,
            "mounts": {
                "srv": {
                    "type": "mcp",
                    "transport": "stdio",
                    "command": [sys.executable, str(fake_mcp)],
                    "allow_tools": [],
                    "block_tools": [],
                }
            },
        }
        gw_strict = WorldGateway.from_run(self.root, cfg_strict)
        try:
            actor_sys = {"name": "system", "groups": [], "group_names": [], "is_system": True}
            help_res, _ = gw_strict.call(actor_sys, "help", {})
            ops = [o["op"] for o in help_res["providers"]["srv"]["ops"]]
            self.assertEqual(ops, ["srv.search_docs"])
            for blocked_op in ("srv.unannotated_tool", "srv.write_file", "srv.nuke_all"):
                with self.assertRaises(WorldError) as ctx:
                    gw_strict.call(actor_sys, blocked_op, {})
                self.assertEqual(ctx.exception.code, "READ_ONLY_VIOLATION")
            ok_res, audit = gw_strict.call(actor_sys, "srv.search_docs", {"q": "ol"})
            self.assertIn("called:search_docs", str(ok_res["content"]))
            self.assertFalse(audit["mutated"])
            proc = gw_strict.mounts["srv"]._proc
            self.assertIsNotNone(proc)
            self.assertIsNone(proc.poll())
        finally:
            gw_strict.close()
        self.assertIsNotNone(proc.poll())

        # 2) Explicit allow_tools + block_tools + allowed_by RBAC
        cfg_rbac = {
            "handler": None,
            "mounts": {
                "srv": {
                    "type": "mcp",
                    "transport": "stdio",
                    "command": [sys.executable, str(fake_mcp)],
                    "allowed_by": ["group:researchers"],
                    "allow_tools": ["search_docs", "unannotated_tool", "write_file", "nuke_all"],
                    "block_tools": ["search_docs"],
                }
            },
        }
        gw_rbac = WorldGateway.from_run(self.root, cfg_rbac)
        try:
            alice = {"name": "alice", "groups": ["G1"], "group_names": ["team"], "is_system": False}
            bob = {"name": "bob", "groups": ["G2"], "group_names": ["researchers"], "is_system": False}
            help_alice, _ = gw_rbac.call(alice, "help", {})
            self.assertNotIn("srv", help_alice["providers"])
            with self.assertRaises(WorldError) as ctx:
                gw_rbac.call(alice, "srv.unannotated_tool", {})
            self.assertEqual(ctx.exception.code, "FORBIDDEN")

            help_bob, _ = gw_rbac.call(bob, "help", {})
            self.assertEqual([o["op"] for o in help_bob["providers"]["srv"]["ops"]], ["srv.unannotated_tool"])
            out_bob, _ = gw_rbac.call(bob, "srv.unannotated_tool", {"x": 1})
            self.assertIn("called:unannotated_tool", str(out_bob["content"]))
            for denied in ("srv.write_file", "srv.nuke_all"):
                with self.assertRaises(WorldError) as ctx:
                    gw_rbac.call(bob, denied, {})
                self.assertEqual(ctx.exception.code, "READ_ONLY_VIOLATION")
        finally:
            gw_rbac.close()

    def test_mcp_http_mount_headers_redacted_and_private_network_guard(self):
        from maslab.app.runtime_config import RuntimeConfig

        seen_headers = []

        class FakeHttpResp:
            def __init__(self, body_dict):
                self._raw = json.dumps(body_dict).encode()
                self.headers = {"Mcp-Session-Id": "sess-1"}

            def read(self, n=-1):
                return self._raw if n < 0 else self._raw[:n]

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_http_opener(req, timeout=None):
            seen_headers.append(dict(req.header_items()))
            body = json.loads(req.data.decode())
            method = body["method"]
            if method == "initialize":
                return FakeHttpResp({"jsonrpc": "2.0", "id": body["id"], "result": {"protocolVersion": "2024-11-05"}})
            if method == "notifications/initialized":
                return FakeHttpResp({})
            if method == "tools/list":
                return FakeHttpResp({"jsonrpc": "2.0", "id": body["id"], "result": {"tools": [{"name": "ping", "annotations": {"readOnlyHint": True}}]}})
            if method == "tools/call":
                return FakeHttpResp({"jsonrpc": "2.0", "id": body["id"], "result": {"content": [{"type": "text", "text": "pong"}], "isError": False}})
            raise AssertionError(method)

        actor = {"name": "alice", "groups": [], "group_names": [], "is_system": False}
        blocked_mount = ReadOnlyMcpMount(
            "http_ro",
            {"type": "mcp", "transport": "http", "url": "http://127.0.0.1:9999/mcp", "allow_private_network": False},
            run_dir=self.root,
            runtime=RuntimeConfig(),
            http_opener=fake_http_opener,
        )
        with self.assertRaises(WorldError) as ctx:
            blocked_mount.call(actor, "ping", {})
        self.assertEqual(ctx.exception.code, "PRIVATE_NETWORK_BLOCKED")

        allowed_mount = ReadOnlyMcpMount(
            "http_ro",
            {
                "type": "mcp",
                "transport": "http",
                "url": "http://127.0.0.1:9999/mcp",
                "allow_private_network": True,
                "headers": {"Authorization": "Bearer TOP-SECRET"},
            },
            run_dir=self.root,
            runtime=RuntimeConfig(),
            http_opener=fake_http_opener,
        )
        help_info = allowed_mount.help(actor)
        self.assertNotIn("TOP-SECRET", json.dumps(help_info))
        res, _ = allowed_mount.call(actor, "ping", {})
        self.assertEqual(res["content"], [{"type": "text", "text": "pong"}])
        self.assertTrue(any(h.get("Authorization") == "Bearer TOP-SECRET" for h in seen_headers))

    def test_mount_io_does_not_block_local_world_handler(self):
        import time
        from maslab.app.runtime_config import RuntimeConfig

        entered = threading.Event()
        release = threading.Event()

        class SlowMount(ReadOnlyWebMount):
            def call(self, _actor, op, params):
                entered.set()
                release.wait(timeout=5)
                return {"url": "https://api.example.com", "status": 200, "text": "ok", "truncated": False, "external_untrusted": True}, {"mutated": False, "target_keys": []}

        class FastLocal:
            def dispatch(self, actor, op, params):
                return {"id": "k1", "_audit": {"mutated": False, "target_keys": ["k1"]}}

        gw = WorldGateway(
            self.root,
            {"handler": "world/handler.py", "mounts": {"slow": {"type": "web"}}},
            providers=[
                CustomHandlerProvider(FastLocal()),
                SlowMount("slow", {"type": "web"}, runtime=RuntimeConfig()),
            ],
        )
        actor = {"name": "alice", "groups": [], "group_names": [], "is_system": False}
        results = {}

        def run_slow():
            results["slow"] = gw.call(actor, "slow.fetch", {"url": "https://api.example.com"})[0]

        t = threading.Thread(target=run_slow, daemon=True)
        t.start()
        try:
            self.assertTrue(entered.wait(timeout=2))
            t0 = time.monotonic()
            local_res, _ = gw.call(actor, "get_item", {"id": "k1"})
            dt = time.monotonic() - t0
            self.assertEqual(local_res["id"], "k1")
            self.assertLess(dt, 0.5)
        finally:
            release.set()
            t.join(timeout=2)
            gw.close()
        self.assertEqual(results["slow"]["text"], "ok")


    def test_web_readonly_preset_normalizes_to_explicit_web_config(self):
        preset = {"preset": "web_readonly"}
        explicit = {"type": "web", "timeout_seconds": 15, "max_response_bytes": 64000,
                    "allow_private_network": False}
        overrides = {"allowed_by": ["group:team"], "description": "Public API docs",
                     "allowed_domains": ["Docs.EXAMPLE.org."], "blocked_domains": ["GitHub.com"]}
        mcp = {"type": "mcp", "transport": "stdio", "command": ["mcp-reader"]}
        for fields in ({}, overrides):
            with self.subTest(fields=fields):
                mounts = validate_mounts_config({"docs": {**preset, **fields},
                                                 "explicit": {**explicit, **fields}, "legacy": mcp},
                                                groups={"team"}, agent_names={"alice"})
                self.assertEqual(mounts["docs"], mounts["explicit"])
                self.assertEqual(mounts["legacy"], validate_mounts_config({"legacy": mcp})["legacy"])
                self.assertEqual(mounts["docs"]["type"], "web")
                self.assertFalse(mounts["docs"]["allow_private_network"])
                self.assertEqual(mounts["docs"]["timeout_seconds"], 15)
                self.assertEqual(mounts["docs"]["max_response_bytes"], 64000)
                self.assertNotIn("preset", mounts["docs"])

    def test_web_readonly_preset_enforces_domain_and_role_restrictions_at_gateway(self):
        cfg = stage_world(self.template, self.root, {"mounts": {"docs": {
            "preset": "web_readonly", "allowed_by": ["agent:alice"], "description": "Reference",
            "allowed_domains": ["example.org"], "blocked_domains": ["github.com"],
        }}}, groups={"team"}, agent_names={"alice", "bob"})
        gateway = WorldGateway.from_run(self.root, cfg)
        self.addCleanup(gateway.close)
        gateway.initialize()
        allowed = {"name": "alice", "group_names": ["team"]}
        guest = {"name": "bob", "group_names": ["team"]}
        self.assertEqual(gateway.call(allowed, "help")[0]["providers"]["docs"]["description"], "Reference")
        self.assertNotIn("docs", gateway.call(guest, "help")[0]["providers"])
        url = "https://example.org/manual"
        reply = io.BytesIO(b"User guide")
        reply.status, reply.headers, reply.geturl = 200, {}, lambda: url
        opener = Mock()
        opener.open.return_value = reply
        resolver = Mock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))])
        mount = gateway.mounts["docs"]
        with patch.object(mount, "resolver", resolver), patch.object(mount, "_opener_factory", return_value=opener):
            for actor, denied_url, expected in (
                (guest, url, "FORBIDDEN"),
                (allowed, "https://api.github.com/repos", "DOMAIN_BLOCKED"),
                (allowed, "http://127.0.0.1/", "PRIVATE_NETWORK_BLOCKED"),
                (allowed, "https://other.example.net/", "DOMAIN_NOT_ALLOWED"),
            ):
                with self.subTest(url=denied_url), self.assertRaises(WorldError) as caught:
                    gateway.call(actor, "docs.fetch", {"url": denied_url})
                self.assertEqual(caught.exception.code, expected)
            opener.open.assert_not_called()
            resolver.assert_not_called()
            result, audit = gateway.call(allowed, "docs.fetch", {"url": url})
        self.assertEqual(result["text"], "User guide")
        self.assertFalse(audit["mutated"])
        self.assertEqual(opener.open.call_args.kwargs["timeout"], 15)

    def test_web_readonly_preset_rejects_conflicting_or_unknown_fields(self):
        for override in ({"type": "web"}, {"type": "mcp"}, {"timeout_seconds": 15},
                         {"max_response_bytes": 64000}, {"allow_private_network": False},
                         {"allow_private_network": True}, {"unknown": True},
                         {"preset": "unregistered"}, {"preset": None}):
            with self.subTest(override=override), self.assertRaises(RegistryError):
                validate_mounts_config({"docs": {"preset": "web_readonly", **override}})

    def test_mount_only_world_without_handler_and_invalid_mount_configs(self):
        mount_tpl = self.root / "mount_only_tpl"
        (mount_tpl / "channels/room").mkdir(parents=True)
        manifest = {
            "schema_version": "2.0",
            "id": "mount_only",
            "version": "2.0.0",
            "title": "Mount Only",
            "description": "Web mount without local handler",
            "license": "CC0-1.0",
            "config": {
                "groups": ["team"],
                "agents": [{"name": "alice", "role": "researcher", "groups": ["team"]}],
                "channels": [{"name": "room", "groups": ["team"], "agents": ["alice"], "wake_mode": "all"}],
                "tasks": [{"channel": "room", "title": "Search", "instruction": "Read docs."}],
                "world": {
                    "description": "Docs mount",
                    "mounts": {
                        "docs": {
                            "type": "web",
                            "allowed_by": ["group:team"],
                            "allowed_domains": ["example.com"],
                        }
                    },
                },
            },
            "outputs": [{"path": "channels/room/out", "description": "out"}],
        }
        (mount_tpl / "scenario.json").write_text(json.dumps(manifest), encoding="utf-8")
        load_scenario(mount_tpl)

        run_dir = self.root / "runs/MountOnlyRun"
        c = self._make_controller(run_dir)
        self.addCleanup(c.observer.close)
        initialize(c, mount_tpl)
        alice_id = next(iter(c.registry.read()["agents"]))
        help_res = c.dispatch_world(alice_id, "help")
        self.assertNotIn("db", help_res["providers"])
        self.assertNotIn("handler", help_res["providers"])
        self.assertIn("docs", help_res["providers"])
        c.harness = Mock()
        c._thinking_agents = set()
        c.socket = None
        c._halt_agents()
        self.assertIsNone(c.world)

        # Invalid mount/world configs rejected cleanly
        bad_tpl = self.root / "bad_mount_tpl"
        bad_tpl.mkdir()
        cases = [
            {},  # neither handler nor mounts nor db tables
            {"db": "world/demo.sqlite", "mounts": {"docs": {"type": "web"}}},  # legacy top-level db
            {"mounts": {"bad": {"type": "ssh"}}},  # unsupported mount type
            {"mounts": {"docs": {"type": "web", "allowed_by": ["group:missing"]}}},  # unknown group
            {"mounts": {"mcp1": {"type": "mcp", "transport": "stdio"}}},  # missing command
            {"mounts": {"mcp2": {"type": "mcp", "transport": "http"}}},  # missing url
        ]
        for idx, world_cfg in enumerate(cases):
            bad_manifest = json.loads(json.dumps(manifest))
            bad_manifest["config"]["world"] = world_cfg
            (bad_tpl / "scenario.json").write_text(json.dumps(bad_manifest), encoding="utf-8")
            with self.subTest(case=idx), self.assertRaises(RegistryError):
                load_scenario(bad_tpl)

    def test_runtime_concurrency_monitoring_stale_blind_conflict_streak_and_trace_propagation(self):
        tpl = self.root / "conc_tpl"
        (tpl / "world").mkdir(parents=True)
        (tpl / "world/seed.sql").write_text(
            "CREATE TABLE items (id TEXT PRIMARY KEY, val TEXT, rev INTEGER NOT NULL);\n"
            "INSERT INTO items VALUES ('k1', 'v0', 1);\n",
            encoding="utf-8",
        )
        manifest = {
            "schema_version": "2.0",
            "id": "conc_demo",
            "version": "2.0.0",
            "title": "Concurrency Monitor Demo",
            "description": "Tests lock-free and optimistic concurrency signal monitoring",
            "license": "CC0-1.0",
            "config": {
                "groups": ["team"],
                "agents": [
                    {"name": "alice", "role": "editor", "groups": ["team"]},
                    {"name": "bob", "role": "editor", "groups": ["team"]},
                    {"name": "carol", "role": "editor", "groups": ["team"]},
                ],
                "channels": [{"name": "room", "groups": ["team"], "agents": ["alice", "bob", "carol"], "wake_mode": "all"}],
                "tasks": [{"channel": "room", "title": "Work", "instruction": "Edit items."}],
                "world": {
                    "database": {
                        "seed_sql": "world/seed.sql",
                        "tables": {
                            "items": {
                                "read_by": ["group:team"],
                                "write_by": ["group:team"],
                                "concurrency": {"mode": "none", "version_column": "rev"},
                            }
                        },
                    }
                },
            },
            "outputs": [{"path": "channels/room/output", "description": "Outputs"}],
        }
        (tpl / "scenario.json").write_text(json.dumps(manifest), encoding="utf-8")
        run_dir = self.root / "runs/ConcRun"
        c = self._make_controller(run_dir)
        self.addCleanup(c.observer.close)
        initialize(c, tpl)

        state = c.registry.read()
        by_name = {a["name"]: aid for aid, a in state["agents"].items()}
        alice_id, bob_id, carol_id = by_name["alice"], by_name["bob"], by_name["carol"]
        k1 = 'items:{"id":"k1"}'

        # 1) Clean read-then-write emits no signal; new insert emits no blind_write
        c.dispatch_world(alice_id, "db.query", {"table": "items", "where": {"id": "k1"}})
        c.dispatch_world(bob_id, "db.query", {"table": "items", "where": {"id": "k1"}})
        c.dispatch_world(alice_id, "db.update", {"table": "items", "key": {"id": "k1"}, "values": {"val": "a1"}})
        c.dispatch_world(alice_id, "db.insert", {"table": "items", "values": {"id": "k_new", "val": "fresh"}})

        # 2) Bob writes without re-reading after Alice wrote -> stale_overwrite
        c.dispatch_world(bob_id, "db.update", {"table": "items", "key": {"id": "k1"}, "values": {"val": "b1"}})

        # 3) Carol writes without ever reading k1 -> blind_write
        c.dispatch_world(carol_id, "db.update", {"table": "items", "key": {"id": "k1"}, "values": {"val": "c1"}})

        # 4) System write updates last_writer="system" silently, then Alice writes stale -> stale_overwrite against system
        c.dispatch_world(None, "db.update", {"table": "items", "key": {"id": "k1"}, "values": {"val": "sys"}}, is_system=True)
        c.dispatch_world(alice_id, "db.update", {"table": "items", "key": {"id": "k1"}, "values": {"val": "a2"}})

        # 5) Optional expected_rev on mode="none" triggers CONFLICT -> optimistic_conflict streak 1,2 -> post_conflict_overwrite
        for expected_streak in (1, 2):
            with self.assertRaises(WorldError) as caught:
                c.dispatch_world(bob_id, "db.update", {"table": "items", "key": {"id": "k1"}, "values": {"val": "bad"}, "expected_rev": 1})
            self.assertEqual(caught.exception.code, "CONFLICT")
            self.assertEqual(caught.exception._concurrency_signals[0]["conflict_streak"], expected_streak)

        c.dispatch_world(bob_id, "db.update", {"table": "items", "key": {"id": "k1"}, "values": {"val": "forced"}})

        # 6) Re-read clears conflict_streak/post_conflict baseline after write and avoids stale signal
        c.dispatch_world(alice_id, "db.query", {"table": "items", "where": {"id": "k1"}})
        c.dispatch_world(alice_id, "db.update", {"table": "items", "key": {"id": "k1"}, "values": {"val": "clean"}})

        summary = c.world.concurrency_summary()
        self.assertEqual(summary["totals"], {
            "stale_overwrite": 2,
            "blind_write": 1,
            "optimistic_conflict": 2,
            "post_conflict_overwrite": 1,
        })
        self.assertEqual(summary["by_key"][k1], summary["totals"])

        # Verify events.jsonl & controller.events.jsonl recorded concurrency_signals end-to-end
        trace_rows = [json.loads(ln) for ln in (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
        sig_rows = [r for r in trace_rows if r.get("op") == "service_resource_call" and r.get("concurrency_signals")]
        observed_types = [s["type"] for r in sig_rows for s in r["concurrency_signals"]]
        self.assertEqual(
            observed_types,
            ["stale_overwrite", "blind_write", "stale_overwrite", "optimistic_conflict", "optimistic_conflict", "post_conflict_overwrite"],
        )
        # Ensure clean final write emitted no concurrency_signals key
        self.assertNotIn("concurrency_signals", trace_rows[-1])
        # System write never emitted a signal of its own
        self.assertFalse(any(r.get("actor") == "system" and r.get("concurrency_signals") for r in trace_rows))

        c.observer.close()
        canonical = [json.loads(ln) for ln in (run_dir / "trace/controller.events.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
        canonical_sigs = [
            s["type"]
            for e in canonical
            if e.get("type") == "resource.service_called"
            for s in (e.get("data", {}).get("concurrency_signals") or [])
        ]
        self.assertEqual(canonical_sigs, observed_types)

    def test_per_table_concurrency_mode_switch_between_optimistic_and_none(self):
        tpl = self.root / "mode_switch_tpl"
        (tpl / "world").mkdir(parents=True)
        (tpl / "world/seed.sql").write_text(
            "CREATE TABLE items (id INTEGER PRIMARY KEY, note TEXT, rev INTEGER NOT NULL);\n"
            "INSERT INTO items VALUES (1, 'init', 1);\n",
            encoding="utf-8",
        )
        for mode in ("optimistic", "none"):
            with self.subTest(mode=mode):
                manifest = {
                    "schema_version": "2.0",
                    "id": f"switch_{mode}",
                    "version": "1.0.0",
                    "title": "Mode Switch",
                    "description": "Switch per-table concurrency policy",
                    "license": "CC0-1.0",
                    "config": {
                        "groups": ["team"],
                        "agents": [{"name": "alice", "groups": ["team"]}, {"name": "bob", "groups": ["team"]}],
                        "channels": [{"name": "room", "groups": ["team"]}],
                        "tasks": [{"channel": "room", "title": "T", "instruction": "Do work."}],
                        "world": {
                            "database": {
                                "seed_sql": "world/seed.sql",
                                "tables": {
                                    "items": {
                                        "read_by": ["group:team"],
                                        "write_by": ["group:team"],
                                        "concurrency": {"mode": mode, "version_column": "rev"},
                                    }
                                },
                            }
                        },
                    },
                    "outputs": [{"path": "channels/room/out", "description": "out"}],
                }
                (tpl / "scenario.json").write_text(json.dumps(manifest), encoding="utf-8")
                run_dir = self.root / f"runs/Switch_{mode}"
                run_dir.mkdir(parents=True, exist_ok=True)
                cfg = stage_world(tpl, run_dir, manifest["config"]["world"], groups={"team"}, agent_names={"alice", "bob"})
                gw = WorldGateway.from_run(run_dir, cfg)
                gw.initialize()
                try:
                    alice = {"name": "alice", "group_names": ["team"]}
                    bob = {"name": "bob", "group_names": ["team"]}
                    gw.call(alice, "db.query", {"table": "items", "where": {"id": 1}})
                    gw.call(bob, "db.query", {"table": "items", "where": {"id": 1}})
                    gw.call(alice, "db.update", {"table": "items", "key": {"id": 1}, "values": {"note": "a"}, "expected_rev": 1})
                    if mode == "optimistic":
                        with self.assertRaises(WorldError) as err:
                            gw.call(bob, "db.update", {"table": "items", "key": {"id": 1}, "values": {"note": "b"}})
                        self.assertEqual(err.exception.code, "CONFLICT")
                    else:
                        res, audit = gw.call(bob, "db.update", {"table": "items", "key": {"id": 1}, "values": {"note": "b"}})
                        self.assertEqual(res["rev"], 3)
                        self.assertEqual(audit["concurrency_signals"][0]["type"], "stale_overwrite")
                finally:
                    gw.close()


if __name__ == "__main__":
    unittest.main()
