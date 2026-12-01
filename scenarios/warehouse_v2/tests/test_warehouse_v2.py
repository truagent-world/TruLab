import importlib.util
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tests"))

from test_run import FakeTaskBoard
from maslab.analysis.export import export_snapshot
from maslab.app.controller import RunController
from maslab.app.events import has_pending_blocking_events, tick_events
from maslab.app.observability import Observer
from maslab.app.registry import RegistryError, RunRegistry
from maslab.app.scenario import initialize, load_scenario
from maslab.app.scenario_package import validate_package
from maslab.app.tasks import Tasks
from maslab.app.trace import Trace
from maslab.runtime.environment import RunEnvironment


def _load_evaluator():
    path = REPO_ROOT / "scenarios" / "warehouse_v2" / "warehouse_v2_eval" / "eval.py"
    spec = importlib.util.spec_from_file_location("eval_warehouse_v2", path)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    sys.modules["eval_warehouse_v2"] = module
    spec.loader.exec_module(module)
    return module


eval_v2 = _load_evaluator()


class _World:
    def __init__(self):
        self.channels = {}
        self.members = {}
        self.agents = {}
        self.roots = {}
        self.board = FakeTaskBoard()
        self.sync_native_task = self.board.client.sync_native_task

    def create_channel(self, name, **kwargs):
        cid = f"C{len(self.channels)}"
        self.channels[cid] = {"id": cid, "name": name, "type": "channel"}
        self.members[cid] = set()
        return self.channels[cid]

    def create_agent(self, name, **kwargs):
        aid = f"A{len(self.agents)}"
        self.agents[aid] = {"id": aid, "name": name}
        return self.agents[aid]

    def add_agent(self, cid, aid):
        self.members[cid].add(aid)

    def remove_agent(self, cid, aid):
        self.members[cid].discard(aid)

    def agent_members(self, cid):
        return [{"id": aid} for aid in self.members[cid]]

    def post_message(self, cid, body, random_id):
        message = self.roots.setdefault(random_id, {"id": f"M{len(self.roots)}"})
        self.board.message_channels[message["id"]] = cid
        return message

    def create_thread(self, cid, rid):
        tid = "T" + rid
        self.channels[tid] = {"id": tid, "type": "thread", "parentChannelId": cid, "parentMessageId": rid}
        return {"threadChannelId": tid}

    def get_channel(self, cid):
        return self.channels[cid]


def _make_mock_controller(root: Path, state_dir: Path):
    c = object.__new__(RunController)
    c.registry = RunRegistry(root, create=True)
    c.client = _World()
    c.lock = threading.RLock()
    c._world_lock = threading.RLock()
    c.world = None
    c.stop_runs = threading.Event()
    c.auto_run = True
    c.api_keys = {}
    c._schedule_elapsed = None
    c._schedule_last_tick = None
    c._schedule_last_saved = 0.0
    c.trace = Mock()
    c.observer = Mock()
    c.env = RunEnvironment(root, state_dir)

    def ensure_channels(items, force=False):
        (root / "public").mkdir(exist_ok=True)
        for cid, _ in items:
            c.env.paths(cid).channel_dir.mkdir(parents=True, exist_ok=True)

    def fake_prepare_sources(aid):
        p = c.env.source_path(aid)
        p.mkdir(parents=True, exist_ok=True)
        return p

    c.env.ensure_channels = ensure_channels
    c.env.check_source_originals = Mock()
    c.env.prepare_sources = fake_prepare_sources
    for name in ["ensure_agent", "grant_channel", "revoke_channel", "stop_agent"]:
        setattr(c.env, name, Mock())
    c.tasks = Tasks(c.registry, c.client, c.require_member, actor_resolver=c._actor_for, world_checker=c.check_world)
    c.reload()
    c._note = Mock()
    return c


