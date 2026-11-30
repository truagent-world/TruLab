import hashlib
from pathlib import Path
import stat
import tempfile
import unittest
import zipfile

from maslab.app.scenario import load_template
from maslab.app.scenario_package import import_zip, validate_package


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
