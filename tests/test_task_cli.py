"""Exercise offline validation, external Run inputs and bounded batch execution."""
from contextlib import chdir, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from maslab.__main__ import _main
from maslab.app.batch import run_batch
from maslab.app.registry import RegistryError, RunRegistry
from maslab.app.scenario import load_scenario


class TaskCliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(chdir(self.root))
        self.scenario = Path("scenarios/example")
        self.scenario.mkdir(parents=True)
        self.config = {
            "groups": ["dev"], "agents": [{"name": "Alice", "groups": ["dev"]}],
            "channels": [{"name": "engineering", "groups": ["dev"]}],
            "task_templates": {"review": {"channel": "engineering", "title": "Review {item}",
                                           "instruction": "Read {item}", "eligible": ["group:dev"]}},
            "tasks": [{"channel": "engineering", "title": "Initial", "instruction": "Get started"}],
        }
        self.manifest = {
            "schema_version": "2.0", "id": "example", "version": "1.0.0", "title": "Example",
            "description": "Task orchestration fixture", "license": "CC0-1.0", "config": self.config,
            "outputs": [{"path": "channels/engineering/output", "description": "Results"}],
        }
        (self.scenario / "scenario.json").write_text(json.dumps(self.manifest))
        self.jobs = Path("jobs")
        self.jobs.mkdir()
        self.overlay = self.jobs / "tasks.json"
        self.overlay.write_text(json.dumps({"mode": "replace", "tasks": [
            {"template": "review", "params": {"item": "the report"}},
        ]}))
        self.batch = self.jobs / "batch.json"

    def cli(self, *args):
        output = io.StringIO()
        with patch.object(sys, "argv", ["maslab", *map(str, args)]), redirect_stdout(output):
            _main()
        return output.getvalue()

    def test_validate_directory_and_zip_are_offline_and_reject_hidden_files(self):
        output = self.cli("validate", self.scenario)
        self.assertIn("VALID example-v1_0_0", output)
        self.assertIn("task_templates=1", output)
        archive = self.root / "scenario.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.write(self.scenario / "scenario.json", "scenario.json")
        self.assertEqual(self.cli("validate", archive), output)
        (self.scenario / ".env").write_text("private")
        with zipfile.ZipFile(archive, "a") as z:
            z.write(self.scenario / ".env", ".env")
        for path in (self.scenario, archive):
            with self.subTest(path=path), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                self.cli("validate", path)
            self.assertNotEqual(error.exception.code, 0)
        self.assertFalse(Path("runs").exists())

    def test_run_tasks_file_reaches_initialize_before_side_effects(self):
        with patch("maslab.app.controller.connect"), patch("maslab.app.controller.RunController") as controller, \
                patch("maslab.app.scenario.initialize") as init:
            controller.return_value.prepare_admin.return_value = None
            self.cli("run", "RunA", "--scenario", "example", "--tasks-file", self.overlay, "--init-only")
            config, fingerprint = init.call_args.kwargs["prepared"]
            self.assertEqual([t["title"] for t in config["tasks"]], ["Review the report"])
            self.assertNotEqual(fingerprint, load_scenario(self.scenario)[1])
            self.overlay.write_text('{"tasks":[{"template":"missing"}]}')
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.cli("run", "Bad", "--scenario", "example", "--tasks-file", self.overlay)
            self.assertEqual(controller.call_count, 1)
            self.assertFalse(Path("runs/Bad").exists())

    def test_external_template_parameters_preserve_literal_braces(self):
        text = '/books/{id} f"{key}" {{var}}'
        self.overlay.write_text(json.dumps({"tasks": [{"template": "review", "params": {"item": text}}]}))
        config, _ = load_scenario(self.scenario, tasks_file=self.overlay)
        self.assertEqual(config["tasks"][-1]["instruction"], "Read " + text)

    def test_resume_compares_explicit_overlay_against_saved_run(self):
        _, fingerprint = load_scenario(self.scenario, tasks_file=self.overlay)
        registry = RunRegistry(Path("runs/Existing"), create=True)
        with registry.transaction() as state:
            state.update(scenario="example", scenario_initialized=True, scenario_fingerprint=fingerprint)
        with patch("maslab.app.controller.connect") as connect, patch("maslab.app.controller.RunController") as controller, \
                patch("maslab.app.scenario.initialize") as init:
            controller.return_value.prepare_admin.return_value = None
            self.cli("run", "Existing", "--tasks-file", self.overlay, "--init-only")
            self.assertEqual(init.call_args.kwargs["prepared"][1], fingerprint)
            self.overlay.write_text('{"mode":"replace","tasks":[{"template":"review","params":{"item":"other"}}]}')
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.cli("run", "Existing", "--tasks-file", self.overlay, "--init-only")
            self.assertEqual(connect.call_count, 1)

    def write_batch(self, runs, parallel=2):
        self.batch.write_text(json.dumps({"max_parallel": parallel, "runs": runs}))

    def test_batch_limits_concurrency_and_reports_each_run_in_manifest_order(self):
        self.write_batch([{"run_id": run_id, "scenario": "example", "tasks_file": "tasks.json",
                           "duration": 9, "idle_timeout": 2}
                          for run_id in ["A", "B", "C", "-D"]])
        started, active = [], set()
        high_water = 0

        def launch(argv):
            nonlocal high_water
            run_id = argv[-1]
            self.assertEqual(argv[:4], [sys.executable, "-m", "maslab", "run"])
            self.assertEqual(argv[argv.index("--tasks-file") + 1], str(self.overlay.absolute()))
            self.assertEqual(argv[argv.index("--duration") + 1], "9")
            self.assertEqual(argv[argv.index("--idle-timeout") + 1], "2")
            self.assertIn("--non-interactive", argv)
            started.append(run_id)
            active.add(run_id)
            high_water = max(high_water, len(active))

            def poll():
                if run_id == "A" and "C" not in started:
                    return None  # B ends and its slot can start C while A is still active.
                active.remove(run_id)
                return 5 if run_id == "B" else 0

            return Mock(poll=poll)

        result = run_batch(self.batch, launch=launch)
        self.assertEqual(high_water, 2)
        self.assertEqual(started, ["A", "B", "C", "-D"])
        self.assertEqual([r["run_id"] for r in result], started)
        self.assertEqual([r["exit_code"] for r in result], [0, 5, 0, 0])
        self.assertEqual([r["status"] for r in result], ["succeeded", "failed", "succeeded", "succeeded"])
        self.assertEqual(result[0]["path"], str(Path("runs/A").absolute()))
        output = io.StringIO()
        with patch("maslab.app.batch.run_batch", return_value=result), redirect_stdout(output), \
                patch.object(sys, "argv", ["maslab", "batch", str(self.batch)]), self.assertRaises(SystemExit) as exc:
            _main()
        self.assertEqual(exc.exception.code, 1)
        self.assertEqual(json.loads(output.getvalue())["runs"], result)

    def test_batch_preflights_all_entries_before_launch(self):
        launch = Mock()
        good = {"run_id": "One", "scenario": "example"}
        for change in ({"run_id": "One"}, {"run_id": "../Escape"}, {"scenario": "missing"},
                       {"idle_timeout": -1}, {"duration": True}, {"duration": float("nan")},
                       {"tasks_file": "missing.json"}, {"unexpected": True}):
            self.write_batch([good, {**good, "run_id": "Two", **change}])
            with self.subTest(change=change), self.assertRaises((RegistryError, OSError)):
                run_batch(self.batch, launch=launch)
        self.write_batch([good], parallel=0)
        with self.assertRaises(RegistryError):
            run_batch(self.batch, launch=launch)
        launch.assert_not_called()

    def test_batch_refuses_symlinked_input_and_launch_error_keeps_remaining_jobs(self):
        self.write_batch([{"run_id": name, "scenario": "example"} for name in ("A", "B")])
        link = self.jobs / "link.json"
        link.symlink_to(self.batch.name)
        launch = Mock(side_effect=[OSError("spawn failed"), Mock(poll=Mock(return_value=0))])
        with self.assertRaises(RegistryError):
            run_batch(link, launch=launch)
        launch.assert_not_called()
        failed, succeeded = run_batch(self.batch, launch=launch)
        self.assertEqual((failed["status"], failed["exit_code"]), ("failed", None))
        self.assertEqual(succeeded["exit_code"], 0)

    def test_batch_defaults_and_interrupt_reap_active_children(self):
        self.write_batch([{"run_id": name, "scenario": "example"} for name in ("A", "B")], parallel=1)
        process = Mock()
        process.poll.side_effect = KeyboardInterrupt
        launch = Mock(return_value=process)
        with self.assertRaises(KeyboardInterrupt):
            run_batch(self.batch, launch=launch)
        self.assertEqual(launch.call_count, 1)
        argv = launch.call_args.args[0]
        self.assertEqual(argv[argv.index("--idle-timeout") + 1], "60")
        process.terminate.assert_called_once_with()
        process.wait.assert_called_once()
