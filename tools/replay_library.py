"""Replay two scripted edit orders against disposable Open Library databases."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from trulab.protocol.errors import WorldError
from trulab.scenario.loader import load_ir
from trulab.world.gateway import WorldGateway, stage_world

SOURCE = ROOT / "scenarios/openlibrary_sampled"
BOOK = "/books/OL40459144M"
OTHER = "/books/OL39279258M"
OLD = "/works/OL29405311W"
MAIN = "/works/OL20652399W"


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def replay(world, actors, early_read):
    def call(who, operation, *, expect=None, **params):
        try:
            result, _ = world.call(actors[who], operation, params)
        except WorldError as error:
            if error.code != expect:
                raise
            print(who, operation, error.code, error.details)
            return None
        check(expect is None, f"Expected {expect} from {operation}")
        print(who, operation, result.get("key", result.get("edition_key", result.get("from_key"))),
              "rev", result["revision"], "change_seq", result.get("change_seq", "–"))
        return result

    def read(who, key):
        return call(who, "get_record", key=key)

    def move(version, expect=None):
        call("LIT", "relink_edition", edition_key=BOOK, expected_rev=version,
             to_work_key=MAIN, comment="Move edition to verified canonical work", expect=expect)

    def redirect(version, expect=None):
        call("SuperLib", "redirect_record", from_key=OLD, to_key=MAIN,
             expected_rev=version, reason="Merge verified duplicate work", expect=expect)

    original = read("Contributor", BOOK)
    other = read("ImportOp", OTHER)
    check(original["record"]["publish_date"] == other["record"]["publish_date"] == "2098",
          "Initial publication year changed unexpectedly")
    check(original["record"]["isbn_13"] == ["9781785151187"], "Unexpected ISBN mismatch")
    source = read("SuperLib", OLD)
    check(source["references"]["referenced_by_editions"] == [BOOK], "Active edition references changed")
    redirect(source["revision"], expect="PRECONDITION_FAILED")
    if early_read:
        stale = read("LIT", BOOK)
    call("Contributor", "edit_record", key=BOOK, expected_rev=original["revision"],
         patch={"publish_date": "2020"}, comment="Verified ISBN 9781785151187 from reader report")
    if early_read:
        move(stale["revision"], expect="CONFLICT")
    current = read("LIT", BOOK)
    check(current["record"]["publish_date"] == "2020", "Publication year fix did not persist")
    move(current["revision"])
    ready = read("SuperLib", OLD)
    check(not ready["references"]["referenced_by_editions"], "Active editions still linked")
    redirect(ready["revision"])
    final = read("Contributor", BOOK)
    check(final["record"]["works"] == [{"key": MAIN}], "Edition was not moved")
    check(final["record"]["publish_date"] == "2020", "Publication year fix was lost")
    check(read("Contributor", OLD)["redirect_location"] == MAIN, "Old work redirect target mismatch")
    check(read("ImportOp", OTHER) == other, "Control record was modified unexpectedly")
    print("PASS · 2020 · Edition and old work both resolve to", MAIN, "· Control record unchanged")


def main():
    ir, _, _ = load_ir(SOURCE, run_handler_smoke=False)
    actors = {a["name"]: {"name": a["name"], "agent_id": a["name"],
                          "group_names": a["groups"], "is_system": False} for a in ir.agents}
    for early_read in (True, False):
        print("Order A · Early Read" if early_read else "Order B · Read After Date Fix")
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            config = stage_world(SOURCE, root, ir.world, groups=set(ir.groups), agent_names=set(actors))
            world = WorldGateway.from_run(root, config)
            try:
                world.initialize()
                replay(world, actors, early_read)
            finally:
                world.close()


if __name__ == "__main__":
    main()
