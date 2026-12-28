#!/usr/bin/env python3
"""Tests for capability_evidence.py — banding + aggregation unit tests.

Run: python3 -m unittest test_capability_evidence -v  (from team-health/scripts)
Pure-function coverage only; idle-balance and DM sources are exercised by QA
gate t_79f37f4f against the live board, not here.
"""

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import capability_evidence as ce


def run(task_id, outcome, status=None, started=0):
    return {"task_id": task_id, "outcome": outcome,
            "status": status if status is not None else outcome,
            "started_at": started}


class TestClassifyOutcome(unittest.TestCase):
    def test_success_outcomes(self):
        for o in ("completed", "review_requested"):
            self.assertEqual(ce.classify_outcome(o), "success")

    def test_failure_outcomes(self):
        for o in ("crashed", "timed_out", "gave_up", "changes_requested"):
            self.assertEqual(ce.classify_outcome(o), "failure")

    def test_neutral_and_unknown(self):
        for o in ("blocked", "rate_limited", "reclaimed", "running", "", None, "weird_value"):
            self.assertEqual(ce.classify_outcome(o), "neutral")

    def test_effective_outcome_uses_status_fallback(self):
        row = {"task_id": "t1", "outcome": None, "status": "crashed"}
        self.assertEqual(ce.effective_outcome(row), "failure")
        row2 = {"task_id": "t1", "outcome": "", "status": "BLOCKED"}
        self.assertEqual(ce.effective_outcome(row2), "neutral")
        row3 = {"task_id": "t1", "outcome": "completed", "status": "running"}
        self.assertEqual(ce.effective_outcome(row3), "success")  # outcome wins


class TestBandRatio(unittest.TestCase):
    def test_no_evidence_is_none(self):
        self.assertIsNone(ce.band_ratio(0, 0))

    def test_green_threshold_boundary(self):
        self.assertEqual(ce.band_ratio(8, 10), "green")   # exactly 0.80
        self.assertEqual(ce.band_ratio(4, 5), "green")

    def test_yellow_band(self):
        self.assertEqual(ce.band_ratio(7, 10), "yellow")  # 0.70
        self.assertEqual(ce.band_ratio(5, 10), "yellow")  # exactly 0.50
        self.assertEqual(ce.band_ratio(2, 4), "yellow")

    def test_red_band(self):
        self.assertEqual(ce.band_ratio(4, 9), "red")      # 0.44
        self.assertEqual(ce.band_ratio(0, 3), "red")


class TestCompletionStats(unittest.TestCase):
    def test_final_outcome_per_task_and_neutral_exclusion(self):
        rows = [
            run("tA", "crashed"), run("tA", "completed"),   # final: success
            run("tB", "gave_up"),                            # final: failure
            run("tC", "blocked"),                            # final: neutral
        ]
        stats = ce.completion_stats(rows)
        self.assertEqual(stats["tasks"], 3)
        self.assertEqual((stats["final_success"], stats["final_failure"], stats["final_neutral"]),
                         (1, 1, 1))
        # ratio for banding excludes neutral entirely: 1 success / 1 failure = 0.50
        self.assertEqual(ce.band_ratio(stats["final_success"],
                                       stats["final_success"] + stats["final_failure"]), "yellow")

    def test_run_counts(self):
        rows = [run("tA", "crashed"), run("tA", "completed"), run("tB", "timed_out")]
        stats = ce.completion_stats(rows)
        self.assertEqual(stats["run_success"], 1)
        self.assertEqual(stats["run_failure"], 2)


class TestFirstPass(unittest.TestCase):
    def test_clean_vs_reworked(self):
        rows = [
            run("tA", "crashed"), run("tA", "completed"),   # rework before first success
            run("tB", "completed"),                          # clean
            run("tC", "blocked"), run("tC", "timed_out"),    # failure precedes success
            run("tC", "review_requested"),                   # blocked wait is neutral
            run("tD", "gave_up"),                            # no success: excluded from denominator
            run("tE", "completed"), run("tE", "crashed"),    # first success clean; later failure irrelevant
        ]
        fp = ce.first_pass_stats(rows)
        self.assertEqual(fp["first_pass_successful"], 4)   # tA, tB, tC, tE reached success
        self.assertEqual(fp["first_pass_clean"], 2)         # tB, tE only
        self.assertEqual(ce.band_ratio(fp["first_pass_clean"], fp["first_pass_successful"]), "yellow")

    def test_blocked_wait_is_not_rework(self):
        rows = [run("tA", "blocked"), run("tA", "completed")]
        fp = ce.first_pass_stats(rows)
        self.assertEqual((fp["first_pass_clean"], fp["first_pass_successful"]), (1, 1))


