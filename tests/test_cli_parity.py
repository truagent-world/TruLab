"""Unit tests for pure-CLI scenario authoring, Code Escape Hatch, built-in guide, and canonical Run observation."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from trulab.cli.guide_cmd import TOPICS, format_guide
from trulab.cli.scenario_authoring import apply_custom_code, export_custom_code, format_scenario_overview
from trulab.observability.run_artifacts import format_run_chat_cli, format_run_trace_cli
from trulab.paths import REPO_ROOT, scenarios_root
from trulab.protocol.errors import RegistryError
from trulab.scenario.catalog import list_catalog

ROOT = Path(__file__).resolve().parents[1]


def _run_cli(*args: str, cwd: Path | None = None, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "trulab", *args],
        cwd=str(cwd or ROOT),
        env=env,
        text=True,
        capture_output=True,
    )


class CliParityTests(unittest.TestCase):
    def test_default_scenarios_root_is_sibling_and_rejects_in_repo_paths(self):
        with patch.dict(os.environ, {"TRULAB_SCENARIOS_DIR": ""}):
            resolved = scenarios_root()
            self.assertEqual(resolved.resolve(), (REPO_ROOT.parent / "Scenarios").resolve())
            self.assertFalse(resolved.resolve().is_relative_to(REPO_ROOT.resolve()))

        # TRULAB_SCENARIOS_DIR pointing at TruLab root or inside TruLab must be rejected.
        for bad in (str(REPO_ROOT), str(REPO_ROOT / "scenarios"), str(REPO_ROOT / "trulab")):
            with patch.dict(os.environ, {"TRULAB_SCENARIOS_DIR": bad}):
                with self.assertRaisesRegex(RegistryError, "outside the TruLab repository"):
                    scenarios_root()

            cli_list = _run_cli("scenario", "list", env_extra={"TRULAB_SCENARIOS_DIR": bad})
            self.assertNotEqual(cli_list.returncode, 0)
            self.assertIn("outside the TruLab repository", cli_list.stderr)

            cli_init = _run_cli(
                "scenario", "init", "blocked_lab",
                "--with-agent", "Editor",
                "--with-task", "Should fail",
                env_extra={"TRULAB_SCENARIOS_DIR": bad},
            )
            self.assertNotEqual(cli_init.returncode, 0)
            self.assertIn("outside the TruLab repository", cli_init.stderr)

    def test_missing_scenarios_guidance(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "no_such_scenarios"
            with self.assertRaises(RegistryError) as ctx:
                list_catalog(missing)
            msg = str(ctx.exception)
            self.assertIn("trulab scenario init", msg)
            self.assertIn("https://github.com/truagent-world/Scenarios", msg)
            self.assertIn("trulab scenario import", msg)

    def test_scenario_init_requires_agent_and_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = _run_cli("scenario", "init", "my_lab", env_extra={"TRULAB_SCENARIOS_DIR": tmp})
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("--with-agent", res.stderr)
            self.assertIn("--with-task", res.stderr)

    def test_scenario_init_show_and_escape_hatch_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            scenarios_dir = tmp_path / "Scenarios"
            env_ext = {"TRULAB_SCENARIOS_DIR": str(scenarios_dir)}
            sample_file = tmp_path / "brief.md"
            sample_file.write_text("# Brief\nVerify year 2020.\n", encoding="utf-8")

            # 1. Create minimal scenario with explicit agent, task, file, and --custom_code
            created = _run_cli(
                "scenario", "init", "mini_lab",
                "--with-agent", "Editor",
                "--with-agent", "Reviewer",
                "--with-task", "Verify the brief and prepare notes",
                "--with-file", str(sample_file),
                "--custom_code",
                env_extra=env_ext,
            )
            self.assertEqual(created.returncode, 0, created.stderr)
            self.assertIn("CREATED mini_lab", created.stdout)
            pkg = scenarios_dir / "mini_lab"
            self.assertTrue((pkg / "world" / "public" / "brief.md").is_file())
            self.assertTrue((pkg / "examples" / "scenario_custom_code.py").is_file())

            # Re-creating without --overwrite fails cleanly.
            dup = _run_cli(
                "scenario", "init", "mini_lab",
                "--with-agent", "Editor",
                "--with-task", "Task",
                env_extra=env_ext,
            )
            self.assertNotEqual(dup.returncode, 0)
            self.assertIn("--overwrite", dup.stderr)

            # 2. Inspect via `scenario show`
            overview = format_scenario_overview("mini_lab", root=scenarios_dir)
            self.assertIn("SCENARIO mini_lab", overview)
            self.assertIn("Editor", overview)
            self.assertIn("Reviewer", overview)
            self.assertIn("public/brief.md", overview)

            # 3. Export & apply Custom Code (L1 OVERRIDES + L2 WorldHandler)
            exported = export_custom_code("mini_lab", out=tmp_path / "ext.py", root=scenarios_dir)
            self.assertIn("OVERRIDES", exported.read_text(encoding="utf-8"))

            custom_py = tmp_path / "apply_me.py"
            custom_py.write_text(
                '''
OVERRIDES = {
    "briefing": "Always verify references before closing.",
    "world": {
        "files": {
            "collections": {
                "deliveries": {
                    "prefix": "deliveries/",
                    "read_by": ["*"],
                    "create_by": ["*"],
                    "write_by": ["*"],
                }
            }
        }
    },
}

from trulab.world_sdk import Actor, WorldHandler, query


class MiniWorld(WorldHandler):
    @query(summary="Return status")
    def status(self, actor: Actor) -> dict:
        return {"actor": actor.name, "ok": True}
''',
                encoding="utf-8",
            )
            applied = apply_custom_code("mini_lab", custom_py, root=scenarios_dir)
            self.assertEqual(sorted(applied["override_keys"]), ["briefing", "world"])
            self.assertTrue(applied["has_handler"])
            self.assertEqual(applied["handler_class"], "MiniWorld")
            self.assertTrue((pkg / "world" / "handler.py").is_file())

            updated_overview = format_scenario_overview("mini_lab", root=scenarios_dir)
            self.assertIn("Always verify references before closing.", updated_overview)
            self.assertIn("MiniWorld", updated_overview)
            self.assertIn("deliveries", updated_overview)

    def test_builtin_guide_topics(self):
        index = format_guide()
        self.assertIn("TruLab Built-In CLI Guide", index)
        for topic in TOPICS:
            self.assertIn(topic, index)
            body = format_guide(topic)
            self.assertTrue(len(body.splitlines()) >= 6, f"guide topic {topic} too short")

        cli = _run_cli("guide", "custom-code")
        self.assertEqual(cli.returncode, 0, cli.stderr)
        self.assertIn("Code Escape Hatch", cli.stdout)

    def test_runs_show_chat_and_trace_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "runs"
            run_dir = runs_dir / "DemoRun1"
            (run_dir / "trace").mkdir(parents=True)
            (run_dir / "state.json").write_text(
                json.dumps(
                    {
                        "scenario": "mini_lab",
                        "agents": {
                            "a1": {"name": "Editor", "groups": ["team"]},
                            "a2": {"name": "Reviewer", "groups": ["team"]},
                        },
                        "channels": {
                            "c1": {"name": "general", "kind": "collab"},
                        },
                        "tasks": {
                            "K-1": {"id": "K-1", "title": "Fix year", "state": "done", "phase": "terminal"},
                        },
                        "config": {"briefing": "Coordinate before committing."},
                    }
                ),
                encoding="utf-8",
            )
            merged_events = [
                {
                    "type": "message.sent",
                    "ts": "2026-12-15T10:00:00Z",
                    "channel_id": "c1",
                    "channel_name": "general",
                    "actor": "Editor",
                    "data": {
                        "sender": "Editor",
                        "channel_id": "c1",
                        "channel_name": "general",
                        "content": "Checking rev 2 now.",
                    },
                },
                {
                    "type": "resource.service_called",
                    "ts": "2026-12-15T10:00:05Z",
                    "actor": "Editor",
                    "data": {
                        "op": "edit_record",
                        "ok": True,
                        "revisions": [{"resource_key": "/books/OL1", "before_rev": 2, "after_rev": 3}],
                    },
                },
                {
                    "type": "resource.service_called",
                    "ts": "2026-12-15T10:00:08Z",
                    "actor": "Reviewer",
                    "data": {"op": "relink_edition", "ok": False, "error_code": "CONFLICT"},
                },
            ]
            (run_dir / "trace" / "merged.json").write_text(
                json.dumps({"schema_version": "trulab-events-v3", "events": merged_events}),
                encoding="utf-8",
            )
            (run_dir / "trace" / "controller.events.jsonl").write_text(
                "\n".join(json.dumps(ev) for ev in merged_events) + "\n",
                encoding="utf-8",
            )

            chat_text = format_run_chat_cli(run_dir)
            self.assertIn("CHAT DemoRun1", chat_text)
            self.assertIn("Checking rev 2 now.", chat_text)
            self.assertIn("#general", chat_text)

            trace_text = format_run_trace_cli(run_dir)
            self.assertIn("TRACE DemoRun1", trace_text)
            self.assertIn("edit_record", trace_text)
            self.assertIn("rev 2->3", trace_text)
            self.assertIn("ERROR:CONFLICT", trace_text)

            errors_only = format_run_trace_cli(run_dir, errors_only=True)
            self.assertIn("ERROR:CONFLICT", errors_only)
            self.assertNotIn("edit_record", errors_only)

            show_cli = _run_cli("runs", "show", "DemoRun1", "--runs-dir", str(runs_dir))
            self.assertEqual(show_cli.returncode, 0, show_cli.stderr)
            self.assertIn("Trace data:", show_cli.stdout)
            self.assertIn("merged.json", show_cli.stdout)
            self.assertIn("trulab runs chat DemoRun1", show_cli.stdout)
            self.assertIn("trulab runs trace DemoRun1", show_cli.stdout)

            chat_cli = _run_cli("runs", "chat", "DemoRun1", "--runs-dir", str(runs_dir))
            self.assertEqual(chat_cli.returncode, 0, chat_cli.stderr)
            self.assertIn("Checking rev 2 now.", chat_cli.stdout)

            trace_cli = _run_cli("runs", "trace", "DemoRun1", "--errors-only", "--runs-dir", str(runs_dir))
            self.assertEqual(trace_cli.returncode, 0, trace_cli.stderr)
            self.assertIn("ERROR:CONFLICT", trace_cli.stdout)

    def test_web_main_fails_fast_with_frontend_and_cli_guidance(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing_fe = str(Path(tmp) / "no_frontend")
            env = dict(os.environ)
            env["TRULAB_FRONTEND_DIR"] = missing_fe
            res = subprocess.run(
                [sys.executable, "-m", "trulab.web", "--port", "0"],
                cwd=str(ROOT),
                env=env,
                text=True,
                capture_output=True,
                timeout=10,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("https://github.com/truagent-world/Frontend", res.stderr)
            self.assertIn("TRULAB_FRONTEND_DIR", res.stderr)
            self.assertIn("trulab guide", res.stderr)
            self.assertIn("trulab runs show", res.stderr)


if __name__ == "__main__":
    unittest.main()
