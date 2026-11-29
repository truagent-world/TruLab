import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from maslab.app.lifecycle import ensure_server, bind_existing, delete_run
from maslab.app.registry import RunRegistry, RegistryError
from maslab.raft.client import RaftClient, RaftError
from maslab.runtime import env_admin


class Servers:
    def __init__(self, shared=None, sid=None):
        self.shared = shared if shared is not None else {}
        self.server_id = sid
        self.lose_response = False
    def for_server(self, sid):
        return Servers(self.shared, sid)
    def list_servers(self):
        return [s for s in self.shared.values() if not s.get("deleted")]
    def create_server(self, name, slug):
        sid = str(uuid4())
        self.shared[sid] = dict(id=sid, name=name, slug=slug, agents=[], channels=[])
        if self.lose_response:
            self.lose_response = False
            raise RaftError("response lost")
        return self.shared[sid]
    def get_server(self):
        server = self.shared.get(self.server_id)
        if not server or server.get("deleted"):
            raise RaftError("missing",404)
        return server
    def list_agents(self):
        return self.get_server()["agents"]
    def list_channels(self):
        return [dict(id="all",name="all"),*self.get_server()["channels"]]
    def delete_server(self):
        if self.server_id in self.shared:
            self.shared[self.server_id]["deleted"] = True


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.directory = self.root / "runs" / "One"
        self.registry = RunRegistry(self.directory,create=True)
        self.client = Servers()
        self.state_dir = self.root / "state"
        self.state_dir.mkdir()
    def bind_new(self):
        return ensure_server(self.registry,self.client,create=True)

    def test_new_runs_get_distinct_servers_and_resume_does_not_create(self):
        first = self.bind_new()
        other = RunRegistry(self.root/"runs"/"Two",create=True)
        second = ensure_server(other,self.client,create=True)
        self.assertNotEqual(first.server_id,second.server_id)
        before = self.registry.path.read_bytes()
        self.assertEqual(ensure_server(self.registry,self.client).server_id,first.server_id)
        self.assertEqual(before,self.registry.path.read_bytes())
        self.assertEqual(len(self.client.shared),2)

    def test_lost_create_response_reuses_persisted_slug(self):
        self.client.lose_response = True
        with self.assertRaises(RaftError):
            self.bind_new()
        self.assertNotIn("server_id",self.registry.read())
        recovered = self.bind_new()
        self.assertEqual(len(self.client.shared),1)
        self.assertEqual(self.registry.read()["server_id"],recovered.server_id)

    def test_missing_server_never_recreates(self):
        bound = self.bind_new()
        bound.delete_server()
        with self.assertRaisesRegex(RegistryError,"原 server"):
            self.bind_new()
        self.assertEqual(len(self.client.shared),1)

    def test_legacy_binding_preserves_sessions_and_rejects_shared_server(self):
        server = self.client.create_server("legacy","legacy")
        server["agents"] = [dict(id="agent")]
        server["channels"] = [dict(id="channel",name="work")]
        with self.registry.transaction() as state:
            state["agents"]={"agent":{"name":"east"}}
            state["channels"]={"channel":{"name":"work"}}
            state["sessions"]={"agent:channel":{"id":"private-session","seen":12}}
        before=deepcopy(self.registry.read())
        bind_existing(self.directory,self.client,server["id"])
        after=self.registry.read()
        after.pop("server_id");after.pop("server_slug")
        self.assertEqual(before,after)
        other=RunRegistry(self.root/"runs"/"Two",create=True)
        with self.assertRaisesRegex(RegistryError,"已被 Run"):
            bind_existing(other.directory,self.client,server["id"])

    def test_legacy_binding_rejects_extra_objects(self):
        server=self.client.create_server("legacy","legacy")
        server["agents"]=[dict(id="unrelated")]
        with self.assertRaisesRegex(RegistryError,"不一致"):
            bind_existing(self.directory,self.client,server["id"])
        self.assertNotIn("server_id",self.registry.read())

    def test_seeded_server_rejected_on_create_and_resume(self):
        original=self.client.create_server
        def seeded(name,slug):
            server=original(name,slug)
            server["agents"]=[dict(id="demo")]
            return server
        self.client.create_server=seeded
        with self.assertRaisesRegex(RegistryError,"非场景对象"):self.bind_new()
        with self.assertRaisesRegex(RegistryError,"非场景对象"):self.bind_new()
        self.assertEqual(len(self.client.shared),1)

    @patch("maslab.app.lifecycle.RunEnvironment")
    def test_delete_is_retryable_after_remote_success(self,environment):
        bound=self.bind_new()
        other=RunRegistry(self.root/"runs"/"Two",create=True)
        other_server=ensure_server(other,self.client,create=True)
        environment.return_value.destroy.side_effect=RuntimeError("disk unavailable")
        with self.assertRaisesRegex(RuntimeError,"disk unavailable"):
            delete_run(self.directory,self.client,state_dir=self.state_dir)
        self.assertTrue(self.registry.read()["deleting"])
        self.assertTrue(self.registry.read()["server_deleted"])
        self.assertTrue(self.client.shared[bound.server_id]["deleted"])
        with self.assertRaisesRegex(RegistryError,"正在删除"):
            ensure_server(self.registry,self.client)
        environment.return_value.destroy.side_effect=None
        with patch.object(Servers,"delete_server",side_effect=AssertionError("must not delete twice")):
            delete_run(self.directory,self.client,state_dir=self.state_dir)
        self.assertFalse(self.directory.exists())
        self.assertFalse(self.client.shared[other_server.server_id].get("deleted",False))

    @patch("maslab.app.lifecycle.RunEnvironment")
    def test_delete_refuses_live_or_shared_run(self,environment):
        bound=self.bind_new()
        self.registry.acquire_controller()
        try:
            with self.assertRaisesRegex(RegistryError,"已有控制器"):
                delete_run(self.directory,self.client,state_dir=self.state_dir)
        finally:self.registry.close()
        other=RunRegistry(self.root/"runs"/"Two",create=True)
        with other.transaction() as state:state["server_id"]=bound.server_id
        with self.assertRaisesRegex(RegistryError,"已被 Run"):
            delete_run(self.directory,self.client,state_dir=self.state_dir)
        environment.assert_not_called()
        self.assertFalse(self.client.shared[bound.server_id].get("deleted",False))

    @patch("maslab.app.lifecycle.RunEnvironment")
    def test_delete_refuses_symlink_and_wrong_binding(self,environment):
        self.bind_new()
        link=self.root/"runs"/"Alias";link.symlink_to(self.directory,target_is_directory=True)
        with self.assertRaisesRegex(RegistryError,"符号链接"):
            delete_run(link,self.client,state_dir=self.state_dir)
        link.unlink()
        with self.registry.transaction() as state:state["server_slug"]="another-server"
        with self.assertRaisesRegex(RegistryError,"绑定不一致"):
            delete_run(self.directory,self.client,state_dir=self.state_dir)
        environment.assert_not_called()

    def test_helper_refuses_foreign_account_before_side_effects(self):
        with self.registry.transaction() as state:state["deleting"]=True
        path=self.state_dir/"env-accounts-One.json"
        path.write_text(json.dumps({"agents":{"victim":{"user":"maslaba11111111","uid":1501,
                                                      "group":"maslabp11111111","gid":1502}}}))
        args=argparse.Namespace(env_root=self.directory,state=path,lab_user="tester")
        lab=SimpleNamespace(pw_dir=str(self.root),pw_uid=os.getuid(),pw_gid=os.getgid())
        with patch.object(env_admin,"_lab",return_value=lab),patch.object(env_admin,"stop_user") as stop:
            with self.assertRaisesRegex(env_admin.AdminError,"不属于"):
                env_admin.delete_run_data(args)
            stop.assert_not_called()
        self.assertTrue(self.directory.exists())

    def test_handles_fit_raft_limit_without_run_prefix(self):
        from maslab.app.controller import RunController
        controller=object.__new__(RunController)
        name=controller._server_name("channel", "a" * 80)
        self.assertEqual(len(name),32)
        self.assertNotEqual(name,controller._server_name("channel", "a" * 80))

    def test_login_does_not_depend_on_a_seed_server(self):
        from maslab.app.controller import connect
        config=self.root/"connection.json"
        config.write_text(json.dumps({"accounts":{"owner":{"email":"test@example.invalid","password":"test-only"}}}))
        with patch.object(RaftClient,"login"):
            self.assertIsNone(connect(config).server_id)

    def test_scoped_client_does_not_change_original_scope(self):
        transport=Mock(return_value=(200,{"id":"placeholder"}))
        original=RaftClient(str(uuid4()),transport)
        original.token="test-token"
        sid=str(uuid4());scoped=original.for_server(sid)
        scoped.get_server()
        self.assertEqual(transport.call_args.args[-1],sid)
        self.assertNotEqual(original.server_id,scoped.server_id)
        self.assertEqual(original.token,scoped.token)


if __name__ == "__main__":
    unittest.main()
