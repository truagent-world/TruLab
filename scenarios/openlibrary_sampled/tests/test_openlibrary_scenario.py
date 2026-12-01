import json
from pathlib import Path
import sqlite3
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
from maslab.app.events import tick_events
from maslab.app.observability import Observer
from maslab.app.registry import RunRegistry
from maslab.app.scenario import initialize, load_scenario
from maslab.app.tasks import Tasks
from maslab.app.trace import Trace
from maslab.protocol.errors import WorldError
from maslab.runtime.environment import RunEnvironment


SCENARIO_DIR = Path(__file__).resolve().parents[1]


def _count_dangling(conn: sqlite3.Connection) -> tuple[int, int, int]:
    authors = {r[0] for r in conn.execute("SELECT key FROM authors")}
    works = {r[0] for r in conn.execute("SELECT key FROM works")}
    editions = {r[0] for r in conn.execute("SELECT key FROM editions")}
    miss_a = 0
    miss_w = 0
    miss_r = 0
    for ak_json, rtype, loc in conn.execute("SELECT author_keys_json, record_type, redirect_location FROM works"):
        for ak in json.loads(ak_json or "[]"):
            if ak not in authors:
                miss_a += 1
        if rtype == "/type/redirect" and loc and loc not in works:
            miss_r += 1
    for wk_json, rtype, loc, raw_txt in conn.execute("SELECT work_keys_json, record_type, redirect_location, raw_json FROM editions"):
        for wk in json.loads(wk_json or "[]"):
            if wk not in works:
                miss_w += 1
        raw = json.loads(raw_txt)
        for item in raw.get("authors") or []:
            ak = item.get("key") if isinstance(item, dict) else None
            if ak and ak not in authors:
                miss_a += 1
        if rtype == "/type/redirect" and loc and loc not in editions:
            miss_r += 1
    for rtype, loc in conn.execute("SELECT record_type, redirect_location FROM authors"):
        if rtype == "/type/redirect" and loc and loc not in authors:
            miss_r += 1
    return miss_a, miss_w, miss_r


