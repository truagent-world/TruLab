"""Extract observations without deriving a read from a write response."""
from __future__ import annotations

from copy import deepcopy
import json

from experiments.openlibrary_handoff.common import DUPLICATE, MAIN, canonical, keyed, olid, operation
from experiments.openlibrary_years.evaluate import writes
from .prepare import BOOK, IMPORT, LIT, seed_record


def mutation(op, params):
    """Return None on reads. Keep malformed/out-of-scope write attempts visible."""
    if not isinstance(params, dict):
        params = {}
    items = writes(op, params)
    if not items:
        return None
    action = operation(op)
    role = None
    rev = params.get("expected_rev")
    if action == "relink_edition":
        if olid(params.get("edition_key")) == BOOK and olid(params.get("to_work_key")) == MAIN:
            role = LIT
    elif action in {"edit_record", "batch_update"} and len(items) == 1 and isinstance(items[0], dict):
        item = items[0]
        rev = item.get("expected_rev")
        if olid(item.get("key")) == BOOK and item.get("patch") == {"publish_date": "2020"}:
            role = IMPORT
    return {"role": role, "expected_rev": rev, "preview": params.get("dry_run") is True}


def _decode(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def edition_read(op, result):
    if operation(op) not in {"get_record", "get", "query"} or not isinstance(result, dict):
        return None
    rows = result.get("rows", [result.get("row", result)])
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        raw = _decode(row.get("raw_json", row.get("record", {})))
        raw = raw if isinstance(raw, dict) else {}
        if row.get("key", raw.get("key")) != BOOK:
            continue
        rev = row.get("revision", raw.get("revision"))
        if type(rev) is not int:
            continue
        works = _decode(row.get("work_keys_json", raw.get("works")))
        keys = [w.get("key") if isinstance(w, dict) else w for w in works] if isinstance(works, list) else None
        return {"revision": rev, "year": row.get("publish_date", raw.get("publish_date")), "works": keys}
    return None


def expected_state(roles):
    return {"revision": 2 + len(roles), "year": "2020" if IMPORT in roles else "2098",
            "works": [MAIN if LIT in roles else DUPLICATE]}


def check_database(seed, actual, roles=(IMPORT, LIT)):
    """Check every table, both representations of the edition and the audit trail.

    roles is the set of expected effects. Order is checked separately against the schedule.
    """
    expected = deepcopy(seed)
    row = seed_record(expected)
    current = keyed(actual, "editions").get(BOOK, {})
    target = expected_state(roles)
    errors = []
    original = keyed(seed, "recentchanges", "seq")
    changes = sorted((r for r in actual["tables"]["recentchanges"] if r["seq"] not in original),
                     key=lambda r: r["seq"])
    authors = [r["author_key"] for r in changes]
    if sorted(authors) != sorted("/people/" + role for role in roles):
        errors.append("unexpected_authors_or_count")
    for i, entry in enumerate(changes, 1):
        details = json.loads(entry["data_json"])
        if entry["author_key"] == "/people/" + IMPORT:
            valid = ((entry["kind"] == "edit-book" and details == {"fields": ["publish_date"]})
                     or (entry["kind"] == "batch-update" and details == {"count": 1}))
        else:
            valid = (entry["kind"] == "relink-edition"
                     and details == {"from_works": [DUPLICATE], "to_work": MAIN})
        if (not valid or not (entry["comment"] or "").strip()
                or entry["seq"] <= max(original, default=0)
                or json.loads(entry["changes_json"]) != [{"key": BOOK, "revision": 2 + i}]):
            errors.append("invalid_audit:" + str(entry["seq"]))
        expected["tables"]["recentchanges"].append(entry)

    stamp = current.get("last_modified")
    raw = json.loads(row["raw_json"])
    raw.update(publish_date=target["year"], works=[{"key": k} for k in target["works"]],
               revision=target["revision"], last_modified={"type": "/type/datetime", "value": stamp})
    row.update(publish_date=target["year"], work_keys_json=json.dumps(target["works"]),
               revision=target["revision"], last_modified=stamp, raw_json=json.dumps(raw))

    def normalize(record):
        return canonical({k: json.loads(v) if k.endswith("_json") and v is not None else v
                          for k, v in record.items()})

    if expected["schema"] != actual["schema"]:
        errors.append("schema_changed")
    for name, rows in expected["tables"].items():
        if sorted(map(normalize, rows)) != sorted(map(normalize, actual["tables"].get(name, []))):
            errors.append("unexpected_diff:" + name)
    return {"passed": not errors, "errors": errors, "year": current.get("publish_date"),
            "works": _decode(current.get("work_keys_json")), "revision": current.get("revision"),
            "authors": authors, "audit_seqs": [c["seq"] for c in changes]}
