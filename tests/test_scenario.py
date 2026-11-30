from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from test_run import FakeTaskBoard

from maslab.app.controller import RunController
from maslab.app.registry import RunRegistry, RegistryError
from maslab.app.scenario import initialize, load_scenario, scenario_path
from maslab.app.tasks import Tasks
from maslab.runtime.environment import EnvError, RunEnvironment


class World:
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


class ScenarioTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / "runs" / "R"
        c = self.c = object.__new__(RunController)
        c.registry = RunRegistry(self.root, create=True)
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
        c.env = RunEnvironment(self.root, self.base / "state")

        def ensure_channels(items, force=False):
            (self.root / "public").mkdir(exist_ok=True)
            for cid, _ in items:
                c.env.paths(cid).channel_dir.mkdir(parents=True, exist_ok=True)

        c.env.ensure_channels = ensure_channels
        self._real_check_source_originals = c.env.check_source_originals
        for name in ["ensure_agent", "grant_channel", "revoke_channel", "stop_agent", "check_source_originals"]:
            setattr(c.env, name, Mock())
        c.tasks = Tasks(c.registry, c.client, c.require_member, actor_resolver=c._actor_for)
        c.trace = Mock()
        c.observer = Mock()
        c._note = Mock()
        c.reload()

        self.config = {
            "groups": ["operations"],
            "agents": [{"name": "alice", "role": "coordinator", "groups": ["operations"]}],
            "channels": [
                {"name": "operations", "groups": ["operations"], "wake_mode": "all"},
                {"name": "office", "agents": ["alice"], "wake_mode": "mention_only"},
            ],
            "tasks": [{"channel": "operations", "eligible": ["group:operations"], "title": "核对订单", "instruction": "读取 orders.csv"}],
        }
        self.template = self.base / "scenarios" / "sample_team"
        self.template.mkdir(parents=True)
        self.write_config(self.config)
        for name in ["public", "channels/operations", "channels/office"]:
            p = self.template / name
            p.mkdir(parents=True)
            (p / "orders.csv").write_text("order,units\nA1,10\n")

    def write_config(self, value):
        manifest = {
            "schema_version": "2.0",
            "id": "sample_team",
            "version": "2.0.0",
            "title": "Sample Team",
            "description": "Test scenario",
            "license": "CC0-1.0",
            "config": value,
            "outputs": [{"path": "public/output", "description": "output"}],
        }
        (self.template / "scenario.json").write_text(json.dumps(manifest), encoding="utf-8")

    def test_group_and_channel_are_decoupled_with_dynamic_membership(self):
        initialize(self.c, scenario_path("sample_team", self.template.parent))
        s = self.c.registry.read()
        gid = next(iter(s["groups"]))
        self.assertEqual(s["groups"][gid], {"name": "operations"})
        self.assertFalse((self.root / "groups").exists())
        ops = next(k for k, v in s["channels"].items() if v["name"] == "operations")
        office = next(k for k, v in s["channels"].items() if v["name"] == "office")
        self.assertEqual(s["channels"][ops]["groups"], [gid])
        self.assertEqual(s["channels"][office]["wake_mode"], "mention_only")
        self.assertEqual(next(iter(s["tasks"].values()))["channel_id"], ops)
        self.assertEqual(self.c.env.paths(ops).channel_dir, self.root / "channels" / ops)
        self.assertTrue((self.c.env.paths(ops).channel_dir / "orders.csv").exists())

        aid = next(iter(s["agents"]))
        self.assertIn(aid, self.c.client.members[ops])
        self.c.leave_group(aid, gid)
        self.assertNotIn(aid, self.c.client.members[ops])
        self.assertIn(aid, self.c.client.members[office])
        self.c.join_group(aid, gid)
        self.assertIn(aid, self.c.client.members[ops])

    def test_invalid_references_fail_before_external_entities(self):
        cases = []
        for field, key, value in [
            ("agents", "groups", ["typo"]),
            ("channels", "groups", ["typo"]),
            ("channels", "agents", ["typo"]),
            ("tasks", "channel", "typo"),
        ]:
            cfg = deepcopy(self.config)
            cfg[field][0][key] = value
            cases.append(cfg)
        cfg = deepcopy(self.config)
        cfg["channels"].append({"name": "operations"})
        cases.append(cfg)
        for cfg in cases:
            self.write_config(cfg)
            with self.assertRaises(RegistryError):
                initialize(self.c, self.template)
            self.assertEqual(self.c.client.channels, {})

    def test_wrong_scenario_and_legacy_python_rejected_and_resume_preserves_files(self):
        initialize(self.c, self.template)
        ops = next(k for k, v in self.c.registry.read()["channels"].items() if v["name"] == "operations")
        file = self.c.env.paths(ops).channel_dir / "orders.csv"
        file.write_text("Agent edit")
        before = self.c.registry.path.read_bytes()
        with self.assertRaises(RegistryError):
            initialize(self.c, self.template.parent / "hospital")
        self.assertEqual(self.c.registry.path.read_bytes(), before)
        initialize(self.c, self.template)
        self.assertEqual(file.read_text(), "Agent edit")

        # Pure legacy scenario.py is rejected
        legacy = self.base / "scenarios" / "legacy_py"
        legacy.mkdir(parents=True)
        (legacy / "scenario.py").write_text("SCENARIO = {}")
        with self.assertRaises(RegistryError):
            load_scenario(legacy)

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("setfacl"), "Linux ACL test")
    def test_personal_sources_are_private_readonly_and_follow_the_agent(self):
        self.config["agents"].append({"name": "bob"})
        self.write_config(self.config)
        for name in ("alice", "bob"):
            inbox = self.template / "sources" / name / "inbox"
            inbox.mkdir(parents=True)
            (inbox / "order.txt").write_text(name)
        env = self.c.env
        env.check_source_originals = self._real_check_source_originals
        env._agent_account = lambda aid: {"user": aid, "gid": 65000 + int(aid[1:])}
        env._sudo_output = Mock(return_value="0 0 -1 -1 original")
        initialize(self.c, self.template)
        agents = self.c.registry.read()["agents"]
        for aid, agent in agents.items():
            sources = env.source_path(aid)
            seeded = sources / "inbox/order.txt"
            self.assertEqual(seeded.read_text(), agent["name"])
            self.assertEqual(seeded.stat().st_mode & 0o022, 0)
            acl = subprocess.check_output(["getfacl", "-ncp", str(sources)], text=True)
            self.assertIn(f"group:{env._agent_account(aid)['gid']}:r-x", acl)
            self.assertIn("other::---", acl)
            for target in ("T1", "T2"):
                run = env.agent_run("C", target, aid, [])
                self.assertEqual(set(run.add_dirs), {env.data_root / "public", sources})
                self.assertFalse(sources.is_relative_to(run.dsh_home))
        probes = set()
        for call in env._sudo_output.call_args_list:
            args = call.args
            self.assertEqual(args[0], "probe")
            user = args[args.index("--user") + 1]
            probes.update((user, Path(path)) for path in args[args.index("--") + 1:])
        self.assertEqual(probes, {
            (aid, path)
            for aid, agent in agents.items()
            for path in (self.template / "scenario.json",
                         self.template / "sources" / ("bob" if agent["name"] == "alice" else "alice") / "inbox/order.txt")
        })
        alice_copy = env.source_path("A0") / "inbox/order.txt"
        alice_copy.write_text("kept across restart")
        initialize(self.c, self.template)
        self.assertEqual(alice_copy.read_text(), "kept across restart")

    def test_agent_count_expansion_and_shared_base_sources(self):
        shutil.rmtree(self.template / "channels/office")
        self.config["agents"] = [{"name": "worker", "count": 2, "role": "pool", "groups": ["operations"]}]
        self.config["channels"] = [{"name": "operations", "groups": ["operations"]}]
        self.config["tasks"] = [{"channel": "operations", "title": "t1", "instruction": "do"}]
        self.write_config(self.config)
        src = self.template / "sources/worker"
        src.mkdir(parents=True)
        (src / "guide.md").write_text("shared guide")
        self.c.env.prepare_sources = lambda aid: self.c.env.source_path(aid)
        initialize(self.c, self.template)
        state = self.c.registry.read()
        names = {a["name"] for a in state["agents"].values()}
        self.assertEqual(names, {"worker_1", "worker_2"})
        for aid in state["agents"]:
            self.assertEqual((self.c.env.source_path(aid) / "guide.md").read_text(), "shared guide")

    def test_unknown_or_exposed_personal_sources_rejected(self):
        inbox = self.template / "sources" / "typo"
        inbox.mkdir(parents=True)
        with self.assertRaisesRegex(RegistryError, "sources/typo"):
            load_scenario(self.template)
        inbox.rename(inbox.with_name("alice"))
        letter = self.template / "sources/alice/order.txt"
        letter.write_text("original")
        env = self.c.env
        env.check_source_originals = self._real_check_source_originals
        env._agent_account = Mock(return_value={"user": "bob"})
        env._sudo_output = Mock(return_value=f"1 0 1 1 {letter}")
        with self.assertRaisesRegex(EnvError, "bob 可直接读取"):
            env.check_source_originals(self.template / "sources", {"alice": "A0", "bob": "A1"})
        env._agent_account.assert_called_once_with("A1")

    def test_hidden_roots_probed_reverse_whitelist_and_tools_cli_path(self):
        from maslab.runtime import environment as env_mod
        events_dir = self.template / "events"
        events_dir.mkdir(parents=True)
        ev_file = events_dir / "wave.md"
        ev_file.write_text("secret")
        env = self.c.env
        env.check_source_originals = self._real_check_source_originals
        env._agent_account = Mock(return_value={"user": "alice"})
        env._sudo_output = Mock(return_value=f"1 0 1 1 {ev_file}")
        with self.assertRaisesRegex(EnvError, "alice 可直接读取敏感目录"):
            env.check_source_originals(self.template / "sources", {"alice": "A0"}, extra_hidden_roots=[events_dir])

        # Also test non-standard dir + scenario.json via initialize reverse-whitelist probe
        eval_dir = self.template / "eval"
        eval_dir.mkdir()
        (eval_dir / "answer.json").write_text("{}")
        env.check_source_originals = Mock()
        initialize(self.c, self.template)
        extra_roots = env.check_source_originals.call_args.kwargs["extra_hidden_roots"]
        extra_names = {p.name for p in extra_roots}
        self.assertIn("eval", extra_names)
        self.assertIn("scenario.json", extra_names)

        with patch.object(env_mod, "TOOLS_HELPER", self.base / "missing_tools.py"):
            self.assertEqual(env.tools_cli_path(), env_mod.TOOLS_SOURCE)
        installed_tools = self.base / "installed_tools.py"
        installed_tools.write_text("#!/usr/bin/python3\n")
        with patch.object(env_mod, "TOOLS_HELPER", installed_tools):
            self.assertEqual(env.tools_cli_path(), installed_tools)

    def test_failed_copy_has_no_partial_target_and_retries_without_duplicate_tasks(self):
        with patch("maslab.app.scenario.shutil.copyfileobj", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                initialize(self.c, self.template)
        self.assertFalse((self.root / "public" / "orders.csv").exists())
        self.assertEqual(list(self.root.rglob(".seed-*")), [])
        initialize(self.c, self.template)
        initialize(self.c, self.template)
        self.assertEqual(len(self.c.registry.read()["tasks"]), 1)

    def test_changed_partial_template_is_rejected(self):
        with patch("maslab.app.scenario.shutil.copyfileobj", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                initialize(self.c, self.template)
        self.config["agents"][0]["role"] = "changed"
        self.write_config(self.config)
        with self.assertRaisesRegex(RegistryError, "模板已改变"):
            initialize(self.c, self.template)

    def test_source_and_target_symlinks_are_rejected(self):
        with self.assertRaises(RegistryError):
            scenario_path("../sample_team", self.template.parent)
        link = self.template / "public" / "link"
        link.symlink_to("/etc/passwd")
        with self.assertRaises(RegistryError):
            initialize(self.c, self.template)
        link.unlink()
        (self.root / "public").symlink_to(self.template / "public", target_is_directory=True)
        with self.assertRaises(RegistryError):
            initialize(self.c, self.template)

    def test_create_group_does_not_create_side_channel_and_is_idempotent(self):
        gid = self.c.create_group("operations")
        again = self.c.create_group("operations")
        self.assertEqual(gid, again)
        state = self.c.registry.read()
        self.assertEqual(state["channels"], {})
        self.assertEqual(state["groups"][gid], {"name": "operations"})
