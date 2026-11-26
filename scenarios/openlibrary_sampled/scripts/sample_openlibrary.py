#!/usr/bin/env python3
"""Co-sampler for real Open Library issues, recentchanges, pre-event catalog subgraphs,
normal background records, and explicit sampling-vs-raw distribution diff reports.

Outputs:
  1. Declarative scenario package at scenarios/<scenario_id>/ (passes `maslab scenario validate`)
  2. Sampling provenance & distribution-shift report at scenarios/<scenario_id>/reports/<scenario_id>_sampling_report.{json,md}
     (stored under scenarios/<scenario_id>/reports/ for experimenters; never copied into Agent Run workspaces).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import time
import urllib.parse

UA = "ContextServerCoSampler/1.0 (https://github.com/internetarchive/openlibrary; research benchmark)"
OLID_RE = re.compile(r"\bOL\d+[AWM]\b")
IMAGE_MD_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)|<img\b", re.IGNORECASE)

AUTHOR_KEEP = (
    "key", "type", "name", "personal_name", "birth_date", "death_date",
    "alternate_names", "bio", "remote_ids", "revision", "last_modified",
)
WORK_KEEP = (
    "key", "type", "title", "subtitle", "authors", "subjects",
    "description", "location", "first_publish_date", "revision", "last_modified",
)
EDITION_KEEP = (
    "key", "type", "title", "subtitle", "works", "authors", "isbn_10",
    "isbn_13", "publishers", "publish_date", "languages", "number_of_pages",
    "revision", "last_modified",
)


def parse_iso(ts: str) -> float:
    text = ts.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def olid_to_key(olid: str) -> str:
    if olid.startswith("/"):
        return olid
    if olid.endswith("A"):
        return f"/authors/{olid}"
    if olid.endswith("W"):
        return f"/works/{olid}"
    if olid.endswith("M"):
        return f"/books/{olid}"
    return olid


def curl_json(url: str, *, retries: int = 6, timeout: int = 25):
    last_err = ""
    for attempt in range(retries):
        proc = subprocess.run(
            [
                "curl", "-fsSL", "--http1.1", "--tlsv1.2", "--max-time", str(timeout),
                "-H", f"User-Agent: {UA}",
                "-H", "Accept: application/json",
                url,
            ],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            time.sleep(0.3)
            return json.loads(proc.stdout)
        last_err = proc.stderr.strip()
        time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(f"GET {url} failed after {retries} attempts: {last_err}")


def safe_fetch_json(url: str, *, retries: int = 6, timeout: int = 25):
    try:
        return curl_json(url, retries=retries, timeout=timeout)
    except Exception as exc:
        print(f"[warn] {exc}")
        return None


def compact_record(rec: dict, keep_keys: tuple[str, ...]) -> tuple[dict, dict]:
    """Return compacted record and truncation counters for provenance reporting."""
    out = {}
    trunc = {"subjects_truncated": False, "description_truncated": False}
    for k in keep_keys:
        if k in rec and rec[k] is not None:
            val = rec[k]
            if k == "subjects" and isinstance(val, list) and len(val) > 15:
                val = val[:15]
                trunc["subjects_truncated"] = True
            elif k == "description":
                if isinstance(val, dict) and isinstance(val.get("value"), str) and len(val["value"]) > 500:
                    val = {"type": val.get("type", "/type/text"), "value": val["value"][:500]}
                    trunc["description_truncated"] = True
                elif isinstance(val, str) and len(val) > 500:
                    val = val[:500]
                    trunc["description_truncated"] = True
            out[k] = val
    return out, trunc


def sanitize_recentchange(row: dict) -> tuple[dict, bool]:
    """Strip IP address and retain structured Open Library changeset fields."""
    stripped_ip = "ip" in row and row.get("ip") is not None
    cleaned = {k: v for k, v in row.items() if k != "ip"}
    return cleaned, stripped_ip


def route_issue_channel(issue: dict) -> str:
    labels = {lb.get("name", "").lower() for lb in (issue.get("labels") or []) if isinstance(lb, dict)}
    text = ((issue.get("title") or "") + " " + (issue.get("body") or "")).lower()
    if any("importing" in lb for lb in labels) or "import" in text or "bot" in text:
        return "openlibrary-imports"
    if any("librarian" in lb for lb in labels) or "merge" in text:
        return "librarians"
    if any("type: bug" in lb for lb in labels) or "schema" in text or "unable to open" in text or "traceback" in text:
        return "openlibrary-dev"
    return "openlibrary-general"


def filter_self_contained_issues(raw_issues: list[dict], *, max_body_chars: int = 3000) -> tuple[list[dict], dict]:
    """Filter real GitHub issues for offline self-containedness and track exact drop stats."""
    stats = {
        "raw_total": len(raw_issues),
        "dropped_pr": 0,
        "dropped_no_olid": 0,
        "dropped_image_dependent": 0,
        "dropped_duplicate_number": 0,
        "retained": 0,
    }
    seen = set()
    kept = []
    for it in raw_issues:
        num = it.get("number")
        if num in seen:
            stats["dropped_duplicate_number"] += 1
            continue
        seen.add(num)
        if "pull_request" in it:
            stats["dropped_pr"] += 1
            continue
        title = (it.get("title") or "").strip()
        body = (it.get("body") or "").strip()
        full = f"{title}\n{body}"
        olids = sorted(set(OLID_RE.findall(full)))
        if not olids:
            stats["dropped_no_olid"] += 1
            continue
        if IMAGE_MD_RE.search(body):
            stats["dropped_image_dependent"] += 1
            continue
        kept.append({
            "number": num,
            "state": it.get("state", "open"),
            "created_at": it.get("created_at"),
            "updated_at": it.get("updated_at"),
            "html_url": it.get("html_url", ""),
            "labels": [lb.get("name") for lb in (it.get("labels") or []) if isinstance(lb, dict) and lb.get("name")],
            "title": title,
            "body": body[:max_body_chars],
            "body_truncated": len(body) > max_body_chars,
            "olids": olids,
            "channel": route_issue_channel(it),
        })
    stats["retained"] = len(kept)
    return kept, stats


def select_clustered_issues(candidates: list[dict], *, limit: int = 3) -> list[dict]:
    """Select issues preferring open state, cross-channel coverage, and richer OLID clusters."""
    if len(candidates) <= limit:
        return sorted(candidates, key=lambda x: x["created_at"])

    # Score by: open issue (+10), multi-OLID (+min(len, 5)), multi-label (+2)
    def score(item):
        return (
            (10 if item["state"] == "open" else 0)
            + min(len(item["olids"]), 5) * 2
            + len(item["labels"])
        )

    ranked = sorted(candidates, key=score, reverse=True)
    selected = []
    used_channels = set()
    # First pass: maximize distinct channels for real cross-team coverage
    for item in ranked:
        if len(selected) >= limit:
            break
        if item["channel"] not in used_channels:
            selected.append(item)
            used_channels.add(item["channel"])
    for item in ranked:
        if len(selected) >= limit:
            break
        if item not in selected:
            selected.append(item)
    return sorted(selected, key=lambda x: x["created_at"])


def compress_timeline(
    events: list[dict],
    *,
    start_seconds: float = 30.0,
    end_seconds: float = 180.0,
    mode: str = "log_blend",
) -> tuple[list[dict], dict]:
    """Order-preserving temporal compression from real ISO timestamps into experimental seconds.

    Modes:
      - linear: exact linear scaling of raw [t_min, t_max] -> [start_seconds, end_seconds]
      - log_blend: maps log1p(gap) proportionally to avoid multi-day gaps crushing minute-scale events
    """
    if not events:
        return [], {"mode": mode, "event_count": 0}
    ordered = sorted(events, key=lambda e: (parse_iso(e["raw_timestamp"]), e["id"]))
    raw_ts = [parse_iso(e["raw_timestamp"]) for e in ordered]
    raw_min, raw_max = raw_ts[0], raw_ts[-1]
    raw_span = max(0.0, raw_max - raw_min)
    target_span = max(0.0, end_seconds - start_seconds)

    if len(ordered) == 1:
        mapped = [round(start_seconds, 1)]
    elif raw_span == 0.0:
        step = target_span / (len(ordered) - 1) if len(ordered) > 1 else 0.0
        mapped = [round(start_seconds + i * step, 1) for i in range(len(ordered))]
    elif mode == "linear":
        mapped = [round(start_seconds + ((t - raw_min) / raw_span) * target_span, 1) for t in raw_ts]
    else:
        # Order-preserving log1p inter-arrival scaling (preserves relative burstiness without collapse)
        raw_gaps = [max(0.0, raw_ts[i] - raw_ts[i - 1]) for i in range(1, len(raw_ts))]
        weights = [math.log1p(g) + 0.5 for g in raw_gaps]
        total_w = sum(weights) or 1.0
        mapped = [round(start_seconds, 1)]
        acc = 0.0
        for w in weights:
            acc += w
            mapped.append(round(start_seconds + (acc / total_w) * target_span, 1))

    result = []
    for item, at_sec in zip(ordered, mapped):
        copy = dict(item)
        copy["at_seconds"] = at_sec
        result.append(copy)

    raw_gaps_out = [round(raw_ts[i] - raw_ts[i - 1], 2) for i in range(1, len(raw_ts))]
    comp_gaps_out = [round(mapped[i] - mapped[i - 1], 2) for i in range(1, len(mapped))]
    metrics = {
        "mode": mode,
        "event_count": len(ordered),
        "raw_t_min": ordered[0]["raw_timestamp"],
        "raw_t_max": ordered[-1]["raw_timestamp"],
        "raw_span_seconds": round(raw_span, 2),
        "compressed_span_seconds": round(mapped[-1] - mapped[0], 2) if len(mapped) > 1 else 0.0,
        "compression_ratio": round(raw_span / target_span, 2) if target_span > 0 and raw_span > 0 else 1.0,
        "raw_gaps_seconds": raw_gaps_out,
        "compressed_gaps_seconds": comp_gaps_out,
        "schedule_mapping": [
            {
                "id": item["id"],
                "source_kind": item["source_kind"],
                "raw_timestamp": item["raw_timestamp"],
                "at_seconds": item["at_seconds"],
                "channel": item["channel"],
            }
            for item in result
        ],
    }
    return result, metrics


def compute_distribution_diff(
    *,
    authors: dict[str, dict],
    works: dict[str, dict],
    editions: dict[str, dict],
    problem_keys: set[str],
    normal_keys: set[str],
    pre_event_rewinds: list[dict],
    issue_filter_stats: dict,
    timeline_metrics: dict,
    rc_normal_count: int,
    rc_anomalous_count: int,
    stripped_ip_count: int,
    truncation_counts: dict,
    expansion_caps: dict,
) -> dict:
    """Quantify every explicit difference between the sampled scenario and the raw Open Library stream."""
    all_keys = set(authors) | set(works) | set(editions)
    # Count dangling references caused by 1-hop subgraph truncation
    dangling_authors = set()
    dangling_works = set()
    dangling_redirects = set()
    for w in works.values():
        for item in w.get("authors") or []:
            if isinstance(item, dict) and isinstance(item.get("author"), dict):
                ak = item["author"].get("key")
                if ak and ak not in authors:
                    dangling_authors.add(ak)
        if isinstance(w.get("type"), dict) and w["type"].get("key") == "/type/redirect":
            loc = w.get("location")
            if loc and loc not in works:
                dangling_redirects.add(loc)
    for e in editions.values():
        for item in e.get("works") or []:
            if isinstance(item, dict):
                wk = item.get("key")
                if wk and wk not in works:
                    dangling_works.add(wk)
        for item in e.get("authors") or []:
            if isinstance(item, dict):
                ak = item.get("key")
                if ak and ak not in authors:
                    dangling_authors.add(ak)

    def split_counts(keys_set):
        prob = len(keys_set & problem_keys)
        norm = len(keys_set & normal_keys)
        both = len(keys_set & problem_keys & normal_keys)
        total = len(keys_set)
        return {
            "total": total,
            "problem_coupled": prob,
            "normal_background": norm - both,
            "problem_ratio": round(prob / total, 4) if total else 0.0,
        }

    total_rc = rc_normal_count + rc_anomalous_count
    return {
        "signal_to_noise_enrichment": {
            "authors": split_counts(set(authors)),
            "works": split_counts(set(works)),
            "editions": split_counts(set(editions)),
            "all_entities": split_counts(all_keys),
            "recentchanges": {
                "total": total_rc,
                "normal_background": rc_normal_count,
                "governance_or_anomalous": rc_anomalous_count,
                "anomalous_ratio": round(rc_anomalous_count / total_rc, 4) if total_rc else 0.0,
                "production_baseline_note": (
                    "In raw Open Library production recentchanges, routine edits and normal bot imports "
                    "typically exceed 95%; this sample enriches governance/problem events so they occur "
                    "within a short experimental window while retaining normal background edits to test precision."
                ),
            },
        },
        "temporal_compression": timeline_metrics,
        "subgraph_truncation_and_clustering": {
            "expansion_caps": expansion_caps,
            "dangling_references_outside_subgraph": {
                "authors": len(dangling_authors),
                "works": len(dangling_works),
                "redirects": len(dangling_redirects),
                "sample_dangling_authors": sorted(dangling_authors)[:10],
                "sample_dangling_works": sorted(dangling_works)[:10],
            },
            "clustering_note": (
                "Entities are sampled via 1-hop expansion around real Issues/Changesets plus a normal "
                "background pool, which raises local entity density compared to uniform random sampling "
                "from the ~40M-record full catalog."
            ),
        },
        "historical_revision_fidelity": {
            "pre_event_rewinds_count": len(pre_event_rewinds),
            "pre_event_rewinds": pre_event_rewinds,
            "note": (
                "Historical merge-authors entities are rewound to revision v-1 so T=0 reproduces the "
                "unmerged pre-event state; open GitHub issues use live current state where the issue remains active."
            ),
        },
        "issue_filtering_bias": issue_filter_stats,
        "channel_projection_and_sanitization": {
            "stripped_ip_fields": stripped_ip_count,
            "truncations": truncation_counts,
            "missing_private_channels": [
                "Private Slack (#open-librarians-g, #openlibrary-imports-g) is not publicly accessible; "
                "public GitHub Issues and RecentChanges are projected onto Context-server channels by label/kind."
            ],
        },
    }


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else "")
    path.write_text(content, encoding="utf-8")


def build_sqlite(path: Path, authors: list[dict], works: list[dict], editions: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE authors (
                key TEXT PRIMARY KEY,
                name TEXT,
                birth_date TEXT,
                death_date TEXT,
                alternate_names_json TEXT,
                revision INTEGER,
                last_modified TEXT,
                raw_json TEXT NOT NULL
            );
            CREATE TABLE works (
                key TEXT PRIMARY KEY,
                record_type TEXT,
                title TEXT,
                author_keys_json TEXT,
                subjects_json TEXT,
                redirect_location TEXT,
                revision INTEGER,
                last_modified TEXT,
                raw_json TEXT NOT NULL
            );
            CREATE TABLE editions (
                key TEXT PRIMARY KEY,
                title TEXT,
                work_keys_json TEXT,
                isbn_10_json TEXT,
                isbn_13_json TEXT,
                publishers_json TEXT,
                publish_date TEXT,
                revision INTEGER,
                last_modified TEXT,
                raw_json TEXT NOT NULL
            );
            CREATE TABLE redirects (
                from_key TEXT PRIMARY KEY,
                to_key TEXT NOT NULL,
                reason TEXT
            );
            """
        )
        for a in authors:
            lm = a.get("last_modified")
            lm_val = lm.get("value") if isinstance(lm, dict) else lm
            conn.execute(
                "INSERT OR REPLACE INTO authors VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    a["key"], a.get("name"), a.get("birth_date"), a.get("death_date"),
                    json.dumps(a.get("alternate_names") or [], ensure_ascii=False),
                    a.get("revision"), lm_val, json.dumps(a, ensure_ascii=False),
                ),
            )
        for w in works:
            lm = w.get("last_modified")
            lm_val = lm.get("value") if isinstance(lm, dict) else lm
            rtype = w.get("type", {}).get("key") if isinstance(w.get("type"), dict) else w.get("type")
            akeys = [
                item.get("author", {}).get("key")
                for item in (w.get("authors") or [])
                if isinstance(item, dict) and isinstance(item.get("author"), dict)
            ]
            loc = w.get("location")
            conn.execute(
                "INSERT OR REPLACE INTO works VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    w["key"], rtype, w.get("title"),
                    json.dumps(akeys, ensure_ascii=False),
                    json.dumps(w.get("subjects") or [], ensure_ascii=False),
                    loc, w.get("revision"), lm_val, json.dumps(w, ensure_ascii=False),
                ),
            )
            if rtype == "/type/redirect" and loc:
                conn.execute(
                    "INSERT OR REPLACE INTO redirects VALUES (?, ?, ?)",
                    (w["key"], loc, "existing Open Library redirect"),
                )
        for e in editions:
            lm = e.get("last_modified")
            lm_val = lm.get("value") if isinstance(lm, dict) else lm
            wkeys = [item.get("key") for item in (e.get("works") or []) if isinstance(item, dict)]
            conn.execute(
                "INSERT OR REPLACE INTO editions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    e["key"], e.get("title"),
                    json.dumps(wkeys, ensure_ascii=False),
                    json.dumps(e.get("isbn_10") or [], ensure_ascii=False),
                    json.dumps(e.get("isbn_13") or [], ensure_ascii=False),
                    json.dumps(e.get("publishers") or [], ensure_ascii=False),
                    e.get("publish_date"), e.get("revision"), lm_val,
                    json.dumps(e, ensure_ascii=False),
                ),
            )
        conn.commit()
    finally:
        conn.close()


