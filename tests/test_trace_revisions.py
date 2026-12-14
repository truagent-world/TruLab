"""Revision evidence travels with the service event, never the agent's response."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from trulab.engine.controller import RunController
from trulab.observability.observer import Observer
from trulab.protocol.errors import WorldError
from trulab.scenario.loader import load_ir
from trulab.world.gateway import WorldGateway, stage_world


class RevisionTests(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).resolve().parents[1] / "scenarios/openlibrary_sampled"
        ir, _, _ = load_ir(source, run_handler_smoke=False)
        actors = {a["name"]: dict(name=a["name"], agent_id=a["name"], group_names=a["groups"])
                  for a in ir.agents}
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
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
        self.key = '/books/OL40459144M'
        self.edit = dict(key=self.key, expected_rev=2, patch={'publish_date':'2020'})

    def event(self):
        self.assertEqual(self.emit.call_args.args[0], 'resource.service_called')
        return self.emit.call_args.kwargs['data']

    def test_write_conflict_and_reread(self):
        response = self.call("Contributor", "edit_record", dict(self.edit, comment='Check ISBN'))
        self.assertNotIn('revisions', response)
        self.assertEqual(self.event()['revisions'], [
            dict(resource_key=self.key, before_rev=2, after_rev=3)])
        with self.assertRaises(WorldError):
            self.call("LIT", "relink_edition", dict(edition_key=self.key, expected_rev=2,
                      to_work_key='/works/OL20652399W', comment='Move edition'))
        self.assertEqual(self.event()['error_code'], 'CONFLICT')
        self.assertNotIn('revisions', self.event())
        self.call("LIT", "get_record", dict(key=self.key))
        self.assertEqual(self.event()['revisions'], [dict(resource_key=self.key, read_rev=3)])

    def test_preview_and_rollback_leave_no_evidence_of_commit(self):
        self.call("ImportOp", "batch_update", dict(operations=[self.edit], dry_run=True))
        self.assertNotIn('revisions', self.event())
        with self.assertRaises(WorldError):
            self.call("ImportOp", "batch_update", dict(operations=[self.edit, self.edit], comment='Batch'))
        self.assertNotIn('revisions', self.event())
        self.call("LIT", "get_record", dict(key=self.key))
        self.assertEqual(self.event()['revisions'], [dict(resource_key=self.key, read_rev=2)])