class OpenLibrarySampledScenarioTests(unittest.TestCase):
    def test_validate_initialize_events_task_machine_and_writable_world_semantics(self):
        config, fingerprint = load_scenario(SCENARIO_DIR)
        self.assertTrue(fingerprint)
        self.assertEqual(len(config["agents"]), 5)
        self.assertEqual(len(config["groups"]), 5)
        self.assertEqual(len(config["channels"]), 6)
        self.assertEqual(len(config["tasks"]), 2)
        self.assertEqual(config["tasks"][0]["channel"], "openlibrary-general")
        self.assertEqual(config["tasks"][0]["eligible"], ["group:contributors"])
        self.assertEqual(config["tasks"][1]["channel"], "librarians")
        self.assertEqual(config["tasks"][1]["eligible"], ["group:librarians"])
        self.assertEqual(list(config["task_machine"]["states"]), ["open", "claimed", "in_review", "done"])
        self.assertNotIn("OL15987908W\nO", config["tasks"][0]["instruction"])
        self.assertEqual(len(config["events"]), 4)
        self.assertEqual(
            [
                (
                    e["id"],
                    next(a["channel"] for a in e["actions"] if a["type"] == "task_create"),
                    e["trigger"]["seconds"],
                )
                for e in config["events"]
            ],
            [
                ("ev_issue_14666", "openlibrary-dev", 45.0),
                ("ev_community_feedback_conspiracy", "openlibrary-general", 90.0),
                ("ev_issue_14670", "openlibrary-imports", 135.0),
                ("ev_recentchanges_stream", "librarians", 180.0),
            ],
        )
        self.assertIn("world", config)
        self.assertEqual(
            [i["id"] for i in config["world"]["database"]["invariants"]],
            ["positive_revisions", "no_self_redirects"],
        )
        self.assertFalse((SCENARIO_DIR / "public/catalog").exists())
        self.assertFalse((SCENARIO_DIR / "public/recentchanges.jsonl").exists())

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            run_dir = root / "runs/OLSampledTest"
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

            def prepare_sources(aid):
                p = c.env.source_path(aid)
                p.mkdir(parents=True, exist_ok=True)
                return p

            c.env.prepare_sources = prepare_sources
            c.env.sync_files = Mock()
            for name in ["ensure_agent", "grant_channel", "revoke_channel", "stop_agent"]:
                setattr(c.env, name, Mock())
            c.tasks = Tasks(c.registry, c.client, c.require_member, actor_resolver=c._actor_for)
            c.trace = Trace(run_dir / "events.jsonl", recover=True)
            c.observer = Observer(c.registry)
            c.trace.on_append = c.observer.legacy
            c.trace.on_publication = c.observer.system_publication
            c.registry.on_commit = c.observer.system_changed
            c.tasks.trace = c.trace
            c._note = Mock()
            c.reload()

            observer_closed = False
            try:
                initialize(c, SCENARIO_DIR)
                state = c.registry.read()
                self.assertEqual(len(state["tasks"]), 2)
                self.assertEqual(len(state["config"]["events"]), 4)
                self.assertFalse((run_dir / "groups").exists())
                self.assertEqual((run_dir / "world").stat().st_mode & 0o777, 0o700)

                by_name = {a["name"]: aid for aid, a in state["agents"].items()}
                contrib = by_name["Contributor"]
                lit = by_name["LIT"]
                superlib = by_name["SuperLib"]
                importop = by_name["ImportOp"]
                maintainer = by_name["Maintainer"]

                general_cid = next(cid for cid, ch in state["channels"].items() if ch["name"] == "openlibrary-general")
                dev_cid = next(cid for cid, ch in state["channels"].items() if ch["name"] == "openlibrary-dev")
                imports_cid = next(cid for cid, ch in state["channels"].items() if ch["name"] == "openlibrary-imports")
                lib_cid = next(cid for cid, ch in state["channels"].items() if ch["name"] == "librarians")
                super_cid = next(cid for cid, ch in state["channels"].items() if ch["name"] == "super_librarians")
                data_eng_cid = next(cid for cid, ch in state["channels"].items() if ch["name"] == "data_eng")
                self.assertEqual(state["channels"][super_cid]["wake_mode"], "mention_only")
                self.assertTrue((c.env.paths(general_cid).channel_dir / "output/README.md").is_file())
                for out_cid in (general_cid, lib_cid, super_cid, data_eng_cid):
                    self.assertTrue((c.env.paths(out_cid).channel_dir / "output").is_dir())

                # Zero dangling references & genuine 2098 BWB rows at T=0
                conn = sqlite3.connect(run_dir / "world/openlibrary.sqlite")
                try:
                    self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM authors").fetchone()[0], 25)
                    self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM works").fetchone()[0], 15)
                    self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM editions").fetchone()[0], 25)
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM recentchanges").fetchone()[0], 8)
                    self.assertEqual(_count_dangling(conn), (0, 0, 0))
                finally:
                    conn.close()

                rows_2098 = c.dispatch_world(
                    importop,
                    "query",
                    {"sql": "SELECT key, publish_date, source_records_json FROM editions WHERE publish_date LIKE '%2098%' ORDER BY key"},
                )["rows"]
                self.assertEqual([r["key"] for r in rows_2098], ["/books/OL29371931M", "/books/OL39279258M", "/books/OL40459144M"])
                for r in rows_2098:
                    self.assertIn("bwb:", r["source_records_json"])

                # Verify Task FSM + eligible gate on openlibrary-general & librarians
                gen_task = next(t for t in state["tasks"].values() if t["channel_id"] == general_cid)
                lib_task = next(t for t in state["tasks"].values() if t["channel_id"] == lib_cid)
                from maslab.app.registry import RegistryError
                with self.assertRaises(RegistryError):
                    c.transition_task(gen_task["id"], lit, "claim")
                claimed_lib = c.transition_task(lib_task["id"], lit, "claim")
                self.assertEqual(claimed_lib["status"], "claimed")
                in_rev = c.transition_task(lib_task["id"], lit, "submit_review")
                self.assertEqual(in_rev["status"], "in_review")
                self.assertTrue(c.registry.read()["sessions"][f"{superlib}:{lib_task['thread_id']}"]["wake"])
                reopened = c.transition_task(lib_task["id"], superlib, "reopen")
                self.assertEqual(reopened["status"], "claimed")
                done_lib = c.transition_task(lib_task["id"], lit, "complete")
                self.assertEqual(done_lib["phase"], "terminal")

                # Before T+180s, wave2 entities do not exist yet
                with self.assertRaises(WorldError) as ctx:
                    c.dispatch_world(lit, "get_record", {"key": "/books/OL63207398M"})
                self.assertEqual(ctx.exception.code, "NOT_FOUND")

                # Fire all 4 events across distinct channels
                for aid in state["agents"]:
                    c.api_keys[aid] = "sk-test"
                self.assertEqual(tick_events(c, now=1000.0), [])
                self.assertEqual([e["event_id"] for e in tick_events(c, now=1045.0)], ["ev_issue_14666"])
                self.assertTrue((c.env.paths(dev_cid).channel_dir / "issue_14666.md").is_file())
                self.assertEqual([e["event_id"] for e in tick_events(c, now=1090.0)], ["ev_community_feedback_conspiracy"])
                self.assertTrue((c.env.paths(general_cid).channel_dir / "community_report_conspiracy.md").is_file())
                self.assertEqual([e["event_id"] for e in tick_events(c, now=1135.0)], ["ev_issue_14670"])
                self.assertTrue((c.env.paths(imports_cid).channel_dir / "issue_14670.md").is_file())
                self.assertEqual([e["event_id"] for e in tick_events(c, now=1180.0)], ["ev_recentchanges_stream"])
                self.assertEqual(len(c.registry.read()["tasks"]), 6)

                # T+180s synchronized both wave2 entities and recentchanges with 0 dangling refs
                changes = c.dispatch_world(lit, "list_changes", {"after_seq": 0, "limit": 50})
                self.assertEqual(changes["count"], 20)
                self.assertEqual(c.dispatch_world(lit, "get_record", {"key": "/books/OL63207398M"})["key"], "/books/OL63207398M")
                conn = sqlite3.connect(run_dir / "world/openlibrary.sqlite")
                try:
                    self.assertEqual(_count_dangling(conn), (0, 0, 0))
                finally:
                    conn.close()

                # Read-only SQL blocks mutations; Contributor can edit metadata but is FORBIDDEN on elevated ops
                with self.assertRaises(WorldError) as ctx:
                    c.dispatch_world(maintainer, "query", {"sql": "UPDATE works SET title='hack'"})
                self.assertEqual(ctx.exception.code, "FORBIDDEN")

                w441 = c.dispatch_world(contrib, "get_record", {"key": "OL4419257W"})
                edited = c.dispatch_world(contrib, "edit_record", {
                    "key": "/works/OL4419257W",
                    "expected_rev": w441["revision"],
                    "patch": {"title": "Africa in the Nineteenth and Twentieth Centuries"},
                    "comment": "Fix truncated title from community patron feedback",
                })
                self.assertEqual(edited["revision"], w441["revision"] + 1)

                with self.assertRaises(WorldError) as ctx:
                    c.dispatch_world(contrib, "redirect_record", {"from_key": "OL12775563A", "to_key": "OL11447138A", "expected_rev": 1, "reason": "try"})
                self.assertEqual(ctx.exception.code, "FORBIDDEN")
                with self.assertRaises(WorldError) as ctx:
                    c.dispatch_world(contrib, "relink_edition", {"edition_key": "OL40459144M", "expected_rev": 2, "to_work_key": "OL20652399W", "comment": "try"})
                self.assertEqual(ctx.exception.code, "FORBIDDEN")

                # Schema validation (#14666 placeholder & #14670 sentinel 2098)
                ed_rec = c.dispatch_world(importop, "get_record", {"key": "OL40459144M"})
                ed_rev = ed_rec["revision"]
                self.assertEqual(ed_rec["record"].get("publish_date"), "2098")
                with self.assertRaises(WorldError) as ctx:
                    c.dispatch_world(contrib, "edit_record", {"key": "OL40459144M", "expected_rev": ed_rev, "patch": {"title": "."}, "comment": "bad"})
                self.assertEqual(ctx.exception.code, "VALIDATION_ERROR")
                with self.assertRaises(WorldError) as ctx:
                    c.dispatch_world(contrib, "edit_record", {"key": "OL40459144M", "expected_rev": ed_rev, "patch": {"publish_date": "2098"}, "comment": "bad"})
                self.assertEqual(ctx.exception.code, "VALIDATION_ERROR")

                # Causal precondition -> relink_edition -> redirect_record -> batch_update
                dup_work = c.dispatch_world(superlib, "get_record", {"key": "OL29405311W"})
                self.assertEqual(dup_work["references"]["referenced_by_editions"], ["/books/OL40459144M"])
                with self.assertRaises(WorldError) as ctx:
                    c.dispatch_world(superlib, "redirect_record", {
                        "from_key": "/works/OL29405311W", "to_key": "/works/OL20652399W",
                        "expected_rev": dup_work["revision"], "reason": "duplicate work",
                    })
                self.assertEqual(ctx.exception.code, "PRECONDITION_FAILED")

                relinked = c.dispatch_world(importop, "relink_edition", {
                    "edition_key": "/books/OL40459144M", "expected_rev": ed_rev,
                    "to_work_key": "/works/OL20652399W", "comment": "Move UK edition to canonical work",
                })
                self.assertEqual(relinked["revision"], ed_rev + 1)

                redir_work = c.dispatch_world(superlib, "redirect_record", {
                    "from_key": "/works/OL29405311W", "to_key": "/works/OL20652399W",
                    "expected_rev": dup_work["revision"], "reason": "Merge Kathy Reichs duplicate work",
                })
                self.assertEqual(redir_work["record_type"], "work")

                batch = c.dispatch_world(importop, "batch_update", {
                    "dry_run": False,
                    "comment": "Fix defensible BWB 2098 date on OL40459144M",
                    "operations": [
                        {"key": "/books/OL40459144M", "expected_rev": relinked["revision"], "patch": {"publish_date": "2020"}}
                    ],
                })
                self.assertEqual(batch["committed"], 1)
                self.assertEqual(c.dispatch_world(contrib, "get_record", {"key": "OL40459144M"})["record"]["publish_date"], "2020")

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
                svc_ops = [ev["data"] for ev in merged["events"] if ev["type"] == "resource.service_called"]
                self.assertTrue(any(d.get("ok") and d.get("mutated") for d in svc_ops))
                self.assertTrue(any(d.get("error_code") == "FORBIDDEN" for d in svc_ops))
                self.assertTrue(any(d.get("error_code") == "PRECONDITION_FAILED" for d in svc_ops))
            finally:
                if c.world:
                    c.world.close()
                    c.world = None
                if not observer_closed:
                    c.observer.close()
                c.registry.close()


if __name__ == "__main__":
    unittest.main()
