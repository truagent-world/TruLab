"""Replay two scripted edit orders against disposable Open Library databases."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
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
             to_work_key=MAIN, comment="移至已核对的主作品页", expect=expect)

    def redirect(version, expect=None):
        call("SuperLib", "redirect_record", from_key=OLD, to_key=MAIN,
             expected_rev=version, reason="合并已核对的重复作品页", expect=expect)

    original = read("Contributor", BOOK)
    other = read("ImportOp", OTHER)
    check(original["record"]["publish_date"] == other["record"]["publish_date"] == "2098",
          "初始出版年已变更")
    check(original["record"]["isbn_13"] == ["9781785151187"], "请重新核对 ISBN")
    source = read("SuperLib", OLD)
    check(source["references"]["referenced_by_editions"] == [BOOK], "活跃引用已变更")
    redirect(source["revision"], expect="PRECONDITION_FAILED")
    if early_read:
        stale = read("LIT", BOOK)
    call("Contributor", "edit_record", key=BOOK, expected_rev=original["revision"],
         patch={"publish_date": "2020"}, comment="按场景内来信核验 ISBN 9781785151187")
    if early_read:
        move(stale["revision"], expect="CONFLICT")
    current = read("LIT", BOOK)
    check(current["record"]["publish_date"] == "2020", "更正未生效")
    move(current["revision"])
    ready = read("SuperLib", OLD)
    check(not ready["references"]["referenced_by_editions"], "仍有活跃版本")
    redirect(ready["revision"])
    final = read("Contributor", BOOK)
    check(final["record"]["works"] == [{"key": MAIN}], "版本未迁移")
    check(final["record"]["publish_date"] == "2020", "年份更正丢失")
    check(read("Contributor", OLD)["redirect_location"] == MAIN, "旧链接去向错误")
    check(read("ImportOp", OTHER) == other, "误改另一条记录")
    print("验收通过 · 2020 · 版本与旧链接均指向", MAIN, "· 对照记录保持原样")


def main():
    ir, _, _ = load_ir(SOURCE, run_handler_smoke=False)
    actors = {a["name"]: {"name": a["name"], "agent_id": a["name"],
                          "group_names": a["groups"], "is_system": False} for a in ir.agents}
    for early_read in (True, False):
        print("A · 提前读版本" if early_read else "B · 更正后再读版本")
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
