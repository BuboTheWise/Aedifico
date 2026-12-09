#!/usr/bin/env python3
"""Tests for check_capability.py — derive-on-demand capability scorer.

Tests run against a temporary kanban DB with controlled data, a
synthetic evidence directory, and deterministic timestamps.
"""

import json
import os
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest import TestCase, main

# Ensure the module is importable
import check_capability as scorer


class TestFreshnessDecay(TestCase):
    """Test freshness_decay linear decay logic."""

    def _ts(self, offset_hours: int) -> str:
        dt = datetime(2026, 12, 8, 0, 0, 0, tzinfo=timezone.utc) - timedelta(hours=offset_hours)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_fresh_evidence_returns_1(self):
        self.assertEqual(scorer.freshness_decay(self._ts(0), self._ts(0)), 1.0)

    def test_7_day_evidence_returns_1(self):
        self.assertEqual(scorer.freshness_decay(self._ts(168), self._ts(0)), 1.0)

    def test_14_day_evidence_returns_0(self):
        self.assertEqual(scorer.freshness_decay(self._ts(336), self._ts(0)), 0.0)

    def test_intermediate_decay(self):
        # 252h = halfway between 168h and 336h
        decay = scorer.freshness_decay(self._ts(252), self._ts(0))
        self.assertGreater(decay, 0.0)
        self.assertLessEqual(decay, 1.0)

    def test_bad_timestamp_returns_0(self):
        self.assertEqual(scorer.freshness_decay("not-a-date", self._ts(0)), 0.0)


class TestComputeComponentScores(TestCase):
    """Test component score computation with synthetic evidence."""

    def test_completion_from_verdicts(self):
        """Green=1.0, Yellow=0.5, Red=0.0 averaged across evidence."""
        evidence = [
            {"scope": "workflow-efficiency", "check": "task-completion-rate",
             "result": {"status": "green"}},
            {"scope": "workflow-efficiency", "check": "task-completion-rate",
             "result": {"status": "yellow"}},
            {"scope": "workflow-efficiency", "check": "task-completion-rate",
             "result": {"status": "red"}},
        ]
        scores = scorer.compute_component_scores(
            "test-profile", evidence, [], [], scorer.DEFAULT_WEIGHTS)
        self.assertEqual(scores["completion"], 0.5)

    def test_no_completion_evidence_defaults_half(self):
        evidence = []
        scores = scorer.compute_component_scores(
            "test-profile", evidence, [], [], scorer.DEFAULT_WEIGHTS)
        self.assertEqual(scores["completion"], 0.5)

    def test_communication_defaults_half(self):
        evidence = []
        scores = scorer.compute_component_scores(
            "test-profile", evidence, [], [], scorer.DEFAULT_WEIGHTS)
        self.assertEqual(scores["communication"], 0.5)

    def test_recall_defaults_half(self):
        evidence = []
        scores = scorer.compute_component_scores(
            "test-profile", evidence, [], [], scorer.DEFAULT_WEIGHTS)
        self.assertEqual(scores["recall"], 0.5)

    def test_liveness_no_evidence_assumed_alive(self):
        evidence = []
        scores = scorer.compute_component_scores(
            "test-profile", evidence, [], [], scorer.DEFAULT_WEIGHTS)
        self.assertEqual(scores["liveness"], 1.0)

    def test_infra_isolation_content_issues(self):
        """Content outcomes (blocked, changes_requested) reduce isolation."""
        runs = [
            {"profile": "test-profile", "outcome": "blocked", "task_id": "t1",
             "started_at": 0, "task_title": "x"},
            {"profile": "test-profile", "outcome": "completed", "task_id": "t2",
             "started_at": 0, "task_title": "x"},
            {"profile": "test-profile", "outcome": "completed", "task_id": "t3",
             "started_at": 0, "task_title": "x"},
        ]
        evidence = []
        scores = scorer.compute_component_scores(
            "test-profile", evidence, runs, [], scorer.DEFAULT_WEIGHTS)
        # 1 content issue / 3 total = 0.333; 1 - 0.333 = 0.667
        self.assertEqual(scores["infra_isolation"], round(2 / 3, 4))

    def test_infra_isolation_crash_does_not_penalize(self):
        """Infra outcomes (crashed) do NOT reduce isolation score."""
        runs = [
            {"profile": "test-profile", "outcome": "crashed", "task_id": "t1",
             "started_at": 0, "task_title": "x"},
            {"profile": "test-profile", "outcome": "completed", "task_id": "t2",
             "started_at": 0, "task_title": "x"},
        ]
        evidence = []
        scores = scorer.compute_component_scores(
            "test-profile", evidence, runs, [], scorer.DEFAULT_WEIGHTS)
        # 0 content / 2 total = 0; 1 - 0 = 1.0
        self.assertEqual(scores["infra_isolation"], 1.0)

    def test_infra_isolation_no_runs_defaults_1(self):
        evidence = []
        scores = scorer.compute_component_scores(
            "test-profile", evidence, [], [], scorer.DEFAULT_WEIGHTS)
        self.assertEqual(scores["infra_isolation"], 1.0)


