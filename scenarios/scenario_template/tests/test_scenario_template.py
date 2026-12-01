from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tests"))

from test_scenario import World

from maslab.analysis.export import export_snapshot
from maslab.app.controller import RunController
from maslab.app.events import has_pending_blocking_events, tick_events
from maslab.app.observability import Observer
from maslab.app.registry import RegistryError, RunRegistry
from maslab.app.scenario import initialize, load_scenario, load_template
from maslab.app.scenario_package import validate_package
from maslab.app.tasks import Tasks
from maslab.app.trace import Trace
from maslab.protocol.errors import WorldError
from maslab.runtime.environment import RunEnvironment


SCENARIO_DIR = Path(__file__).resolve().parents[1]


class ScenarioTemplateTests(unittest.TestCase):
    def test_validate_overlay_initialize_world_fsm_events_and_trace_viewer_output(self):
        manifest = validate_package(SCENARIO_DIR)
        self.assertEqual(manifest["id"], "scenario_template")
        config, fingerprint, _ = load_template(SCENARIO_DIR)
        self.assertTrue(fingerprint)
        self.assertEqual([a["name"] for a in config["expanded_agents"]], ["Operator_1", "Operator_2", "Reviewer"])
        self.assertEqual(len(config["tasks"]), 2)
        self.assertIn("process_request", config["task_templates"])
        self.assertEqual(len(config["world"]["database"]["invariants"]), 5)
        self.assertEqual(len(config["world"]["operations"]), 7)

        overlay_cfg, overlay_fp = load_scenario(
            SCENARIO_DIR,
            tasks_file=SCENARIO_DIR / "examples/tasks_overlay.json",
        )
        self.assertNotEqual(overlay_fp, fingerprint)
        self.assertEqual(len(overlay_cfg["tasks"]), 3)
        self.assertTrue(overlay_cfg["tasks"][2]["title"].startswith("[REQ-OVERLAY-1]"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            run_dir = root / "runs/TemplateTestRun"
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
            c.env = RunEnvironment(run_dir, root / "state")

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
            c.tasks = Tasks(
                c.registry,
                c.client,
                c.require_member,
                c.trace,
                actor_resolver=c._actor_for,
                world_checker=c.check_world,
            )
            c._note = Mock()
            c.reload()

            observer_closed = False
            try:
                initialize(c, SCENARIO_DIR)
                state = c.registry.read()
                self.assertEqual((run_dir / "world").stat().st_mode & 0o777, 0o700)
                self.assertEqual((run_dir / ".events").stat().st_mode & 0o777, 0o700)

                by_name = {a["name"]: aid for aid, a in state["agents"].items()}
                op1, op2, reviewer = by_name["Operator_1"], by_name["Operator_2"], by_name["Reviewer"]
                for aid in (op1, op2):
                    self.assertTrue((c.env.source_path(aid) / "sop.md").is_file())
                self.assertTrue((c.env.source_path(reviewer) / "sop.md").is_file())

                by_ch = {ch["name"]: cid for cid, ch in state["channels"].items()}
                ws_dir = c.env.paths(by_ch["workspace"]).channel_dir
                rev_dir = c.env.paths(by_ch["review-desk"]).channel_dir
                self.assertEqual(state["channels"][by_ch["review-desk"]]["wake_mode"], "mention_only")
                self.assertTrue((ws_dir / "output").is_dir())
                self.assertTrue((rev_dir / "output").is_dir())

                tasks_by_title = sorted(state["tasks"].values(), key=lambda t: t["title"])
                task1, task2 = tasks_by_title[0], tasks_by_title[1]

                # Eligible gate + claim -> submit_review
                with self.assertRaises(RegistryError):
                    c.transition_task(task1["id"], reviewer, "claim")
                c.transition_task(task1["id"], op1, "claim")
                c.transition_task(task2["id"], op2, "claim")

                # World reads + dry_run + commit + optimistic conflict (with concurrency_signals)
                res_a = c.dispatch_world(op1, "get_resource", {"id": "RES-A"})["row"]
                self.assertEqual((res_a["available"], res_a["rev"]), (10, 1))

                dry = c.dispatch_world(
                    op1,
                    "reserve_resource",
                    {"alloc_id": "ALLOC-REQ-1", "req_id": "REQ-1", "resource_id": "RES-A", "units": 4, "expected_rev": 1, "dry_run": True},
                )
                self.assertTrue(dry["dry_run"])
                self.assertEqual(c.dispatch_world(op1, "get_resource", {"id": "RES-A"})["row"]["available"], 10)

                committed = c.dispatch_world(
                    op1,
                    "reserve_resource",
                    {"alloc_id": "ALLOC-REQ-1", "req_id": "REQ-1", "resource_id": "RES-A", "units": 4, "expected_rev": 1},
                )
                self.assertEqual((committed["available"], committed["reserved"], committed["resource_rev"]), (6, 4, 2))

                # Stale rev triggers CONFLICT + concurrency_signals
                with self.assertRaises(WorldError) as conflict_err:
                    c.dispatch_world(
                        op2,
                        "reserve_resource",
                        {"alloc_id": "ALLOC-REQ-2", "req_id": "REQ-A2", "resource_id": "RES-A", "units": 2, "expected_rev": 1},
                    )
                self.assertEqual(conflict_err.exception.code, "CONFLICT")
                self.assertTrue(getattr(conflict_err.exception, "_concurrency_signals", ()))

                # Role RBAC forbids Operator from deciding
                with self.assertRaises(WorldError) as forb_err:
                    c.dispatch_world(
                        op1,
                        "decide_allocation",
                        {"alloc_id": "ALLOC-REQ-1", "decision": "APPROVED", "expected_rev": 1},
                    )
                self.assertEqual(forb_err.exception.code, "FORBIDDEN")

                # World guard blocks approve_close before any allocation is decided
                c.transition_task(task1["id"], op1, "submit_review")
                with self.assertRaises(RegistryError):
                    c.transition_task(task1["id"], reviewer, "approve_close")

                # Enable clock & fire world trigger (has_pending_holds)
                c.api_keys = {aid: "sk-test" for aid in state["agents"]}
                self.assertTrue(has_pending_blocking_events(state))
                self.assertEqual([e["event_id"] for e in tick_events(c, now=1000.0)], ["ev_hold_notify"])

                # Reviewer inspects HOLD allocations and approves ALLOC-REQ-1
                holds = c.dispatch_world(reviewer, "list_allocations", {"status": "HOLD"})["rows"]
                self.assertEqual([h["id"] for h in holds], ["ALLOC-REQ-1"])
                decided = c.dispatch_world(
                    reviewer,
                    "decide_allocation",
                    {"alloc_id": "ALLOC-REQ-1", "decision": "APPROVED", "expected_rev": 1, "note": "Approved batch A"},
                )
                self.assertEqual((decided["status"], decided["alloc_rev"]), ("APPROVED", 2))

                # Double-decide blocked by PRECONDITION_FAILED
                with self.assertRaises(WorldError) as pre_err:
                    c.dispatch_world(
                        reviewer,
                        "decide_allocation",
                        {"alloc_id": "ALLOC-REQ-1", "decision": "REJECTED", "expected_rev": 2},
                    )
                self.assertEqual(pre_err.exception.code, "PRECONDITION_FAILED")

                # World guard now passes approve_close
                done_t1 = c.transition_task(task1["id"], reviewer, "approve_close")
                self.assertEqual(done_t1["phase"], "terminal")

                # Global invariant blocks negative available balance even on system_restock
                with self.assertRaises(WorldError) as inv_err:
                    c.dispatch_world(None, "system_restock", {"resource_id": "RES-A", "delta": -999}, is_system=True)
                self.assertEqual(inv_err.exception.code, "INVARIANT_VIOLATION")

                # Timed event (at T+60s) restocks RES-A, copies notice, and creates REQ-3
                fired_at = tick_events(c, now=1060.0)
                self.assertEqual([e["event_id"] for e in fired_at], ["ev_timed_restock"])
                self.assertEqual(c.dispatch_world(op1, "get_resource", {"id": "RES-A"})["row"]["available"], 11)
                self.assertTrue((ws_dir / "restock_notice.md").is_file())
                self.assertEqual(len(c.registry.read()["tasks"]), 3)
                self.assertFalse(has_pending_blocking_events(c.registry.read()))

                # File event triggers once final_decision.md meets min_bytes
                (rev_dir / "output/final_decision.md").write_text("# Final Decision\n\nALLOC-REQ-1 APPROVED.\n", encoding="utf-8")
                self.assertEqual([e["event_id"] for e in tick_events(c, now=1062.0)], ["ev_handoff_detected"])
                self.assertEqual(tick_events(c, now=1065.0), [])

                if c.world:
                    c.world.close()
                    c.world = None
                c.observer.close()
                observer_closed = True
                merged, _ = export_snapshot(run_dir, collector=lambda *a, **k: {})
                event_types = {ev["type"] for ev in merged["events"]}
                self.assertTrue(
                    {"registry.snapshot", "task.state_changed", "resource.service_called", "scenario.event_fired", "message.sent"}
                    <= event_types
                )
                svc_ops = [ev["data"] for ev in merged["events"] if ev["type"] == "resource.service_called"]
                error_codes = {d.get("error_code") for d in svc_ops if not d.get("ok")}
                self.assertTrue({"CONFLICT", "FORBIDDEN", "PRECONDITION_FAILED", "INVARIANT_VIOLATION"} <= error_codes)
                self.assertTrue(any(d.get("error_code") == "CONFLICT" and d.get("concurrency_signals") for d in svc_ops))
                fired_triggers = {
                    ev["data"].get("trigger")
                    for ev in merged["events"]
                    if ev["type"] == "scenario.event_fired"
                }
                self.assertEqual(fired_triggers, {"world", "at", "file"})
            finally:
                if c.world:
                    c.world.close()
                    c.world = None
                if not observer_closed:
                    c.observer.close()
                c.registry.close()


if __name__ == "__main__":
    unittest.main()
