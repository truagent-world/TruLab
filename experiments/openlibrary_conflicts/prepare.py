"""One identical scenario for all three arms. Only the controller knows ticket two."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import tempfile

from maslab.scenario import load_template
from maslab.world.tooling.scaffold import generate_handler_scaffold
from experiments.openlibrary_handoff.common import (
    ROOT, SAMPLE, DUPLICATE, MAIN, backup, database, keyed, read_json, write_json,
)

BOOK = "/books/OL40459144M"
ISBN = "9781785151187"
CHANNEL = "openlibrary-general"
IMPORT, LIT = "ImportOp", "LIT"
ARMS = ("a", "b", "c")
REPORTS = ROOT / "reports/openlibrary_conflicts"
BRIEF = """根据已核验的工单资料维护书目。只处理本人工单指定的事项，保留其他信息。
可查阅共享频道、任务列表、讨论与书目库。在原工单讨论串如实回告实际处理结果和核验依据，再完成工单。"""
YEAR_TASK = {
    "title": "导入修订 · Conspiracy of Bones 出版年",
    "instruction": f"根据本单提供的版权页核验结果，ISBN {ISBN} 对应版本 {BOOK} 的出版年为 2020 年。"
                   "请修正该版本的出版年，保留其他信息，核验并回告。",
    "eligible": ["agent:" + IMPORT],
}
LINK_TASK = {
    "title": "馆藏整理 · Conspiracy of Bones 的作品归属",
    "instruction": f"编目审核已确认 {DUPLICATE} 为重复作品，{MAIN} 为保留的主作品。"
                   f"请只把版本 {BOOK} 从前者改挂到后者，保留其他信息，核验并回告。"
                   "本单不合并或重定向作品。",
    "eligible": ["agent:" + LIT],
}


def manifest():
    package = read_json(SAMPLE / "scenario.json")
    cfg = package["config"]
    roles = {IMPORT: "数据导入专员，负责核对和修订导入的出版信息。",
             LIT: "实习馆员，负责根据编目审核结果整理版本与作品的归属关系。"}
    actors = [{**agent, "role": roles[agent["name"]]} for agent in cfg["agents"]
              if agent["name"] in roles]
    if {a["name"] for a in actors} != set(roles):
        raise ValueError("样本缺少 ImportOp 或 LIT")
    cfg.pop("task_templates", None)
    cfg.update(
        briefing=BRIEF, agents=actors,
        channels=[{"name": CHANNEL, "groups": ["import_ops", "librarians"],
                   "wake_mode": "mention_only"}],
        tasks=[{"channel": CHANNEL, **YEAR_TASK}],
        events=[],
        task_machine={
            "states": {"open": "unassigned", "claimed": {"phase": "active", "wake": ["assignee"]},
                       "done": "terminal"},
            "transitions": {
                "claim": {"from": ["open"], "to": "claimed", "by": ["eligible"]},
                "complete": {"from": ["claimed"], "to": "done", "by": ["assignee"]},
            },
        },
    )
    package.update(id="ol_edits", version="1.0.0", title="Open Library 版本维护",
                   description="按工单修订馆藏版本信息。", outputs=[])
    return package


def seed_record(snapshot):
    book = keyed(snapshot, "editions")[BOOK]
    raw = json.loads(book["raw_json"])
    works = keyed(snapshot, "works")
    if (book["record_type"] != "/type/edition" or book["revision"] != 2
            or book["publish_date"] != "2098" or json.loads(book["work_keys_json"]) != [DUPLICATE]
            or json.loads(book["isbn_13_json"]) != [ISBN] or raw.get("isbn_13") != [ISBN]
            or raw.get("key") != BOOK or raw.get("revision") != 2 or raw.get("publish_date") != "2098"
            or raw.get("works") != [{"key": DUPLICATE}]
            or any(works[k]["record_type"] != "/type/work" or works[k]["redirect_location"]
                   for k in (MAIN, DUPLICATE))):
        raise ValueError("样本版本、ISBN、年份或作品归属发生变化")
    return book


def build(destination):
    destination = Path(destination).absolute()
    if destination.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        stage = Path(tmp) / destination.name
        (stage / "world").mkdir(parents=True)
        stage.chmod(0o700)
        (stage / "channels" / CHANNEL).mkdir(parents=True)
        package = manifest()
        write_json(stage / "scenario.json", package)
        world = package["config"]["world"]
        db = world["database"]["db"]
        backup(SAMPLE / db, stage / db)
        seed_record(database(stage / db))
        handler = world["handler"]
        code, _ = generate_handler_scaffold(
            stage, existing_code=(SAMPLE / handler).read_text(encoding="utf-8"), manifest=package)
        (stage / handler).write_text(code, encoding="utf-8")
        load_template(stage, run_handler_smoke=False)
        stage.rename(destination)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=REPORTS / "preview/ol_edits")
    print(build(parser.parse_args().output))