class TestComputeComposite(TestCase):
    """Test weighted composite calculation."""

    def test_perfect_scores(self):
        scores = {"completion": 1.0, "communication": 1.0, "recall": 1.0,
                   "liveness": 1.0, "infra_isolation": 1.0}
        composite = scorer.compute_composite(scores, scorer.DEFAULT_WEIGHTS, 1.0)
        self.assertEqual(composite, 1.0)

    def test_zero_scores(self):
        scores = {"completion": 0.0, "communication": 0.0, "recall": 0.0,
                   "liveness": 0.0, "infra_isolation": 0.0}
        composite = scorer.compute_composite(scores, scorer.DEFAULT_WEIGHTS, 1.0)
        self.assertEqual(composite, 0.0)

    def test_freshness_decay_applied(self):
        scores = {"completion": 1.0, "communication": 1.0, "recall": 1.0,
                   "liveness": 1.0, "infra_isolation": 1.0}
        composite = scorer.compute_composite(scores, scorer.DEFAULT_WEIGHTS, 0.5)
        self.assertEqual(composite, 0.5)

    def test_partial_weights(self):
        # Only completion weight matters
        weights = {"completion": 1.0}
        scores = {"completion": 1.0, "communication": 0.0, "recall": 0.0,
                   "liveness": 0.0, "infra_isolation": 0.0}
        composite = scorer.compute_composite(scores, weights, 1.0)
        self.assertEqual(composite, 1.0)


class TestDetermineQualified(TestCase):
    """Test qualification threshold decision."""

    def test_above_threshold(self):
        self.assertEqual(scorer.determine_qualified(0.5, 0.45), "qualified")

    def test_at_threshold(self):
        self.assertEqual(scorer.determine_qualified(0.45, 0.45), "qualified")

    def test_below_threshold(self):
        self.assertEqual(scorer.determine_qualified(0.44, 0.45), "unqualified")


class TestBuildEvidence(TestCase):
    """Test evidence schema construction."""

    def test_evidence_structure(self):
        evidence = scorer.build_evidence(
            "test-profile",
            {"completion": 0.8, "communication": 0.7, "recall": 0.6,
             "liveness": 0.9, "infra_isolation": 0.85},
            0.8, "qualified", 1.0, scorer.DEFAULT_WEIGHTS,
            "2026-12-08T00:00:00Z")
        self.assertEqual(evidence["profile"], "test-profile")
        self.assertEqual(evidence["scope"], scorer.SCOPE)
        self.assertEqual(evidence["check"], scorer.CHECK)
        self.assertIn("composite_score", evidence["result"]["metrics"])
        self.assertIn("qualified", evidence["result"]["metrics"])
        self.assertEqual(evidence["result"]["metrics"]["qualified"], "qualified")


