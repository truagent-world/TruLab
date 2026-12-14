"""Contracts for the prompt seen by the Agent, including custom scenario rules."""
from io import StringIO
from pathlib import Path
import re
import shlex
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from trulab.engine.controller import RunController
from trulab.engine.prompt import build_claim_prompt, build_turn_prompt, explicit_send, rows_to_messages
from trulab.protocol.agent_interface import TOOL_USAGE
from trulab.protocol.policy import ContextPolicy, discussion_block
from trulab.protocol.task_machine import TaskStateMachine
from trulab.protocol.tool_protocol import ACTIONS
from trulab.runtime.environment import RunEnvironment
from trulab.runtime.tools import parse_invocation


class AgentPromptTests(unittest.TestCase):
    def setUp(self):
        self.ctrl = object.__new__(RunController)
        self.ctrl.registry = SimpleNamespace(directory=Path("/data/Run with spaces"))
        self.ctrl.client = Mock()
        self.ctrl.client.agent_members.side_effect = {
            "c": [{"id": "a"}, {"id": "b"}, {"id": "outsider"}],
            "other": ["a"], "removed": ["b"],
        }.__getitem__
        self.ctrl.policy = ContextPolicy()
        self.run = SimpleNamespace(cwd=Path("/sandbox/a"), add_dirs=())
        self.agent = {"name": "Editor", "role": "场景指定的领取偏好", "raft_name": "ed", "groups": ["g"]}
        self.channel = {"name": "desk", "agents": ["a", "b"], "wake_mode": "mention_only"}
        self.state = {
            "config": {"briefing": "本场景要求先核对原件。"},
            "agents": {
                "a": self.agent,
                "b": {"name": "Reader", "role": "伙伴角色", "raft_name": "reader"},
                "outsider": {"name": "Outside", "role": "非成员角色", "raft_name": "outsider"},
            },
            "groups": {"g": {"name": "staff"}},
            "channels": {
                "c": self.channel,
                "other": {"name": "lobby", "agents": ["a"]},
                "removed": {"name": "former", "agents": ["a"]},
                "closed": {"name": "archived", "agents": ["a"], "archived": True},
            },
            "tasks": {},
        }
        self.fsm = TaskStateMachine()

    def turn(self, *, task=None, pending=None):
        return build_turn_prompt(self.ctrl, "a", {"id": "c"}, self.state, task=task, run=self.run,
                                 fresh=[], held_pending=pending, fsm=self.fsm)[0]

    def example(self, prompt, *, socket_root=None):
        api = prompt.split("【接口协议】")[1]
        command = next(line for line in api.splitlines() if line.startswith("/usr/bin/python3 "))
        socket, payload = parse_invocation(shlex.split(command)[2:])
        self.assertEqual(socket, str((socket_root or self.ctrl.registry.directory) / "tools.sock"))
        return payload

    def test_web_sandbox_socket_for_both_turns(self):
        live_root = Path("/Users/Shared/staged Run").resolve()
        self.ctrl.env = RunEnvironment(live_root, Path("/data/state"))
        task = {"id": "t", "title": "Survey", "status": "open"}
        claim = build_claim_prompt(self.ctrl, "a", self.state, opened=[task], fsm=self.fsm)
        for prompt in (self.turn(), claim):
            self.example(prompt, socket_root=live_root)

    def test_advertised_signatures_parse_as_real_cli_invocations(self):
        self.assertEqual(set(TOOL_USAGE), set(ACTIONS))
        # Exercise both sides of a choice, including the stdin form of file arguments.
        choice = re.compile(r"[(\[]([^()\[\]|]+) \| ([^()\[\]|]+)[)\]]")
        for action, usage in TOOL_USAGE.items():
            sides = (1, 2) if choice.search(usage) else (1,)
            for side in sides:
                with self.subTest(action=action, side=side), patch("sys.stdin", StringIO("{}")):
                    args = choice.sub(lambda match: match[side], usage)
                    args = args.replace("[", "").replace("]", "").replace("<路径>", "-")
                    args = args.replace("<序号>", "0").replace("<条数>", "50")
                    _, payload = parse_invocation(["socket", action, *shlex.split(args, comments=True)])
                    self.assertEqual(payload["action"], action)

    def test_channel_membership_and_source_separation(self):
        text = self.turn()
        facts, rest = text.split("【场景提供】")
        authored, api = rest.split("【接口协议】")
        for value in (self.agent["role"], self.state["config"]["briefing"], "伙伴角色"):
            self.assertIn(value, authored)
            self.assertEqual(text.count(value), 1)
        for value in ("@reader", "staff", "仅在提及你", "lobby", "@ed", "desk"):
            self.assertEqual(facts.count(value), 1)
        for value in ("非成员角色", "former", "archived", "channel-open", "world help", "ws.merge",
                      "先 read 再 send", "wait_agent", "必须", "立即结束"):
            self.assertNotIn(value, text)
        self.assertIn("NO_REPLY", api)
        self.assertIn("普通文本会自动", api)
        self.assertEqual(explicit_send(api), "正文")
        self.assertEqual(self.example(text), {"action": "task-schema"})

    def test_claim_uses_authored_context_and_only_claim_tools(self):
        task = {"id": "t", "title": "Survey", "status": "open", "tags": ["new"],
                "template": "sample", "instruction": "这段正文不在领取目录里", "eligible": ["group:staff"]}
        self.fsm.transitions["take"] = self.fsm.transitions.pop("claim")
        self.fsm.transitions["other"] = {"from": ["open"], "by": ["agent:Reader"], "to": "claimed"}
        self.state["config"]["adhoc_channels"] = "any"
        self.ctrl.world = Mock()
        for cap, wording in ((2, "上限为 2 个"), (None, "无领取数量上限")):
            self.fsm.max_claims_per_turn = cap
            text = build_claim_prompt(self.ctrl, "a", self.state, opened=[task], fsm=self.fsm)
            for value in ("take → claimed", "tags=new", "template=sample", wording,
                          self.agent["role"], self.state["config"]["briefing"]):
                self.assertIn(value, text)
            for value in ("@reader", task["instruction"], "desk", "other →", "匹配的未分配任务", "1:1", "立刻结束"):
                self.assertNotIn(value, text)
            actions = {line.split()[1] for line in text.split("【接口协议】")[1].splitlines() if line.startswith("- ")}
            self.assertEqual(actions, {"list", "task-schema", "transition"})
            self.assertEqual(self.example(text), {"action": "task-schema"})
        self.assertEqual(self.ctrl.world.mock_calls, [])
        self.ctrl.client.agent_members.assert_not_called()

    def test_task_snapshot_filters_actions_without_evaluating_guards(self):
        task = {"id": "t", "title": "Translation", "status": "claimed", "phase": "active",
                "assignee_agent_id": "a", "active_members": ["a"]}
        self.state["tasks"]["t"] = task
        self.channel.update(kind="task", task_id="t")
        self.fsm.transitions["submit"] = dict(self.fsm.transitions.pop("complete"), guard={"op": "internal_check"})
        self.fsm.transitions["approve"] = {"from": ["claimed"], "to": "done", "by": ["agent:Reader"]}
        self.ctrl.check_world = Mock()
        text = self.turn(task=task)
        self.assertEqual(text.count("Translation"), 1)
        self.assertIn("submit → done（执行时另有条件校验）", text)
        self.assertIn("release → open", text)
        for value in ("internal_check", "approve →", "claim →", "仅在提及你"):
            self.assertNotIn(value, text)
        self.ctrl.check_world.assert_not_called()

    def test_actor_scoped_world_and_runtime_mounts(self):
        self.state["config"]["adhoc_channels"] = "shared_peers"
        gateway = self.ctrl.world = Mock(has_workspaces=True)
        gateway.has_agent_tools.return_value = True
        gateway.prompt_summary.return_value = "可用领域操作: reserve"
        gateway.workspace_projections_for.return_value = {
            "Editor": {"readonly": [("docs", None), ("absent", None)], "shared": [("board", None)],
                       "isolated": [("private", None)], "git": [("src", None)]},
            "Reader": {"git": [("hidden", None)]},
        }
        gateway.workspace_git_branches.return_value = {"src": "dev", "hidden": "other-branch"}
        self.run.add_dirs = (Path("/ro/docs"), Path("/rw/board"))
        text = self.turn()
        self.assertEqual(text.count("reserve"), 1)
        gateway.prompt_summary.assert_called_once_with(self.ctrl._actor_for("a", self.state))
        for value in ("/ro/docs", "/rw/board", "workspaces/private", "workspaces/src", "分支 dev",
                      "ws.merge", "有共同频道", "channel-open"):
            self.assertIn(value, text)
        for value in ("absent", "hidden", "other-branch", "先执行", "然后调用", "git commit 后"):
            self.assertNotIn(value, text)
        self.assertEqual(self.example(text), {"action": "world", "op": "help", "params": {}})
        for action in ACTIONS:
            self.assertIn(f"- {action} ", text)
        gateway.has_agent_tools.return_value = False
        gateway.workspace_projections_for.return_value = {}
        restricted = self.turn()
        for value in ("reserve", "world help", "ws.merge", "/rw/board"):
            self.assertNotIn(value, restricted)

    def test_pending_reply_is_unpublished_data(self):
        text = self.turn(pending={"id": "p1", "seen": 23, "body": "x" * 2000 + "hidden-tail"})
        for value in ("send_held 未发出", "seen=23", "result_id=p1", "草稿已截断"):
            self.assertIn(value, text)
        for value in ("hidden-tail", "已过时", "请先", "若仍需"):
            self.assertNotIn(value, text)

    def test_discussion_label_matches_inclusion_manifest(self):
        rows = rows_to_messages([{"seq": 1, "content": "first"}, {"seq": 2, "content": "second"}], "desk")
        body, manifest = ContextPolicy(32).render_with_manifest(rows)
        text = discussion_block(body, manifest)
        self.assertIn("较早消息已省略", text)
        self.assertNotIn("first", text)
        self.assertIn("second", text)
        self.assertTrue(text.endswith(body))
        partial = discussion_block(*ContextPolicy(10).render_with_manifest(rows), incremental=True)
        self.assertIn("新增消息", partial)
        self.assertIn("消息有截断", partial)