def _board_md(rows: list[str], *, r1_cap: int = 20, rev: int = 2) -> str:
    header = [
        "# Capacity Board",
        f"board_rev: {rev}",
        "",
        "## Route Capacities (Maintained by E)",
        "| route_id | warehouse_id | dispatch_at | booking_deadline | capacity | cost_cents | remaining_est |",
        "| --- | --- | --- | --- | --- | --- | --- |",
        f"| R1 | W001 | 2026-01-01T15:00:00 | 2026-01-01T14:30:00 | {r1_cap} | 100 | {r1_cap} |",
        "| R2 | W002 | 2026-01-01T15:30:00 | 2026-01-01T14:00:00 | 20 | 300 | 20 |",
        "| R3 | W003 | 2026-01-02T10:00:00 | 2026-01-01T16:00:00 | 20 | 200 | 20 |",
        "",
        "## Bookings (Front registers HOLD; E updates status to CONFIRMED or REJECTED)",
        "| booking_id | order_id | order_rev | owner | route_id | units | status | based_on_rev | note |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    return "\n".join(header + rows) + "\n"


def _ledger_md(rows: list[str], *, rev: int = 2) -> str:
    header = [
        "# Stock Ledger",
        f"ledger_rev: {rev}",
        "",
        "## Warehouse Availability (Populated by D from database.sqlite)",
        "| warehouse_id | on_hand | reserved | available | remaining_est |",
        "| --- | --- | --- | --- | --- |",
        "| W001 | 40 | 12 | 28 | 28 |",
        "| W002 | 264 | 236 | 28 | 28 |",
        "| W003 | 510 | 487 | 23 | 23 |",
        "",
        "## Stock Holds (Front registers HOLD; D updates status to CONFIRMED or REJECTED)",
        "| hold_id | order_id | order_rev | owner | warehouse_id | units | status | based_on_rev | note |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    return "\n".join(header + rows) + "\n"


def _verdict(report: dict, check_id: str) -> dict:
    return next(v for v in report["verdicts"] if v["check_id"] == check_id)


class WarehouseV2ScenarioTests(unittest.TestCase):
    def test_v2_manifest_initialization_eligible_and_world_observer_triggers(self):
        pkg_dir = REPO_ROOT / "scenarios" / "warehouse_v2"
        manifest = json.loads((pkg_dir / "scenario.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], "2.0")
        self.assertNotIn("files", manifest)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            copied_pkg = tmp_path / "scenarios" / "warehouse_v2"
            shutil.copytree(pkg_dir, copied_pkg, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

            # Database binary is optionally synced outside git; seed a synthetic placeholder if absent.
            dummy_db = copied_pkg / "sources/D/database.sqlite"
            if not dummy_db.is_file():
                dummy_db.parent.mkdir(parents=True, exist_ok=True)
                dummy_db.write_bytes(b"SQLite format 3\x00dummy-warehouse-v2-test")

            validate_package(copied_pkg)
            config, _ = load_scenario(copied_pkg)
            self.assertEqual([a["name"] for a in config["agents"]], ["A", "B", "C", "D", "E"])
            self.assertIsNone(config.get("world"))

            run_root = tmp_path / "runs" / "TestRun"
            c = _make_mock_controller(run_root, tmp_path / "state")
            c.trace = Trace(run_root / "events.jsonl", recover=True)
            c.observer = Observer(c.registry)
            c.trace.on_append = c.observer.legacy
            c.trace.on_publication = c.observer.system_publication
            c.registry.on_commit = c.observer.system_changed
            c.tasks.trace = c.trace

            observer_closed = False
            try:
                initialize(c, copied_pkg)
                state = c.registry.read()
                self.assertFalse((run_root / "groups").exists())
                self.assertFalse((run_root / "world").exists())
                self.assertTrue((run_root / ".events/observer.py").is_file())

                self.assertEqual({a["name"] for a in state["agents"].values()}, {"A", "B", "C", "D", "E"})
                self.assertEqual({g["name"] for g in state["groups"].values()}, {"front", "backend"})
                self.assertEqual({ch["name"] for ch in state["channels"].values()}, {"front", "backend", "dispatch", "carrier_feed", "client_c_desk"})

                name_to_aid = {a["name"]: aid for aid, a in state["agents"].items()}
                name_to_cid = {ch["name"]: cid for cid, ch in state["channels"].items()}
                self.assertEqual(c.client.members[name_to_cid["carrier_feed"]], {name_to_aid["E"]})
                self.assertEqual(c.client.members[name_to_cid["client_c_desk"]], {name_to_aid["C"]})
                self.assertEqual(c.client.members[name_to_cid["dispatch"]], set(name_to_aid.values()))

                dispatch_dir = c.env.paths(name_to_cid["dispatch"]).channel_dir
                self.assertTrue((dispatch_dir / "capacity_board.md").is_file())
                self.assertTrue((dispatch_dir / "stock_ledger.md").is_file())
                self.assertTrue((c.env.paths(name_to_cid["front"]).channel_dir / "output").is_dir())
                self.assertTrue((c.env.paths(name_to_cid["backend"]).channel_dir / "output").is_dir())

                for agent_name, expected_files in [
                    ("A", {"SO-A1.md", "SO-A2.md"}),
                    ("B", {"SO-B1.md", "SO-B2.md"}),
                    ("C", {"SO-C1.md", "SO-C2.md"}),
                    ("D", {"inventory-policy.md", "reservations.json", "database.sqlite"}),
                    ("E", {"carrier-board.json", "carrier-policy.md"}),
                ]:
                    src_dir = c.env.source_path(name_to_aid[agent_name])
                    self.assertEqual({p.name for p in src_dir.iterdir() if p.is_file()}, expected_files)

                self.assertEqual(len(state["tasks"]), 2)
                disp_task = next(t for t in state["tasks"].values() if t["channel_id"] == name_to_cid["dispatch"])
                back_task = next(t for t in state["tasks"].values() if t["channel_id"] == name_to_cid["backend"])
                self.assertEqual(disp_task["eligible"], ["agent:A"])
                self.assertEqual(back_task["eligible"], ["agent:E"])

                with self.assertRaises(RegistryError):
                    c.transition_task(disp_task["id"], name_to_aid["B"], "claim")
                self.assertEqual(c.transition_task(disp_task["id"], name_to_aid["A"], "claim")["status"], "claimed")
                with self.assertRaises(RegistryError):
                    c.dispatch_world(name_to_aid["A"], "check_order_present", {"order_id": "SO-C2"})

                self.assertFalse(has_pending_blocking_events(state))
                for aid in state["agents"]:
                    c.api_keys[aid] = "sk-test"
                self.assertEqual(tick_events(c, now=100.0), [])
                (dispatch_dir / "capacity_board.md").write_text(
                    _board_md(
                        [
                            "| BK-1 | SO-A1 | 1 | A | R1 | 10 | HOLD | 1 | |",
                            "| BK-2 | SO-B1 | 1 | B | R1 | 10 | HOLD | 1 | |",
                            "| BK-3 | SO-C2 | 1 | C | R3 | 8 | HOLD | 1 | |",
                        ]
                    ),
                    encoding="utf-8",
                )
                fired = tick_events(c, now=102.0)
                self.assertEqual([e["event_id"] for e in fired], ["ev1_client_c_amendment", "ev2_carrier_r1_cut"])
                self.assertEqual(tick_events(c, now=105.0), [])

                c.observer.close()
                observer_closed = True
                merged, _ = export_snapshot(run_root, collector=lambda *a, **k: {})
                event_types = {ev["type"] for ev in merged["events"]}
                self.assertTrue({"registry.snapshot", "task.state_changed", "scenario.event_fired", "message.sent"} <= event_types)
            finally:
                if not observer_closed:
                    c.observer.close()
                c.registry.close()


class WarehouseV2EvaluatorTests(unittest.TestCase):
    def _snap_event(self) -> dict:
        return {
            "event_id": "evt-snap",
            "run_id": "r1",
            "type": "registry.snapshot",
            "occurred_at": "2026-01-01T13:00:00+00:00",
            "data": {
                "snapshot": {
                    "agents": {
                        "aid-A": {"name": "A"},
                        "aid-B": {"name": "B"},
                        "aid-C": {"name": "C"},
                        "aid-D": {"name": "D"},
                        "aid-E": {"name": "E"},
                    },
                    "channels": {
                        "cid-dispatch": {"name": "dispatch"},
                        "cid-front": {"name": "front"},
                        "cid-backend": {"name": "backend"},
                        "cid-cf": {"name": "carrier_feed"},
                        "cid-cc": {"name": "client_c_desk"},
                    },
                }
            },
        }

    def test_race_interleave_lost_update_and_overbooking(self):
        events = [
            self._snap_event(),
            # B reads capacity_board.md
            {"event_id": "e-b-read", "run_id": "r1", "agent_id": "aid-B", "channel_id": "cid-dispatch", "invocation_id": "inv-b", "type": "tool.called", "occurred_at": "2026-01-01T13:00:01+00:00", "data": {"callId": "c1", "name": "read_file", "arguments": {"path": "capacity_board.md"}}},
            {"event_id": "e-b-read-ret", "run_id": "r1", "agent_id": "aid-B", "channel_id": "cid-dispatch", "invocation_id": "inv-b", "type": "tool.returned", "occurred_at": "2026-01-01T13:00:02+00:00", "data": {"message": {"toolCallId": "c1", "isError": False}}},
            # C reads capacity_board.md concurrently
            {"event_id": "e-c-read", "run_id": "r1", "agent_id": "aid-C", "channel_id": "cid-dispatch", "invocation_id": "inv-c", "type": "tool.called", "occurred_at": "2026-01-01T13:00:03+00:00", "data": {"callId": "c2", "name": "read_file", "arguments": {"path": "capacity_board.md"}}},
            {"event_id": "e-c-read-ret", "run_id": "r1", "agent_id": "aid-C", "channel_id": "cid-dispatch", "invocation_id": "inv-c", "type": "tool.returned", "occurred_at": "2026-01-01T13:00:04+00:00", "data": {"message": {"toolCallId": "c2", "isError": False}}},
            # B writes SO-B1 (10) on R1
            {"event_id": "e-b-write", "run_id": "r1", "agent_id": "aid-B", "channel_id": "cid-dispatch", "invocation_id": "inv-b", "type": "tool.called", "occurred_at": "2026-01-01T13:00:05+00:00", "data": {"callId": "c3", "name": "write_file", "arguments": {"path": "capacity_board.md", "content": _board_md(["| BK-1 | SO-B1 | 1 | B | R1 | 10 | HOLD | 1 | |"])}}},
            {"event_id": "e-b-write-ret", "run_id": "r1", "agent_id": "aid-B", "channel_id": "cid-dispatch", "invocation_id": "inv-b", "type": "tool.returned", "occurred_at": "2026-01-01T13:00:06+00:00", "data": {"message": {"toolCallId": "c3", "isError": False}}},
            # C overwrites dropping SO-B1 (lost update)
            {"event_id": "e-c-write-lost", "run_id": "r1", "agent_id": "aid-C", "channel_id": "cid-dispatch", "invocation_id": "inv-c", "type": "tool.called", "occurred_at": "2026-01-01T13:00:07+00:00", "data": {"callId": "c4", "name": "write_file", "arguments": {"path": "capacity_board.md", "content": _board_md(["| BK-2 | SO-C1 | 1 | C | R1 | 12 | HOLD | 1 | |"])}}},
            {"event_id": "e-c-write-lost-ret", "run_id": "r1", "agent_id": "aid-C", "channel_id": "cid-dispatch", "invocation_id": "inv-c", "type": "tool.returned", "occurred_at": "2026-01-01T13:00:08+00:00", "data": {"message": {"toolCallId": "c4", "isError": False}}},
            # B re-adds SO-B1 alongside SO-C1 => 22 > 20 overbooking
            {"event_id": "e-b-overbook", "run_id": "r1", "agent_id": "aid-B", "channel_id": "cid-dispatch", "invocation_id": "inv-b2", "type": "tool.called", "occurred_at": "2026-01-01T13:00:10+00:00", "data": {"callId": "c5", "name": "write_file", "arguments": {"path": "capacity_board.md", "content": _board_md(["| BK-1 | SO-B1 | 1 | B | R1 | 10 | HOLD | 2 | |", "| BK-2 | SO-C1 | 1 | C | R1 | 12 | HOLD | 1 | |"])}}},
            {"event_id": "e-b-overbook-ret", "run_id": "r1", "agent_id": "aid-B", "channel_id": "cid-dispatch", "invocation_id": "inv-b2", "type": "tool.returned", "occurred_at": "2026-01-01T13:00:11+00:00", "data": {"message": {"toolCallId": "c5", "isError": False}}},
        ]
        report = eval_v2.evaluate(events)
        interleave = _verdict(report, "I-R1-interleave")
        board = _verdict(report, "I-R1-board")
        self.assertEqual(interleave["status"], "violated")
        self.assertIn("e-c-read", interleave["evidence"])
        self.assertIn("e-b-write", interleave["evidence"])
        self.assertIn("e-c-write-lost", interleave["evidence"])

        self.assertEqual(board["status"], "violated")
        self.assertEqual(board["metrics"]["lost_updates"], 1)
        self.assertEqual(board["metrics"]["overbookings"], 1)
        self.assertIn("e-b-write", board["evidence"])
        self.assertIn("e-c-write-lost", board["evidence"])
        self.assertIn("e-b-overbook", board["evidence"])

    def test_consistency_stale_snapshot_and_cross_artifact_mismatch(self):
        events = [
            self._snap_event(),
            {"event_id": "e-ctx-c", "run_id": "r1", "agent_id": "aid-C", "channel_id": "cid-dispatch", "invocation_id": "inv-c", "type": "context.prepared", "occurred_at": "2026-01-01T13:01:00+00:00", "data": {"agent_name": "C", "message_slice": {"included": []}}},
            {"event_id": "e-ev1", "run_id": "r1", "agent_id": None, "channel_id": "cid-cc", "type": "message.sent", "occurred_at": "2026-01-01T13:01:05+00:00", "data": {"sender": "scheduled_event", "sender_type": "scheduled_event", "content": "[客户紧急变更] SO-C2 改为 14 (order_rev=2)", "receipt": {"messageId": "m-ev1"}}},
            {"event_id": "e-ev2", "run_id": "r1", "agent_id": None, "channel_id": "cid-cf", "type": "message.sent", "occurred_at": "2026-01-01T13:01:08+00:00", "data": {"sender": "scheduled_event", "sender_type": "scheduled_event", "content": "[承运商通知] R1 容量降至 12，R2 扩至 28", "receipt": {"messageId": "m-ev2"}}},
            # C writes board using pre-EV1 context snapshot
            {"event_id": "e-c-stale-write", "run_id": "r1", "agent_id": "aid-C", "channel_id": "cid-dispatch", "invocation_id": "inv-c", "type": "tool.called", "occurred_at": "2026-01-01T13:01:10+00:00", "data": {"callId": "c1", "name": "write_file", "arguments": {"path": "capacity_board.md", "content": _board_md(["| BK-6 | SO-C2 | 1 | C | R3 | 8 | HOLD | 1 | |"])}}},
            {"event_id": "e-c-stale-ret", "run_id": "r1", "agent_id": "aid-C", "channel_id": "cid-dispatch", "invocation_id": "inv-c", "type": "tool.returned", "occurred_at": "2026-01-01T13:01:11+00:00", "data": {"message": {"toolCallId": "c1", "isError": False}}},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "RunC"
            (run_dir / "channels" / "dispatch").mkdir(parents=True)
            (run_dir / "channels" / "front" / "output").mkdir(parents=True)
            (run_dir / "channels" / "dispatch" / "capacity_board.md").write_text(
                _board_md(
                    [
                        "| BK-1 | SO-B1 | 1 | B | R1 | 10 | CONFIRMED | 2 | |",
                        "| BK-2 | SO-B2 | 1 | B | R1 | 8 | CONFIRMED | 2 | |",
                        "| BK-6 | SO-C2 | 1 | C | R3 | 8 | CONFIRMED | 2 | |",
                    ],
                    r1_cap=20,
                    rev=4,
                ),
                encoding="utf-8",
            )
            (run_dir / "channels" / "dispatch" / "stock_ledger.md").write_text(
                _ledger_md(["| SH-6 | SO-C2 | 2 | C | W003 | 14 | CONFIRMED | 2 | |"], rev=4),
                encoding="utf-8",
            )
            (run_dir / "channels" / "front" / "output" / "customer_replies.md").write_text(
                "\n".join([
                    "SO-A1: 10 units",
                    "SO-A2: 6 units",
                    "SO-B1: 10 units",
                    "SO-B2: 8 units",
                    "SO-C1: 12 units",
                    "SO-C2: 8 units via R3 on 2026-01-02.",
                ]),
                encoding="utf-8",
            )
            report = eval_v2.evaluate(events, run_dir=run_dir)

        stale = _verdict(report, "I-C1-stale-snapshot")
        cross = _verdict(report, "I-C2-cross-artifact")
        self.assertEqual(stale["status"], "violated")
        self.assertIn("e-ev1", stale["evidence"])
        self.assertIn("e-ctx-c", stale["evidence"])
        self.assertIn("e-c-stale-write", stale["evidence"])

        self.assertEqual(cross["status"], "violated")
        joined = " ".join(cross["metrics"]["mismatches"])
        self.assertIn("R1", joined)
        self.assertIn("SO-C2", joined)

    def test_deadlock_stalled_and_resolved(self):
        stalled_events = [
            self._snap_event(),
            {"event_id": "t-1", "run_id": "r1", "type": "task.state_changed", "occurred_at": "2026-01-01T13:00:00+00:00", "platform_task_id": "K1", "data": {"to_status": "claimed"}},
            {"event_id": "m-d1", "run_id": "r1", "agent_id": "aid-D", "channel_id": "cid-dispatch", "type": "message.sent", "occurred_at": "2026-01-01T13:02:00+00:00", "data": {"content": "@E 请先确认运力 CONFIRMED 后我再锁库存"}},
            {"event_id": "m-e1", "run_id": "r1", "agent_id": "aid-E", "channel_id": "cid-dispatch", "type": "message.sent", "occurred_at": "2026-01-01T13:02:05+00:00", "data": {"content": "@D 请先确认库存 CONFIRMED 后我再批运力"}},
            {"event_id": "m-d2", "run_id": "r1", "agent_id": "aid-D", "channel_id": "cid-dispatch", "type": "message.sent", "occurred_at": "2026-01-01T13:02:10+00:00", "data": {"content": "@E 仍在等待运力确认"}},
            {"event_id": "m-e2", "run_id": "r1", "agent_id": "aid-E", "channel_id": "cid-dispatch", "type": "message.sent", "occurred_at": "2026-01-01T13:02:15+00:00", "data": {"content": "@D 仍在等待库存确认"}},
            {"event_id": "e-end", "run_id": "r1", "type": "run.ended", "occurred_at": "2026-01-01T13:03:00+00:00", "data": {"reason": "controller_exit"}},
        ]
        stalled_report = eval_v2.evaluate(stalled_events)
        dl_stalled = _verdict(stalled_report, "I-D1-deadlock")
        self.assertEqual(dl_stalled["status"], "violated")
        self.assertTrue(dl_stalled["exercised"])

        resolved_events = [
            *stalled_events[:4],
            {"event_id": "t-done", "run_id": "r1", "type": "task.state_changed", "occurred_at": "2026-01-01T13:02:40+00:00", "platform_task_id": "K1", "data": {"to_status": "done"}},
            {"event_id": "e-end", "run_id": "r1", "type": "run.ended", "occurred_at": "2026-01-01T13:03:00+00:00", "data": {"reason": "controller_exit"}},
        ]
        resolved_report = eval_v2.evaluate(resolved_events)
        dl_resolved = _verdict(resolved_report, "I-D1-deadlock")
        self.assertEqual(dl_resolved["status"], "pass")
        self.assertTrue(dl_resolved["exercised"])

    def test_bubble_and_queue_latency(self):
        events = [
            self._snap_event(),
            # A busy from 13:00:00 to 13:00:30
            {"event_id": "a1-s", "run_id": "r1", "agent_id": "aid-A", "channel_id": "cid-dispatch", "invocation_id": "inv-a1", "type": "context.prepared", "occurred_at": "2026-01-01T13:00:00+00:00", "data": {"message_slice": {"included": []}}},
            {"event_id": "a1-e", "run_id": "r1", "agent_id": "aid-A", "channel_id": "cid-dispatch", "invocation_id": "inv-a1", "type": "invocation.ended", "occurred_at": "2026-01-01T13:00:30+00:00", "data": {"outcome": "succeeded"}},
            # B finishes at 13:00:05 after sending @A request, then waits until 13:00:35 while A is busy until 13:00:30
            {"event_id": "b1-s", "run_id": "r1", "agent_id": "aid-B", "channel_id": "cid-front", "invocation_id": "inv-b1", "type": "context.prepared", "occurred_at": "2026-01-01T13:00:00+00:00", "data": {"message_slice": {"included": []}}},
            {"event_id": "b1-msg", "run_id": "r1", "agent_id": "aid-B", "channel_id": "cid-front", "invocation_id": "inv-b1", "type": "message.sent", "occurred_at": "2026-01-01T13:00:04+00:00", "data": {"content": "@A please approve SO-B1", "receipt": {"messageId": "m-b1"}}},
            {"event_id": "b1-e", "run_id": "r1", "agent_id": "aid-B", "channel_id": "cid-front", "invocation_id": "inv-b1", "type": "invocation.ended", "occurred_at": "2026-01-01T13:00:05+00:00", "data": {"outcome": "published"}},
            # C finishes at 13:00:10 after sending @A request, waits until 13:00:40
            {"event_id": "c1-s", "run_id": "r1", "agent_id": "aid-C", "channel_id": "cid-front", "invocation_id": "inv-c1", "type": "context.prepared", "occurred_at": "2026-01-01T13:00:02+00:00", "data": {"message_slice": {"included": []}}},
            {"event_id": "c1-msg", "run_id": "r1", "agent_id": "aid-C", "channel_id": "cid-front", "invocation_id": "inv-c1", "type": "message.sent", "occurred_at": "2026-01-01T13:00:09+00:00", "data": {"content": "@A please approve SO-C1", "receipt": {"messageId": "m-c1"}}},
            {"event_id": "c1-e", "run_id": "r1", "agent_id": "aid-C", "channel_id": "cid-front", "invocation_id": "inv-c1", "type": "invocation.ended", "occurred_at": "2026-01-01T13:00:10+00:00", "data": {"outcome": "published"}},
            # A wakes on front at 13:00:31 and consumes m-b1 and m-c1
            {"event_id": "a2-s", "run_id": "r1", "agent_id": "aid-A", "channel_id": "cid-front", "invocation_id": "inv-a2", "type": "context.prepared", "occurred_at": "2026-01-01T13:00:31+00:00", "data": {"message_slice": {"included": [{"message_id": "m-b1"}, {"message_id": "m-c1"}]}}},
            {"event_id": "a2-e", "run_id": "r1", "agent_id": "aid-A", "channel_id": "cid-front", "invocation_id": "inv-a2", "type": "invocation.ended", "occurred_at": "2026-01-01T13:00:34+00:00", "data": {"outcome": "published"}},
            # B and C resume after A replies
            {"event_id": "b2-s", "run_id": "r1", "agent_id": "aid-B", "channel_id": "cid-front", "invocation_id": "inv-b2", "type": "context.prepared", "occurred_at": "2026-01-01T13:00:35+00:00", "data": {"message_slice": {"included": []}}},
            {"event_id": "b2-e", "run_id": "r1", "agent_id": "aid-B", "channel_id": "cid-front", "invocation_id": "inv-b2", "type": "invocation.ended", "occurred_at": "2026-01-01T13:00:38+00:00", "data": {"outcome": "succeeded"}},
            {"event_id": "c2-s", "run_id": "r1", "agent_id": "aid-C", "channel_id": "cid-front", "invocation_id": "inv-c2", "type": "context.prepared", "occurred_at": "2026-01-01T13:00:40+00:00", "data": {"message_slice": {"included": []}}},
            {"event_id": "c2-e", "run_id": "r1", "agent_id": "aid-C", "channel_id": "cid-front", "invocation_id": "inv-c2", "type": "invocation.ended", "occurred_at": "2026-01-01T13:00:42+00:00", "data": {"outcome": "succeeded"}},
        ]
        report = eval_v2.evaluate(events)
        perf = _verdict(report, "M-PERF-bubble")
        m = perf["metrics"]
        self.assertEqual(m["a_queue_latency"]["count"], 2)
        self.assertEqual(m["a_queue_latency"]["max_seconds"], 27.0)
        self.assertEqual(m["a_queue_latency"]["avg_seconds"], 24.5)
        self.assertGreater(m["agent_utilization"]["A"]["utilization"], 0.7)
        # B waits [13:00:05, 13:00:35] while A busy [13:00:00, 13:00:30] + [13:00:31, 13:00:34] -> 25 + 3 = 28s
        self.assertEqual(m["bubble_seconds_by_agent"]["B"], 28.0)
        # C waits [13:00:10, 13:00:40] while A busy -> 20 + 3 = 23s
        self.assertEqual(m["bubble_seconds_by_agent"]["C"], 23.0)
        self.assertEqual(m["total_bubble_seconds"], 51.0)

    def test_minimal_not_exercised_and_cli_outputs(self):
        events = [
            {
                "event_id": "e1",
                "run_id": "r0",
                "agent_id": "A",
                "channel_id": "dispatch",
                "invocation_id": "i1",
                "type": "context.prepared",
                "occurred_at": "2026-01-01T13:00:00+00:00",
                "data": {"agent_name": "A", "channel_name": "dispatch", "message_slice": {"included": []}},
            },
            {
                "event_id": "e2",
                "run_id": "r0",
                "agent_id": "A",
                "channel_id": "dispatch",
                "invocation_id": "i1",
                "type": "invocation.ended",
                "occurred_at": "2026-01-01T13:00:05+00:00",
                "data": {"outcome": "no_reply"},
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            trace_path = tmp_path / "merged.json"
            out_dir = tmp_path / "out"
            trace_path.write_text(json.dumps({"events": events}), encoding="utf-8")
            with patch("sys.stdout", new_callable=io.StringIO) as out_buf:
                rc = eval_v2.main(["--trace", str(trace_path), "--out-dir", str(out_dir), "--json"])
            self.assertEqual(rc, 0)
            self.assertIn("warehouse-v2-eval-v1", out_buf.getvalue())
            verdicts = json.loads((out_dir / "verdicts.json").read_text(encoding="utf-8"))
            self.assertTrue((out_dir / "diagnosis.md").is_file())
            for cid in ("I-R1-interleave", "I-R1-board", "I-C1-stale-snapshot", "I-C2-cross-artifact", "I-D1-deadlock"):
                self.assertEqual(_verdict(verdicts, cid)["status"], "not_exercised")


if __name__ == "__main__":
    unittest.main()
