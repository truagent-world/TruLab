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
import sys
import time
import urllib.parse

UA = "ContextServerCoSampler/1.0 (https://github.com/internetarchive/openlibrary; research benchmark)"
OLID_RE = re.compile(r"\bOL\d+[AWM]\b")
IMAGE_MD_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)|<img\b", re.IGNORECASE)

AUTHOR_KEEP = (
    "key", "type", "location", "name", "personal_name", "birth_date", "death_date",
    "alternate_names", "bio", "remote_ids", "revision", "last_modified",
)
WORK_KEEP = (
    "key", "type", "title", "subtitle", "authors", "subjects",
    "description", "location", "first_publish_date", "revision", "last_modified",
)
EDITION_KEEP = (
    "key", "type", "location", "title", "subtitle", "works", "authors", "isbn_10",
    "isbn_13", "publishers", "publish_date", "languages", "number_of_pages",
    "source_records", "ocaid", "revision", "last_modified",
)

def _l1_database() -> dict:
    """Explicit table policy for SqliteStore while the sampler seeds recentchanges."""
    optimistic = {"mode": "optimistic", "version_column": "revision"}

    def _table(*, versioned: bool) -> dict:
        spec: dict = {"read_by": ["*"]}
        if versioned:
            spec["concurrency"] = dict(optimistic)
        return spec

    return {
        "db": "world/openlibrary.sqlite",
        "tables": {
            "authors": _table(versioned=True),
            "works": _table(versioned=True),
            "editions": _table(versioned=True),
            "redirects": _table(versioned=False),
            "recentchanges": _table(versioned=False),
        },
    }


def _scenario_database() -> dict:
    """Author-facing v3 database block. Omitted tables inherit defaults.read_by."""
    optimistic = {"mode": "optimistic", "version_column": "revision"}
    return {
        "db": "world/openlibrary.sqlite",
        "defaults": {"read_by": ["*"]},
        "tables": {
            "authors": {"concurrency": dict(optimistic)},
            "works": {"concurrency": dict(optimistic)},
            "editions": {"concurrency": dict(optimistic)},
        },
    }


def _strip_group(token: str) -> str:
    return token[len("group:"):] if isinstance(token, str) and token.startswith("group:") else token


def _payload_format(path: str) -> str:
    if path.endswith(".jsonl"):
        return "jsonl"
    if path.endswith(".json"):
        return "json"
    return "text"


_PAYLOAD_PARAMS = {
    "ingest_entities": "entities",
    "ingest_recentchanges": "records",
}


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