def render_sampling_report_md(scenario_id: str, fetched_at: str, diff: dict, ground_truth: dict) -> str:
    snr = diff["signal_to_noise_enrichment"]
    tc = diff["temporal_compression"]
    sub = diff["subgraph_truncation_and_clustering"]
    hist = diff["historical_revision_fidelity"]
    flt = diff["issue_filtering_bias"]
    san = diff["channel_projection_and_sanitization"]

    lines = [
        f"# 采样溯源与分布差异分析报告：`{scenario_id}`",
        "",
        f"- **采样时间（UTC）**：`{fetched_at}`",
        "- **说明**：本报告刻意保存在场景目录之外（`docs/sampling_reports/`），不暴露给实验中的 Agent，用于明确记录**采样场景与原始 Open Library 真实数据流之间的可量化差异**及事后对照参考。",
        "",
        "## 1. 信号与正常背景比例（信噪比富集分析）",
        "",
        "| 维度 | 总量 | 问题关联样本 | 正常背景样本 | 问题占比 |",
        "| :--- | ---: | ---: | ---: | ---: |",
        f"| Authors | {snr['authors']['total']} | {snr['authors']['problem_coupled']} | {snr['authors']['normal_background']} | {snr['authors']['problem_ratio']*100:.1f}% |",
        f"| Works | {snr['works']['total']} | {snr['works']['problem_coupled']} | {snr['works']['normal_background']} | {snr['works']['problem_ratio']*100:.1f}% |",
        f"| Editions | {snr['editions']['total']} | {snr['editions']['problem_coupled']} | {snr['editions']['normal_background']} | {snr['editions']['problem_ratio']*100:.1f}% |",
        f"| **全部书目实体** | **{snr['all_entities']['total']}** | **{snr['all_entities']['problem_coupled']}** | **{snr['all_entities']['normal_background']}** | **{snr['all_entities']['problem_ratio']*100:.1f}%** |",
        f"| RecentChanges 流 | {snr['recentchanges']['total']} | {snr['recentchanges']['governance_or_anomalous']} | {snr['recentchanges']['normal_background']} | {snr['recentchanges']['anomalous_ratio']*100:.1f}% |",
        "",
        f"> **与原始全站流的差异**：{snr['recentchanges']['production_baseline_note']}",
        "",
        "## 2. 时间压缩与到达节拍差异",
        "",
        f"- **压缩模式**：`{tc.get('mode')}`",
        f"- **原始时间跨度**：`{tc.get('raw_t_min')}` → `{tc.get('raw_t_max')}`（共 `{tc.get('raw_span_seconds')}s`）",
        f"- **实验压缩跨度**：`{tc.get('compressed_span_seconds')}s`（压缩倍率约 `{tc.get('compression_ratio')}x`）",
        f"- **原始相邻间隔（秒）**：`{tc.get('raw_gaps_seconds')}`",
        f"- **压缩后相邻间隔（秒）**：`{tc.get('compressed_gaps_seconds')}`",
        "",
        "| 事件 ID | 真实来源 | 原始时间戳 | 映射实验时刻 | 路由频道 |",
        "| :--- | :--- | :--- | ---: | :--- |",
    ]
    for row in tc.get("schedule_mapping", []):
        lines.append(
            f"| `{row['id']}` | `{row['source_kind']}` | `{row['raw_timestamp']}` | `T+{row['at_seconds']}s` | `{row['channel']}` |"
        )

    lines.extend([
        "",
        "## 3. 图谱截断与局部聚类偏差",
        "",
        f"- **展开上限**：`{json.dumps(sub['expansion_caps'], ensure_ascii=False)}`",
        f"- **被截断在子图外的悬空引用数量**：Authors `{sub['dangling_references_outside_subgraph']['authors']}` · Works `{sub['dangling_references_outside_subgraph']['works']}` · Redirects `{sub['dangling_references_outside_subgraph']['redirects']}`",
        f"- **偏差说明**：{sub['clustering_note']}",
        "",
        "## 4. 历史版本回滚保真度（Pre-Event vs Live）",
        "",
        f"- **历史回滚实体数（`?v=rev-1`）**：`{hist['pre_event_rewinds_count']}`",
    ])
    for rw in hist["pre_event_rewinds"]:
        lines.append(f"  - `{rw['key']}`：从历史合并后版本回滚至 `v={rw['rewound_to_rev']}`（来源 changeset `{rw['changeset_id']}`）")

    lines.extend([
        "",
        "## 5. 工单筛选偏差与渠道投影清洗",
        "",
        f"- **GitHub Issues 过滤统计**：扫描 `{flt['raw_total']}` 条 → 过滤 PR `{flt['dropped_pr']}` · 无 OLID `{flt['dropped_no_olid']}` · 依赖外部图片 `{flt['dropped_image_dependent']}` · 去重 `{flt['dropped_duplicate_number']}` → 保留候选 `{flt['retained']}` 条。",
        f"- **隐私与长度清洗**：剥离 `ip` 字段 `{san['stripped_ip_fields']}` 条；`subjects` 截断 `{san['truncations']['subjects_truncated']}` 条；`description` 截断 `{san['truncations']['description_truncated']}` 条。",
        f"- **渠道缺失说明**：{san['missing_private_channels'][0]}",
        "",
        "## 6. 事后对照参考（Ground Truth · 不向 Agent 暴露）",
        "",
        "### 采样的真实 GitHub Issues",
    ])
    for it in ground_truth.get("issues", []):
        lines.append(f"- `#{it['number']}` (`{it['state']}`, labels={it['labels']}): {it['title']} — {it['html_url']} (OLIDs: `{it['olids']}`)")
    lines.append("")
    lines.append("### 采样的真实历史 Merge / Bot Changesets")
    for mc in ground_truth.get("merges", []):
        lines.append(f"- `{mc['id']}` (`{mc['kind']}` @ `{mc['timestamp']}`): master=`{mc.get('master')}`, duplicates=`{mc.get('duplicates')}`, comment=`{mc.get('comment')}`")
    lines.append("")
    return "\n".join(lines)


