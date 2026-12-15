"""Revision evidence travels with the service event, never the agent's response."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from trulab.engine.controller import RunController
from trulab.observability.observer import Observer
from trulab.protocol.errors import WorldError
from trulab.scenario.loader import load_ir
from trulab.world.gateway import WorldGateway, stage_world


_SEED_SQL = """
CREATE TABLE items (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    revision INTEGER NOT NULL
);
INSERT INTO items (key, value, revision) VALUES ('/books/OL40459144M', '2098', 2);
"""

_HANDLER_PY = """
from trulab.world_sdk import Actor, WorldError, WorldHandler, action, query


class RevisionTestHandler(WorldHandler):
    @query(summary="Read one item and record read_rev")
    def get_record(self, actor: Actor, key: str) -> dict:
        row = self.one("SELECT key, value, revision FROM items WHERE key = ?", (key,))
        if row is None:
            raise WorldError("NOT_FOUND", f"Missing item: {key}")
        self.record_revision(key, row["revision"])
        return dict(row)

    @action(roles=["group:editors"], summary="Update item with optimistic locking")
    def edit_record(self, actor: Actor, key: str, expected_rev: int, value: str, dry_run: bool = False) -> dict:
        with self.tx(tables=["items"], dry_run=dry_run) as tx:
            row, next_rev = tx.guard("items", {"key": key}, expected_rev)
            tx.execute("UPDATE items SET value = ?, revision = ? WHERE key = ?", (value, next_rev, key))
            tx.track_row("items", {"key": key})
            if not dry_run:
                self.record_revision(key, next_rev, previous=row["revision"])
            return {"key": key, "value": value, "revision": next_rev}

    @action(roles=["group:editors"], summary="Apply multiple edits atomically")
    def batch_update(self, actor: Actor, operations: list, dry_run: bool = False) -> dict:
        with self.tx(tables=["items"], dry_run=dry_run) as tx:
            updated = []
            for op in operations:
                row, next_rev = tx.guard("items", {"key": op["key"]}, op["expected_rev"])
                tx.execute("UPDATE items SET value = ?, revision = ? WHERE key = ?", (op["value"], next_rev, op["key"]))
                tx.track_row("items", {"key": op["key"]})
                if not dry_run:
                    self.record_revision(op["key"], next_rev, previous=row["revision"])
                updated.append(op["key"])
            return {"updated": updated}
"""

_MANIFEST = {
    "schema_version": "3.0",
    "id": "revision_test",
    "version": "1.0.0",
    "title": "Revision Evidence Test",
    "description": "Self-contained scenario testing revision evidence on service events.",
    "license": "MIT",
    "config": {
        "agents": [
            {"name": "Contributor", "groups": ["editors"], "role": "Editor"},
            {"name": "LIT", "groups": ["editors"], "role": "Librarian"},
            {"name": "ImportOp", "groups": ["editors"], "role": "Import analyst"},
        ],
        "tasks": [{"title": "Edit record", "instruction": "Update record safely."}],
        "world": {
            "handler": "world/handler.py",
            "database": {
                "seed_sql": "world/seed.sql",
                "defaults": {"read_by": ["*"], "concurrency": {"mode": "optimistic", "version_column": "revision"}},
                "tables": {"items": {"read_by": ["*"], "write_by": []}},
            },
        },
    },
}


class RevisionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        source = base / "scenario"
        (source / "world").mkdir(parents=True)
        (source / "scenario.json").write_text(json.dumps(_MANIFEST), encoding="utf-8")
        (source / "world" / "seed.sql").write_text(_SEED_SQL, encoding="utf-8")
        (source / "world" / "handler.py").write_text(_HANDLER_PY, encoding="utf-8")

        ir, _, _ = load_ir(source, run_handler_smoke=False)
        actors = {
            a["name"]: dict(name=a["name"], agent_id=a["name"], group_names=a["groups"])
            for a in ir.agents
        }
        root = base / "run"
        root.mkdir()
        config = stage_world(source, root, ir.world, groups=set(ir.groups), agent_names=set(actors))
        world = WorldGateway.from_run(root, config)
        self.addCleanup(world.close)
        world.initialize()
        observer = Observer.__new__(Observer)
        observer.trace = Mock()
        observer.request_export = Mock()
        self.emit = observer.trace.emit
        controller = RunController.__new__(RunController)
        controller.observer = observer
        controller._ensure_world_loaded = lambda: world
        controller._actor_for = lambda aid, **kw: actors[aid]
        self.call = controller.dispatch_world
        self.key = "/books/OL40459144M"
        self.edit = dict(key=self.key, expected_rev=2, value="2020")

    def event(self):
        self.assertEqual(self.emit.call_args.args[0], "resource.service_called")
        return self.emit.call_args.kwargs["data"]

    def test_write_conflict_and_reread(self):
        response = self.call("Contributor", "edit_record", dict(self.edit))
        self.assertNotIn("revisions", response)
        self.assertEqual(
            self.event()["revisions"],
            [dict(resource_key=self.key, before_rev=2, after_rev=3)],
        )
        with self.assertRaises(WorldError):
            self.call("LIT", "edit_record", dict(key=self.key, expected_rev=2, value="2021"))
        self.assertEqual(self.event()["error_code"], "CONFLICT")
        self.assertNotIn("revisions", self.event())
        self.call("LIT", "get_record", dict(key=self.key))
        self.assertEqual(self.event()["revisions"], [dict(resource_key=self.key, read_rev=3)])

    def test_preview_and_rollback_leave_no_evidence_of_commit(self):
        self.call("ImportOp", "batch_update", dict(operations=[self.edit], dry_run=True))
        self.assertNotIn("revisions", self.event())
        with self.assertRaises(WorldError):
            self.call("ImportOp", "batch_update", dict(operations=[self.edit, self.edit]))
        self.assertNotIn("revisions", self.event())
        self.call("LIT", "get_record", dict(key=self.key))
        self.assertEqual(self.event()["revisions"], [dict(resource_key=self.key, read_rev=2)])
