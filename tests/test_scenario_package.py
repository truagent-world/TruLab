import copy
import io
import json
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import zipfile
from maslab.app.scenario import load_scenario
from maslab.app.scenario_package import import_files, import_zip, validate_package
from maslab.app.registry import RegistryError


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.package = self.root / "package"
        self.package.mkdir()
        (self.package / "public").mkdir()
        (self.package / "public/data.csv").write_bytes(b"id,units\nA,3\n")
        self.manifest = {
            "schema_version": "2.0",
            "id": "sample",
            "version": "1.0.0",
            "title": "Example",
            "description": "Synthetic data",
            "license": "CC0-1.0",
            "config": {
                "groups": ["team"],
                "agents": [{"name": "owner", "groups": ["team"]}],
                "channels": [{"name": "room", "groups": ["team"], "agents": ["owner"], "wake_mode": "all"}],
                "tasks": [{"channel": "room", "title": "Read data", "instruction": "Read public data and write output/result.json."}],
            },
            "outputs": [{"path": "channels/room/output", "description": "Result JSON"}],
        }
        self.write()

    def write(self):
        (self.package / "scenario.json").write_text(json.dumps(self.manifest))

    def zip(self, name="package.zip", extra=None):
        archive = self.root / name
        with zipfile.ZipFile(archive, "w") as z:
            for file in self.package.rglob("*"):
                if file.is_file():
                    z.write(file, str(file.relative_to(self.package)))
            if extra:
                extra(z)
        return archive

    def test_import_world_without_tasks_then_inject_standalone_plan(self):
        self.manifest["config"].pop("tasks")
        self.write()
        folder = import_zip(self.zip(), self.root / "catalog")
        base, _ = load_scenario(folder)
        self.assertEqual(base["tasks"], [])
        task = {"channel": "room", "title": "Review", "instruction": "Review public/data.csv"}
        plan = self.root / "tasks.json"
        plan.write_text(json.dumps({"tasks": [task]}))
        self.assertEqual(load_scenario(folder, tasks_file=plan)[0]["tasks"], [task])

    def test_json_template_and_immutable_version_import(self):
        config, _ = load_scenario(self.package)
        self.assertEqual(config["tasks"][0]["channel"], "room")
        folder = import_zip(self.zip(), self.root / "catalog")
        self.assertEqual(folder.name, "sample-v1_0_0")
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        self.assertTrue((folder / "channels/room/output").is_dir())
        with self.assertRaisesRegex(RegistryError, "已经存在"):
            import_zip(self.zip("again.zip"), self.root / "catalog")
        self.manifest["version"] = "1.0.1"
        self.write()
        self.assertNotEqual(import_zip(self.zip("next.zip"), self.root / "catalog"), folder)

    def test_cli_validate_and_import_allow_companion_scripts_and_extra_files(self):
        from maslab.__main__ import _main
        (self.package / "scripts").mkdir()
        (self.package / "scripts/helper.py").write_text('print("ok")\n')
        (self.package / "reports").mkdir()
        (self.package / "reports/summary.md").write_text("# Summary\n")
        (self.package / "public/data.csv").write_bytes(b"id,units\nA,99\n")
        _, fingerprint = load_scenario(self.package)
        archive = self.zip()
        for action in ("validate", "import"):
            args = ["maslab", "scenario", action, str(self.package if action == "validate" else archive)]
            if action == "import":
                args += ["--destination", str(self.root / "catalog")]
            with self.subTest(action=action), patch("sys.argv", args), patch(
                "sys.stdout", new_callable=io.StringIO
            ) as output:
                _main()
                self.assertIn("sample-v1_0_0", output.getvalue())
                if action == "validate":
                    self.assertIn("fingerprint=" + fingerprint, output.getvalue())

    def test_upload_does_not_execute_python(self):
        marker = self.root / "executed"
        (self.package / "scenario.py").write_text(f"open({str(marker)!r},'w').write('BAD')\nSCENARIO={{}}")
        import_zip(self.zip(), self.root / "catalog")
        self.assertFalse(marker.exists())
        (self.package / "scenario.json").unlink()
        with self.assertRaises(RegistryError):
            import_zip(self.zip("py_only.zip"), self.root / "catalog")
        self.assertFalse(marker.exists())

    def test_imports_sources_for_declared_agent_only(self):
        inbox = self.package / "sources/owner"
        inbox.mkdir(parents=True)
        letter = inbox / "letter.txt"
        letter.write_bytes(b"letter")
        imported = import_zip(self.zip(), self.root / "catalog")
        self.assertEqual((imported / "sources/owner/letter.txt").read_bytes(), b"letter")
        inbox.rename(inbox.with_name("stranger"))
        with self.assertRaisesRegex(RegistryError, "sources/stranger"):
            load_scenario(self.package)

    def test_zip_traversal_and_symlink_rejected(self):
        for i, extra in enumerate([lambda z: z.writestr("../escape", "bad"), self.symlink]):
            with self.subTest(case=i), self.assertRaises(RegistryError):
                import_zip(self.zip(f"bad{i}.zip", extra), self.root / "catalog")
        self.assertFalse((self.root / "escape").exists())

    def symlink(self, z):
        info = zipfile.ZipInfo("public/link")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(info, "/etc/passwd")

    def test_invalid_references_and_credentials_rejected(self):
        initial = copy.deepcopy(self.manifest)
        cases = []
        m = copy.deepcopy(initial); m["config"]["channels"][0]["agents"] = ["missing"]; cases.append(m)
        m = copy.deepcopy(initial); m["config"]["channels"][0]["groups"] = ["missing"]; cases.append(m)
        m = copy.deepcopy(initial); m["outputs"][0]["path"] = "channels/missing/output"; cases.append(m)
        m = copy.deepcopy(initial); m["outputs"][0]["path"] = "groups/team/output"; cases.append(m)
        for m in cases:
            self.manifest = m
            self.write()
            with self.assertRaises(RegistryError):
                load_scenario(self.package)
        self.manifest = initial
        self.write()
        (self.package / ".env").write_text("SECRET=1\n")
        with self.assertRaises(RegistryError):
            load_scenario(self.package)

    def test_v1_and_python_scenarios_are_rejected(self):
        self.manifest["schema_version"] = "1.0"
        self.write()
        with self.assertRaises(RegistryError):
            load_scenario(self.package)
        (self.package / "scenario.json").unlink()
        (self.package / "scenario.py").write_text("SCENARIO = {}")
        with self.assertRaises(RegistryError):
            load_scenario(self.package)

    def test_imported_json_uses_the_existing_task_initialization(self):
        import test_scenario
        from maslab.app.scenario import initialize
        fixture = test_scenario.ScenarioTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        folder = import_zip(self.zip(), self.root / "catalog")
        initialize(fixture.c, folder)
        state = fixture.c.registry.read()
        self.assertEqual(len(state["tasks"]), 1)
        cid = next(k for k, v in state["channels"].items() if v["name"] == "room")
        self.assertTrue((fixture.c.env.paths(cid).channel_dir / "output").is_dir())

    def test_outputs_optional_and_empty_allowed(self):
        import test_scenario
        from maslab.app.scenario import initialize

        for label, update in (("omitted", None), ("empty", [])):
            with self.subTest(outputs=label):
                m = copy.deepcopy(self.manifest)
                m["version"] = f"1.0.{0 if update is None else 1}"
                if update is None:
                    m.pop("outputs", None)
                else:
                    m["outputs"] = update
                (self.package / "scenario.json").write_text(json.dumps(m), encoding="utf-8")
                cfg, _ = load_scenario(self.package)
                self.assertEqual(cfg["tasks"][0]["channel"], "room")
                folder = import_zip(self.zip(f"{label}.zip"), self.root / "catalog")
                fixture = test_scenario.ScenarioTests()
                fixture.setUp()
                self.addCleanup(fixture.doCleanups)
                initialize(fixture.c, folder)
                self.assertTrue(fixture.c.registry.read()["scenario_initialized"])

    def test_import_files_and_cli_with_manifest_and_db(self):
        from maslab.__main__ import _main

        resolved_root = self.root.resolve()
        loose = resolved_root / "loose"
        loose.mkdir()
        catalog = resolved_root / "catalog"

        db_file = loose / "orders.db"
        with sqlite3.connect(db_file) as conn:
            conn.executescript("CREATE TABLE orders (id INTEGER PRIMARY KEY, status TEXT NOT NULL, rev INTEGER NOT NULL);")
        sqlite3_file = loose / "custom.sqlite3"
        with sqlite3.connect(sqlite3_file) as conn:
            conn.executescript("CREATE TABLE orders (id INTEGER PRIMARY KEY, status TEXT NOT NULL, rev INTEGER NOT NULL);")
        sql_file = loose / "init.sql"
        sql_file.write_text(
            "CREATE TABLE orders (id INTEGER PRIMARY KEY, status TEXT NOT NULL, rev INTEGER NOT NULL);\n",
            encoding="utf-8",
        )

        # 1. Flat filename "db": "orders.db" + CLI validate/import with --db
        m1 = copy.deepcopy(self.manifest)
        m1.pop("outputs", None)
        m1["id"] = "orders_app"
        m1["config"]["world"] = {
            "database": {
                "db": "orders.db",
                "tables": {"orders": {"read_by": ["group:team"], "write_by": ["group:team"]}},
            }
        }
        j1 = loose / "my_scenario.json"
        j1.write_text(json.dumps(m1), encoding="utf-8")
        with patch("sys.argv", ["maslab", "validate", str(j1), "--db", str(db_file)]), patch(
            "sys.stdout", new_callable=io.StringIO
        ) as out:
            _main()
            self.assertIn("VALID orders_app-v1_0_0", out.getvalue())

        with patch(
            "sys.argv",
            ["maslab", "scenario", "import", str(j1), "--db", str(db_file), "--destination", str(catalog)],
        ), patch("sys.stdout", new_callable=io.StringIO) as out:
            _main()
            self.assertIn("IMPORTED ", out.getvalue())
        imported1 = catalog / "orders_app-v1_0_0"
        self.assertTrue((imported1 / "world/orders.db").is_file())
        loaded1 = json.loads((imported1 / "scenario.json").read_text(encoding="utf-8"))
        self.assertEqual(loaded1["config"]["world"]["database"]["db"], "world/orders.db")

        # Duplicate version is rejected cleanly
        with self.assertRaisesRegex(RegistryError, "已经存在"):
            import_files(j1, catalog, db_path=db_file)

        # 2. Omitted world.database.db filled automatically from --db .sqlite3
        m2 = copy.deepcopy(m1)
        m2["version"] = "1.0.1"
        m2["config"]["world"]["database"].pop("db")
        j2 = loose / "v2.json"
        j2.write_text(json.dumps(m2), encoding="utf-8")
        imported2 = import_files(j2, catalog, db_path=sqlite3_file)
        self.assertTrue((imported2 / "world/custom.sqlite3").is_file())
        loaded2 = json.loads((imported2 / "scenario.json").read_text(encoding="utf-8"))
        self.assertEqual(loaded2["config"]["world"]["database"]["db"], "world/custom.sqlite3")

        # 3. Explicit seed_sql with .sql file
        m3 = copy.deepcopy(m1)
        m3["version"] = "1.0.2"
        m3["config"]["world"]["database"] = {
            "seed_sql": "world/init.sql",
            "tables": {"orders": {"read_by": ["group:team"]}},
        }
        j3 = loose / "v3.json"
        j3.write_text(json.dumps(m3), encoding="utf-8")
        imported3 = import_files(j3, catalog, db_path=sql_file)
        self.assertTrue((imported3 / "world/init.sql").is_file())

        # 4. JSON-only scenario without --db
        m4 = copy.deepcopy(self.manifest)
        m4.pop("outputs", None)
        m4["id"] = "json_only"
        j4 = loose / "json_only.json"
        j4.write_text(json.dumps(m4), encoding="utf-8")
        with patch("sys.argv", ["maslab", "validate", str(j4)]), patch("sys.stdout", new_callable=io.StringIO) as out:
            _main()
            self.assertIn("VALID json_only-v1_0_0", out.getvalue())

        # 5. Rejection cases
        with self.assertRaisesRegex(RegistryError, "冲突"):
            import_files(j1, catalog, db_path=sql_file)
        bad_txt = loose / "bad.txt"
        bad_txt.write_text("bad", encoding="utf-8")
        with self.assertRaisesRegex(RegistryError, "扩展名"):
            import_files(j1, catalog, db_path=bad_txt)
        sym_json = loose / "link.json"
        sym_json.symlink_to(j4)
        with self.assertRaisesRegex(RegistryError, "符号链接"):
            import_files(sym_json, catalog)
        sym_db = loose / "link.db"
        sym_db.symlink_to(db_file)
        with self.assertRaisesRegex(RegistryError, "符号链接"):
            import_files(j1, catalog, db_path=sym_db)
        archive = self.zip("plain.zip")
        resolved_pkg = resolved_root / "dir_pkg"
        resolved_pkg.mkdir()
        (resolved_pkg / "scenario.json").write_text(j4.read_text(encoding="utf-8"), encoding="utf-8")
        for bad_target in (archive, resolved_pkg):
            with patch("sys.argv", ["maslab", "validate", str(bad_target), "--db", str(db_file)]), patch(
                "sys.stderr", new_callable=io.StringIO
            ):
                with self.assertRaises(SystemExit):
                    _main()

    def test_two_file_nocode_end_to_end_initialize_events_and_trace(self):
        tests_dir = Path(__file__).resolve().parent
        if str(tests_dir) not in sys.path:
            sys.path.insert(0, str(tests_dir))
        from test_scenario import World
        from maslab.analysis.export import export_snapshot
        from maslab.app.controller import RunController
        from maslab.app.events import tick_events
        from maslab.app.observability import Observer
        from maslab.app.registry import RunRegistry
        from maslab.app.scenario import initialize
        from maslab.app.tasks import Tasks
        from maslab.app.trace import Trace
        from maslab.protocol.errors import WorldError
        from maslab.runtime.environment import RunEnvironment

        base = self.root.resolve()
        loose = base / "two_files"
        loose.mkdir()
        db_file = loose / "orders.db"
        with sqlite3.connect(db_file) as conn:
            conn.executescript(
                """
                CREATE TABLE orders (
                    id INTEGER PRIMARY KEY,
                    item TEXT NOT NULL,
                    status TEXT NOT NULL,
                    rev INTEGER NOT NULL
                );
                INSERT INTO orders (id, item, status, rev) VALUES (1, 'book', 'pending', 1);
                """
            )
        manifest = {
            "schema_version": "2.0",
            "id": "two_file_demo",
            "version": "1.0.0",
            "title": "Two-File No-Code Demo",
            "description": "Only scenario.json and orders.db uploaded",
            "license": "CC0-1.0",
            "config": {
                "groups": ["ops"],
                "agents": [{"name": "Clerk", "role": "Confirm pending orders", "groups": ["ops"]}],
                "channels": [{"name": "desk", "groups": ["ops"], "wake_mode": "all"}],
                "tasks": [{"channel": "desk", "title": "Confirm order #1", "instruction": "Run confirm_order."}],
                "world": {
                    "database": {
                        "db": "orders.db",
                        "tables": {"orders": {"concurrency": {"mode": "optimistic", "version_column": "rev"}}},
                        "invariants": [
                            {
                                "id": "valid_status",
                                "assert_sql": "SELECT NOT EXISTS (SELECT 1 FROM orders WHERE status NOT IN ('pending', 'confirmed'))",
                                "message": "status must remain pending or confirmed",
                            }
                        ],
                    },
                    "operations": {
                        "get_order": {
                            "kind": "read",
                            "params": {"order_id": {"type": "int", "required": True}},
                            "cardinality": "one",
                            "target_keys": ["orders:id={order_id}"],
                            "sql": "SELECT id, item, status, rev FROM orders WHERE id = :order_id",
                        },
                        "is_order_confirmed": {
                            "kind": "read",
                            "params": {"order_id": {"type": "int", "required": True}},
                            "cardinality": "optional_one",
                            "sql": "SELECT id FROM orders WHERE id = :order_id AND status = 'confirmed' LIMIT 1",
                        },
                        "confirm_order": {
                            "kind": "write",
                            "allowed_by": ["group:ops"],
                            "params": {
                                "order_id": {"type": "int", "required": True},
                                "status": {"type": "string", "required": True},
                                "expected_rev": {"type": "int", "required": True},
                            },
                            "guards": [
                                {"alias": "o", "table": "orders", "key": {"id": ":order_id"}, "expected_rev": ":expected_rev"}
                            ],
                            "steps": [
                                {
                                    "sql": "UPDATE orders SET status = :status, rev = :_guard_o_next_rev WHERE id = :order_id",
                                    "expect_rowcount": 1,
                                }
                            ],
                            "returns_sql": "SELECT id, item, status, rev FROM orders WHERE id = :order_id",
                        },
                    },
                },
                "events": [
                    {
                        "id": "ev_confirmed",
                        "trigger": {"type": "world", "op": "is_order_confirmed", "params": {"order_id": 1}},
                        "actions": [
                            {
                                "type": "message_send",
                                "channel": "desk",
                                "body": "Order 1 confirmed.",
                            }
                        ],
                    }
                ],
            },
        }
        json_file = loose / "my_scenario.json"
        json_file.write_text(json.dumps(manifest), encoding="utf-8")

        pkg = import_files(json_file, base / "catalog", db_path=db_file)
        run_dir = base / "runs/TwoFileRun"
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
        c.env = RunEnvironment(run_dir, base / "state")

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
        c.tasks = Tasks(c.registry, c.client, c.require_member, c.trace, actor_resolver=c._actor_for, world_checker=c.check_world)
        c._note = Mock()
        c.reload()

        observer_closed = False
        try:
            initialize(c, pkg)
            state = c.registry.read()
            clerk_id = next(iter(state["agents"]))
            c.api_keys[clerk_id] = "sk-test"
            task_id = next(iter(state["tasks"]))
            c.transition_task(task_id, clerk_id, "claim")

            before = c.dispatch_world(clerk_id, "get_order", {"order_id": 1})
            self.assertEqual(before["row"]["status"], "pending")
            self.assertEqual(tick_events(c, now=10.0), [])

            with self.assertRaises(WorldError) as inv_err:
                c.dispatch_world(clerk_id, "confirm_order", {"order_id": 1, "status": "bogus", "expected_rev": 1})
            self.assertEqual(inv_err.exception.code, "INVARIANT_VIOLATION")

            res = c.dispatch_world(clerk_id, "confirm_order", {"order_id": 1, "status": "confirmed", "expected_rev": 1})
            self.assertEqual((res["status"], res["rev"]), ("confirmed", 2))

            fired = tick_events(c, now=15.0)
            self.assertEqual([ev["event_id"] for ev in fired], ["ev_confirmed"])
            self.assertEqual(fired[0]["actions"][0]["type"], "message_send")
            c.transition_task(task_id, clerk_id, "complete")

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
            svc_events = [ev["data"] for ev in merged["events"] if ev["type"] == "resource.service_called"]
            self.assertTrue(any(d.get("op") == "confirm_order" and d.get("error_code") == "INVARIANT_VIOLATION" for d in svc_events))
            self.assertTrue(any(d.get("op") == "confirm_order" and d.get("ok") and d.get("mutated") for d in svc_events))
        finally:
            if c.world:
                c.world.close()
                c.world = None
            if not observer_closed:
                c.observer.close()
            c.registry.close()
