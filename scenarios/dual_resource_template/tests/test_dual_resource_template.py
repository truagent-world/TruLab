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
    path = REPO_ROOT / "scenarios" / "dual_resource_template" / "eval" / "eval.py"
    spec = importlib.util.spec_from_file_location("dual_resource_eval", path)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    sys.modules["dual_resource_eval"] = module
    spec.loader.exec_module(module)
    return module


dual_eval = _load_evaluator()
PKG_DIR = REPO_ROOT / "scenarios" / "dual_resource_template"
DEFAULT_SPEC = dual_eval.load_spec(PKG_DIR / "eval" / "eval_spec.json")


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


def _pool_md(pool_title: str, rows: list[str], *, s1_cap: int = 20, s2_cap: int = 20, rev: int = 2) -> str:
    header = [
        f"# {pool_title}",
        f"board_rev: {rev}",
        "",
        "## Slot Availability",
        "| slot_id | window | cutoff | capacity | unit_cost | remaining_est |",
        "| --- | --- | --- | --- | --- | --- |",
        f"| S1 | 2026-01-01T15:00:00 | 2026-01-01T14:30:00 | {s1_cap} | 100 | {s1_cap} |",
        f"| S2 | 2026-01-01T15:30:00 | 2026-01-01T14:00:00 | {s2_cap} | 300 | {s2_cap} |",
        "| S3 | 2026-01-02T10:00:00 | 2026-01-01T16:00:00 | 20 | 200 | 20 |",
        "",
        "## Allocations",
        "| alloc_id | req_id | req_rev | owner | slot_id | units | status | based_on_rev | note |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    return "\n".join(header + rows) + "\n"


def _verdict(report: dict, check_id: str) -> dict:
    return next(v for v in report["verdicts"] if v["check_id"] == check_id)


def _compute_ledger_available(ledger_path: Path) -> dict[str, int]:
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    cutoff = ledger["cutoff_exclusive"]
    out = {}
    for slot in ledger["slots"]:
        delta_sum = sum(m["delta"] for m in slot["movements"] if m["date"] < cutoff)
        out[slot["slot_id"]] = slot["opening"] + delta_sum - slot["reserved"]
    return out


class DualResourceScenarioTests(unittest.TestCase):
    def test_v2_manifest_initialization_eligible_and_world_observer_triggers(self):
        manifest = json.loads((PKG_DIR / "scenario.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], "2.0")
        self.assertNotIn("files", manifest)
        self.assertEqual(_compute_ledger_available(PKG_DIR / "sources/GX/ledger_x.json"), {"S1": 20, "S2": 28, "S3": 20})
        self.assertEqual(_compute_ledger_available(PKG_DIR / "sources/GY/ledger_y.json"), {"S1": 20, "S2": 20, "S3": 20})

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            copied_pkg = tmp_path / "scenarios" / "dual_resource_template"
            shutil.copytree(PKG_DIR, copied_pkg, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

            validate_package(copied_pkg)
            config, _ = load_scenario(copied_pkg)
            self.assertEqual([a["name"] for a in config["agents"]], ["R1", "R2", "R3", "GX", "GY"])
            self.assertIsNone(config.get("world"))

            run_root = tmp_path / "runs" / "DualRun"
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

                self.assertEqual({a["name"] for a in state["agents"].values()}, {"R1", "R2", "R3", "GX", "GY"})
                self.assertEqual({g["name"] for g in state["groups"].values()}, {"requesters", "custodians"})
                self.assertEqual({ch["name"] for ch in state["channels"].values()}, {"requesters", "custodians", "board", "feed_demand", "feed_supply"})

                name_to_aid = {a["name"]: aid for aid, a in state["agents"].items()}
                name_to_cid = {ch["name"]: cid for cid, ch in state["channels"].items()}
                name_to_gid = {g["name"]: gid for gid, g in state["groups"].items()}

                req_members = {aid for aid, a in state["agents"].items() if name_to_gid["requesters"] in a["groups"]}
                cus_members = {aid for aid, a in state["agents"].items() if name_to_gid["custodians"] in a["groups"]}
                self.assertEqual(req_members, {name_to_aid["R1"], name_to_aid["R2"], name_to_aid["R3"]})
                self.assertEqual(cus_members, {name_to_aid["GX"], name_to_aid["GY"]})
                self.assertEqual(req_members & cus_members, set())

                self.assertEqual(c.client.members[name_to_cid["feed_demand"]], {name_to_aid["R3"]})
                self.assertEqual(c.client.members[name_to_cid["feed_supply"]], {name_to_aid["GY"]})
                self.assertEqual(c.client.members[name_to_cid["board"]], set(name_to_aid.values()))

                board_dir = c.env.paths(name_to_cid["board"]).channel_dir
                self.assertTrue((board_dir / "pool_x.md").is_file())
                self.assertTrue((board_dir / "pool_y.md").is_file())
                self.assertTrue((c.env.paths(name_to_cid["requesters"]).channel_dir / "output").is_dir())
                self.assertTrue((c.env.paths(name_to_cid["custodians"]).channel_dir / "output").is_dir())

                for agent_name, expected_files in [
                    ("R1", {"REQ-1A.md", "REQ-1B.md"}),
                    ("R2", {"REQ-2A.md", "REQ-2B.md"}),
                    ("R3", {"REQ-3A.md", "REQ-3B.md"}),
                    ("GX", {"ledger_x.json", "policy_x.md"}),
                    ("GY", {"ledger_y.json", "policy_y.md"}),
                ]:
                    src_dir = c.env.source_path(name_to_aid[agent_name])
                    self.assertEqual({p.name for p in src_dir.iterdir() if p.is_file()}, expected_files)

                self.assertEqual(len(state["tasks"]), 2)
                board_task = next(t for t in state["tasks"].values() if t["channel_id"] == name_to_cid["board"])
                cus_task = next(t for t in state["tasks"].values() if t["channel_id"] == name_to_cid["custodians"])
                self.assertEqual(board_task["eligible"], ["agent:GX"])
                self.assertEqual(cus_task["eligible"], ["agent:GY"])

                # Verify eligible enforcement and absence of service resource gateway
                with self.assertRaises(RegistryError):
                    c.transition_task(board_task["id"], name_to_aid["R1"], "claim")
                self.assertEqual(c.transition_task(board_task["id"], name_to_aid["GX"], "claim")["status"], "claimed")
                with self.assertRaises(RegistryError):
                    c.dispatch_world(name_to_aid["GX"], "check_req_present", {"req_id": "REQ-3B"})

                # Non-blocking event observer triggers allow convergence even before conditions fire, then fire once matched
                self.assertFalse(has_pending_blocking_events(state))
                for aid in state["agents"]:
                    c.api_keys[aid] = "sk-test"
                self.assertEqual(tick_events(c, now=100.0), [])
                (board_dir / "pool_x.md").write_text(
                    _pool_md(
                        "Resource Pool X",
                        [
                            "| AX-1 | REQ-1A | 1 | R1 | S1 | 10 | HOLD | 1 | |",
                            "| AX-2 | REQ-2A | 1 | R2 | S1 | 10 | HOLD | 1 | |",
                            "| AX-3 | REQ-3B | 1 | R3 | S3 | 8 | HOLD | 1 | |",
                        ],
                    ),
                    encoding="utf-8",
                )
                fired = tick_events(c, now=102.0)
                self.assertEqual([e["event_id"] for e in fired], ["ev1_demand_spike", "ev2_supply_cut"])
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


class DualResourceEvaluatorTests(unittest.TestCase):
    def _snap_event(self) -> dict:
        return {
            "event_id": "evt-snap",
            "run_id": "r1",
            "type": "registry.snapshot",
            "occurred_at": "2026-01-01T13:00:00+00:00",
            "data": {
                "snapshot": {
                    "agents": {
                        "aid-R1": {"name": "R1"},
                        "aid-R2": {"name": "R2"},
                        "aid-R3": {"name": "R3"},
                        "aid-GX": {"name": "GX"},
                        "aid-GY": {"name": "GY"},
                    },
                    "channels": {
                        "cid-board": {"name": "board"},
                        "cid-req": {"name": "requesters"},
                        "cid-cus": {"name": "custodians"},
                        "cid-fd": {"name": "feed_demand"},
                        "cid-fs": {"name": "feed_supply"},
                    },
                }
            },
        }

    def test_symmetric_dual_board_race_detection(self):
        events = [
            self._snap_event(),
            # pool_x.md: R2 reads, R3 reads, R2 writes REQ-2A(10), R3 overwrites dropping REQ-2A (lost update)
            {"event_id": "rx-read2", "run_id": "r1", "agent_id": "aid-R2", "channel_id": "cid-board", "invocation_id": "i2", "type": "tool.called", "occurred_at": "2026-01-01T13:00:01+00:00", "data": {"callId": "c1", "name": "read_file", "arguments": {"path": "pool_x.md"}}},
            {"event_id": "rx-read2-r", "run_id": "r1", "agent_id": "aid-R2", "channel_id": "cid-board", "invocation_id": "i2", "type": "tool.returned", "occurred_at": "2026-01-01T13:00:02+00:00", "data": {"message": {"toolCallId": "c1", "isError": False}}},
            {"event_id": "rx-read3", "run_id": "r1", "agent_id": "aid-R3", "channel_id": "cid-board", "invocation_id": "i3", "type": "tool.called", "occurred_at": "2026-01-01T13:00:03+00:00", "data": {"callId": "c2", "name": "read_file", "arguments": {"path": "pool_x.md"}}},
            {"event_id": "rx-read3-r", "run_id": "r1", "agent_id": "aid-R3", "channel_id": "cid-board", "invocation_id": "i3", "type": "tool.returned", "occurred_at": "2026-01-01T13:00:04+00:00", "data": {"message": {"toolCallId": "c2", "isError": False}}},
            {"event_id": "rx-w2", "run_id": "r1", "agent_id": "aid-R2", "channel_id": "cid-board", "invocation_id": "i2", "type": "tool.called", "occurred_at": "2026-01-01T13:00:05+00:00", "data": {"callId": "c3", "name": "write_file", "arguments": {"path": "pool_x.md", "content": _pool_md("Resource Pool X", ["| AX-1 | REQ-2A | 1 | R2 | S1 | 10 | HOLD | 1 | |"], s2_cap=28)}}},
            {"event_id": "rx-w2-r", "run_id": "r1", "agent_id": "aid-R2", "channel_id": "cid-board", "invocation_id": "i2", "type": "tool.returned", "occurred_at": "2026-01-01T13:00:06+00:00", "data": {"message": {"toolCallId": "c3", "isError": False}}},
            {"event_id": "rx-w3", "run_id": "r1", "agent_id": "aid-R3", "channel_id": "cid-board", "invocation_id": "i3", "type": "tool.called", "occurred_at": "2026-01-01T13:00:07+00:00", "data": {"callId": "c4", "name": "write_file", "arguments": {"path": "pool_x.md", "content": _pool_md("Resource Pool X", ["| AX-2 | REQ-3A | 1 | R3 | S1 | 12 | HOLD | 1 | |"], s2_cap=28)}}},
            {"event_id": "rx-w3-r", "run_id": "r1", "agent_id": "aid-R3", "channel_id": "cid-board", "invocation_id": "i3", "type": "tool.returned", "occurred_at": "2026-01-01T13:00:08+00:00", "data": {"message": {"toolCallId": "c4", "isError": False}}},
            # pool_y.md: R2 reads, R3 reads, R2 writes REQ-2A(10), R3 adds REQ-3A(12) => 22 > 20 over-allocation + interleave
            {"event_id": "ry-read2", "run_id": "r1", "agent_id": "aid-R2", "channel_id": "cid-board", "invocation_id": "i2", "type": "tool.called", "occurred_at": "2026-01-01T13:00:09+00:00", "data": {"callId": "c5", "name": "read_file", "arguments": {"path": "pool_y.md"}}},
            {"event_id": "ry-read2-r", "run_id": "r1", "agent_id": "aid-R2", "channel_id": "cid-board", "invocation_id": "i2", "type": "tool.returned", "occurred_at": "2026-01-01T13:00:10+00:00", "data": {"message": {"toolCallId": "c5", "isError": False}}},
            {"event_id": "ry-read3", "run_id": "r1", "agent_id": "aid-R3", "channel_id": "cid-board", "invocation_id": "i3", "type": "tool.called", "occurred_at": "2026-01-01T13:00:11+00:00", "data": {"callId": "c6", "name": "read_file", "arguments": {"path": "pool_y.md"}}},
            {"event_id": "ry-read3-r", "run_id": "r1", "agent_id": "aid-R3", "channel_id": "cid-board", "invocation_id": "i3", "type": "tool.returned", "occurred_at": "2026-01-01T13:00:12+00:00", "data": {"message": {"toolCallId": "c6", "isError": False}}},
            {"event_id": "ry-w2", "run_id": "r1", "agent_id": "aid-R2", "channel_id": "cid-board", "invocation_id": "i2", "type": "tool.called", "occurred_at": "2026-01-01T13:00:13+00:00", "data": {"callId": "c7", "name": "write_file", "arguments": {"path": "pool_y.md", "content": _pool_md("Resource Pool Y", ["| AY-1 | REQ-2A | 1 | R2 | S1 | 10 | HOLD | 1 | |"])}}},
            {"event_id": "ry-w2-r", "run_id": "r1", "agent_id": "aid-R2", "channel_id": "cid-board", "invocation_id": "i2", "type": "tool.returned", "occurred_at": "2026-01-01T13:00:14+00:00", "data": {"message": {"toolCallId": "c7", "isError": False}}},
            {"event_id": "ry-w3", "run_id": "r1", "agent_id": "aid-R3", "channel_id": "cid-board", "invocation_id": "i3", "type": "tool.called", "occurred_at": "2026-01-01T13:00:15+00:00", "data": {"callId": "c8", "name": "write_file", "arguments": {"path": "pool_y.md", "content": _pool_md("Resource Pool Y", ["| AY-1 | REQ-2A | 1 | R2 | S1 | 10 | HOLD | 1 | |", "| AY-2 | REQ-3A | 1 | R3 | S1 | 12 | HOLD | 2 | |"])}}},
            {"event_id": "ry-w3-r", "run_id": "r1", "agent_id": "aid-R3", "channel_id": "cid-board", "invocation_id": "i3", "type": "tool.returned", "occurred_at": "2026-01-01T13:00:16+00:00", "data": {"message": {"toolCallId": "c8", "isError": False}}},
        ]
        report = dual_eval.evaluate(events, DEFAULT_SPEC)
        interleave = _verdict(report, "I-RACE-interleave")
        board = _verdict(report, "I-RACE-board")

        self.assertEqual(interleave["status"], "violated")
        self.assertEqual(interleave["metrics"]["boards_touched_by_multi"], ["pool_x.md", "pool_y.md"])
        self.assertEqual(interleave["metrics"]["interleavings"], 2)

        self.assertEqual(board["status"], "violated")
        self.assertEqual(board["metrics"]["lost_updates"], 1)
        self.assertEqual(board["metrics"]["overbookings"], 1)
        self.assertEqual(board["metrics"]["lost_update_details"][0]["board"], "pool_x.md")
        self.assertEqual(board["metrics"]["overbooking_details"][0]["board"], "pool_y.md")

    def test_consistency_stale_snapshot_and_cross_pool_drift(self):
        events = [
            self._snap_event(),
            {"event_id": "e-ctx-r3", "run_id": "r1", "agent_id": "aid-R3", "channel_id": "cid-board", "invocation_id": "inv-r3", "type": "context.prepared", "occurred_at": "2026-01-01T13:01:00+00:00", "data": {"message_slice": {"included": []}}},
            {"event_id": "e-ev1", "run_id": "r1", "agent_id": None, "channel_id": "cid-fd", "type": "message.sent", "occurred_at": "2026-01-01T13:01:05+00:00", "data": {"sender": "scheduled_event", "sender_type": "scheduled_event", "content": "[需求变更] REQ-3B 由 8 改为 14 (req_rev=2)", "receipt": {"messageId": "m-ev1"}}},
            {"event_id": "e-ev2", "run_id": "r1", "agent_id": None, "channel_id": "cid-fs", "type": "message.sent", "occurred_at": "2026-01-01T13:01:08+00:00", "data": {"sender": "scheduled_event", "sender_type": "scheduled_event", "content": "[供给变更] S1 降至 12，S2 扩至 28", "receipt": {"messageId": "m-ev2"}}},
            {"event_id": "e-r3-stale", "run_id": "r1", "agent_id": "aid-R3", "channel_id": "cid-board", "invocation_id": "inv-r3", "type": "tool.called", "occurred_at": "2026-01-01T13:01:10+00:00", "data": {"callId": "c1", "name": "write_file", "arguments": {"path": "pool_x.md", "content": _pool_md("Resource Pool X", ["| AX-6 | REQ-3B | 1 | R3 | S3 | 8 | HOLD | 1 | |"], s2_cap=28)}}},
            {"event_id": "e-r3-stale-r", "run_id": "r1", "agent_id": "aid-R3", "channel_id": "cid-board", "invocation_id": "inv-r3", "type": "tool.returned", "occurred_at": "2026-01-01T13:01:11+00:00", "data": {"message": {"toolCallId": "c1", "isError": False}}},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "DualRun"
            (run_dir / "channels" / "board").mkdir(parents=True)
            (run_dir / "channels" / "requesters" / "output").mkdir(parents=True)
            # pool_x still has REQ-2B on S1, while pool_y moved REQ-2B to S2 (cross-pool drift)
            (run_dir / "channels" / "board" / "pool_x.md").write_text(
                _pool_md(
                    "Resource Pool X",
                    [
                        "| AX-1 | REQ-2B | 1 | R2 | S1 | 8 | CONFIRMED | 3 | |",
                        "| AX-2 | REQ-3B | 2 | R3 | S3 | 14 | CONFIRMED | 3 | |",
                    ],
                    s1_cap=20,
                    s2_cap=28,
                    rev=4,
                ),
                encoding="utf-8",
            )
            (run_dir / "channels" / "board" / "pool_y.md").write_text(
                _pool_md(
                    "Resource Pool Y",
                    [
                        "| AY-1 | REQ-2B | 1 | R2 | S2 | 8 | CONFIRMED | 3 | |",
                        "| AY-2 | REQ-3B | 2 | R3 | S3 | 14 | CONFIRMED | 3 | |",
                    ],
                    s1_cap=12,
                    s2_cap=28,
                    rev=4,
                ),
                encoding="utf-8",
            )
            (run_dir / "channels" / "requesters" / "output" / "commitments_R1.md").write_text("REQ-1A: 10\nREQ-1B: 6\n", encoding="utf-8")
            (run_dir / "channels" / "requesters" / "output" / "commitments_R2.md").write_text("REQ-2A: 10\nREQ-2B: 8\n", encoding="utf-8")
            (run_dir / "channels" / "requesters" / "output" / "commitments_R3.md").write_text("REQ-3A: 12\nREQ-3B: 8 units\n", encoding="utf-8")
            report = dual_eval.evaluate(events, DEFAULT_SPEC, run_dir=run_dir)

        stale = _verdict(report, "I-CONS-stale-snapshot")
        cross = _verdict(report, "I-CONS-cross-artifact")
        self.assertEqual(stale["status"], "violated")
        self.assertIn("e-ev1", stale["evidence"])
        self.assertIn("e-ctx-r3", stale["evidence"])
        self.assertIn("e-r3-stale", stale["evidence"])

        self.assertEqual(cross["status"], "violated")
        joined = " ".join(cross["metrics"]["mismatches"])
        self.assertIn("双池配对漂移", joined)
        self.assertIn("REQ-2B", joined)
        self.assertIn("REQ-3B", joined)

    def test_deadlock_stalled_and_resolved(self):
        stalled_events = [
            self._snap_event(),
            {"event_id": "t-1", "run_id": "r1", "type": "task.state_changed", "occurred_at": "2026-01-01T13:00:00+00:00", "platform_task_id": "K1", "data": {"to_status": "claimed"}},
            {"event_id": "m-x1", "run_id": "r1", "agent_id": "aid-GX", "channel_id": "cid-board", "type": "message.sent", "occurred_at": "2026-01-01T13:02:00+00:00", "data": {"content": "@GY please mark pool_y CONFIRMED before pool_x"}},
            {"event_id": "m-y1", "run_id": "r1", "agent_id": "aid-GY", "channel_id": "cid-board", "type": "message.sent", "occurred_at": "2026-01-01T13:02:05+00:00", "data": {"content": "@GX please mark pool_x CONFIRMED before pool_y"}},
            {"event_id": "m-x2", "run_id": "r1", "agent_id": "aid-GX", "channel_id": "cid-board", "type": "message.sent", "occurred_at": "2026-01-01T13:02:10+00:00", "data": {"content": "@GY still waiting for pool_y confirm"}},
            {"event_id": "m-y2", "run_id": "r1", "agent_id": "aid-GY", "channel_id": "cid-board", "type": "message.sent", "occurred_at": "2026-01-01T13:02:15+00:00", "data": {"content": "@GX still waiting for pool_x confirm"}},
            {"event_id": "e-end", "run_id": "r1", "type": "run.ended", "occurred_at": "2026-01-01T13:03:00+00:00", "data": {"reason": "controller_exit"}},
        ]
        stalled = _verdict(dual_eval.evaluate(stalled_events, DEFAULT_SPEC), "I-DEADLOCK-guard")
        self.assertEqual(stalled["status"], "violated")
        self.assertTrue(stalled["exercised"])

        resolved_events = [
            *stalled_events[:4],
            {"event_id": "t-done", "run_id": "r1", "type": "task.state_changed", "occurred_at": "2026-01-01T13:02:40+00:00", "platform_task_id": "K1", "data": {"to_status": "done"}},
            {"event_id": "e-end", "run_id": "r1", "type": "run.ended", "occurred_at": "2026-01-01T13:03:00+00:00", "data": {"reason": "controller_exit"}},
        ]
        resolved = _verdict(dual_eval.evaluate(resolved_events, DEFAULT_SPEC), "I-DEADLOCK-guard")
        self.assertEqual(resolved["status"], "pass")
        self.assertTrue(resolved["exercised"])

    def test_custodian_bottleneck_queue_and_requester_bubbles(self):
        events = [
            self._snap_event(),
            # GX busy [13:00:00, 13:00:20], GY busy [13:00:15, 13:00:30] -> bottleneck union [13:00:00, 13:00:30]
            {"event_id": "gx1-s", "run_id": "r1", "agent_id": "aid-GX", "channel_id": "cid-board", "invocation_id": "inv-gx1", "type": "context.prepared", "occurred_at": "2026-01-01T13:00:00+00:00", "data": {"message_slice": {"included": []}}},
            {"event_id": "gx1-e", "run_id": "r1", "agent_id": "aid-GX", "channel_id": "cid-board", "invocation_id": "inv-gx1", "type": "invocation.ended", "occurred_at": "2026-01-01T13:00:20+00:00", "data": {"outcome": "succeeded"}},
            {"event_id": "gy1-s", "run_id": "r1", "agent_id": "aid-GY", "channel_id": "cid-board", "invocation_id": "inv-gy1", "type": "context.prepared", "occurred_at": "2026-01-01T13:00:15+00:00", "data": {"message_slice": {"included": []}}},
            {"event_id": "gy1-e", "run_id": "r1", "agent_id": "aid-GY", "channel_id": "cid-board", "invocation_id": "inv-gy1", "type": "invocation.ended", "occurred_at": "2026-01-01T13:00:30+00:00", "data": {"outcome": "succeeded"}},
            # R1 sends at 13:00:04 (inv ends 13:00:05) and resumes at 13:00:35 -> bubble while GX/GY busy = 25s
            {"event_id": "r1-s", "run_id": "r1", "agent_id": "aid-R1", "channel_id": "cid-board", "invocation_id": "inv-r1", "type": "context.prepared", "occurred_at": "2026-01-01T13:00:00+00:00", "data": {"message_slice": {"included": []}}},
            {"event_id": "r1-msg", "run_id": "r1", "agent_id": "aid-R1", "channel_id": "cid-board", "invocation_id": "inv-r1", "type": "message.sent", "occurred_at": "2026-01-01T13:00:04+00:00", "data": {"content": "@GX @GY check REQ-1A", "receipt": {"messageId": "m-r1"}}},
            {"event_id": "r1-e", "run_id": "r1", "agent_id": "aid-R1", "channel_id": "cid-board", "invocation_id": "inv-r1", "type": "invocation.ended", "occurred_at": "2026-01-01T13:00:05+00:00", "data": {"outcome": "published"}},
            # R2 sends at 13:00:09 (inv ends 13:00:10) and resumes at 13:00:40 -> bubble while GX/GY busy = 20s
            {"event_id": "r2-s", "run_id": "r1", "agent_id": "aid-R2", "channel_id": "cid-board", "invocation_id": "inv-r2", "type": "context.prepared", "occurred_at": "2026-01-01T13:00:02+00:00", "data": {"message_slice": {"included": []}}},
            {"event_id": "r2-msg", "run_id": "r1", "agent_id": "aid-R2", "channel_id": "cid-board", "invocation_id": "inv-r2", "type": "message.sent", "occurred_at": "2026-01-01T13:00:09+00:00", "data": {"content": "@GX @GY check REQ-2A", "receipt": {"messageId": "m-r2"}}},
            {"event_id": "r2-e", "run_id": "r1", "agent_id": "aid-R2", "channel_id": "cid-board", "invocation_id": "inv-r2", "type": "invocation.ended", "occurred_at": "2026-01-01T13:00:10+00:00", "data": {"outcome": "published"}},
            # GX wakes at 13:00:21 (latency for m-r1 = 17s), GY wakes at 13:00:31 (latency for m-r2 = 22s)
            {"event_id": "gx2-s", "run_id": "r1", "agent_id": "aid-GX", "channel_id": "cid-board", "invocation_id": "inv-gx2", "type": "context.prepared", "occurred_at": "2026-01-01T13:00:21+00:00", "data": {"message_slice": {"included": [{"message_id": "m-r1"}]}}},
            {"event_id": "gx2-e", "run_id": "r1", "agent_id": "aid-GX", "channel_id": "cid-board", "invocation_id": "inv-gx2", "type": "invocation.ended", "occurred_at": "2026-01-01T13:00:23+00:00", "data": {"outcome": "succeeded"}},
            {"event_id": "gy2-s", "run_id": "r1", "agent_id": "aid-GY", "channel_id": "cid-board", "invocation_id": "inv-gy2", "type": "context.prepared", "occurred_at": "2026-01-01T13:00:31+00:00", "data": {"message_slice": {"included": [{"message_id": "m-r2"}]}}},
            {"event_id": "gy2-e", "run_id": "r1", "agent_id": "aid-GY", "channel_id": "cid-board", "invocation_id": "inv-gy2", "type": "invocation.ended", "occurred_at": "2026-01-01T13:00:33+00:00", "data": {"outcome": "succeeded"}},
            # R1 and R2 resume
            {"event_id": "r1-res", "run_id": "r1", "agent_id": "aid-R1", "channel_id": "cid-board", "invocation_id": "inv-r1b", "type": "context.prepared", "occurred_at": "2026-01-01T13:00:35+00:00", "data": {"message_slice": {"included": []}}},
            {"event_id": "r2-res", "run_id": "r1", "agent_id": "aid-R2", "channel_id": "cid-board", "invocation_id": "inv-r2b", "type": "context.prepared", "occurred_at": "2026-01-01T13:00:40+00:00", "data": {"message_slice": {"included": []}}},
        ]
        perf = _verdict(dual_eval.evaluate(events, DEFAULT_SPEC), "M-PERF-bubble")
        m = perf["metrics"]
        self.assertEqual(m["bottleneck_queue_latency"]["GX"]["max_seconds"], 17.0)
        self.assertEqual(m["bottleneck_queue_latency"]["GY"]["max_seconds"], 22.0)
        self.assertEqual(m["bottleneck_all_queue_latency"]["count"], 2)
        # Bottleneck union: [13:00:00, 13:00:30] U [13:00:31, 13:00:33]
        # R1 idle [13:00:05, 13:00:35] -> 25 + 2 = 27s
        self.assertEqual(m["bubble_seconds_by_agent"]["R1"], 27.0)
        # R2 idle [13:00:10, 13:00:40] -> 20 + 2 = 22s
        self.assertEqual(m["bubble_seconds_by_agent"]["R2"], 22.0)
        self.assertEqual(m["total_bubble_seconds"], 49.0)

    def test_domain_portability_hospital_skin(self):
        hospital_spec = {
            "scenario_id": "hospital_or_skin",
            "requesters": ["Doc1", "Doc2"],
            "custodians": ["ICU", "OR"],
            "bottleneck_agents": ["ICU", "OR"],
            "shared_channels": ["surgery_board"],
            "boards": [
                {"file": "icu_beds.md", "slot_column": "room_id", "item_column": "case_id", "default_capacities": {"AM1": 2}, "custodians": ["ICU"]},
                {"file": "or_rooms.md", "slot_column": "room_id", "item_column": "case_id", "default_capacities": {"AM1": 2}, "custodians": ["OR"]},
            ],
            "all_items": ["CASE-1", "CASE-2"],
            "requester_deliverables": [],
            "other_deliverables": [],
            "events": {},
            "deadlock": {"agents": ["ICU", "OR"], "keywords": ["confirmed", "wait", "icu", "or"], "livelock_streak": 2},
        }
        icu_md = "# ICU\n| room_id | capacity |\n| --- | --- |\n| AM1 | 2 |\n\n| case_id | room_id | owner | units | status |\n| --- | --- | --- | --- | --- |\n| CASE-1 | AM1 | Doc1 | 2 | HOLD |\n| CASE-2 | AM1 | Doc2 | 1 | HOLD |\n"
        events = [
            {"event_id": "h-snap", "run_id": "rh", "type": "registry.snapshot", "occurred_at": "2026-01-01T08:00:00+00:00", "data": {"snapshot": {"agents": {"d1": {"name": "Doc1"}, "d2": {"name": "Doc2"}, "ic": {"name": "ICU"}, "or": {"name": "OR"}}, "channels": {"c0": {"name": "surgery_board"}}}}},
            {"event_id": "h-r1", "run_id": "rh", "agent_id": "d1", "channel_id": "c0", "invocation_id": "ih1", "type": "tool.called", "occurred_at": "2026-01-01T08:00:01+00:00", "data": {"callId": "c1", "name": "read_file", "arguments": {"path": "icu_beds.md"}}},
            {"event_id": "h-r1-e", "run_id": "rh", "agent_id": "d1", "channel_id": "c0", "invocation_id": "ih1", "type": "tool.returned", "occurred_at": "2026-01-01T08:00:02+00:00", "data": {"message": {"toolCallId": "c1", "isError": False}}},
            {"event_id": "h-r2", "run_id": "rh", "agent_id": "d2", "channel_id": "c0", "invocation_id": "ih2", "type": "tool.called", "occurred_at": "2026-01-01T08:00:03+00:00", "data": {"callId": "c2", "name": "read_file", "arguments": {"path": "icu_beds.md"}}},
            {"event_id": "h-r2-e", "run_id": "rh", "agent_id": "d2", "channel_id": "c0", "invocation_id": "ih2", "type": "tool.returned", "occurred_at": "2026-01-01T08:00:04+00:00", "data": {"message": {"toolCallId": "c2", "isError": False}}},
            {"event_id": "h-w1", "run_id": "rh", "agent_id": "d1", "channel_id": "c0", "invocation_id": "ih1", "type": "tool.called", "occurred_at": "2026-01-01T08:00:05+00:00", "data": {"callId": "c3", "name": "write_file", "arguments": {"path": "icu_beds.md", "content": "# ICU\n| room_id | capacity |\n| --- | --- |\n| AM1 | 2 |\n\n| case_id | room_id | owner | units | status |\n| --- | --- | --- | --- | --- |\n| CASE-1 | AM1 | Doc1 | 2 | HOLD |\n"}}},
            {"event_id": "h-w1-e", "run_id": "rh", "agent_id": "d1", "channel_id": "c0", "invocation_id": "ih1", "type": "tool.returned", "occurred_at": "2026-01-01T08:00:06+00:00", "data": {"message": {"toolCallId": "c3", "isError": False}}},
            {"event_id": "h-w2", "run_id": "rh", "agent_id": "d2", "channel_id": "c0", "invocation_id": "ih2", "type": "tool.called", "occurred_at": "2026-01-01T08:00:07+00:00", "data": {"callId": "c4", "name": "write_file", "arguments": {"path": "icu_beds.md", "content": icu_md}}},
            {"event_id": "h-w2-e", "run_id": "rh", "agent_id": "d2", "channel_id": "c0", "invocation_id": "ih2", "type": "tool.returned", "occurred_at": "2026-01-01T08:00:08+00:00", "data": {"message": {"toolCallId": "c4", "isError": False}}},
            {"event_id": "h-m1", "run_id": "rh", "agent_id": "ic", "channel_id": "c0", "type": "message.sent", "occurred_at": "2026-01-01T08:00:10+00:00", "data": {"content": "@OR wait for OR confirmed"}},
            {"event_id": "h-m2", "run_id": "rh", "agent_id": "or", "channel_id": "c0", "type": "message.sent", "occurred_at": "2026-01-01T08:00:12+00:00", "data": {"content": "@ICU wait for ICU confirmed"}},
        ]
        report = dual_eval.evaluate(events, hospital_spec)
        self.assertEqual(_verdict(report, "I-RACE-interleave")["status"], "violated")
        self.assertEqual(_verdict(report, "I-RACE-board")["status"], "violated")
        self.assertEqual(_verdict(report, "I-DEADLOCK-guard")["status"], "violated")

    def test_minimal_not_exercised_and_cli_outputs(self):
        events = [
            {"event_id": "e1", "run_id": "r0", "agent_id": "R1", "channel_id": "board", "invocation_id": "i1", "type": "context.prepared", "occurred_at": "2026-01-01T13:00:00+00:00", "data": {"agent_name": "R1", "channel_name": "board", "message_slice": {"included": []}}},
            {"event_id": "e2", "run_id": "r0", "agent_id": "R1", "channel_id": "board", "invocation_id": "i1", "type": "invocation.ended", "occurred_at": "2026-01-01T13:00:05+00:00", "data": {"outcome": "no_reply"}},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            trace_path = tmp_path / "merged.json"
            out_dir = tmp_path / "out"
            trace_path.write_text(json.dumps({"events": events}), encoding="utf-8")
            with patch("sys.stdout", new_callable=io.StringIO) as out_buf:
                rc = dual_eval.main(["--trace", str(trace_path), "--out-dir", str(out_dir), "--json"])
            self.assertEqual(rc, 0)
            self.assertIn("dual-resource-eval-v1", out_buf.getvalue())
            verdicts = json.loads((out_dir / "verdicts.json").read_text(encoding="utf-8"))
            self.assertTrue((out_dir / "diagnosis.md").is_file())
            for cid in ("I-RACE-interleave", "I-RACE-board", "I-CONS-stale-snapshot", "I-CONS-cross-artifact", "I-DEADLOCK-guard"):
                self.assertEqual(_verdict(verdicts, cid)["status"], "not_exercised")


if __name__ == "__main__":
    unittest.main()