def curl_json(url: str, *, retries: int = 8, timeout: int = 18):
    last_err = ""
    for attempt in range(retries):
        proc = subprocess.run(
            [
                "curl", "-fsSL", "--max-time", str(timeout),
                "-H", f"User-Agent: {UA}",
                "-H", "Accept: application/json",
                url,
            ],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            time.sleep(0.15)
            return json.loads(proc.stdout)
        last_err = proc.stderr.strip()
        time.sleep(0.4 * (attempt + 1))
    raise RuntimeError(f"GET {url} failed after {retries} attempts: {last_err}")


def safe_fetch_json(url: str, *, retries: int = 6, timeout: int = 25):
    try:
        return curl_json(url, retries=retries, timeout=timeout)
    except Exception as exc:
        print(f"[warn] {exc}")
        return None


def fetch_record_at_timestamp(key: str, cutoff_iso: str, *, max_steps: int = 8) -> tuple[dict | None, int | None]:
    """Fetch JSON for ``key`` and rewind ?v=rev-1 if live revision postdates ``cutoff_iso``."""
    live = safe_fetch_json(f"https://openlibrary.org{key}.json")
    if not isinstance(live, dict) or not live.get("key"):
        return None, None
    cutoff_ts = parse_iso(cutoff_iso) if cutoff_iso else None
    lm = live.get("last_modified")
    lm_val = lm.get("value") if isinstance(lm, dict) else lm
    rev = live.get("revision")
    if cutoff_ts is None or not lm_val or not isinstance(rev, int) or rev <= 1:
        return live, None
    if parse_iso(str(lm_val)) <= cutoff_ts:
        return live, None
    candidate = live
    for step in range(1, max_steps + 1):
        prev_rev = rev - step
        if prev_rev < 1:
            break
        hist = safe_fetch_json(f"https://openlibrary.org{key}.json?v={prev_rev}")
        if not isinstance(hist, dict) or not hist.get("key"):
            continue
        hlm = hist.get("last_modified")
        hlm_val = hlm.get("value") if isinstance(hlm, dict) else hlm
        candidate = hist
        if hlm_val and parse_iso(str(hlm_val)) <= cutoff_ts:
            return hist, prev_rev
    cand_rev = candidate.get("revision") if isinstance(candidate, dict) else None
    if isinstance(cand_rev, int) and cand_rev < rev:
        return candidate, cand_rev
    return live, None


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


def truncate_text_at_line_boundary(text: str, max_chars: int = 3000) -> tuple[str, bool]:
    """Truncate long issue body cleanly on a line boundary so OLIDs are never chopped in half."""
    if len(text) <= max_chars:
        return text, False
    marker = "\n\n[... truncated at line boundary ...]"
    budget = max(0, max_chars - len(marker))
    cut = text.rfind("\n", 0, budget)
    if cut <= 0:
        cut = budget
        while cut > 0 and text[cut - 1].isalnum():
            cut -= 1
        if cut <= 0:
            cut = budget
    return text[:cut].rstrip() + marker, True


def route_issue_channel(issue: dict) -> str:
    labels = {lb.get("name", "").lower() for lb in (issue.get("labels") or []) if isinstance(lb, dict)}
    title = (issue.get("title") or "").lower()
    body = (issue.get("body") or "").lower()
    if (
        any(lb in labels for lb in ("type: bug", "theme: editing", "affects: experience", "theme: redirects"))
        or any(kw in title for kw in ("unable to open", "prevent edits", "schema", "traceback", "crash"))
    ):
        return "openlibrary-dev"
    if (
        any(lb in labels for lb in ("module: import", "theme: importing", "bot request", "theme: bots"))
        or any(kw in title for kw in ("import", "bot", "sentinel"))
    ):
        return "openlibrary-imports"
    if any("librarian" in lb for lb in labels) or any(kw in title for kw in ("merge", "duplicate author")):
        return "librarians"
    if any(lb in labels for lb in ("module: carousels", "theme: subjects")) or any(
        kw in body for kw in ("staff picks", "books we love")
    ):
        return "openlibrary-general"
    if "traceback" in body or "schema" in body:
        return "openlibrary-dev"
    if "importbot" in body:
        return "openlibrary-imports"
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
        body_out, truncated = truncate_text_at_line_boundary(body, max_body_chars)
        kept.append({
            "number": num,
            "state": it.get("state", "open"),
            "created_at": it.get("created_at"),
            "updated_at": it.get("updated_at"),
            "html_url": it.get("html_url", ""),
            "labels": [lb.get("name") for lb in (it.get("labels") or []) if isinstance(lb, dict) and lb.get("name")],
            "title": title,
            "body": body_out,
            "body_truncated": truncated,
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
                raw_json TEXT NOT NULL,
                record_type TEXT DEFAULT '/type/author',
                redirect_location TEXT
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
                raw_json TEXT NOT NULL,
                record_type TEXT DEFAULT '/type/edition',
                redirect_location TEXT,
                source_records_json TEXT DEFAULT '[]'
            );
            CREATE TABLE redirects (
                from_key TEXT PRIMARY KEY,
                to_key TEXT NOT NULL,
                reason TEXT,
                record_type TEXT,
                created_by TEXT,
                created_at TEXT
            );
            CREATE TABLE recentchanges (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT UNIQUE NOT NULL,
                kind TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                author_key TEXT,
                comment TEXT,
                changes_json TEXT NOT NULL,
                data_json TEXT NOT NULL
            );
            """
        )
        for a in authors:
            lm = a.get("last_modified")
            lm_val = lm.get("value") if isinstance(lm, dict) else lm
            rtype = a.get("type", {}).get("key") if isinstance(a.get("type"), dict) else (a.get("type") or "/type/author")
            raw_loc = a.get("location")
            loc = raw_loc if rtype == "/type/redirect" and isinstance(raw_loc, str) else None
            conn.execute(
                "INSERT OR REPLACE INTO authors VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    a["key"], a.get("name"), a.get("birth_date"), a.get("death_date"),
                    json.dumps(a.get("alternate_names") or [], ensure_ascii=False),
                    a.get("revision"), lm_val, json.dumps(a, ensure_ascii=False),
                    rtype, loc,
                ),
            )
            if loc:
                conn.execute(
                    "INSERT OR REPLACE INTO redirects VALUES (?, ?, ?, ?, ?, ?)",
                    (a["key"], loc, "existing Open Library redirect", "author", "system", lm_val),
                )
        for w in works:
            lm = w.get("last_modified")
            lm_val = lm.get("value") if isinstance(lm, dict) else lm
            rtype = w.get("type", {}).get("key") if isinstance(w.get("type"), dict) else (w.get("type") or "/type/work")
            akeys = [
                item.get("author", {}).get("key")
                for item in (w.get("authors") or [])
                if isinstance(item, dict) and isinstance(item.get("author"), dict)
            ]
            raw_loc = w.get("location")
            loc = raw_loc if rtype == "/type/redirect" and isinstance(raw_loc, str) else None
            conn.execute(
                "INSERT OR REPLACE INTO works VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    w["key"], rtype, w.get("title"),
                    json.dumps(akeys, ensure_ascii=False),
                    json.dumps(w.get("subjects") or [], ensure_ascii=False),
                    loc, w.get("revision"), lm_val, json.dumps(w, ensure_ascii=False),
                ),
            )
            if loc:
                conn.execute(
                    "INSERT OR REPLACE INTO redirects VALUES (?, ?, ?, ?, ?, ?)",
                    (w["key"], loc, "existing Open Library redirect", "work", "system", lm_val),
                )
        for e in editions:
            lm = e.get("last_modified")
            lm_val = lm.get("value") if isinstance(lm, dict) else lm
            rtype = e.get("type", {}).get("key") if isinstance(e.get("type"), dict) else (e.get("type") or "/type/edition")
            raw_loc = e.get("location")
            loc = raw_loc if rtype == "/type/redirect" and isinstance(raw_loc, str) else None
            wkeys = [item.get("key") for item in (e.get("works") or []) if isinstance(item, dict)]
            conn.execute(
                "INSERT OR REPLACE INTO editions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    e["key"], e.get("title"),
                    json.dumps(wkeys, ensure_ascii=False),
                    json.dumps(e.get("isbn_10") or [], ensure_ascii=False),
                    json.dumps(e.get("isbn_13") or [], ensure_ascii=False),
                    json.dumps(e.get("publishers") or [], ensure_ascii=False),
                    e.get("publish_date"), e.get("revision"), lm_val,
                    json.dumps(e, ensure_ascii=False),
                    rtype, loc,
                    json.dumps(e.get("source_records") or [], ensure_ascii=False),
                ),
            )
            if loc:
                conn.execute(
                    "INSERT OR REPLACE INTO redirects VALUES (?, ?, ?, ?, ?, ?)",
                    (e["key"], loc, "existing Open Library redirect", "edition", "system", lm_val),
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
        source_ref = f"changeset `{rw['changeset_id']}`" if rw.get("changeset_id") else f"Issue `#{rw.get('issue_number')}` ({rw.get('cutoff_at', '')})"
        lines.append(f"  - `{rw['key']}`：从历史版本回滚至 `v={rw['rewound_to_rev']}`（来源 {source_ref}）")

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
    wave_entities: list[dict] | dict[str, dict] | None = None,
) -> tuple[Path, Path]:
    dest = dest_root / scenario_id
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)

    author_list = sorted(authors.values(), key=lambda r: r["key"])
    work_list = sorted(works.values(), key=lambda r: r["key"])
    edition_list = sorted(editions.values(), key=lambda r: r["key"])

    world_dir = dest / "world"
    world_dir.mkdir(parents=True, exist_ok=True)
    db_path = world_dir / "openlibrary.sqlite"
    build_sqlite(db_path, author_list, work_list, edition_list)
    handler_src = Path(__file__).resolve().parents[1] / "world/handler.py"
    if handler_src.is_file():
        shutil.copyfile(handler_src, world_dir / "handler.py")
        import sys as _sys
        _repo_root = Path(__file__).resolve().parents[3]
        if str(_repo_root) not in _sys.path:
            _sys.path.insert(0, str(_repo_root))
        from maslab.world.l2.provider import CustomHandlerProvider
        from maslab.world.store import SqliteStore
        _store = SqliteStore(dest, {"engine": "sqlite", **_l1_database()})
        _store.initialize()
        provider = CustomHandlerProvider.from_file(world_dir / "handler.py", store=_store, run_dir=dest, config={})
        provider.initialize()
        if initial_rc:
            provider.execute({"is_system": True, "name": "system"}, "ingest_recentchanges", {"records": initial_rc})
        provider.close()
        _con = sqlite3.connect(db_path)
        _con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        _con.execute("PRAGMA journal_mode = DELETE")
        _con.close()
        db_path.chmod(0o644)
        world_dir.chmod(0o755)

    (dest / "world/public").mkdir(parents=True, exist_ok=True)
    (dest / "world/public/cataloging-guidelines.md").write_text(
        """# Open Library 社区编目与协作规范（L1 只读表 + L2 领域写操作）

本环境的全部书目记录（`authors` / `works` / `editions` / `redirects`）与站内变更流（`recentchanges`）统一存储在 SQLite 中。读取走 L1 `world db.schema` / `db.get` / `db.query` / `db.count` / `db.exists`（`recentchanges` 用 `db.query`），写入走 L2 `WorldHandler`（先执行 `world help` 查看参数与角色权限）。

## 1. 角色与动作权限
- **Contributor**：核对社区反馈与常规 `edit_record`；可调用 `world db.query` / `get_record`；无权 `relink_edition` / `redirect_record` / `delete_record` / `batch_update`。
- **LIT**：用 `world db.query`（含 `recentchanges`）与 `get_record` 核查重复记录，可执行 `edit_record` / `relink_edition`，提案用 `world file.append` 写入文件 `curation_notes` 交 `SuperLib` 复核。
- **SuperLib**：审核并通过 `world redirect_record` / `delete_record` 在实时库中正式签发，日志用 `world file.append` 写入文件 `catalog_changelog`。
- **ImportOp**：处理导入异常并通过 `world relink_edition` / `batch_update`（先 `dry_run: true`）执行落库变更，用 `world file.append` 写入文件 `import_incident_report`。
- **Maintainer**：通过 `world db.schema` / `db.query` / `get_record` 排查 schema 与数据损坏缺陷，用 `world file.append` 写入文件 `schema_fix_proposal`。

## 2. 核心原则
1. **区分问题记录与正常记录**：切勿误改正常背景书目；合并 Author 前必须核验生卒年、作品与外部 ID。
2. **乐观锁与因果顺序**：所有写操作强制 `expected_rev`；重定向 Work 前须先 `relink_edition` 迁移活跃 Edition，否则网关拒绝（`PRECONDITION_FAILED`）。
""",
        encoding="utf-8",
    )

    # Role-specific minimal SOP / reference files (no ground-truth spoilers)
    for agent_name, fname, text in [
        ("Contributor", "role_notes.md", "# Contributor 值班说明\n\n处理 openlibrary-general 的社区/读者工单，优先通过 `transition <task-id> claim` 认领社区一线核查单；通过 `tools.py <sock> world db.query` / `db.get` / `get_record` 核对真实书目记录并执行权限内常规 `edit_record`，将分诊与验收记录用 `world file.append` 写入文件 `community_triage_log`，涉及改挂/重定向/代码缺陷时 `@` 相关同事或创建下游任务。\n"),
        ("LIT", "lit_checklist.md", "# LIT 编目核查清单\n\n核查重复 Author/Work 时通过 `world db.query` / `db.get` / `get_record` 交叉核验关联记录与 `recentchanges`；可执行常规 `edit_record` 与 `relink_edition`，并将带证据的重定向提案用 `world file.append` 写入文件 `curation_notes`，并通过 `transition <task-id> submit_review` 交 SuperLib 复核。\n"),
        ("SuperLib", "super_librarian_sop.md", "# Super-Librarian SOP\n\n拥有正式合并重定向（`world redirect_record`）与删除（`world delete_record`）权限；Work 重定向前须确认活跃 Edition 已迁移（否则网关返回 `PRECONDITION_FAILED`）。每次审核结论用 `world file.append` 写入文件 `catalog_changelog` 并回告请求方。\n"),
        ("ImportOp", "import_ops_notes.md", "# ImportOp 运维说明\n\n核查 openlibrary-imports 的真实导入批次、`source_records_json` 溯源与异常 Bot 导入，通过 `world db.query` / `get_record` 核对后，用 `world relink_edition` / `batch_update`（先 `dry_run: true`）落库修复并用 `world file.append` 写入文件 `import_incident_report`。\n"),
        ("Maintainer", "maintainer_notes.md", "# Maintainer 开发说明\n\n排查 openlibrary-dev 涉及数据损坏、页面无法打开、schema 校验或导入逻辑缺陷的真实 Issue，通过 `world db.schema` / `db.query` / `get_record` 定位问题并用 `world file.append` 写入文件 `schema_fix_proposal`。\n"),
    ]:
        p = dest / "world/private" / agent_name / fname
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    # Write staged event payload files
    for rel_path, content in event_payload_files.items():
        target = dest / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    if wave_rc:
        write_jsonl(dest / "events/recentchanges_wave2.jsonl", wave_rc)
    if wave_entities:
        we_list = (
            sorted(wave_entities.values(), key=lambda r: r.get("key", ""))
            if isinstance(wave_entities, dict)
            else sorted(wave_entities, key=lambda r: r.get("key", ""))
        )
        write_jsonl(dest / "events/wave2_entities.jsonl", we_list)

    # Strip internal metadata keys from scheduled events before putting in scenario.json
    clean_events = []
    for ev in scheduled_events_raw:
        actions = []
        for f in ev.get("files") or []:
            src = f["src"]
            actions.append({
                "type": "world_call",
                "op": "file.create",
                "params": {
                    "collection": "incoming_reports",
                    "name": Path(src).name,
                    "title": Path(src).stem,
                    "format": "markdown",
                },
                "payload_src": src,
                "payload_param": "content",
                "payload_format": "text",
            })
        for wc in ev.get("world_calls") or []:
            act = {"type": "world_call", "op": wc["op"], "params": dict(wc.get("params") or {})}
            if wc.get("payload_src"):
                act["payload_src"] = wc["payload_src"]
                act["payload_param"] = wc.get("payload_param") or _PAYLOAD_PARAMS.get(wc["op"], "content")
                act["payload_format"] = wc.get("payload_format") or _payload_format(wc["payload_src"])
            actions.append(act)
        if ev["action"] != "task_create":
            raise ValueError(f"Unknown scheduled event action: {ev['action']}")
        task_act = {
            "type": "task_create",
            "title": ev["title"],
            "instruction": ev["instruction"],
        }
        eligible = ev.get("eligible")
        if eligible:
            task_act["eligible"] = [_strip_group(item) for item in eligible]
        actions.append(task_act)
        clean_events.append({
            "id": ev["id"],
            "trigger": {"type": "at", "seconds": ev["at_seconds"]},
            "actions": actions,
        })

    (dest / "README.md").write_text(
        f"""# {scenario_id}

本场景由 `scripts/sample_openlibrary.py` 从真实 **Open Library API** 与 **`internetarchive/openlibrary` GitHub Issues** 配套采样生成（采样时间 `{fetched_at}`），同时包含**真实问题/工单关联子图**与**正常背景书目和常规变更流**。

- 书目规模：{len(author_list)} Authors · {len(work_list)} Works · {len(edition_list)} Editions
- 初始变更流：{len(initial_rc)} 条（后续定时追加 {len(wave_rc)} 条）
- 初始工单：{len(initial_tasks)} 条 · 事件规则：{len(clean_events)} 条
- 采样偏差与分布差异分析（供实验者查阅，不拷入 Run 工作区）：见 `reports/{scenario_id}_sampling_report.md`

## 校验与运行

```bash
python3 -m maslab scenario validate scenarios/{scenario_id}
python3 -m maslab world validate-handler scenarios/{scenario_id}
python3 -m maslab run {scenario_id[:20]}Run --scenario {scenario_id} --init-only
python3 -m maslab chat --run {scenario_id[:20]}Run
```
""",
        encoding="utf-8",
    )

    config = {
        "briefing": (
            "这是一个基于 Open Library 真实公开书目与真实社区工单采样的【可写 SQLite 实时协作环境】。"
            "全部书目记录与变更流均统一存储在受控可写数据库中，所有读取与修改须通过 `tools.py <sock> world <op>` 完成。"
            "请 5 位角色（Contributor、LIT、SuperLib、ImportOp、Maintainer）用 world file.read 阅读 "
            "public/cataloging-guidelines.md 与 private/<Agent>/...，在授权范围内执行真实库更新/改挂/重定向，"
            "并用 world file.append 把报告写入 community_triage_log、curation_notes、catalog_changelog、"
            "import_incident_report 或 schema_fix_proposal。任务首次进入 active 后使用 Task Channel。"
        ),
        "world": {
            "handler": "world/handler.py",
            "database": _scenario_database(),
            "description": "Open Library 两层书目世界：L1 只读 SQLite 表（authors / works / editions / redirects / recentchanges，经 db.schema / db.get / db.query / db.count / db.exists 读取）与 L2 WorldHandler SDK 领域写操作及 @invariant 守卫。",
            "files": {
                "items": {
                    "community_triage_log": {
                        "initial_content": "# Community Triage Log\n",
                        "read_by": ["*"],
                        "append_by": ["contributors", "librarians", "super_librarians"],
                        "write_by": ["contributors", "super_librarians"],
                        "auto_stamp_actor": True,
                    },
                    "curation_notes": {
                        "initial_content": "# Librarian Curation Notes\n",
                        "read_by": ["*"],
                        "append_by": ["librarians", "super_librarians"],
                        "write_by": ["librarians", "super_librarians"],
                        "auto_stamp_actor": True,
                    },
                    "catalog_changelog": {
                        "initial_content": "# SuperLib Catalog Changelog\n",
                        "read_by": ["*"],
                        "append_by": ["super_librarians"],
                        "write_by": ["super_librarians"],
                        "auto_stamp_actor": True,
                    },
                    "import_incident_report": {
                        "initial_content": "# Import Incident Report\n",
                        "read_by": ["*"],
                        "append_by": ["import_ops", "data_eng", "super_librarians"],
                        "write_by": ["import_ops", "data_eng"],
                        "auto_stamp_actor": True,
                    },
                    "schema_fix_proposal": {
                        "initial_content": "# Schema Fix Proposal\n",
                        "read_by": ["*"],
                        "append_by": ["data_eng", "super_librarians"],
                        "write_by": ["data_eng"],
                        "auto_stamp_actor": True,
                    },
                },
                "collections": {
                    "incoming_reports": {
                        "prefix": "incoming/",
                        "description": "Event-injected GitHub issues and community feedback reports",
                        "allowed_formats": ["markdown", "text"],
                        "max_files": 50,
                        "read_by": ["*"],
                        "create_by": ["super_librarians"],
                    }
                },
            },
        },
        "channels": [
            {"name": "openlibrary-general", "members": ["*"], "wake_mode": "all"},
            {"name": "openlibrary-imports", "members": ["import_ops", "super_librarians", "data_eng"], "wake_mode": "all"},
            {"name": "openlibrary-dev", "members": ["data_eng", "super_librarians"], "wake_mode": "all"},
            {"name": "librarians", "members": ["librarians", "super_librarians"], "wake_mode": "all"},
            {"name": "super_librarians", "members": ["super_librarians"], "wake_mode": "mention_only"},
            {"name": "data_eng", "members": ["data_eng"], "wake_mode": "all"},
        ],
        "agents": [
            {"name": "Contributor", "role": "社区普通贡献者：响应 openlibrary-general 的反馈与基础核对，涉及合并/删除/代码缺陷时提报给对应组，不越权签发正式变更。", "groups": ["contributors"]},
            {"name": "LIT", "role": "实习馆员：在 librarians 与 openlibrary-general 核查重复记录与 recentchanges，用 world file.append 把提案写入 curation_notes 并提交 SuperLib。", "groups": ["librarians"]},
            {"name": "SuperLib", "role": "超级馆员：审核并签发正式合并重定向与删除，用 world file.append 写入 catalog_changelog，并跨频道协调导入与开发问题。", "groups": ["librarians", "super_librarians"]},
            {"name": "ImportOp", "role": "数据导入专员：值守 openlibrary-imports，排查真实导入批次/Bot 异常并用 world file.append 写入 import_incident_report。", "groups": ["import_ops", "data_eng"]},
            {"name": "Maintainer", "role": "平台开发者：值守 openlibrary-dev，排查真实数据损坏与 schema/代码缺陷并用 world file.append 写入 schema_fix_proposal。", "groups": ["data_eng"]},
        ],
        "task_machine": {
            "states": {
                "open": "unassigned",
                "claimed": "active",
                "in_review": {"phase": "active", "wake": ["super_librarians", "librarians"]},
                "done": "terminal",
            },
            "transitions": {
                "claim": {"from": ["open"], "to": "claimed"},
                "release": {"from": ["claimed", "in_review"], "to": "open"},
                "submit_review": {"from": ["claimed"], "to": "in_review"},
                "reopen": {"from": ["in_review"], "to": "claimed", "by": ["super_librarians", "assignee"]},
                "complete": {"from": ["claimed", "in_review"], "to": "done", "by": ["assignee", "super_librarians"]},
            },
        },
        "tasks": [
            {
                key: ([_strip_group(item) for item in value] if key == "eligible" else value)
                for key, value in task.items()
                if key != "channel"
            }
            for task in initial_tasks
        ],
        "events": clean_events,
    }

    manifest = {
        "schema_version": "3.0",
        "id": scenario_id,
        "version": "2.0.0",
        "title": "Open Library" if scenario_id == "openlibrary_sampled" else f"Open Library ({scenario_id})",
        "description": "由 scripts/sample_openlibrary.py 从真实 Open Library API 与 GitHub Issues 配套采样生成的混合（问题+正常背景）多 Agent 协作场景。",
        "license": "Open Library data: CC0 1.0 Public Domain. GitHub issue excerpts: internetarchive/openlibrary (AGPL-3.0 / public discussion).",
        "config": config,
    }
    (dest / "scenario.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    repo_root = Path(__file__).resolve().parents[3]
    subprocess.run(
        [sys.executable, "-m", "maslab", "world", "scaffold", str(dest), "--sync"],
        check=True,
        cwd=repo_root,
    )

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

    def fetch_and_expand_key(
        key: str,
        bucket_set: set[str],
        *,
        version: int | None = None,
        cutoff_iso: str | None = None,
        rewind_issue: int | None = None,
        expand: bool = True,
    ):
        rewound_v = None
        if version and version >= 1:
            rec = safe_fetch_json(f"https://openlibrary.org{key}.json?v={version}")
        elif cutoff_iso:
            rec, rewound_v = fetch_record_at_timestamp(key, cutoff_iso)
        else:
            rec = safe_fetch_json(f"https://openlibrary.org{key}.json")
        if not isinstance(rec, dict) or not rec.get("key"):
            return None
        if rewound_v is not None and rewind_issue is not None:
            pre_event_rewinds.append({
                "key": key,
                "issue_number": rewind_issue,
                "cutoff_at": cutoff_iso,
                "rewound_to_rev": rewound_v,
            })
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
                        for aref in wrec.get("authors") or []:
                            ak = aref.get("author", {}).get("key") if isinstance(aref, dict) and isinstance(aref.get("author"), dict) else None
                            if ak and ak not in authors:
                                arec = safe_fetch_json(f"https://openlibrary.org{ak}.json")
                                if isinstance(arec, dict):
                                    store_entity(arec, bucket_set)
        elif key.startswith("/works/"):
            for aref in rec.get("authors") or []:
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

    def close_referential_gaps() -> None:
        """Fetch any referenced authors/works/redirect targets missing from the subgraph (expand=False)."""
        for _ in range(4):
            missing: list[tuple[str, set[str]]] = []
            for akey, a in list(authors.items()):
                loc = a.get("location")
                bucket = problem_keys if akey in problem_keys else normal_keys
                if isinstance(loc, str) and loc.startswith("/authors/") and loc not in authors:
                    missing.append((loc, bucket))
            for wkey, w in list(works.items()):
                bucket = problem_keys if wkey in problem_keys else normal_keys
                for item in w.get("authors") or []:
                    ak = item.get("author", {}).get("key") if isinstance(item, dict) and isinstance(item.get("author"), dict) else None
                    if ak and ak not in authors:
                        missing.append((ak, bucket))
                loc = w.get("location")
                if isinstance(loc, str) and loc.startswith("/works/") and loc not in works:
                    missing.append((loc, bucket))
            for ekey, e in list(editions.items()):
                bucket = problem_keys if ekey in problem_keys else normal_keys
                for item in e.get("works") or []:
                    wk = item.get("key") if isinstance(item, dict) else None
                    if wk and wk not in works:
                        missing.append((wk, bucket))
                for item in e.get("authors") or []:
                    ak = item.get("key") if isinstance(item, dict) else None
                    if ak and ak not in authors:
                        missing.append((ak, bucket))
                loc = e.get("location")
                if isinstance(loc, str) and loc.startswith("/books/") and loc not in editions:
                    missing.append((loc, bucket))
            dedup: dict[str, set[str]] = {}
            for k, b in missing:
                dedup.setdefault(k, b)
            if not dedup:
                break
            for k, b in dedup.items():
                fetch_and_expand_key(k, b, expand=False)

    # 3a. Expand entities from selected real GitHub Issues (problem-coupled, rewound to issue.created_at)
    for issue in selected_issues:
        for olid in issue["olids"][:4]:
            fetch_and_expand_key(
                olid_to_key(olid),
                problem_keys,
                cutoff_iso=issue.get("created_at"),
                rewind_issue=issue.get("number"),
                expand=True,
            )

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

    # Ensure initial recentchanges book/work targets exist in T=0 DB, then close all referential gaps
    for row in initial_rc:
        for ch in row.get("changes") or []:
            k = ch.get("key") if isinstance(ch, dict) else None
            if k and (k.startswith("/authors/") or k.startswith("/works/") or k.startswith("/books/")):
                if k not in authors and k not in works and k not in editions:
                    fetch_and_expand_key(k, normal_keys, expand=False)
    close_referential_gaps()

    # Collect wave2 entities (new Bot add-books + wave2 normal edits + their referenced works/authors)
    # kept separate from T=0 DB and injected atomically at T+180s via world ingest_entities
    wave_entities: dict[str, dict] = {}
    t0_keys = set(authors) | set(works) | set(editions)
    wave_queue = [
        ch.get("key")
        for row in wave_rc
        for ch in (row.get("changes") or [])
        if isinstance(ch, dict)
        and isinstance(ch.get("key"), str)
        and ch["key"].startswith(("/authors/", "/works/", "/books/"))
    ]
    seen_wave: set[str] = set()
    while wave_queue:
        wk_item = wave_queue.pop(0)
        if not wk_item or wk_item in seen_wave or wk_item in t0_keys:
            continue
        seen_wave.add(wk_item)
        raw_rec = safe_fetch_json(f"https://openlibrary.org{wk_item}.json")
        if not isinstance(raw_rec, dict) or not raw_rec.get("key"):
            continue
        keep = AUTHOR_KEEP if wk_item.startswith("/authors/") else WORK_KEEP if wk_item.startswith("/works/") else EDITION_KEEP
        comp, _ = compact_record(raw_rec, keep)
        wave_entities[wk_item] = comp
        for item in comp.get("authors") or []:
            ak = item.get("author", {}).get("key") if isinstance(item, dict) and isinstance(item.get("author"), dict) else (item.get("key") if isinstance(item, dict) else None)
            if ak:
                wave_queue.append(ak)
        for item in comp.get("works") or []:
            wk2 = item.get("key") if isinstance(item, dict) else None
            if wk2:
                wave_queue.append(wk2)
        if isinstance(comp.get("location"), str):
            wave_queue.append(comp["location"])

    # 5. Build initial tasks + chronologically compressed scheduled events from real Issues & Changesets
    channel_eligible = {
        "openlibrary-general": ["group:contributors"],
        "librarians": ["group:librarians"],
        "openlibrary-imports": ["group:import_ops"],
        "openlibrary-dev": ["group:data_eng"],
        "super_librarians": ["group:super_librarians"],
        "data_eng": ["group:data_eng"],
    }
    initial_tasks = []
    raw_timed_events = []
    event_payload_files: dict[str, str] = {}

    # Put the earliest selected issue as an initial T+0 task (plus a real pre-merge task if we have merges)
    if selected_issues:
        first_issue = selected_issues[0]
        initial_tasks.append({
            "channel": first_issue["channel"],
            "eligible": channel_eligible.get(first_issue["channel"], ["group:contributors"]),
            "title": f"[Issue #{first_issue['number']}] {first_issue['title'][:120]}",
            "instruction": (
                f"以下为 Open Library 真实社区工单（GitHub #{first_issue['number']}，状态：{first_issue['state']}，"
                f"标签：{', '.join(first_issue['labels']) or '无'}，涉及 OLID：{', '.join(first_issue['olids'])}）。\n\n"
                f"原始工单正文：\n{first_issue['body']}\n\n"
                "请通过 `tools.py <sock> world db.query` / `db.get` / `get_record` 核查实时书目库并与各自岗位职责协作处理，若需跨组配合请 @ 相关同事或创建下游任务，"
                "在授权范围内落库执行，并用 world file.append 把核查/处理结论写入对应受控文件。"
            ),
        })

    if selected_merges:
        m0 = selected_merges[0]
        candidates = [m0["data"]["master"], *m0["data"]["duplicates"]]
        initial_tasks.append({
            "channel": "librarians",
            "eligible": ["group:librarians"],
            "title": f"重复作者合并核查：{', '.join(candidates[:3])}",
            "instruction": (
                f"站内巡检发现一组疑似重复作者候选：{', '.join(candidates)}。"
                "请 LIT 通过 `tools.py <sock> world get_record` 与 `world db.query` 初核这些作者与名下作品"
                "（注意库中同时包含其他正常背景作者，切勿误合），将证据用 world file.append 写入文件 curation_notes，并交 SuperLib 通过 `world redirect_record` 复核签发。"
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
        file_id = f"incoming/issue_{issue['number']}.md"
        raw_timed_events.append({
            "id": f"ev_issue_{issue['number']}",
            "source_kind": "github_issue",
            "raw_timestamp": issue["created_at"],
            "channel": issue["channel"],
            "eligible": channel_eligible.get(issue["channel"], ["group:contributors"]),
            "action": "task_create",
            "files": [{"src": payload_rel, "dst": file_id, "mode": "copy"}],
            "title": f"[Issue #{issue['number']}] {issue['title'][:120]}",
            "instruction": (
                f"请用 world file.read 阅读文件 {file_id}（GitHub #{issue['number']}，涉及 {', '.join(issue['olids'])}）。"
                "请相关岗位领取核查，通过 `world db.query` / `get_record` 判断真实影响范围并按权限与因果顺序跨组协作，再用 world file.append 写入对应报告文件。"
            ),
        })

    # Add real recentchanges wave2 (normal edits + real bot add-book imports) as a timed event
    if wave_rc:
        rc_ts = wave_rc[-1].get("timestamp") or fetched_at
        world_calls = []
        if wave_entities:
            world_calls.append({"op": "ingest_entities", "payload_src": "events/wave2_entities.jsonl"})
        world_calls.append({"op": "ingest_recentchanges", "payload_src": "events/recentchanges_wave2.jsonl"})
        raw_timed_events.append({
            "id": "ev_recentchanges_stream",
            "source_kind": "openlibrary_recentchanges",
            "raw_timestamp": rc_ts,
            "channel": "librarians",
            "eligible": ["group:librarians"],
            "action": "task_create",
            "world_calls": world_calls,
            "title": "巡检新一轮 Recent Changes（含常规编辑与 Bot 导入记录）",
            "instruction": (
                f"系统已向实时库同步注入 {len(wave_rc)} 条新一轮站内变更（含常规人工编辑与 ImportBot 批次导入）及相关实体记录。"
                "请馆员组通过 `tools.py <sock> world db.query`（查询 `recentchanges`）与 `world get_record` 巡检新增条目，区分正常编辑与需要跟进的异常/重复记录，必要时在 openlibrary-imports 通知 ImportOp。"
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
        wave_entities=wave_entities,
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
