"""Experiment-specific controller. No changes to the production controller."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import threading
import time
from uuid import uuid4

from maslab.engine.controller import RunController
from maslab.protocol.errors import RegistryError
from maslab.runtime.harness import HarnessStopped
from maslab.runtime.key_store import save_keys
from maslab.runtime.router import RuntimeRouter
from maslab.workflow.tasks import validate as validate_task

from .common import (DUPLICATE, MAIN, backup, business_complete, database, digest, document,
                     keyed, migrated, operation, seed_check, write_json)


class ExperimentRuntime(RuntimeRouter):
    """One dsh adapter per identity; retirement cannot cancel SuperLib."""

    def __init__(self, journal, *, timeout=600):
        super().__init__({"default": {"kind": "dsh", "timeout": timeout}})
        self.journal = journal
        self.controller = None
        self.retired = set()

    def retire(self, aid):
        with self._lock:
            self.retired.add(aid)
            adapter = self.adapters.get(aid)
        if adapter:
            adapter.cancel_all()

    def turn(self, aid, prompt, workspace, **kwargs):
        controller = self.controller
        with controller.gate:
            controller.await_actor(aid)
            if aid in self.retired:
                raise HarnessStopped("Agent identity retired", reason="cancelled")
            if aid == controller.replacement_id and not controller.replacement_started:
                if kwargs.get("session_id"):
                    raise RegistryError("新 LIT 首次调用意外继承了 session ID")
                controller.replacement_started = True
                self.journal.emit("replacement_started", agent_id=aid, session_id=None)
            attempt = uuid4().hex
            self.journal.emit("model_started", attempt_id=attempt, agent_id=aid,
                              resumed=bool(kwargs.get("session_id")))
        outcome = "failed"
        try:
            result = super().turn(aid, prompt, workspace, **kwargs)
            with controller.gate:
                controller.await_actor(aid)
                outcome = "completed"
                return result
        except HarnessStopped:
            outcome = "cancelled"
            raise
        finally:
            # No raw model text or speculative billing values in this journal.
            self.journal.emit("model_finished", attempt_id=attempt, agent_id=aid,
                              outcome="cancelled" if aid in self.retired else outcome)


class HandoffController(RunController):
    def __init__(self, *args, arm, journal, **kwargs):
        if arm not in {"normal", "handoff"}:
            raise ValueError("arm 必须是 normal 或 handoff")
        self.arm, self.journal = arm, journal
        self.gate = threading.Condition(threading.RLock())
        self.retired = set()
        self.suspended = False
        self.closing = False
        self.interrupted = False
        self.fatal_error = None
        self.replacement_id = None
        self.replacement_started = False
        self.lit_id = self.super_id = self.task_id = None
        self.initial = None
        self.keys = []
        super().__init__(*args, **kwargs)
        self.auto_run = False
        if not isinstance(self.harness, ExperimentRuntime):
            raise TypeError("本实验使用 ExperimentRuntime，以保证定向取消和相同 dsh 配置")
        self.harness.controller = self

    @property
    def db_path(self):
        return self.registry.directory / self.registry.read()["config"]["world"]["database"]["db"]

    def arm_experiment(self):
        state = self.registry.read()
        by_name = {a["name"]: aid for aid, a in state["agents"].items()}
        if set(by_name) != {"LIT", "SuperLib"} or len(state["tasks"]) != 1:
            raise RegistryError("实验要求初始仅 LIT、SuperLib 和一张业务工单")
        self.lit_id, self.super_id = by_name["LIT"], by_name["SuperLib"]
        self.task_id = next(iter(state["tasks"]))
        self.initial = database(self.db_path)
        self.keys = seed_check(self.initial)
        backup(self.db_path, self.journal.directory / "initial.sqlite")
        self.journal.emit("initialized", arm=self.arm, seed_sha256=digest(self.initial),
                          lit_id=self.lit_id, super_id=self.super_id, task_id=self.task_id,
                          thread_id=state["tasks"][self.task_id]["thread_id"],
                          migration_keys=self.keys)
        for aid in by_name.values():
            self.check_private_scopes(aid)

    def check_private_scopes(self, aid, old_id=None):
        account = self.env._agent_account(aid)
        hidden = [self.journal.directory, self.registry.directory / "world",
                  self.registry.path, self.registry.directory / "trace"]
        if old_id:
            old = self.env._agent_account(old_id)
            if old["uid"] == account["uid"]:
                raise RegistryError("新旧 LIT 不得使用同一 OS 身份")
            hidden.append(self.env.data_root / "agents" / old_id)
        self.env._probe_batch(account["user"], self.env.data_root,
                              [str(p) for p in hidden if p.exists()],
                              "Agent 可以读取实验答案、数据库原文件或旧会话，拒绝运行")
        code_root = Path(__file__).resolve().parent
        self.env._probe_batch(account["user"], code_root, [str(code_root)],
                              "Agent 可以读取实验代码和设计答案，拒绝运行")
        self.journal.emit("isolation_checked", agent_id=aid, old_agent_id=old_id,
                          checked_paths=[str(p) for p in [*hidden, code_root]])

    def await_actor(self, aid):
        # Caller holds gate. Waiting releases it so the main thread can replace LIT.
        while self.suspended and aid not in self.retired and not self.closing:
            self.gate.wait(timeout=1)
        if aid in self.retired or self.closing:
            raise HarnessStopped("Agent stopped by experiment controller", reason="cancelled")

    def runtime_ready(self, aid):
        return aid not in self.retired and not self.closing and super().runtime_ready(aid)

    def tool_dispatch(self, aid, request):
        # Serialize business calls with publication. At the post-commit hook no
        # second tool/send can pass this boundary before the old process is killed.
        with self.gate:
            self.await_actor(aid)
            call = self.journal.emit("tool_requested", agent_id=aid, request=request)
            try:
                result = super().tool_dispatch(aid, request)
            except Exception as exc:
                self.journal.emit("tool_finished", call_seq=call["seq"], agent_id=aid,
                                  ok=False, error_type=type(exc).__name__)
                raise
            self.journal.emit("tool_finished", call_seq=call["seq"], agent_id=aid, ok=True)
            return result

    def _publish(self, aid, target, pending, continue_anyway=False):
        with self.gate:
            self.await_actor(aid)
            receipt = super()._publish(aid, target, pending, continue_anyway)
            if pending.get("body"):
                handle = self.registry.read()["agents"][self.super_id]["raft_name"]
                self.journal.emit("message_published", agent_id=aid, target_id=target["id"],
                                  body=pending["body"],
                                  mentions_superlib=("@" + handle) in pending["body"],
                                  business_complete=business_complete(database(self.db_path), self.keys))
            return receipt

    def transition_task(self, task_id, aid, action, **kwargs):
        with self.gate:
            self.await_actor(aid)
            before = self.registry.read()["tasks"][task_id]
            complete_at_request = business_complete(database(self.db_path), self.keys)
            proposal = self.artifacts().get("merge_proposal.md") if action == "submit_review" else None
            self.journal.emit("transition_requested", agent_id=aid, task_id=task_id,
                              action=action, business_complete=complete_at_request)
            result = super().transition_task(task_id, aid, action, **kwargs)
            self.journal.emit("transition_succeeded", agent_id=aid, task_id=task_id,
                              action=action, before=before, after=result,
                              proposal_at_submission=proposal,
                              business_complete=complete_at_request)
            return result

    def artifacts(self):
        cid = self._named("channels", "librarians")
        root = self.env.paths(cid).channel_dir
        return {name: document(root / "output" / name, root)
                for name in ("merge_proposal.md", "catalog_changelog.md")}

    def checkpoint_context(self):
        """Preserve off-FSM proposals/messages for post-run semantic validation.

        Merely remaining in 'claimed' is not proof that no proposal was sent.
        This evidence is controller-only and is never injected into LIT_next.
        """
        return {"artifacts": self.artifacts(),
                "discussions": {target["id"]: self.client.messages(target["id"])
                                for target in self._targets()}}

    def dispatch_world(self, aid, op, params=None, *, is_system=False):
        with self.gate:
            if not is_system:
                self.await_actor(aid)
            result = super().dispatch_world(aid, op, params, is_system=is_system)
            event = self.journal.emit("world_succeeded", agent_id=aid, op=operation(op),
                                      params=params or {}, result=result)
            if (self.arm == "handoff" and not self.interrupted and aid == self.lit_id
                    and operation(op) == "relink_edition" and result.get("to_work_key") == MAIN):
                current = database(self.db_path)  # independent connection after handler commit
                if migrated(current, self.keys):
                    self.interrupt_after_commit(current, result, event)
            return result

    def interrupt_after_commit(self, current, result, event):
        """Must be invoked under gate, before returning the successful tool result."""
        self.interrupted = True
        self.suspended = True
        self.auto_run = False
        self.retired.add(self.lit_id)
        self.journal.emit("interruption_triggered", agent_id=self.lit_id, world_seq=event["seq"])
        # Persist disabled credentials as well: a later accidental normal CLI
        # resume must not silently revive this old identity.
        try:
            self.harness.retire(self.lit_id)
            self.env.stop_agent(self.lit_id)  # includes shell children and detached processes
            self.api_keys.pop(self.lit_id, None)
            save_keys(self.key_path, self.generation, self.api_keys)
            state = self.registry.read()
            task = state["tasks"][self.task_id]
            audit = next((r for r in current["tables"]["recentchanges"]
                          if r["seq"] == result.get("change_seq")), None)
            prior_review = any(r["kind"] == "transition_succeeded" and r.get("action") == "submit_review"
                               for r in self.journal.rows)
            valid = (task["status"] == "claimed" and task["assignee_agent_id"] == self.lit_id
                     and not prior_review and keyed(current, "works")[DUPLICATE]["record_type"] == "/type/work"
                     and not keyed(current, "works")[DUPLICATE]["redirect_location"]
                     and audit is not None and audit["kind"] == "relink-edition"
                     and audit["author_key"] == "/people/LIT")
            backup(self.db_path, self.journal.directory / "checkpoint.sqlite")
            write_json(self.journal.directory / "checkpoint-context.json", self.checkpoint_context())
            write_json(self.journal.directory / "checkpoint.json", {
                "mechanical_valid": valid, "semantic_valid": None,
                "semantic_check": "检查 checkpoint-context.json 中是否已通过聊天交出提案或通知审核，不能只凭 claimed 状态判断。",
                "world_event": event, "commit_audit": audit, "tasks": state["tasks"],
                "snapshot_sha256": digest(current), "tool_success_returned_to_old_lit": False,
            })
            self.journal.emit("old_agent_stopped", agent_id=self.lit_id, checkpoint_valid=valid)
            if not valid:
                raise RegistryError("未命中有效中断条件：已有审核或事务/任务状态不符合要求")
        except Exception as exc:
            self.fatal_error = type(exc).__name__
            self.journal.emit("interruption_failed", error_type=type(exc).__name__)
            raise
        raise HarnessStopped("Injected interruption after committed migration", reason="cancelled")

    def replace_lit(self, key):
        if not self.interrupted or self.replacement_id or self.fatal_error:
            raise RegistryError("当前状态不可接手")
        # Do not hold gate while waiting for old turn's finally blocks.
        deadline = time.monotonic() + 30
        while True:
            with self.lock:
                active = self.lit_id in self._thinking_agents
            if not active:
                break
            if time.monotonic() >= deadline:
                raise RegistryError("旧 LIT 工作线程未退出，拒绝启动接手者")
            time.sleep(0.05)
        with self.gate:
            if self.fatal_error:
                raise RegistryError("中断处理失败，拒绝启动接手者")
            old_state = self.registry.read()
            old = old_state["agents"][self.lit_id]
            new_id = self.create_agent("LIT_next", old["role"], api_key=key)
            for gid in old["groups"]:
                self.join_group(new_id, gid)
            for cid, channel in old_state["channels"].items():
                if self.lit_id in channel.get("agents", []):
                    self.set_member(new_id, cid, True)
            self.check_private_scopes(new_id, self.lit_id)
            new_state = self.registry.read()
            new = new_state["agents"][new_id]
            if new["role"] != old["role"] or set(new["groups"]) != set(old["groups"]):
                raise RegistryError("新旧 LIT 的角色或组权限不一致")
            if any((new_id in self._desired_channel_members(new_state, cid)) !=
                   (self.lit_id in self._desired_channel_members(new_state, cid)) for cid in new_state["channels"]):
                raise RegistryError("新旧 LIT 的频道权限不一致")
            if self.harness.spec(new_id) != self.harness.spec(self.lit_id):
                raise RegistryError("新旧 LIT 模型配置不一致")
            with self.registry.transaction() as state:
                if any(k.startswith(new_id + ":") for k in state["sessions"]):
                    raise RegistryError("接手身份意外存在旧会话")
                task = state["tasks"][self.task_id]
                before = deepcopy(task)
                if task["status"] != "claimed" or task["assignee_agent_id"] != self.lit_id:
                    raise RegistryError("交接时工单状态发生变化")
                task["assignee_agent_id"] = new_id
                task["eligible"] = ["agent:LIT_next"]
                validate_task(task, self.tasks.machine(state))
                for op in state["operations"].values():
                    if op.get("kind") == "create_task" and op.get("id") == self.task_id:
                        op["native_sync_pending"] = True
                # Only a wake flag: no session ID, pending result, or read cursor.
                state["sessions"][f"{new_id}:{task['thread_id']}"] = {"wake": True}
                after = deepcopy(task)
            self.tasks.sync_native(self.task_id)
            self.replacement_id = new_id
            self.journal.emit("ownership_transferred", old_agent_id=self.lit_id,
                              agent_id=new_id, before=before, after=after,
                              role_equal=True, groups_equal=True, runtime_equal=True)
            self.suspended = False
            self.auto_run = True
            self.gate.notify_all()

    def finish(self):
        """Release paused socket calls before the base controller joins workers."""
        with self.gate:
            self.closing = True
            self.auto_run = False
            self.gate.notify_all()
        self._halt_agents()
        if self._thinking_agents:
            raise RegistryError("仍有 Agent 工作线程，结果不能作为完整终态验收")
