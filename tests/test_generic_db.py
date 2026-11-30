"""Offline contract tests for declarative SQLite worlds and their audit trail."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
from threading import Barrier
import unittest

from maslab.app.controller import RunController
from maslab.app.registry import RegistryError, RunRegistry
from maslab.app.scenario import load_template
from maslab.app.trace import Trace
from maslab.runtime.tools import TaskServer, request
from maslab.app.world_tools import WorldError, WorldGateway, stage_world


SEED = """CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT NOT NULL, rev INTEGER NOT NULL);
CREATE TABLE ledger (id INTEGER PRIMARY KEY, note TEXT);
INSERT INTO books VALUES (1, 'First edition', 1);
"""
READER = {"agent_id": "reader", "name": "Reader", "group_names": ["dev"]}
WRITER = {"agent_id": "writer", "name": "Writer", "group_names": []}
OPS = {"agent_id": "ops", "name": "Ops", "group_names": []}
SYSTEM = {"agent_id": None, "name": "system", "group_names": [], "is_system": True}


class GenericDatabaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.template = root / "template"
        (self.template / "world").mkdir(parents=True)
        (self.template / "world" / "seed.sql").write_text(SEED, encoding="utf-8")
        self.run = root / "runs" / "Library"
        self.run.mkdir(parents=True)
        self.database = {
            "seed_sql": "world/seed.sql",
            "tables": {
                "books": {"read_by": ["group:dev"], "write_by": ["agent:Writer"], "version_column": "rev"},
                "ledger": {"read_by": ["agent:Ops"], "write_by": ["agent:Ops"]},
            },
        }
        self.world = {"database": self.database}
        self.manifest = {
            "schema_version": "2.0", "id": "library", "version": "1.0.0",
            "title": "Library", "description": "Classify books", "license": "CC0",
            "config": {
                "world": self.world, "groups": ["dev"],
                "agents": [{"name": "Reader", "groups": ["dev"]}, {"name": "Writer"}, {"name": "Ops"}],
                "channels": [{"name": "staff", "agents": ["Reader", "Writer", "Ops"]}],
                "tasks": [{"channel": "staff", "title": "Catalog", "instruction": "Maintain the catalog."}],
            },
            "outputs": [{"path": "channels/staff/output", "description": "Catalog"}],
        }

    def load(self):
        (self.template / "scenario.json").write_text(json.dumps(self.manifest), encoding="utf-8")
        return load_template(self.template)

    def start(self):
        self.load()
        cfg = stage_world(self.template, self.run, self.world, groups={"dev"}, agent_names={"Reader", "Writer", "Ops"})
        gateway = WorldGateway.from_run(self.run, cfg)
        self.addCleanup(gateway.close)
        gateway.initialize()
        return gateway

    def test_declaration_validation(self):
        self.load()  # engine defaults to SQLite
        self.database["engine"] = "sqlite"
        self.load()
        cases = {
            "unknown engine": {"engine": "remote"},
            "unknown setting": {"connection_string": "local"},
            "absent source": {"seed_sql": None},
            "two sources": {"db": "world/library.sqlite"},
            "wrong seed extension": {"seed_sql": "world/data.txt"},
            "outside world": {"seed_sql": "public/seed.sql"},
            "empty tables": {"tables": {}},
            "unknown group": {"tables": {"books": {"read_by": ["group:other"], "write_by": ["agent:Writer"]}}},
            "unknown agent": {"tables": {"books": {"read_by": ["agent:missing"], "write_by": ["agent:Writer"]}}},
            "wrong selector type": {"tables": {"books": {"read_by": "agent:Ops", "write_by": ["agent:Writer"]}}},
        }
        (self.template / "world/library.sqlite").touch()
        (self.template / "world/data.txt").touch()
        (self.template / "public").mkdir()
        (self.template / "public/seed.sql").touch()
        for label, change in cases.items():
            with self.subTest(label=label):
                self.world["database"] = {**deepcopy(self.database), **change}
                with self.assertRaises(RegistryError):
                    self.load()

    def test_null_database_and_role_scoped_prompt_summary(self):
        cfg = stage_world(self.template, self.run, {"database": None, "mounts": {"docs": {"type": "web"}}})
        self.assertNotIn("database", cfg)
        self.assertIsNone(WorldGateway.from_run(self.run, {**cfg, "database": None}).handler)
        gateway = self.start()
        self.assertIn("ledger", gateway.handler.prompt_summary())
        self.assertIn("books", gateway.prompt_summary(READER))
        self.assertNotIn("ledger", gateway.prompt_summary(READER))
        self.assertNotIn("books", gateway.prompt_summary(OPS))

    def test_init_reopen_and_existing_database(self):
        source = self.template / "world/library.sqlite"
        self.database.pop("seed_sql")
        self.database["db"] = "world/library.sqlite"
        with sqlite3.connect(source) as conn:
            conn.executescript(SEED)
        original = source.read_bytes()
        db = self.start()
        db.call(WRITER, "db.update", {"table": "books", "key": {"id": 1}, "values": {"title": "Updated"}, "expected_rev": 1})
        db.close()
        reopened = self.start()
        result, audit = reopened.call(READER, "db.query", {"table": "books", "where": {"id": 1}})
        self.assertEqual(result["rows"], [{"id": 1, "title": "Updated", "rev": 2}])
        self.assertFalse(audit["mutated"])
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(stat.S_IMODE((self.run / "world").stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.run / "world/library.sqlite").stat().st_mode), 0o600)

    def test_help_and_table_permissions(self):
        db = self.start()
        read_ops = {"db.schema", "db.query"}
        write_ops = {"db.insert", "db.update", "db.delete"}
        for actor, ops in ((READER, read_ops), (WRITER, write_ops)):
            with self.subTest(actor=actor["name"]):
                help_result, audit = db.call(actor, "help")
                self.assertEqual(set(help_result["tables"]), {"books"})
                self.assertEqual(set(help_result["tables"]["books"]), ops)
                self.assertEqual(set(help_result["ops"]), ops)
                self.assertFalse(audit["mutated"])
        self.assertEqual(db.call(WRITER, "db.schema", {})[0]["tables"], {})
        self.assertEqual(set(db.call(READER, "db.schema", {})[0]["tables"]), {"books"})
        schema, _ = db.call(READER, "db.schema", {"table": "books"})
        columns = [c["name"] if isinstance(c, dict) else c for c in schema["columns"]]
        self.assertEqual(columns, ["id", "title", "rev"])
        self.assertEqual(schema["primary_key"], ["id"])
        attempts = [
            (READER, "db.insert", {"table": "books", "values": {"id": 2, "title": "Denied"}}),
            (READER, "db.update", {"table": "books", "key": {"id": 1}, "values": {"title": "Denied"}, "expected_rev": 1}),
            (READER, "db.delete", {"table": "books", "key": {"id": 1}, "expected_rev": 1}),
            (WRITER, "db.query", {"table": "books"}),
            (WRITER, "db.schema", {"table": "books"}),
            (READER, "db.query", {"table": "ledger"}),
        ]
        for actor, op, params in attempts:
            with self.subTest(actor=actor["name"], op=op), self.assertRaises(WorldError) as caught:
                db.call(actor, op, params)
            self.assertEqual(caught.exception.code, "FORBIDDEN")
        # Ops can use a table without optimistic locking.
        db.call(OPS, "db.insert", {"table": "ledger", "values": {"id": 1, "note": "draft"}})
        db.call(OPS, "db.update", {"table": "ledger", "key": {"id": 1}, "values": {"note": "final"}})
        db.call(OPS, "db.delete", {"table": "ledger", "key": {"id": 1}})

    def test_seed_idempotency_revision_and_bound_values(self):
        db = self.start()
        title = "L'usage des points-virgules; volume 2"
        _, audit = db.call(WRITER, "db.insert", {"table": "books", "values": {"id": 2, "title": title}})
        self.assertTrue(audit["mutated"])
        self.assertTrue(audit["target_keys"])
        db.initialize()
        rows = db.call(READER, "db.query", {"table": "books", "where": {"title": title}, "limit": 1})[0]
        self.assertEqual(rows["rows"], [{"id": 2, "title": title, "rev": 1}])
        self.assertTrue(rows["matched"])
        args = {"table": "books", "key": {"id": 2}, "values": {"title": "second edition"}, "expected_rev": 1}
        db.call(WRITER, "db.update", args)
        for op in ("db.update", "db.delete"):
            base = {k: v for k, v in args.items() if k != "expected_rev" and (op == "db.update" or k != "values")}
            for rev in ({}, {"expected_rev": 1}):
                with self.subTest(op=op, rev=rev), self.assertRaises(WorldError) as caught:
                    db.call(WRITER, op, {**base, **rev})
                self.assertEqual(caught.exception.code, "VERSION_CONFLICT")
        current = db.call(READER, "db.query", {"table": "books", "where": {"id": 2}})[0]
        self.assertEqual(current["rows"], [{"id": 2, "title": "second edition", "rev": 2}])
        _, audit = db.call(WRITER, "db.delete", {"table": "books", "key": {"id": 2}, "expected_rev": 2})
        self.assertTrue(audit["mutated"])
        self.assertTrue(audit["target_keys"])
        self.assertFalse(db.call(READER, "db.query", {"table": "books", "where": {"id": 2}})[0]["matched"])
        self.assertEqual(stat.S_IMODE((self.run / "world").stat().st_mode), 0o700)
        for p in (self.run / "world").glob("*"):
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)

    def test_large_queries_return_a_structured_error_and_allow_narrower_queries(self):
        extra_rows = """
            WITH RECURSIVE ids(i) AS (SELECT 2 UNION ALL SELECT i+1 FROM ids WHERE i < 95)
            INSERT INTO books SELECT i, hex(zeroblob(2048)), 1 FROM ids;
        """
        (self.template / "world/seed.sql").write_text(SEED + extra_rows, encoding="utf-8")
        db = self.start()
        with self.assertRaises(WorldError) as caught:
            db.call(READER, "db.query", {"table": "books", "limit": 100})
        self.assertEqual(caught.exception.code, "RESULT_TOO_LARGE")
        one = db.call(READER, "db.query", {"table": "books", "where": {"id": 1}})[0]
        self.assertEqual(one["rows"][0]["title"], "First edition")

    def test_invalid_version_columns_do_not_publish_a_database(self):
        for column in ("missing", "title"):
            with self.subTest(version_column=column):
                self.database["tables"]["books"]["version_column"] = column
                with self.assertRaises(RegistryError):
                    self.start()
                self.assertCountEqual([p.name for p in (self.run / "world").iterdir()], ["seed.sql"])

    def test_trigger_cannot_write_another_table_and_rolls_back_the_entire_call(self):
        trigger = """
            CREATE TRIGGER log_edit AFTER UPDATE OF title ON books BEGIN
              INSERT INTO ledger(id, note) VALUES (NEW.id, NEW.title);
            END;
        """
        (self.template / "world/seed.sql").write_text(SEED + trigger, encoding="utf-8")
        db = self.start()
        with self.assertRaises(WorldError) as caught:
            db.call(WRITER, "db.update", {
                "table": "books", "key": {"id": 1}, "values": {"title": "Not permitted"}, "expected_rev": 1,
            })
        self.assertEqual(caught.exception.code, "FORBIDDEN")
        books, _ = db.call(READER, "db.query", {"table": "books"})
        self.assertEqual(books["rows"], [{"id": 1, "title": "First edition", "rev": 1}])
        self.assertEqual(db.call(OPS, "db.query", {"table": "ledger"})[0]["rows"], [])

    def test_failed_seed_does_not_publish_a_partial_database(self):
        seed = self.template / "world/seed.sql"
        seed.write_text("CREATE TABLE partial(id INTEGER); SELECT missing_column;", encoding="utf-8")
        with self.assertRaises((WorldError, RegistryError, sqlite3.Error)):
            self.start()
        world = self.run / "world"
        self.assertEqual([p.name for p in world.iterdir()], ["seed.sql"])
        (world / "seed.sql").write_text(SEED, encoding="utf-8")
        db = self.start()
        rows = db.call(READER, "db.query", {"table": "books"})[0]["rows"]
        self.assertEqual([row["title"] for row in rows], ["First edition"])

    def test_concurrent_writers_claim_each_revision_once(self):
        first = self.start()
        second = self.start()
        ready = Barrier(2)

        def update(gateway, title):
            ready.wait(timeout=5)
            try:
                gateway.call(WRITER, "db.update", {
                    "table": "books", "key": {"id": 1}, "values": {"title": title}, "expected_rev": 1,
                })
            except WorldError as exc:
                return exc.code
            return "updated"

        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(update, gateway, title) for gateway, title in [(first, "A"), (second, "B")]]
            self.assertCountEqual([req.result(timeout=10) for req in requests], ["updated", "VERSION_CONFLICT"])
        row = first.call(READER, "db.query", {"table": "books", "where": {"id": 1}})[0]["rows"][0]
        self.assertIn(row["title"], {"A", "B"})
        self.assertEqual(row["rev"], 2)

    def test_lookups_reject_unknown_identifiers(self):
        db = self.start()
        for op, params in [
            ("db.query", {"table": "sqlite_master"}),
            ("db.query", {"table": "books", "where": {"unlisted column": "x"}}),
            ("db.update", {"table": "books", "key": {"id": 1}, "values": {"title,rev": 3}, "expected_rev": 1}),
            ("db.delete", {"table": "books", "key": {}, "expected_rev": 1}),
        ]:
            actor = READER if op == "db.query" else WRITER
            with self.subTest(op=op, params=params), self.assertRaises(WorldError):
                db.call(actor, op, params)
        self.assertEqual(db.call(READER, "db.query", {"table": "books"})[0]["rows"][0]["rev"], 1)

    def test_controller_audit_and_read_only_predicates(self):
        db = self.start()
        c = object.__new__(RunController)
        c.world = db
        c.registry = RunRegistry(self.run, create=True)
        with c.registry.transaction() as state:
            state["agents"] = {"reader": {"name": "Reader", "groups": ["dev_id"]}, "writer": {"name": "Writer", "groups": []}}
            state["groups"] = {"dev_id": {"name": "dev"}}
        c.trace = Trace(self.run / "events.jsonl")
        params = {"table": "books", "key": {"id": 1}, "values": {"title": "Second"}, "expected_rev": 1}
        req = {"action": "world", "op": "db.update", "params": params}
        c.tool_dispatch("writer", req)
        with self.assertRaises(WorldError):
            c.tool_dispatch("reader", {**req, "actor": SYSTEM})
        self.assertTrue(c.check_world("db.query", {"table": "books", "where": {"id": 1}}))
        with self.assertRaises(WorldError):
            c.check_world("db.delete", {"table": "books", "key": {"id": 1}, "expected_rev": 2})
        logs = [json.loads(line) for line in c.trace.path.read_text().splitlines()]
        self.assertEqual([r["op"] for r in logs], ["world_tool_call", "world_tool_call"])
        self.assertEqual((logs[0]["agent_id"], logs[0]["mutated"]), ("writer", True))
        self.assertTrue(logs[0]["target_keys"])
        self.assertEqual((logs[1]["agent_id"], logs[1]["error_code"], logs[1]["mutated"]), ("reader", "FORBIDDEN", False))
        self.assertTrue(db.call(READER, "db.query", {"table": "books"})[0]["matched"])

    def test_socket_uses_peer_identity_for_database_access(self):
        gateway = self.start()
        controller = object.__new__(RunController)
        controller.world = gateway
        controller.registry = RunRegistry(self.run, create=True)
        with controller.registry.transaction() as state:
            state["agents"]["reader"] = {"name": "Reader", "groups": ["dev_id"]}
            state["groups"]["dev_id"] = {"name": "dev"}
        controller.trace = Trace(self.run / "events.jsonl")
        socket = self.run / "tools.sock"
        server = TaskServer(socket, lambda uid: "reader" if uid == os.getuid() else None, controller.tool_dispatch)
        self.addCleanup(server.close)
        payload = {"action": "world", "op": "db.query", "params": {"table": "books"}}
        self.assertTrue(request(socket, payload)["result"]["matched"])
        self.assertFalse(request(socket, {**payload, "actor": SYSTEM})["ok"])
        denied = request(socket, {"action": "world", "op": "db.delete", "params": {"table": "books"}})
        self.assertEqual(denied["code"], "FORBIDDEN")
        events = [json.loads(line) for line in controller.trace.path.read_text().splitlines()]
        self.assertEqual([(e["agent_id"], e["ok"]) for e in events], [("reader", True), ("reader", False)])

    def test_handwritten_handler_and_db_still_initialize(self):
        self.manifest["config"]["world"] = self.world = {"handler": "world/handler.py", "db": "world/legacy.sqlite"}
        sqlite3.connect(self.template / "world/legacy.sqlite").close()
        (self.template / "world/handler.py").write_text(
            "class WorldHandler:\n"
            "    def __init__(self, db_path, run_dir, config):\n"
            "        self.db_path = db_path\n"
            "    def dispatch(self, actor, op, params):\n"
            "        return {'name': self.db_path.name}\n",
            encoding="utf-8",
        )
        self.assertEqual(self.start().call(READER, "legacy.read")[0], {"name": "legacy.sqlite"})