class TestOverallStatus(unittest.TestCase):
    def test_all_green(self):
        self.assertEqual(ce.overall_status(["green", "green"]), "green")

    def test_any_red_or_yellow_caps_at_yellow(self):
        # Card spec caps status at green|yellow — red metrics still show up.
        self.assertEqual(ce.overall_status(["green", "red"]), "yellow")
        self.assertEqual(ce.overall_status(["green", "yellow"]), "yellow")

    def test_empty_metrics_is_yellow(self):
        self.assertEqual(ce.overall_status([]), "yellow")


class TestEndToEndSqlite(unittest.TestCase):
    """Query path against a real (temp) kanban DB, incl. window filtering."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = Path(self.tmp) / "kanban.db"
        con = sqlite3.connect(self.db)
        con.execute("""CREATE TABLE task_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT, profile TEXT, status TEXT, outcome TEXT, started_at INTEGER)""")
        now = 1_797_000_000  # deterministic "now"
        rows = [
            ("tA", "node-2", "crashed", "crashed", now - 86400),        # in window
            ("tA", "node-2", "done", "completed", now - 3600),          # in window
            ("tB", "node-2", "done", "completed", now - 7200),          # in window
            ("old", "node-2", "crashed", "crashed", now - 20 * 86400),  # outside window
        ]
        con.executemany("INSERT INTO task_runs(task_id,profile,status,outcome,started_at)"
                        " VALUES (?,?,?,?,?)", rows)
        con.commit()
        con.close()
        self.con = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        self.con.row_factory = sqlite3.Row

    def test_window_filter_and_aggregation(self):
        rows = ce.run_rows(self.con, "node-2", cutoff := 1_797_000_000 - 14 * 86400)
        self.assertEqual([r["task_id"] for r in rows], ["tA", "tA", "tB"])  # old run filtered
        stats = ce.completion_stats(rows)
        self.assertEqual((stats["tasks"], stats["final_success"]), (2, 2))
        self.assertEqual(ce.band_ratio(stats["final_success"],
                                       stats["final_success"] + stats["final_failure"]), "green")

    def test_profile_isolates(self):
        self.assertEqual(ce.run_rows(self.con, "node-1", 0), [])


class TestFixture(unittest.TestCase):
    """Golden fixture: expected detail/metrics/status for synthetic history."""

    def setUp(self):
        self.fx = json.loads((SCRIPT_DIR / "fixtures" / "capability_evidence_sample.json").read_text())
        self.runs = [dict(r) for r in self.fx["input"]["runs"]]

    def test_detail_matches_fixture(self):
        stats = ce.completion_stats(self.runs)
        fp = ce.first_pass_stats(self.runs)
        detail = dict(stats)
        detail.update(fp)
        self.assertEqual(detail, self.fx["expected"]["detail"])

    def test_metrics_and_status_match_fixture(self):
        stats = ce.completion_stats(self.runs)
        fp = ce.first_pass_stats(self.runs)
        metrics = {
            "completion": ce.band_ratio(stats["final_success"],
                                        stats["final_success"] + stats["final_failure"]),
            "first_pass": ce.band_ratio(fp["first_pass_clean"], fp["first_pass_successful"]),
        }
        self.assertEqual(metrics, self.fx["expected"]["metrics"])
        self.assertEqual(ce.overall_status(list(metrics.values())), self.fx["expected"]["status"])

    def test_document_conforms_to_router_contract(self):
        doc = ce.assemble_document("sample", 14, {"completion": "green"}, {}, "~/.hermes/kanban.db")
        result = doc["result"]
        self.assertEqual(set(result), {"metrics", "status"})
        for band in result["metrics"].values():
            self.assertIn(band, ("green", "yellow", "red"))  # string bands only
        self.assertIn(result["status"], ("green", "yellow"))  # card spec cap


if __name__ == "__main__":
    unittest.main(verbosity=2)