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
from maslab.app.world import WorldError, WorldGateway, stage_world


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
                "books": {
                    "read_by": ["group:dev"],
                    "write_by": ["agent:Writer"],
                    "concurrency": {"mode": "optimistic", "version_column": "rev"},
                },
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
        self.assertIsNone(WorldGateway.from_run(self.run, {**cfg, "database": None}).store)
        gateway = self.start()
        self.assertIn("ledger", gateway.prompt_summary())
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
                self.assertEqual(help_result["actor"]["name"], actor["name"])
                db_help = help_result["providers"]["db"]
                self.assertEqual(set(db_help["tables"]), {"books"})
                self.assertEqual(set(db_help["tables"]["books"]), ops)
                self.assertEqual(set(db_help["ops"]), ops)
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
                self.assertEqual(caught.exception.code, "CONFLICT")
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
                self.database["tables"]["books"]["concurrency"]["version_column"] = column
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
            self.assertCountEqual([req.result(timeout=10) for req in requests], ["updated", "CONFLICT"])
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
        self.assertEqual([r["op"] for r in logs], ["service_resource_call", "service_resource_call"])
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
        try:
            self.assertTrue(request(socket, payload)["result"]["matched"])
            self.assertFalse(request(socket, {**payload, "actor": SYSTEM})["ok"])
            denied = request(socket, {"action": "world", "op": "db.delete", "params": {"table": "books"}})
        except PermissionError as exc:
            self.skipTest(f"OS sandbox restricts AF_UNIX connect(): {exc}")
        self.assertEqual(denied["code"], "FORBIDDEN")
        events = [json.loads(line) for line in controller.trace.path.read_text().splitlines()]
        self.assertEqual([(e["agent_id"], e["ok"]) for e in events], [("reader", True), ("reader", False)])

    def test_handwritten_handler_and_database_coexist_and_initialize(self):
        sqlite3.connect(self.template / "world/legacy.sqlite").close()
        self.manifest["config"]["world"] = self.world = {
            "handler": "world/handler.py",
            "database": {"db": "world/legacy.sqlite"},
        }
        (self.template / "world/handler.py").write_text(
            "class WorldHandler:\n"
            "    def __init__(self, store, run_dir, config):\n"
            "        self.store = store\n"
            "    def dispatch(self, actor, op, params):\n"
            "        return {'name': self.store.path.name}\n",
            encoding="utf-8",
        )
        self.assertEqual(self.start().call(READER, "legacy.read")[0], {"name": "legacy.sqlite"})

    def test_legacy_top_level_db_and_version_column_rejected(self):
        sqlite3.connect(self.template / "world/library.sqlite").close()
        (self.template / "world/handler.py").write_text(
            "class WorldHandler:\n    def __init__(self, store, run_dir, config): pass\n",
            encoding="utf-8",
        )
        # Top-level world.db is rejected with migration guidance
        self.manifest["config"]["world"] = {"handler": "world/handler.py", "db": "world/library.sqlite"}
        with self.assertRaisesRegex(RegistryError, "world.db 已移除"):
            self.load()

        # Legacy tables.<name>.version_column is rejected
        bad_db = deepcopy(self.database)
        bad_db["tables"]["books"] = {"read_by": ["group:dev"], "version_column": "rev"}
        self.manifest["config"]["world"] = {"database": bad_db}
        with self.assertRaisesRegex(RegistryError, "version_column 已移除"):
            self.load()

        # Optimistic mode without version_column is rejected
        bad_opt = deepcopy(self.database)
        bad_opt["tables"]["books"] = {"read_by": ["group:dev"], "concurrency": {"mode": "optimistic"}}
        self.manifest["config"]["world"] = {"database": bad_opt}
        with self.assertRaisesRegex(RegistryError, "version_column"):
            self.load()

        # Mount named 'db' cannot coexist with world.database
        self.manifest["config"]["world"] = {
            "database": deepcopy(self.database),
            "mounts": {"db": {"type": "web"}},
        }
        with self.assertRaisesRegex(RegistryError, "'db'"):
            self.load()

    def test_db_query_emits_bounded_target_keys_for_read_tracking(self):
        extra = "\n".join(f"INSERT INTO books VALUES ({i}, 'B{i}', 1);" for i in range(2, 125))
        (self.template / "world/seed.sql").write_text(SEED + extra, encoding="utf-8")
        db = self.start()
        one, audit_one = db.call(READER, "db.query", {"table": "books", "where": {"id": 1}})
        self.assertEqual(len(one["rows"]), 1)
        self.assertEqual(audit_one["target_keys"], ['books:{"id":1}'])
        many, audit_many = db.call(READER, "db.query", {"table": "books", "limit": 120})
        self.assertEqual(len(many["rows"]), 120)
        self.assertEqual(len(audit_many["target_keys"]), 100)

    def test_database_and_handler_coexist_with_concurrency_only_tables(self):
        handler_src = (
            "from maslab.app.world.store import format_target_key\n"
            "class WorldHandler:\n"
            "    def __init__(self, store, run_dir, config):\n"
            "        self.store = store\n"
            "    def help(self, actor):\n"
            "        return {'ops': ['write_note']}\n"
            "    def dispatch(self, actor, op, params):\n"
            "        if op == 'write_note':\n"
            "            with self.store.write_tx() as conn:\n"
            "                _, next_rev = self.store.guard_write(conn, 'ledger', {'id': params['id']}, params.get('expected_rev'))\n"
            "                conn.execute('UPDATE ledger SET note = ? WHERE id = ?', (params['note'], params['id']))\n"
            "                return {'note': params['note'], 'next_rev': next_rev, '_audit': {'mutated': True, 'target_keys': [format_target_key('ledger', {'id': params['id']})]}}\n"
            "        raise RuntimeError(op)\n"
        )
        (self.template / "world/handler.py").write_text(handler_src, encoding="utf-8")
        (self.template / "world/seed.sql").write_text(
            SEED + "INSERT INTO ledger VALUES (1, 'v0');\n",
            encoding="utf-8",
        )
        self.manifest["config"]["world"] = self.world = {
            "handler": "world/handler.py",
            "database": {
                "seed_sql": "world/seed.sql",
                "tables": {
                    "books": {"read_by": ["group:dev"], "write_by": ["agent:Writer"], "concurrency": {"mode": "optimistic", "version_column": "rev"}},
                    # ledger has no read_by/write_by -> omitted from GenericDbProvider (db.*), managed via handler + store.guard_write
                    "ledger": {"concurrency": {"mode": "none"}},
                },
            },
        }
        gw = self.start()
        help_res, _ = gw.call(READER, "help")
        self.assertEqual(set(help_res["providers"]["db"]["tables"]), {"books"})
        self.assertEqual(help_res["providers"]["handler"], {"ops": ["write_note"]})
        with self.assertRaises(WorldError) as denied:
            gw.call(OPS, "db.query", {"table": "ledger"})
        self.assertEqual(denied.exception.code, "FORBIDDEN")
        res, audit = gw.call(OPS, "write_note", {"id": 1, "note": "v1"})
        self.assertEqual(res["note"], "v1")
        self.assertTrue(audit["mutated"])

    def test_db_and_sqlite3_extensions_supported(self):
        for ext in (".db", ".sqlite3"):
            with self.subTest(ext=ext):
                rel = f"world/library{ext}"
                src_db = self.template / rel
                if src_db.exists():
                    src_db.unlink()
                with sqlite3.connect(src_db) as conn:
                    conn.executescript(SEED)
                db_cfg = deepcopy(self.database)
                db_cfg.pop("seed_sql", None)
                db_cfg["db"] = rel
                db_cfg["invariants"] = [
                    {
                        "id": "non_blank_title",
                        "assert_sql": "SELECT NOT EXISTS (SELECT 1 FROM books WHERE trim(title) = '')",
                        "message": "Book title must not be blank",
                    }
                ]
                self.manifest["config"]["world"] = {"database": db_cfg}
                (self.template / "scenario.json").write_text(json.dumps(self.manifest), encoding="utf-8")
                loaded, _, _ = load_template(self.template)
                self.assertEqual(loaded["world"]["database"]["db"], rel)

                run_dir = self.run / ext.lstrip(".")
                run_dir.mkdir(parents=True, exist_ok=True)
                cfg = stage_world(
                    self.template,
                    run_dir,
                    self.manifest["config"]["world"],
                    groups={"dev"},
                    agent_names={"Reader", "Writer", "Ops"},
                )
                gw = WorldGateway.from_run(run_dir, cfg)
                self.addCleanup(gw.close)
                gw.initialize()
                self.assertEqual(stat.S_IMODE((run_dir / rel).stat().st_mode), 0o600)

                rows, _ = gw.call(READER, "db.query", {"table": "books", "where": {"id": 1}})
                self.assertEqual(rows["rows"][0]["title"], "First edition")
                with self.assertRaises(WorldError) as inv_err:
                    gw.call(WRITER, "db.update", {"table": "books", "key": {"id": 1}, "values": {"title": "   "}, "expected_rev": 1})
                self.assertEqual(inv_err.exception.code, "INVARIANT_VIOLATION")
                upd, _ = gw.call(WRITER, "db.update", {"table": "books", "key": {"id": 1}, "values": {"title": "Second"}, "expected_rev": 1})
                self.assertEqual(upd["rev"], 2)

        bad_rel = "world/library.txt"
        (self.template / bad_rel).write_text("not sqlite", encoding="utf-8")
        bad_cfg = deepcopy(self.database)
        bad_cfg.pop("seed_sql", None)
        bad_cfg["db"] = bad_rel
        self.manifest["config"]["world"] = {"database": bad_cfg}
        with self.assertRaises(RegistryError):
            self.load()
