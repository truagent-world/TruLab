import json
from pathlib import Path
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sample_openlibrary as sampler
from maslab.app.scenario import load_scenario


class OpenLibrarySamplerTests(unittest.TestCase):
    def test_filter_self_contained_issues_tracks_exact_drop_reasons(self):
        raw = [
            {"number": 1, "pull_request": {}, "title": "PR OL1W", "body": ""},
            {"number": 2, "title": "No OLID here", "body": "Just a general UI suggestion"},
            {"number": 3, "title": "With screenshot OL12W", "body": "See ![bug](https://example.com/a.png)"},
            {"number": 4, "state": "open", "created_at": "2026-11-24T05:00:00Z",
             "labels": [{"name": "Theme: Importing"}], "title": "Bad bwb date OL20652399W",
             "body": "Edition OL29371931M has year 2098."},
            {"number": 4, "state": "open", "created_at": "2026-11-24T05:00:00Z",
             "labels": [{"name": "Affects: Data"}], "title": "Duplicate number", "body": "OL20652399W"},
        ]
        kept, stats = sampler.filter_self_contained_issues(raw)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["number"], 4)
        self.assertEqual(kept[0]["channel"], "openlibrary-imports")
        self.assertEqual(kept[0]["olids"], ["OL20652399W", "OL29371931M"])
        self.assertEqual(stats, {
            "raw_total": 5, "dropped_pr": 1, "dropped_no_olid": 1,
            "dropped_image_dependent": 1, "dropped_duplicate_number": 1, "retained": 1,
        })

    def test_truncate_at_line_boundary_and_route_issue_channel(self):
        long_text = "Header\nOL1000W\nOL2000W\nOL3000W\n"
        cut, flag = sampler.truncate_text_at_line_boundary(long_text + "X" * 200, max_chars=75)
        self.assertTrue(flag)
        self.assertNotIn("OL3000W\nX", cut)
        self.assertIn("truncated at line boundary", cut)

        # Dev bugs route to openlibrary-dev even if body mentions import
        self.assertEqual(
            sampler.route_issue_channel({
                "labels": [{"name": "Theme: Editing"}, {"name": "Affects: Data"}],
                "title": "Prevent edits that leave a record's page unable to open",
                "body": "Sometimes bad imports trigger it too.",
            }),
            "openlibrary-dev",
        )
        # Staff picks / Subjects route to openlibrary-general even if body mentions archive.org / bot
        self.assertEqual(
            sampler.route_issue_channel({
                "labels": [{"name": "Module: Carousels"}, {"name": "Theme: Subjects"}],
                "title": "Move all staff picks into Books we love",
                "body": "Use a bot account to add Open Library Staff Picks.",
            }),
            "openlibrary-general",
        )
        # Import issues route to openlibrary-imports
        self.assertEqual(
            sampler.route_issue_channel({
                "labels": [{"name": "Module: Import"}, {"name": "Bot Request"}],
                "title": "133 editions dated 2098 from bwb imports",
                "body": "ImportBot batch fix.",
            }),
            "openlibrary-imports",
        )

    def test_compress_timeline_preserves_order_and_computes_metrics(self):
        events = [
            {"id": "e3", "source_kind": "rc", "raw_timestamp": "2026-11-26T08:00:00Z", "channel": "librarians"},
            {"id": "e1", "source_kind": "issue", "raw_timestamp": "2026-11-24T08:00:00Z", "channel": "openlibrary-imports"},
            {"id": "e2", "source_kind": "issue", "raw_timestamp": "2026-11-25T08:00:00Z", "channel": "openlibrary-dev"},
        ]
        for mode in ("linear", "log_blend"):
            mapped, metrics = sampler.compress_timeline(events, start_seconds=60.0, end_seconds=180.0, mode=mode)
            self.assertEqual([e["id"] for e in mapped], ["e1", "e2", "e3"])
            self.assertEqual(mapped[0]["at_seconds"], 60.0)
            self.assertEqual(mapped[-1]["at_seconds"], 180.0)
            self.assertGreater(mapped[1]["at_seconds"], 60.0)
            self.assertLess(mapped[1]["at_seconds"], 180.0)
            self.assertGreater(metrics["compression_ratio"], 100.0)

    def test_build_scenario_package_and_diff_report_validates_cleanly(self):
        authors = {
            "/authors/OL1A": {"key": "/authors/OL1A", "type": {"key": "/type/author"}, "name": "Author A", "revision": 5},
            "/authors/OL2A": {"key": "/authors/OL2A", "type": {"key": "/type/author"}, "name": "Normal Author", "revision": 3},
        }
        works = {
            "/works/OL1W": {"key": "/works/OL1W", "type": {"key": "/type/work"}, "title": "Problem Work",
                            "authors": [{"author": {"key": "/authors/OL1A"}}], "revision": 2},
            "/works/OL2W": {"key": "/works/OL2W", "type": {"key": "/type/work"}, "title": "Normal Work",
                            "authors": [{"author": {"key": "/authors/OL2A"}}, {"author": {"key": "/authors/OL999A"}}], "revision": 4},
        }
        editions = {
            "/books/OL1M": {"key": "/books/OL1M", "type": {"key": "/type/edition"}, "title": "Problem Ed",
                            "works": [{"key": "/works/OL1W"}], "publish_date": "2098", "revision": 1},
            "/books/OL2M": {"key": "/books/OL2M", "type": {"key": "/type/edition"}, "title": "Normal Ed",
                            "works": [{"key": "/works/OL2W"}], "publish_date": "2020", "revision": 1},
        }
        diff = sampler.compute_distribution_diff(
            authors=authors, works=works, editions=editions,
            problem_keys={"/authors/OL1A", "/works/OL1W", "/books/OL1M"},
            normal_keys={"/authors/OL2A", "/works/OL2W", "/books/OL2M"},
            pre_event_rewinds=[{"key": "/authors/OL1A", "changeset_id": "rc1", "rewound_to_rev": 4}],
            issue_filter_stats={"raw_total": 10, "dropped_pr": 1, "dropped_no_olid": 5, "dropped_image_dependent": 1, "dropped_duplicate_number": 0, "retained": 3},
            timeline_metrics={"mode": "log_blend", "event_count": 1, "raw_t_min": "2026-11-25T00:00:00Z", "raw_t_max": "2026-11-26T00:00:00Z",
                              "raw_span_seconds": 86400.0, "compressed_span_seconds": 120.0, "compression_ratio": 720.0,
                              "raw_gaps_seconds": [], "compressed_gaps_seconds": [], "schedule_mapping": []},
            rc_normal_count=8, rc_anomalous_count=2, stripped_ip_count=4,
            truncation_counts={"subjects_truncated": 0, "description_truncated": 0},
            expansion_caps={"max_works_per_author": 3, "max_editions_per_work": 3, "normal_seed_entities": 2},
        )
        # Verify mixed normal + problem accounting and dangling reference detection (OL999A)
        self.assertEqual(diff["signal_to_noise_enrichment"]["all_entities"]["problem_coupled"], 3)
        self.assertEqual(diff["signal_to_noise_enrichment"]["all_entities"]["normal_background"], 3)
        self.assertEqual(diff["subgraph_truncation_and_clustering"]["dangling_references_outside_subgraph"]["authors"], 1)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest, report_md = sampler.build_scenario_package(
                scenario_id="ol_unit_sample",
                dest_root=root / "scenarios",
                report_dir=root / "scenarios/ol_unit_sample/reports",
                fetched_at="2026-11-26T08:00:00Z",
                authors=authors, works=works, editions=editions,
                initial_rc=[{"id": "1", "kind": "edit-book"}],
                wave_rc=[{"id": "2", "kind": "add-book"}],
                initial_tasks=[{"channel": "openlibrary-imports", "title": "Check OL1M", "instruction": "Inspect OL1M"}],
                scheduled_events_raw=[{
                    "id": "ev_rc", "at_seconds": 60.0, "action": "task_create", "channel": "librarians",
                    "world_calls": [{"op": "ingest_recentchanges", "payload_src": "events/recentchanges_wave2.jsonl"}],
                    "title": "Inspect RC", "instruction": "Check new changes via world list_changes.",
                }],
                event_payload_files={},
                diff=diff,
                ground_truth={"issues": [], "merges": [], "problem_entity_keys": ["/books/OL1M"], "normal_background_keys": ["/books/OL2M"]},
                wave_entities={"/books/OL3M": {"key": "/books/OL3M", "type": {"key": "/type/edition"}, "title": "Wave Ed", "revision": 1}},
            )
            config, fingerprint = load_scenario(dest)
            self.assertTrue(fingerprint)
            self.assertIn("world", config)
            self.assertTrue((dest / "world/openlibrary.sqlite").is_file())
            self.assertTrue((dest / "world/handler.py").is_file())
            self.assertTrue((dest / "events/wave2_entities.jsonl").is_file())
            self.assertTrue((dest / "channels/openlibrary-general/output/README.md").is_file())
            self.assertFalse((dest / "public/catalog").exists())
            self.assertEqual(len(config["events"]), 1)
            self.assertEqual(config["events"][0]["trigger"], {"type": "at", "seconds": 60.0})
            self.assertTrue(report_md.is_file())
            self.assertTrue((dest / "reports/ol_unit_sample_sampling_report.json").is_file())


if __name__ == "__main__":
    unittest.main()
