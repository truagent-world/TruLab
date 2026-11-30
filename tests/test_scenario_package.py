import copy
import io
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from maslab.app.scenario import load_scenario
from maslab.app.scenario_package import import_zip, validate_package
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