class TestFetchTaskRuns(TestCase):
    """Integration test: fetch_recent_task_runs against real DB."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmpdir, "test_kanban.db")
        self.con = sqlite3.connect(self.db_path)
        self.con.row_factory = sqlite3.Row

        # Create schema
        self.con.executescript("""
            CREATE TABLE tasks (
                id TEXT, title TEXT, assignee TEXT, status TEXT,
                created_at INTEGER, started_at INTEGER,
                PRIMARY KEY (id)
            );
            CREATE TABLE task_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT, profile TEXT, outcome TEXT,
                started_at INTEGER, ended_at INTEGER,
                worker_pid INTEGER, error TEXT
            );
            CREATE TABLE task_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT, run_id INTEGER, kind TEXT,
                payload TEXT, created_at INTEGER
            );
        """)

        # Insert 5h ago (within window)
        now = int(time.time())
        recent = now - 5 * 3600  # 5h ago
        for i in range(10):
            self.con.execute(
                "INSERT INTO task_runs (task_id, profile, outcome, started_at) "
                "VALUES (?, ?, ?, ?)",
                (f"t_{i}", "test-profile", "completed", recent + i * 60))
            self.con.execute(
                "INSERT INTO tasks (id, title, assignee, status, created_at, "
                "started_at) VALUES (?, ?, ?, ?, ?, ?)",
                (f"t_{i}", f"Task {i}", "test-profile", "done", now, recent))

        # Insert 200h ago (outside 168h window)
        old = now - 200 * 3600
        for i in range(5):
            self.con.execute(
                "INSERT INTO task_runs (task_id, profile, outcome, started_at) "
                "VALUES (?, ?, ?, ?)",
                (f"t_old_{i}", "test-profile", "crashed", old))

        self.con.commit()

    def tearDown(self):
        self.con.close()
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_fetch_only_recent(self):
        runs = scorer.fetch_recent_task_runs(self.con, 168, limit=100)
        # Should return 10 recent, not the 5 old
        self.assertEqual(len(runs), 10)

    def test_fetch_limits(self):
        runs = scorer.fetch_recent_task_runs(self.con, 168, limit=5)
        self.assertEqual(len(runs), 5)

    def test_close_connection(self):
        # Verify connection is safe after fetch
        runs = scorer.fetch_recent_task_runs(self.con, 168)
        self.con.close()
        # Connection should be closed without error


class TestFetchBlockedEvents(TestCase):
    """Integration test: fetch_blocked_events against real DB."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmpdir, "test_kanban_events.db")
        self.con = sqlite3.connect(self.db_path)
        self.con.row_factory = sqlite3.Row

        self.con.executescript("""
            CREATE TABLE tasks (
                id TEXT, title TEXT, assignee TEXT, status TEXT,
                created_at INTEGER, started_at INTEGER,
                PRIMARY KEY (id)
            );
            CREATE TABLE task_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT, profile TEXT, outcome TEXT,
                started_at INTEGER, ended_at INTEGER,
                worker_pid INTEGER, error TEXT
            );
            CREATE TABLE task_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT, run_id INTEGER, kind TEXT,
                payload TEXT, created_at INTEGER
            );
        """)

        now = int(time.time())
        # 5h ago
        self.con.execute(
            "INSERT INTO task_events (task_id, kind, payload, created_at) "
            "VALUES (?, ?, ?, ?)",
            ("t_1", "blocked", '{"reason": "dependency"}', now - 5 * 3600))
        # 200h ago
        self.con.execute(
            "INSERT INTO task_events (task_id, kind, payload, created_at) "
            "VALUES (?, ?, ?, ?)",
            ("t_2", "blocked", '{"reason": "old"}', now - 200 * 3600))
        self.con.commit()

    def tearDown(self):
        self.con.close()
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_fetch_reduces_by_window(self):
        events = scorer.fetch_blocked_events(self.con, 168)
        self.assertEqual(len(events), 1)  # only the 5h-old one


class TestLoadEvidence(TestCase):
    """Test evidence directory scanning."""

    def test_loads_json_files(self):
        with tempfile.TemporaryDirectory() as td:
            team_dir = Path(td)
            evidence_dir = team_dir / "evidence"
            evidence_dir.mkdir()

            # Write a valid evidence file
            (evidence_dir / "test.json").write_text(json.dumps({
                "profile": "test-profile", "scope": "workflow-efficiency",
                "check": "task-completion-rate",
                "result": {"status": "green"},
                "time": "2026-12-08T00:00:00Z"
            }))

            # Write invalid JSON (should be skipped)
            (evidence_dir / "bad.json").write_text("not json")

            result = scorer.load_evidence(team_dir)
            self.assertEqual(len(result), 1)
            self.assertIn("test.json", result)

    def test_returns_empty_for_missing_dir(self):
        with tempfile.TemporaryDirectory() as td:
            result = scorer.load_evidence(Path(td))
            self.assertEqual(result, {})


class TestEvidenceGrouping(TestCase):
    """Test load_profile_evidence groups by profile."""

    def test_groups_correctly(self):
        with tempfile.TemporaryDirectory() as td:
            team_dir = Path(td)
            evidence_dir = team_dir / "evidence"
            evidence_dir.mkdir()

            (evidence_dir / "a.json").write_text(json.dumps({
                "profile": "profile-a", "scope": "memory",
                "check": "recall-consistency",
                "result": {"status": "green"}, "time": "2026-12-08T00:00:00Z"
            }))
            (evidence_dir / "b.json").write_text(json.dumps({
                "profile": "profile-a", "scope": "workflow-efficiency",
                "check": "task-completion-rate",
                "result": {"status": "yellow"}, "time": "2026-12-08T00:00:00Z"
            }))
            (evidence_dir / "c.json").write_text(json.dumps({
                "profile": "profile-b", "scope": "liveness",
                "check": "profile-heartbeat",
                "result": {"status": "green"}, "time": "2026-12-08T00:00:00Z"
            }))

            result = scorer.load_profile_evidence(team_dir)
            self.assertEqual(len(result["profile-a"]), 2)
            self.assertEqual(len(result["profile-b"]), 1)


if __name__ == "__main__":
    main()
