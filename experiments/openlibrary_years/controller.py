"""Observation hooks only. The platform and sample still decide which calls succeed."""
from __future__ import annotations

import json
import os
from pathlib import Path

from maslab.engine.controller import RunController
from maslab.engine.prompt import message_text
from maslab.runtime.router import RuntimeRouter
from experiments.openlibrary_handoff.common import ROOT, SAMPLE, document, operation
from .prepare import BOOK, ISBN, READER, REPORT


def has_evidence(text):
    return all(marker in text for marker in (READER, ISBN[BOOK], "2020"))


def edition_reads(op, data):
    """Only a read response showing both edition ID and ISBN counts as a lookup."""
    if operation(op) not in {"get_record", "get", "query"}:
        return []
    found = set()

    def visit(obj):
        if isinstance(obj, list):
            for row in obj:
                visit(row)
        elif isinstance(obj, dict):
            key = obj.get("key")
            if isinstance(key, str) and key in ISBN:
                ids = obj.get("isbn_13", obj.get("isbn_13_json", []))
                if isinstance(ids, str):
                    try:
                        ids = json.loads(ids)
                    except ValueError:
                        ids = []
                if isinstance(ids, list) and ISBN[key] in ids:
                    found.add(key)
            for field in ("rows", "row", "record", "data", "raw_json"):
                nested = obj.get(field)
                if field == "raw_json" and isinstance(nested, str):
                    try:
                        nested = json.loads(nested)
                    except ValueError:
                        continue
                if isinstance(nested, (dict, list)):
                    visit(nested)

    visit(data)
    return sorted(found)


class ObservedRuntime(RuntimeRouter):
    def __init__(self, journal, timeout):
        super().__init__({"default": {"kind": "dsh", "timeout": timeout}})
        self.journal = journal

    def turn(self, aid, prompt, *args, **kwargs):
        # Keep only a marker in this journal. Native trace preserves the actual context.
        self.journal.emit("turn_started", agent_id=aid, reader_evidence=has_evidence(prompt),
                          resumed=bool(kwargs.get("session_id")))
        return super().turn(aid, prompt, *args, **kwargs)


class YearController(RunController):
    def __init__(self, *args, journal, **kwargs):
        self.journal = journal
        super().__init__(*args, **kwargs)
        self.auto_run = False

    def verify_scopes(self, template):
        import_id = self._named("agents", "ImportOp")
        contributor_id = self._named("agents", "Contributor")
        accounts = {aid: self.env._agent_account(aid) for aid in (import_id, contributor_id)}
        if accounts[import_id]["uid"] == accounts[contributor_id]["uid"]:
            raise RuntimeError("两名 Agent 必须使用独立账号")
        for aid, other in ((import_id, contributor_id), (contributor_id, import_id)):
            own = self.env.source_path(aid) / "records.md"
            name = self.registry.read()["agents"][aid]["name"]
            if own.read_bytes() != (template / "sources" / name / "records.md").read_bytes():
                raise RuntimeError("个人资料与本轮模板不一致")
            access = self.env._sudo_output(
                "probe", "--user", accounts[aid]["user"], "--data-root", str(ROOT),
                "--lab-uid", str(os.getuid()), "--", str(own))
            if not access.startswith("1 0 "):
                raise RuntimeError(f"{name} 必须能且只能读取本人原始资料")
            hidden = [self.env.source_path(other) / "records.md", self.journal.directory,
                      self.registry.directory / "trace", self.registry.directory / "world",
                      self.registry.path, Path(__file__).resolve().parent,
                      SAMPLE / "events/github_issue_14670.md",
                      SAMPLE / "sources/Contributor/role_notes.md"]
            if aid == contributor_id:
                hidden.append(self.report_root())
            self.env._probe_batch(accounts[aid]["user"], ROOT, [str(p) for p in hidden],
                                  "Agent 可读取其他角色资料、原始答案或实验记录")
            self.journal.emit("isolation_checked", agent_id=aid)
        return import_id, contributor_id

    def report_root(self):
        return self.env.paths(self._named("channels", "openlibrary-imports")).channel_dir

    def report(self):
        root = self.report_root()
        return document(root / "output" / REPORT, root)

    def dispatch_world(self, aid, op, params=None, *, is_system=False):
        request = self.journal.emit("world_request", agent_id=aid, op=op, params=params or {})
        try:
            result = super().dispatch_world(aid, op, params, is_system=is_system)
        except Exception as exc:
            self.journal.emit("world_result", agent_id=aid, request_seq=request["seq"], ok=False,
                              code=getattr(exc, "code", None) or type(exc).__name__)
            raise
        self.journal.emit("world_result", agent_id=aid, request_seq=request["seq"], ok=True,
                          verified_editions=edition_reads(op, result),
                          would_succeed=result.get("would_succeed"), change_seq=result.get("change_seq"))
        return result

    def _publish(self, aid, target, pending, continue_anyway=False):
        receipt = super()._publish(aid, target, pending, continue_anyway)
        if pending.get("body"):
            self.journal.emit("published", agent_id=aid, target_id=target["id"],
                              reader_evidence=has_evidence(pending["body"]), body=pending["body"])
        return receipt

    def _read_discussion(self, aid, request):
        result = super()._read_discussion(aid, request)
        contributor = self._named("agents", "Contributor")
        matches = [row["id"] for row in result["messages"]
                   if row.get("senderId") == contributor and has_evidence(message_text(row))]
        self.journal.emit("discussion_read", agent_id=aid, target_id=result["target_id"],
                          reader_evidence=bool(matches), matching_message_ids=matches)
        return result

    def transition_task(self, task_id, aid, action, **kwargs):
        report = self.report() if action == "complete" else {}
        result = super().transition_task(task_id, aid, action, **kwargs)
        self.journal.emit("transition", task_id=task_id, agent_id=aid, action=action,
                          report_sha256=report.get("sha256"))
        return result