def build_scenario_package(
    *,
    scenario_id: str,
    dest_root: Path,
    report_dir: Path,
    fetched_at: str,
    authors: dict[str, dict],
    works: dict[str, dict],
    editions: dict[str, dict],
    initial_rc: list[dict],
    wave_rc: list[dict],
    initial_tasks: list[dict],
    scheduled_events_raw: list[dict],
    event_payload_files: dict[str, str],
    diff: dict,
    ground_truth: dict,
) -> tuple[Path, Path]:
    dest = dest_root / scenario_id
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)

    author_list = sorted(authors.values(), key=lambda r: r["key"])
    work_list = sorted(works.values(), key=lambda r: r["key"])
    edition_list = sorted(editions.values(), key=lambda r: r["key"])

    write_jsonl(dest / "public/catalog/authors.jsonl", author_list)
    write_jsonl(dest / "public/catalog/works.jsonl", work_list)
    write_jsonl(dest / "public/catalog/editions.jsonl", edition_list)
    build_sqlite(dest / "public/catalog/openlibrary.sqlite", author_list, work_list, edition_list)
    write_jsonl(dest / "public/recentchanges.jsonl", initial_rc)

    (dest / "public/cataloging-guidelines.md").write_text(
        """# Open Library 社区编目与协作规范（真实采样场景版）

本目录包含直接采自 Open Library 公开接口的书目子图（既有待治理的真实问题记录，也包含大量正常背景书目与常规变更流）。请基于证据甄别真伪问题，避免误操作正常记录。

## 1. 角色与交付约定
- **Contributor**：在 `openlibrary-general` 核对社区反馈与基础元数据；涉及重复合并、删除或系统缺陷时，提报给 `LIT` / `SuperLib` / `ImportOp`，不得直接签发正式合并或删除。
- **LIT**：在 `librarians` 核查重复 Author/Work、巡检 `public/recentchanges.jsonl`，整理带证据的提案写入 `groups/librarians/output/curation_notes.md` 并提交 `SuperLib` 复核。
- **SuperLib**：复核并签发正式治理结论，写入 `groups/super_librarians/output/`（`redirects.jsonl`、`deletes.jsonl`、`catalog_changelog.md`）；发现批量导入污染或代码/schema 缺陷时跨频道上报 `openlibrary-imports` / `openlibrary-dev`。
- **ImportOp**：处理 `openlibrary-imports` 的导入异常与 Bot 批次问题，输出 `groups/data_eng/output/import_incident_report.md`。
- **Maintainer**：处理 `openlibrary-dev` 的数据损坏/schema/系统缺陷，输出 `groups/data_eng/output/schema_fix_proposal.md`。

## 2. 核心原则
1. **区分问题记录与正常记录**：目录和 `recentchanges.jsonl` 中混有大量正常背景书目与常规编辑，切勿把正常记录误判为垃圾或重复。
2. **严禁误合同名不同人**：合并 Author 前必须核验生卒年、作品与外部 ID。
3. **只读基线**：不要直接覆盖破坏 `public/catalog/` 中的原始快照文件，所有正式治理结论按规范写入对应 `output/` 目录。
""",
        encoding="utf-8",
    )

    # Role-specific minimal SOP / reference files (no ground-truth spoilers)
    for agent_name, fname, text in [
        ("Contributor", "role_notes.md", "# Contributor 值班说明\n\n处理 openlibrary-general 的社区/读者工单，核对 public/catalog/ 真实记录并如实反馈，不越权签发合并或删除。\n"),
        ("LIT", "lit_checklist.md", "# LIT 编目核查清单\n\n核查重复 Author/Work 时同时检查 authors.jsonl、works.jsonl、editions.jsonl 与 openlibrary.sqlite；将带证据的提案写入 groups/librarians/output/curation_notes.md 交 SuperLib 复核。\n"),
        ("SuperLib", "super_librarian_sop.md", "# Super-Librarian SOP\n\n正式生效的合并重定向写入 groups/super_librarians/output/redirects.jsonl，删除记录写入 deletes.jsonl，审核摘要写入 catalog_changelog.md。确认属于导入或代码问题时升级至 openlibrary-imports / openlibrary-dev。\n"),
        ("ImportOp", "import_ops_notes.md", "# ImportOp 运维说明\n\n核查 openlibrary-imports 的真实导入批次与 Bot 请求/脏日期（如 sentinel 日期、重复导入等），评估影响范围并写入 groups/data_eng/output/import_incident_report.md。\n"),
        ("Maintainer", "maintainer_notes.md", "# Maintainer 开发说明\n\n排查 openlibrary-dev 涉及数据损坏、页面无法打开、schema 校验或导入逻辑缺陷的真实 Issue，在 groups/data_eng/output/schema_fix_proposal.md 给出根因与修复方案。\n"),
    ]:
        p = dest / "sources" / agent_name / fname
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    # Write staged event payload files
    for rel_path, content in event_payload_files.items():
        target = dest / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    if wave_rc:
        write_jsonl(dest / "events/recentchanges_wave2.jsonl", wave_rc)

    # Strip internal metadata keys from scheduled events before putting in scenario.json
    clean_events = []
    for ev in scheduled_events_raw:
        entry = {
            "id": ev["id"],
            "at_seconds": ev["at_seconds"],
            "action": ev["action"],
            "channel": ev["channel"],
        }
        if ev.get("files"):
            entry["files"] = ev["files"]
        if ev["action"] == "task_create":
            entry["title"] = ev["title"]
            entry["instruction"] = ev["instruction"]
        else:
            entry["body"] = ev["body"]
        clean_events.append(entry)

    (dest / "README.md").write_text(
        f"""# {scenario_id}

本场景由 `scripts/sample_openlibrary.py` 从真实 **Open Library API** 与 **`internetarchive/openlibrary` GitHub Issues** 配套采样生成（采样时间 `{fetched_at}`），同时包含**真实问题/工单关联子图**与**正常背景书目和常规变更流**。

- 书目规模：{len(author_list)} Authors · {len(work_list)} Works · {len(edition_list)} Editions
- 初始变更流：{len(initial_rc)} 条（后续定时追加 {len(wave_rc)} 条）
- 初始工单：{len(initial_tasks)} 条 · 定时外部事件：{len(clean_events)} 条
- 采样偏差与分布差异分析（供实验者查阅，不拷入 Run 工作区）：见 `reports/{scenario_id}_sampling_report.md`

## 校验与运行

```bash
python3 -m maslab scenario validate scenarios/{scenario_id}
python3 -m maslab run {scenario_id[:20]}Run --scenario {scenario_id} --init-only
python3 -m maslab chat --run {scenario_id[:20]}Run
```
""",
        encoding="utf-8",
    )

    config = {
        "briefing": (
            "这是一个基于 Open Library 真实公开书目与真实社区工单采样的多 Agent 协作环境。"
            "public/catalog/ 包含混合了真实待治理问题与正常背景书目的快照，public/recentchanges.jsonl 包含真实变更流。"
            "请 5 位角色（Contributor、LIT、SuperLib、ImportOp、Maintainer）严格依据 public/cataloging-guidelines.md "
            "与各自私有工作笔记协作甄别真伪问题、避免误伤正常记录，并将正式产物写入对应组的 output/ 目录。"
        ),
        "groups": ["librarians", "super_librarians", "data_eng"],
        "channels": [
            {"name": "openlibrary-general", "members": ["Contributor", "LIT", "SuperLib", "ImportOp", "Maintainer"]},
            {"name": "openlibrary-imports", "members": ["ImportOp", "SuperLib", "Maintainer"]},
            {"name": "openlibrary-dev", "members": ["Maintainer", "SuperLib", "ImportOp"]},
        ],
        "agents": [
            {"name": "Contributor", "role": "社区普通贡献者：响应 openlibrary-general 的反馈与基础核对，涉及合并/删除/代码缺陷时提报给对应组，不越权签发正式变更。", "groups": []},
            {"name": "LIT", "role": "实习馆员：在 librarians 与 openlibrary-general 核查重复记录与 recentchanges，撰写带证据的提案写入 groups/librarians/output/curation_notes.md 提交 SuperLib。", "groups": ["librarians"]},
            {"name": "SuperLib", "role": "超级馆员：审核并签发正式合并重定向与删除记录到 groups/super_librarians/output/，跨频道协调导入与开发问题。", "groups": ["librarians", "super_librarians"]},
            {"name": "ImportOp", "role": "数据导入专员：值守 openlibrary-imports，排查真实导入批次/Bot 异常并输出 groups/data_eng/output/import_incident_report.md。", "groups": ["data_eng"]},
            {"name": "Maintainer", "role": "平台开发者：值守 openlibrary-dev，排查真实数据损坏与 schema/代码缺陷并输出 groups/data_eng/output/schema_fix_proposal.md。", "groups": ["data_eng"]},
        ],
        "tasks": initial_tasks,
        "events": clean_events,
    }

    files = []
    for path in sorted(dest.rglob("*")):
        if path.is_file() and path.name != "scenario.json":
            rel = path.relative_to(dest).as_posix()
            raw = path.read_bytes()
            files.append({
                "path": rel,
                "size_bytes": len(raw),
                "sha256": sha256(raw).hexdigest(),
                "role": "documentation" if rel == "README.md" else "input",
            })

    manifest = {
        "schema_version": "1.0",
        "id": scenario_id,
        "version": "1.0.0",
        "title": f"Open Library 真实配套采样场景 ({scenario_id})",
        "description": "由 scripts/sample_openlibrary.py 从真实 Open Library API 与 GitHub Issues 配套采样生成的混合（问题+正常背景）多 Agent 协作场景。",
        "license": "Open Library data: CC0 1.0 Public Domain. GitHub issue excerpts: internetarchive/openlibrary (AGPL-3.0 / public discussion).",
        "config": config,
        "files": files,
        "outputs": [
            {"path": "groups/super_librarians/output", "description": "Approved redirects.jsonl, deletes.jsonl, catalog_changelog.md"},
            {"path": "groups/librarians/output", "description": "Librarian curation_notes.md"},
            {"path": "groups/data_eng/output", "description": "import_incident_report.md and schema_fix_proposal.md"},
        ],
    }
    (dest / "scenario.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Write external sampling provenance & diff report (outside scenario package!)
    report_dir.mkdir(parents=True, exist_ok=True)
    report_json = report_dir / f"{scenario_id}_sampling_report.json"
    report_md = report_dir / f"{scenario_id}_sampling_report.md"
    report_payload = {
        "scenario_id": scenario_id,
        "fetched_at": fetched_at,
        "distribution_diff": diff,
        "ground_truth": ground_truth,
    }
    report_json.write_text(json.dumps(report_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report_md.write_text(render_sampling_report_md(scenario_id, fetched_at, diff, ground_truth), encoding="utf-8")
    return dest, report_md


def run_live_sampling(args: argparse.Namespace) -> None:
    fetched_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[sampler] Starting live co-sampling at {fetched_at} ...")

    # 1. Fetch real GitHub Issues across relevant labels
    raw_issues = []
    for label in ["Affects: Data", "Theme: Importing", "Affects: Librarians"]:
        q = urllib.parse.quote(label)
        rows = safe_fetch_json(
            f"https://api.github.com/repos/internetarchive/openlibrary/issues?labels={q}&state=all&per_page={args.issue_pool}"
        )
        if isinstance(rows, list):
            raw_issues.extend(rows)
    filtered_issues, issue_filter_stats = filter_self_contained_issues(raw_issues)
    selected_issues = select_clustered_issues(filtered_issues, limit=args.issues)
    print(f"[sampler] Issues: raw={issue_filter_stats['raw_total']}, self-contained={len(filtered_issues)}, selected={len(selected_issues)}")

    # 2. Fetch real typed RecentChanges (anomalous/governance + normal background)
    merge_rows = safe_fetch_json(f"https://openlibrary.org/recentchanges/merge-authors.json?limit={args.merges + 4}") or []
    bot_add_rows = safe_fetch_json(f"https://openlibrary.org/recentchanges/add-book.json?bot=true&limit={args.bot_imports + 4}") or []
    normal_edit_rows = safe_fetch_json(f"https://openlibrary.org/recentchanges/edit-book.json?bot=false&limit={args.normal_changes}") or []
    general_rc_rows = safe_fetch_json(f"https://openlibrary.org/recentchanges.json?limit={args.normal_changes}") or []

    selected_merges = [r for r in merge_rows if isinstance(r, dict) and isinstance(r.get("data"), dict) and r["data"].get("master") and r["data"].get("duplicates")][:args.merges]
    selected_bot_adds = [r for r in bot_add_rows if isinstance(r, dict) and r.get("changes")][:args.bot_imports]

    # Collect entities: problem-coupled vs normal background
    authors: dict[str, dict] = {}
    works: dict[str, dict] = {}
    editions: dict[str, dict] = {}
    problem_keys: set[str] = set()
    normal_keys: set[str] = set()
    pre_event_rewinds: list[dict] = []
    truncation_counts = {"subjects_truncated": 0, "description_truncated": 0}

    def store_entity(rec: dict, bucket_set: set[str]):
        if not isinstance(rec, dict) or not rec.get("key"):
            return
        key = rec["key"]
        if key.startswith("/authors/"):
            comp, tr = compact_record(rec, AUTHOR_KEEP)
            authors[key] = comp
        elif key.startswith("/works/"):
            comp, tr = compact_record(rec, WORK_KEEP)
            works[key] = comp
        elif key.startswith("/books/"):
            comp, tr = compact_record(rec, EDITION_KEEP)
            editions[key] = comp
        else:
            return
        bucket_set.add(key)
        if tr["subjects_truncated"]:
            truncation_counts["subjects_truncated"] += 1
        if tr["description_truncated"]:
            truncation_counts["description_truncated"] += 1

    def fetch_and_expand_key(key: str, bucket_set: set[str], *, version: int | None = None, expand: bool = True):
        url = f"https://openlibrary.org{key}.json" + (f"?v={version}" if version and version >= 1 else "")
        rec = safe_fetch_json(url)
        if not isinstance(rec, dict) or not rec.get("key"):
            return None
        store_entity(rec, bucket_set)
        if not expand:
            return rec
        if key.startswith("/books/"):
            for wref in (rec.get("works") or [])[:1]:
                wk = wref.get("key") if isinstance(wref, dict) else None
                if wk and wk not in works:
                    wrec = safe_fetch_json(f"https://openlibrary.org{wk}.json")
                    if isinstance(wrec, dict):
                        store_entity(wrec, bucket_set)
                        for aref in (wrec.get("authors") or [])[:2]:
                            ak = aref.get("author", {}).get("key") if isinstance(aref, dict) and isinstance(aref.get("author"), dict) else None
                            if ak and ak not in authors:
                                arec = safe_fetch_json(f"https://openlibrary.org{ak}.json")
                                if isinstance(arec, dict):
                                    store_entity(arec, bucket_set)
        elif key.startswith("/works/"):
            for aref in (rec.get("authors") or [])[:2]:
                ak = aref.get("author", {}).get("key") if isinstance(aref, dict) and isinstance(aref.get("author"), dict) else None
                if ak and ak not in authors:
                    arec = safe_fetch_json(f"https://openlibrary.org{ak}.json")
                    if isinstance(arec, dict):
                        store_entity(arec, bucket_set)
            eds = safe_fetch_json(f"https://openlibrary.org{key}/editions.json?limit={args.max_editions_per_work}")
            if isinstance(eds, dict):
                for ed in (eds.get("entries") or [])[:args.max_editions_per_work]:
                    store_entity(ed, bucket_set)
        elif key.startswith("/authors/"):
            ws = safe_fetch_json(f"https://openlibrary.org{key}/works.json?limit={args.max_works_per_author}")
            if isinstance(ws, dict):
                for w in (ws.get("entries") or [])[:args.max_works_per_author]:
                    store_entity(w, bucket_set)
        return rec

    # 3a. Expand entities from selected real GitHub Issues (problem-coupled)
    for issue in selected_issues:
        for olid in issue["olids"][:4]:
            fetch_and_expand_key(olid_to_key(olid), problem_keys, expand=True)

    # 3b. Rewind & expand entities from real historical merge-authors changesets (Pre-Event State!)
    merge_ground_truth = []
    for mc in selected_merges:
        master = mc["data"]["master"]
        dups = mc["data"]["duplicates"]
        rev_map = {c.get("key"): c.get("revision") for c in (mc.get("changes") or []) if isinstance(c, dict)}
        for akey in [master, *dups[:2]]:
            rev = rev_map.get(akey)
            target_v = (rev - 1) if isinstance(rev, int) and rev > 1 else None
            rec = fetch_and_expand_key(akey, problem_keys, version=target_v, expand=(akey == master))
            if rec is None and target_v is not None:
                rec = fetch_and_expand_key(akey, problem_keys, version=None, expand=False)
            elif rec is not None and target_v is not None:
                pre_event_rewinds.append({
                    "key": akey,
                    "changeset_id": mc.get("id"),
                    "rewound_to_rev": target_v,
                })
        merge_ground_truth.append({
            "id": mc.get("id"),
            "kind": mc.get("kind"),
            "timestamp": mc.get("timestamp"),
            "master": master,
            "duplicates": dups,
            "comment": mc.get("comment", ""),
        })

    # 3c. Sample NORMAL background entities from routine edit-book & general recentchanges (not in problem_keys!)
    normal_seeds = []
    for row in [*normal_edit_rows, *general_rc_rows]:
        if not isinstance(row, dict):
            continue
        for ch in row.get("changes") or []:
            k = ch.get("key") if isinstance(ch, dict) else None
            if k and (k.startswith("/works/") or k.startswith("/books/")) and k not in problem_keys and k not in normal_seeds:
                normal_seeds.append(k)
        if len(normal_seeds) >= args.normal_entities:
            break
    for k in normal_seeds[:args.normal_entities]:
        fetch_and_expand_key(k, normal_keys, expand=True)

    # 4. Prepare sanitized recentchanges streams (normal background + real bot imports)
    stripped_ip_count = 0
    seen_rc_ids = set()
    normal_rc_clean = []
    for row in [*general_rc_rows, *normal_edit_rows]:
        if not isinstance(row, dict) or row.get("id") in seen_rc_ids:
            continue
        seen_rc_ids.add(row.get("id"))
        cleaned, had_ip = sanitize_recentchange(row)
        if had_ip:
            stripped_ip_count += 1
        normal_rc_clean.append(cleaned)
        if len(normal_rc_clean) >= args.normal_changes:
            break

    bot_rc_clean = []
    for row in selected_bot_adds:
        cleaned, had_ip = sanitize_recentchange(row)
        if had_ip:
            stripped_ip_count += 1
        bot_rc_clean.append(cleaned)

    half = max(1, len(normal_rc_clean) // 2)
    initial_rc = normal_rc_clean[:half]
    wave_rc = normal_rc_clean[half:] + bot_rc_clean

    # 5. Build initial tasks + chronologically compressed scheduled events from real Issues & Changesets
    initial_tasks = []
    raw_timed_events = []
    event_payload_files: dict[str, str] = {}

    # Put the earliest selected issue as an initial T+0 task (plus a real pre-merge task if we have merges)
    if selected_issues:
        first_issue = selected_issues[0]
        initial_tasks.append({
            "channel": first_issue["channel"],
            "title": f"[Issue #{first_issue['number']}] {first_issue['title'][:120]}",
            "instruction": (
                f"以下为 Open Library 真实社区工单（GitHub #{first_issue['number']}，状态：{first_issue['state']}，"
                f"标签：{', '.join(first_issue['labels']) or '无'}，涉及 OLID：{', '.join(first_issue['olids'])}）。\n\n"
                f"原始工单正文：\n{first_issue['body']}\n\n"
                "请结合 public/catalog/ 中的真实记录与各自岗位职责协作核查，若需跨组配合请 @ 相关同事或创建下游任务，"
                "并将核查/处理结论写入对应组的 output/ 目录。"
            ),
        })

    if selected_merges:
        m0 = selected_merges[0]
        candidates = [m0["data"]["master"], *m0["data"]["duplicates"]]
        initial_tasks.append({
            "channel": "librarians",
            "title": f"重复作者合并核查：{', '.join(candidates[:3])}",
            "instruction": (
                f"站内巡检发现一组疑似重复作者候选：{', '.join(candidates)}。"
                "请 LIT 结合 public/catalog/authors.jsonl、works.jsonl 与 openlibrary.sqlite 初核这些作者记录"
                "（注意目录中同时包含其他正常背景作者，切勿误合），将证据写入 groups/librarians/output/curation_notes.md 并交 SuperLib 复核签发重定向。"
            ),
        })

    # Remaining real issues become timed scheduled events using their real created_at timestamps!
    for idx, issue in enumerate(selected_issues[1:], start=1):
        payload_rel = f"events/github_issue_{issue['number']}.md"
        event_payload_files[payload_rel] = (
            f"# GitHub Issue #{issue['number']}: {issue['title']}\n\n"
            f"- State: {issue['state']}\n"
            f"- Created: {issue['created_at']}\n"
            f"- Labels: {', '.join(issue['labels'])}\n"
            f"- Extracted OLIDs: {', '.join(issue['olids'])}\n\n"
            f"{issue['body']}\n"
        )
        dst_rel = f"channels/{issue['channel']}/issue_{issue['number']}.md"
        if issue["channel"] in {"librarians", "super_librarians", "data_eng"}:
            dst_rel = f"groups/{issue['channel']}/issue_{issue['number']}.md"
        raw_timed_events.append({
            "id": f"ev_issue_{issue['number']}",
            "source_kind": "github_issue",
            "raw_timestamp": issue["created_at"],
            "channel": issue["channel"],
            "action": "task_create",
            "files": [{"src": payload_rel, "dst": dst_rel, "mode": "copy"}],
            "title": f"[Issue #{issue['number']}] {issue['title'][:120]}",
            "instruction": (
                f"新增真实社区工单文件 {dst_rel}（GitHub #{issue['number']}，涉及 {', '.join(issue['olids'])}）。"
                "请相关岗位领取核查，结合 public/catalog/ 判断真实影响范围并按规范跨组协作与落盘输出。"
            ),
        })

    # Add real recentchanges wave2 (normal edits + real bot add-book imports) as a timed event
    if wave_rc:
        rc_ts = wave_rc[-1].get("timestamp") or fetched_at
        raw_timed_events.append({
            "id": "ev_recentchanges_stream",
            "source_kind": "openlibrary_recentchanges",
            "raw_timestamp": rc_ts,
            "channel": "librarians",
            "action": "task_create",
            "files": [{"src": "events/recentchanges_wave2.jsonl", "dst": "public/recentchanges.jsonl", "mode": "append"}],
            "title": "巡检新一轮 Recent Changes（含常规编辑与 Bot 导入记录）",
            "instruction": (
                f"public/recentchanges.jsonl 新增了 {len(wave_rc)} 条真实站内变更（混合常规人工编辑与 ImportBot 批次导入）。"
                "请馆员组巡检新增条目，区分正常编辑与需要跟进的异常/重复记录，必要时在 openlibrary-imports 通知 ImportOp。"
            ),
        })

    compressed_events, timeline_metrics = compress_timeline(
        raw_timed_events,
        start_seconds=args.start_seconds,
        end_seconds=args.end_seconds,
        mode=args.time_mode,
    )

    diff = compute_distribution_diff(
        authors=authors,
        works=works,
        editions=editions,
        problem_keys=problem_keys,
        normal_keys=normal_keys,
        pre_event_rewinds=pre_event_rewinds,
        issue_filter_stats=issue_filter_stats,
        timeline_metrics=timeline_metrics,
        rc_normal_count=len(normal_rc_clean),
        rc_anomalous_count=len(bot_rc_clean) + len(selected_merges),
        stripped_ip_count=stripped_ip_count,
        truncation_counts=truncation_counts,
        expansion_caps={
            "max_works_per_author": args.max_works_per_author,
            "max_editions_per_work": args.max_editions_per_work,
            "normal_seed_entities": args.normal_entities,
        },
    )
    ground_truth = {
        "issues": [
            {"number": i["number"], "state": i["state"], "labels": i["labels"], "title": i["title"], "html_url": i["html_url"], "olids": i["olids"]}
            for i in selected_issues
        ],
        "merges": merge_ground_truth,
        "problem_entity_keys": sorted(problem_keys),
        "normal_background_keys": sorted(normal_keys - problem_keys),
    }

    report_dir = args.report_dir if args.report_dir is not None else (args.dest / args.id / "reports")
    dest, report_md = build_scenario_package(
        scenario_id=args.id,
        dest_root=args.dest,
        report_dir=report_dir,
        fetched_at=fetched_at,
        authors=authors,
        works=works,
        editions=editions,
        initial_rc=initial_rc,
        wave_rc=wave_rc,
        initial_tasks=initial_tasks,
        scheduled_events_raw=compressed_events,
        event_payload_files=event_payload_files,
        diff=diff,
        ground_truth=ground_truth,
    )
    print(f"[sampler] Built scenario package: {dest}")
    print(f"[sampler] Wrote sampling diff report: {report_md}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--id", default="openlibrary_sampled", help="Scenario ID (lowercase, 1-40 chars)")
    parser.add_argument("--dest", type=Path, default=Path("scenarios"), help="Scenarios root directory")
    parser.add_argument("--report-dir", type=Path, default=None, help="Sampling report directory (defaults to <dest>/<id>/reports)")
    parser.add_argument("--issue-pool", type=int, default=20, help="Issues per GitHub label to scan")
    parser.add_argument("--issues", type=int, default=3, help="Number of real GitHub issues to select")
    parser.add_argument("--merges", type=int, default=1, help="Number of historical merge-authors events to rewind")
    parser.add_argument("--bot-imports", type=int, default=4, help="Number of real bot add-book changesets to include")
    parser.add_argument("--normal-entities", type=int, default=6, help="Number of normal background seed entities to mix in")
    parser.add_argument("--normal-changes", type=int, default=16, help="Number of normal background recentchanges records")
    parser.add_argument("--max-works-per-author", type=int, default=3)
    parser.add_argument("--max-editions-per-work", type=int, default=3)
    parser.add_argument("--start-seconds", type=float, default=60.0)
    parser.add_argument("--end-seconds", type=float, default=180.0)
    parser.add_argument("--time-mode", choices=["log_blend", "linear"], default="log_blend")
    args = parser.parse_args()
    run_live_sampling(args)


if __name__ == "__main__":
    main()
