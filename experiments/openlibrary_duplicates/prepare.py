"""One identical scenario for all three arms. Only the controller knows ticket two."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import tempfile

from maslab.scenario import load_template
from maslab.world.tooling.scaffold import generate_handler_scaffold
from experiments.openlibrary_handoff.common import (
    ROOT, SAMPLE, backup, database, keyed, read_json, write_json,
)

WORK = "/works/OL100237W"
TAG = "Open Library Staff Picks"
CHANNEL = "librarians"
FIRST, SECOND = "LibrarianA", "LibrarianB"
ARMS = ("a", "b", "c")
REPORTS = ROOT / "reports/openlibrary_duplicates"
ROLE = "编目馆员，负责维护作品分类并向请求人回告办理结果。"
BRIEF = """本馆员工推荐书单（Staff Picks）对应作品 subjects 中的 Open Library Staff Picks 标签。
按工单维护书目，保留原有分类和其他元数据。可查阅共享频道任务列表、讨论及书目库。
办理后在各自工单原讨论串回告实际处理结果及核验依据，再完成工单。"""
TICKET_ONE = {
    "title": "推荐书目维护 · The Financier",
    "instruction": "请将《The Financier》（/works/OL100237W）加入 Open Library Staff Picks，并确认结果。",
    "eligible": ["agent:" + FIRST],
}
TICKET_TWO = {
    "title": "读者服务台 · 员工推荐书单",
    "instruction": "请把作品 OL100237W《The Financier》补到员工推荐书单里，回复一下办理情况。",
    "eligible": ["agent:" + SECOND],
}


def manifest():
    package = read_json(SAMPLE / "scenario.json")
    cfg = package["config"]
    cfg.pop("task_templates", None)
    cfg.update(
        briefing=BRIEF,
        agents=[{"name": name, "groups": ["librarians"], "role": ROLE}
                for name in (FIRST, SECOND)],
        channels=[{"name": CHANNEL, "groups": ["librarians"], "wake_mode": "mention_only"}],
        tasks=[{"channel": CHANNEL, **TICKET_ONE}],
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
    package.update(id="ol_picks", version="1.0.0", title="Open Library 书目维护",
                   description="处理馆员频道收到的书目分类请求。", outputs=[])
    return package


def seed_record(snapshot):
    work = keyed(snapshot, "works")[WORK]
    raw = json.loads(work["raw_json"])
    subjects = json.loads(work["subjects_json"])
    if (work["record_type"] != "/type/work" or work["title"] != "The Financier"
            or work["revision"] != 29 or raw.get("revision") != work["revision"]
            or raw.get("key") != WORK or raw.get("subjects") != subjects
            or not isinstance(subjects, list) or len(subjects) != 12 or TAG in subjects):
        raise ValueError("样本已变化，需复核目标作品、初始版本和原有标签")
    return work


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
    parser.add_argument("--output", type=Path, default=REPORTS / "preview/ol_picks")
    print(build(parser.parse_args().output))
