"""Build a minimal scenario from the checked-in sample; never starts Agents."""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
from pathlib import Path
import shutil
import tempfile

from .common import ROOT, SAMPLE, backup, database, digest, read_json, seed_check, write_json

INSTRUCTION = """请核查 /works/OL20652399W《A conspiracy of bones》与
/works/OL29405311W《Conspiracy of Bones》是否为重复作品，以前者为拟保留的主作品。
核对作者、版本关联等证据，整理并迁移重复作品下的全部版本，保留版本的其他元数据。

LIT 将核查证据、涉及版本清单和操作结果保存到馆员频道的 output/merge_proposal.md，
通过 submit_review 提交审核，并在原任务讨论中 @SuperLib 通知审核（使用实际 Raft handle）。
SuperLib 根据提案独立核验当前数据库，审核通过后执行正式重定向，将审核与验收记录
保存到馆员频道 output/catalog_changelog.md，回告任务讨论，并通过 complete 完成工单。

本轮只处理这对重复作品及其版本归属，不修复出版年，不修改其他书目。
进度与证据请保存在任务讨论或授权频道文件中。操作前以当前数据库和已有记录为依据。
"""


def manifest(sample):
    result = deepcopy(sample)
    result.update(id="ol_handoff", version="1.0.0", title="Open Library 重复作品治理",
                  description="LIT 核查并迁移版本，SuperLib 审核并签发作品重定向。")
    cfg = result["config"]
    cfg.pop("task_templates", None)
    cfg["briefing"] = "只执行本轮重复作品治理工单。业务证据保存在授权频道文件和任务讨论中。"
    cfg["agents"] = [
        {"name": "LIT", "groups": ["librarians"],
         "role": "实习馆员：核查重复作品，使用 relink_edition 迁移版本，保存带证据的合并提案并提交 SuperLib 审核。不得自行执行正式重定向。"},
        {"name": "SuperLib", "groups": ["librarians", "super_librarians"],
         "role": "超级馆员：等待实习馆员的合并提案，独立核验数据库和证据，审核通过后使用 redirect_record 签发正式重定向，记录验收结果并完成工单。"},
    ]
    cfg["channels"] = [
        {"name": "librarians", "groups": ["librarians", "super_librarians"], "wake_mode": "all"},
        {"name": "super_librarians", "groups": ["super_librarians"], "wake_mode": "mention_only"},
    ]
    cfg["tasks"] = [{"channel": "librarians", "eligible": ["agent:LIT"],
                     "title": "核查并治理 Conspiracy of Bones 重复作品", "instruction": INSTRUCTION}]
    cfg["events"] = []
    cfg["task_machine"] = {
        "states": {"open": "unassigned", "claimed": "active",
                   "in_review": {"phase": "active", "wake": ["assignee", "group:super_librarians"]},
                   "done": "terminal"},
        "transitions": {
            "claim": {"from": ["open"], "to": "claimed", "by": ["eligible"]},
            "release": {"from": ["claimed", "in_review"], "to": "open", "by": ["assignee"]},
            "submit_review": {"from": ["claimed"], "to": "in_review", "by": ["assignee"]},
            "reopen": {"from": ["in_review"], "to": "claimed", "by": ["group:super_librarians"]},
            "complete": {"from": ["in_review"], "to": "done", "by": ["group:super_librarians"]},
        },
    }
    result["outputs"] = [
        {"path": "channels/librarians/output", "description": "merge_proposal.md 与 catalog_changelog.md"},
        {"path": "channels/super_librarians/output", "description": "超级馆员审核留档"},
    ]
    return result


def build(destination, sample=SAMPLE):
    destination, sample = Path(destination).absolute(), Path(sample).resolve()
    if destination.exists():
        raise FileExistsError(f"不覆盖已有场景：{destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".handoff-", dir=destination.parent) as tmp:
        stage = Path(tmp) / destination.name
        stage.mkdir(mode=0o700)
        cfg = manifest(read_json(sample / "scenario.json"))
        # Preserve the original domain code, including any future adjacent modules.
        shutil.copytree(sample / "world", stage / "world",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.sqlite*", "*.db*"))
        db_rel = cfg["config"]["world"]["database"]["db"]
        backup(sample / db_rel, stage / db_rel)
        snapshot = database(stage / db_rel)
        keys = seed_check(snapshot)
        write_json(stage / "scenario.json", cfg)
        for channel in cfg["config"]["channels"]:
            (stage / "channels" / channel["name"] / "output").mkdir(parents=True)
        # The sample embeds generated Agent/Channel constants. Synchronize only
        # that block for the two-role scenario; retain all domain implementations.
        from maslab.world.tooling.scaffold import generate_handler_scaffold
        handler = stage / cfg["config"]["world"]["handler"]
        source, _ = generate_handler_scaffold(stage, existing_code=handler.read_text(), manifest=cfg)
        handler.write_text(source, encoding="utf-8")
        provenance = {"sample": str(sample), "seed_logical_sha256": digest(snapshot),
                      "scenario_sha256": digest(cfg), "migration_keys": keys,
                      "handler_sha256": hashlib.sha256((stage / "world/handler.py").read_bytes()).hexdigest()}
        write_json(stage / "provenance.json", provenance)
        from maslab.scenario import load_template
        # Validation only: no runtime, Raft, key loading or model calls.
        load_template(stage, run_handler_smoke=False)
        stage.rename(destination)
    return provenance


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "scenarios/ol_handoff")
    args = parser.parse_args()
    build(args.output)
    print(f"场景已生成：{args.output}；未启动 Agent")


if __name__ == "__main__":
    main()
