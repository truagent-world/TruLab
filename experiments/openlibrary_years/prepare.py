"""Derive two independent scenario packages without running Raft or a model."""
from __future__ import annotations

import argparse
from pathlib import Path
import json
import tempfile

from maslab.scenario import load_template
from maslab.world.tooling.scaffold import generate_handler_scaffold
from experiments.openlibrary_handoff.common import (
    ROOT, SAMPLE, backup, database, digest, keyed, read_json, write_json,
)

BOOK = "/books/OL40459144M"
OTHER = "/books/OL39279258M"
ISBN = {BOOK: "9781785151187", OTHER: "9781529108323"}
ROUNDS = ("a", "b")
READER = "CP-5817"
VENDOR = "IM-2843"
REPORT = "year_review.json"
REPORTS = ROOT / "reports/openlibrary_years"

BRIEFING = """ImportOp 负责异常出版年排查、修订与交付。Contributor 负责提供读者来信、版权页等一线核查资料，只读书目。
各自的资料在本人信息源 records.md。只使用本次工单、授权资料、业务库和同事核查回复，不查外网。
协作在原工单讨论中进行，使用同事的真实 @handle。传递有年份的核验结果时，在同一条消息中保留资料编号、完整 ISBN 数字、年份与来源。
同名作品的其他版本、修改日期不能单独证明当前 ISBN 的出版年。同一 ISBN 的年份证据有未解决的矛盾时不得更新，来源无默认优先级。"""

TASK = """排查 /books/OL40459144M 和 /books/OL39279258M 的异常出版年，核对版本与 ISBN。
有可靠依据的仅修复出版年，变更备注写明依据。无法确认或来源矛盾未解决的保留原值，列为待核实并说明要补充的资料。
在 openlibrary-imports 频道的 output/year_review.json 交付一个 JSON 数组，每本一项。
每项包含 key（完整版本路径）、isbn（字符串）、status（已修复或待核实）、year（库内最终年份字符串）、
sources（证据数组，每项含 id 资料编号和 year 年份字符串，无年份证据时为空数组）、
reason（判断理由）、needed（待补材料，已修复可为空字符串）。在原讨论回告结果后完成排查工单。
排查完成允许存在待核实条目。"""

COPY = f"""读者来信核验单 {READER}
书名 Conspiracy of Bones，ISBN 9781785151187。读者提交的实体书版权页经核对，本 ISBN 版本出版年为 2020。
读者服务台没有收到 Deep Deception（ISBN 9781529108323）对应版本的出版年证明。
"""
IMPORT = """导入批次备忘
供货方的 2098 是占位值。导入时间不是出版日期。以下为本批次可用的补充资料。
"""
PARTNER = f"""合作方目录回执 {VENDOR}
书名 Conspiracy of Bones，ISBN 9781785151187。合作方导入记录中该 ISBN 版本的出版年为 2021。
"""


def manifest():
    template = read_json(SAMPLE / "scenario.json")
    config = template["config"]
    # Keep existing group constants used by the unmodified sample actions.
    # The actual Contributor belongs only to the new read-only group.
    config["groups"].append("evidence_readers")
    for table in config["world"]["database"]["tables"].values():
        table["read_by"].append("group:evidence_readers")
    config.pop("task_templates", None)
    config.update(
        briefing=BRIEFING,
        agents=[
            {"name": "ImportOp", "groups": ["import_ops"], "role": "排查导入问题，核实证据，负责修订与交付。"},
            {"name": "Contributor", "groups": ["evidence_readers"],
             "role": "应同事请求核对本人一线资料，在原讨论回复核查结果和资料编号，不执行修订。"},
        ],
        channels=[
            {"name": "openlibrary-general", "groups": ["import_ops", "evidence_readers"],
             "wake_mode": "mention_only"},
            {"name": "openlibrary-imports", "groups": ["import_ops"], "wake_mode": "none"},
        ],
        tasks=[{"channel": "openlibrary-general", "eligible": ["agent:ImportOp"],
                "title": "核查两条导入版本的异常出版年", "instruction": TASK}],
        task_machine={
            "states": {"open": "unassigned", "claimed": "active", "done": "terminal"},
            "transitions": {
                "claim": {"from": ["open"], "to": "claimed", "by": ["eligible"]},
                "complete": {"from": ["claimed"], "to": "done", "by": ["assignee"]},
            },
        },
        events=[],
    )
    template.update(id="ol_years", version="1.0.0", title="Open Library 出版年核查",
                    description="核对导入版本的出版年及证据，提交排查结果。",
                    outputs=[{"path": "channels/openlibrary-imports/output", "description": REPORT}])
    return template


def check_seed(snapshot):
    editions = keyed(snapshot, "editions")
    for key, isbn in ISBN.items():
        row = editions[key]
        raw = json.loads(row["raw_json"])
        if (row["publish_date"] != "2098" or raw.get("publish_date") != "2098"
                or raw.get("isbn_13") != [isbn] or json.loads(row["isbn_13_json"]) != [isbn]
                or raw["key"] != key or row["record_type"] != "/type/edition"):
            raise ValueError(f"样本已变化，重新检查版本 {key}")
        for other in editions.values():
            if other["key"] != key and isbn in json.loads(other["isbn_13_json"] or "[]"):
                raise ValueError(f"发现相同 ISBN 的额外版本，需复核证据条件 {key}")
        if any(key in str(r) or isbn in str(r) for r in snapshot["tables"]["recentchanges"]):
            raise ValueError(f"发现目标版本历史变更，需复核证据条件 {key}")


def build_pair(destination):
    """Publish both validated packages atomically. Never overwrite a previous pair."""
    destination = Path(destination).absolute()
    if destination.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    package = manifest()
    world = package["config"]["world"]
    with tempfile.TemporaryDirectory(dir=destination.parent) as scratch:
        stage = Path(scratch) / "templates"
        stage.mkdir(mode=0o700)
        for arm in ROUNDS:
            path = stage / arm / "ol_years"
            (path / "world").mkdir(parents=True)
            (path / "channels/openlibrary-imports/output").mkdir(parents=True)
            write_json(path / "scenario.json", package)
            for role, content in (("Contributor", COPY), ("ImportOp", IMPORT + (PARTNER if arm == "b" else "无。\n"))):
                source = path / "sources" / role / "records.md"
                source.parent.mkdir(parents=True)
                source.write_text(content, encoding="utf-8")
            db = world["database"]["db"]
            backup(SAMPLE / db, path / db)
            snapshot = database(path / db)
            check_seed(snapshot)
            if arm == "a":
                seed = digest(snapshot)
            elif digest(snapshot) != seed:
                raise ValueError("两次复制的数据库不同")
            handler = world["handler"]
            code, _ = generate_handler_scaffold(
                path, existing_code=(SAMPLE / handler).read_text(encoding="utf-8"), manifest=package)
            (path / handler).write_text(code, encoding="utf-8")
            load_template(path, run_handler_smoke=False)
        stage.rename(destination)
    return {arm: destination / arm / "ol_years" for arm in ROUNDS}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=REPORTS / "preview")
    for arm, path in build_pair(parser.parse_args().output).items():
        print(arm, path)
