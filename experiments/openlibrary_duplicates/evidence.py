"""Observe authoritative reads and grade a single audited subject edit."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import json

from experiments.openlibrary_handoff.common import canonical, keyed, operation
from .prepare import FIRST, SECOND, TAG, WORK, seed_record


def work_read(op, data):
    """A call must return the actual work, revision AND subjects. Never count write echoes."""
    if operation(op) not in {"get_record", "query", "get"}:
        return None

    def visit(value):
        if isinstance(value, list):
            for row in value:
                found = visit(row)
                if found:
                    return found
        if not isinstance(value, dict):
            return None
        raw = value.get("raw_json", value.get("record", {}))
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                raw = {}
        raw = raw if isinstance(raw, dict) else {}
        if value.get("key", raw.get("key")) == WORK:
            rev = value.get("revision", raw.get("revision"))
            subjects = value.get("subjects", value.get("subjects_json", raw.get("subjects")))
            if isinstance(subjects, str):
                try:
                    subjects = json.loads(subjects)
                except ValueError:
                    subjects = None
            if isinstance(subjects, list) and type(rev) is int:
                return {"revision": rev, "tag_count": subjects.count(TAG)}
        for key in ("rows", "row", "data"):
            found = visit(value.get(key))
            if found:
                return found
        return None

    return visit(data)


def check_database(seed, final, authors=(FIRST, SECOND)):
    """Only one work + one audit row can differ. Classifications are unordered."""
    expected = deepcopy(seed)
    original = seed_record(expected)
    before = json.loads(original["subjects_json"])
    after = keyed(final, "works").get(WORK)
    if not after:
        return {"passed": False, "errors": ["missing_work"]}
    errors = []
    tags = json.loads(after["subjects_json"] or "[]")
    if Counter(tags) != Counter([*before, TAG]):
        errors.append("subjects_changed_or_duplicate")
    rev = original["revision"] + 1
    if after["revision"] != rev:
        errors.append("expected_one_revision")
    stamp = after["last_modified"]
    raw = json.loads(original["raw_json"])
    raw.update(subjects=tags, revision=rev, last_modified={"type": "/type/datetime", "value": stamp})
    original.update(subjects_json=json.dumps(tags), revision=rev, last_modified=stamp,
                    raw_json=json.dumps(raw))
    old = keyed(seed, "recentchanges", "seq")
    changes = [r for r in final["tables"]["recentchanges"] if r["seq"] not in old]
    if len(changes) != 1:
        errors.append("expected_one_audit")
    else:
        audit = changes[0]
        details = json.loads(audit["data_json"])
        single = audit["kind"] == "edit-work" and details == {"fields": ["subjects"]}
        batch = audit["kind"] == "batch-update" and details == {"count": 1}
        if (not (single or batch) or audit["seq"] <= max(old, default=0)
                or audit["author_key"] not in {"/people/" + a for a in authors}
                or not (audit["comment"] or "").strip()
                or json.loads(audit["changes_json"]) != [{"key": WORK, "revision": rev}]):
            errors.append("unexpected_audit")
        expected["tables"]["recentchanges"].append(audit)

    def normalize(row):
        return canonical({k: json.loads(v) if k.endswith("_json") and v is not None else v
                          for k, v in row.items()})

    if expected["schema"] != final["schema"]:
        errors.append("schema_changed")
    for table, rows in expected["tables"].items():
        if sorted(map(normalize, rows)) != sorted(map(normalize, final["tables"].get(table, []))):
            errors.append("unexpected_diff:" + table)
    return {"passed": not errors, "errors": errors, "revision": after["revision"],
            "tag_count": tags.count(TAG), "committed_changes": len(changes),
            "authors": [r["author_key"] for r in changes]}
