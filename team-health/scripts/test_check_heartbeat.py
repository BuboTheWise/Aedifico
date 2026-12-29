#!/usr/bin/env python3
"""Tests for check_heartbeat.py — profile liveness probe.

Tests run against a temporary kanban DB with controlled data,
synthetic session dumps, and deterministic timestamps.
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

# Ensure the module is importable (tests run from team-health/scripts/)
import check_heartbeat as hb


def _make_fake_db(db_path: str, profile: str, started_at_offset_hours: int) -> None:
    """Insert one task_runs row for `profile` with the given offset from now."""
    now = datetime.now(tz=timezone.utc)
    ts = now - timedelta(hours=started_at_offset_hours)
    con = sqlite3.connect(db_path)
    con.execute(
        "CREATE TABLE IF NOT EXISTS task_runs "
        "(rowid INTEGER PRIMARY KEY, profile TEXT, outcome TEXT, started_at INTEGER)"
    )
    con.execute(
        "INSERT INTO task_runs (profile, outcome, started_at) VALUES (?, ?, ?)",
        (profile, "completed", int(ts.timestamp())),
    )
    con.commit()
    con.close()


def _write_dump(session_dir: str, name: str, offset_hours: float) -> None:
    """Write a synthetic request_dump_*.json with the given mtime offset."""
    now = time.time()
    mtime = now - (offset_hours * 3600)
    dump = Path(session_dir) / name
    dump.write_text(json.dumps({"turn": "test", "content": "hello"}))
    os.utime(dump, (mtime, mtime))


class TestClassifyHeartbeat(TestCase):
    """Test verdict classification with all combinations."""

    def _make_now(self, offset_hours: int = 0) -> datetime:
        """Current time shifted by offset_hours for deterministic testing."""
        return datetime.now(tz=timezone.utc) - timedelta(hours=offset_hours)

    def test_green_run_and_turn(self):
        now = self._make_now(0)
        edge = now - timedelta(hours=hb.WINDOW_DEFAULT_HOURS)
        status, reason = hb.classify_heartbeat(
            last_run_ts=int(now.timestamp()),
            turns=[{"mtime": now.timestamp()}],
            evidence_files=[],
            window_hours=hb.WINDOW_DEFAULT_HOURS,
            now=now,
            window_edge=edge,
        )
        self.assertEqual(status, "green")
        self.assertIn("fresh", reason.lower())

    def test_green_run_and_evidence(self):
        now = self._make_now(0)
        edge = now - timedelta(hours=hb.WINDOW_DEFAULT_HOURS)
        status, reason = hb.classify_heartbeat(
            last_run_ts=int(now.timestamp()),
            turns=[],
            evidence_files=[{"mtime": now.timestamp()}],
            window_hours=hb.WINDOW_DEFAULT_HOURS,
            now=now,
            window_edge=edge,
        )
        self.assertEqual(status, "green")

    def test_yellow_run_stale(self):
        """Run exists but outside window → yellow."""
        now = self._make_now(0)
        stale_ts = int((now - timedelta(hours=hb.WINDOW_DEFAULT_HOURS + 24)).timestamp())
        edge = now - timedelta(hours=hb.WINDOW_DEFAULT_HOURS)
        status, reason = hb.classify_heartbeat(
            last_run_ts=stale_ts,
            turns=[],
            evidence_files=[],
            window_hours=hb.WINDOW_DEFAULT_HOURS,
            now=now,
            window_edge=edge,
        )
        self.assertEqual(status, "yellow")

    def test_yellow_turns_stale(self):
        """Run is fresh but turns outside window → yellow."""
        now = self._make_now(0)
        run_ts = int(now.timestamp())
        stale_turn = [{"mtime": (now - timedelta(hours=hb.WINDOW_DEFAULT_HOURS + 24)).timestamp()}]
        edge = now - timedelta(hours=hb.WINDOW_DEFAULT_HOURS)
        status, reason = hb.classify_heartbeat(
            last_run_ts=run_ts,
            turns=stale_turn,
            evidence_files=[],
            window_hours=hb.WINDOW_DEFAULT_HOURS,
            now=now,
            window_edge=edge,
        )
        self.assertEqual(status, "yellow")

    def test_red_no_data(self):
        """No runs, no turns, no evidence → red."""
        now = self._make_now(0)
        edge = now - timedelta(hours=hb.WINDOW_DEFAULT_HOURS)
        status, reason = hb.classify_heartbeat(
            last_run_ts=None,
            turns=[],
            evidence_files=[],
            window_hours=hb.WINDOW_DEFAULT_HOURS,
            now=now,
            window_edge=edge,
        )
        self.assertEqual(status, "red")

    def test_green_with_both_fresh(self):
        """Both run and turns fresh → still green (AND + OR logic)."""
        now = self._make_now(0)
        edge = now - timedelta(hours=hb.WINDOW_DEFAULT_HOURS)
        status, reason = hb.classify_heartbeat(
            last_run_ts=int(now.timestamp()),
            turns=[{"mtime": now.timestamp()}],
            evidence_files=[{"mtime": now.timestamp()}],
            window_hours=hb.WINDOW_DEFAULT_HOURS,
            now=now,
            window_edge=edge,
        )
        self.assertEqual(status, "green")

    def test_yellow_no_run_but_turns_stale(self):
        """No kanban runs, turns outside window → yellow (something found)."""
        now = self._make_now(0)
        stale_turn = [{"mtime": (now - timedelta(hours=500)).timestamp()}]
        edge = now - timedelta(hours=hb.WINDOW_DEFAULT_HOURS)
        status, reason = hb.classify_heartbeat(
            last_run_ts=None,
            turns=stale_turn,
            evidence_files=[],
            window_hours=hb.WINDOW_DEFAULT_HOURS,
            now=now,
            window_edge=edge,
        )
        self.assertEqual(status, "yellow")


class TestEvidenceBuild(TestCase):
    """Test evidence JSON structure matches schema."""

    def test_evidence_has_required_fields(self):
        now = datetime.now(tz=timezone.utc)
        ev = hb.build_evidence(
            profile="test",
            last_run_ts=None,
            turns=[],
            evidence_files=[],
            window_hours=hb.WINDOW_DEFAULT_HOURS,
            now=now,
            total_dumps=0,
            status="red",
            reason="no data",
        )
        self.assertIn("profile", ev)
        self.assertIn("scope", ev)
        self.assertIn("check", ev)
        self.assertIn("result", ev)
        self.assertIn("time", ev)
        self.assertEqual(ev["profile"], "test")
        self.assertEqual(ev["scope"], hb.SCOPE)
        self.assertEqual(ev["check"], hb.CHECK)
        self.assertIn("status", ev["result"])
        self.assertIn("details", ev["result"])
        self.assertIn("metrics", ev["result"])

    def test_metrics_include_verdict(self):
        now = datetime.now(tz=timezone.utc)
        ev = hb.build_evidence(
            profile="test",
            last_run_ts=None,
            turns=[],
            evidence_files=[],
            window_hours=hb.WINDOW_DEFAULT_HOURS,
            now=now,
            total_dumps=0,
            status="red",
            reason="no data",
        )
        self.assertEqual(ev["result"]["metrics"]["verdict"], "red")

    def test_maybe_gone_true_on_red(self):
        now = datetime.now(tz=timezone.utc)
        ev = hb.build_evidence(
            profile="test",
            last_run_ts=None,
            turns=[],
            evidence_files=[],
            window_hours=hb.WINDOW_DEFAULT_HOURS,
            now=now,
            total_dumps=0,
            status="red",
            reason="no data",
        )
        self.assertTrue(ev["result"]["metrics"]["maybe_gone"])


class TestLastRunWindow(TestCase):
    """Test kanban DB query for last run window."""

    def test_returns_newest_run_timestamp(self):
        """Create two runs; last_run_window should return the newest."""
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name
        try:
            now = datetime.now(tz=timezone.utc)
            _make_fake_db(db_path, "test", 0)  # newest
            _make_fake_db(db_path, "test", 200)  # older
            con = hb.connect(Path(db_path))
            ts = hb.last_run_window(con, "test", 50)
            con.close()
            self.assertIsNotNone(ts)
            # Newest run should be within ~0h of now
            age_h = (now - datetime.fromtimestamp(float(ts), tz=timezone.utc)).total_seconds() / 3600
            self.assertLess(age_h, 1)
        finally:
            os.unlink(db_path)

    def test_returns_none_no_runs(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name
        try:
            con = sqlite3.connect(db_path)
            con.execute(
                "CREATE TABLE task_runs "
                "(rowid INTEGER PRIMARY KEY, profile TEXT, outcome TEXT, started_at INTEGER)"
            )
            con.commit()
            con.close()
            conn = hb.connect(Path(db_path))
            ts = hb.last_run_window(conn, "empty", 50)
            conn.close()
            self.assertIsNone(ts)
        finally:
            os.unlink(db_path)

    def test_only_returns_matching_profile(self):
        """Run for other profile should not leak into results."""
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name
        try:
            now = datetime.now(tz=timezone.utc)
            _make_fake_db(db_path, "other", 0)  # has a run
            # No run for "target"
            conn = hb.connect(Path(db_path))
            ts = hb.last_run_window(conn, "target", 50)
            conn.close()
            self.assertIsNone(ts)
        finally:
            os.unlink(db_path)


class TestCollectTurns(TestCase):
    """Test captured-turn discovery and filtering."""

    def test_returns_sorted_dumps(self):
        with tempfile.TemporaryDirectory() as tmp:
            sess_dir = Path(tmp) / "profiles" / "test" / "sessions"
            sess_dir.mkdir(parents=True)
            _write_dump(str(sess_dir), "request_dump_001.json", 1)
            _write_dump(str(sess_dir), "request_dump_002.json", 5)
            turns, total = hb.collect_turns("test", 5, Path(tmp))
            self.assertEqual(len(turns), 2)
            self.assertEqual(total, 2)
            # Newest first
            self.assertGreater(turns[0]["mtime"], turns[1]["mtime"])

    def test_returns_max_n(self):
        with tempfile.TemporaryDirectory() as tmp:
            sess_dir = Path(tmp) / "profiles" / "test" / "sessions"
            sess_dir.mkdir(parents=True)
            for i in range(10):
                _write_dump(str(sess_dir), f"request_dump_{i:03d}.json", i * 0.1)
            turns, total = hb.collect_turns("test", 3, Path(tmp))
            self.assertEqual(len(turns), 3)

    def test_empty_dir_returns_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            sess_dir = Path(tmp) / "profiles" / "test" / "sessions"
            sess_dir.mkdir(parents=True)
            turns, total = hb.collect_turns("test", 5, Path(tmp))
            self.assertEqual(len(turns), 0)
            self.assertEqual(total, 0)

    def test_missing_session_dir_returns_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            turns, total = hb.collect_turns("no_such_profile", 5, Path(tmp))
            self.assertEqual(len(turns), 0)
            self.assertEqual(total, 0)


class TestCollectEvidenceFiles(TestCase):
    """Test health-probe evidence file discovery."""

    def test_returns_profile_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            evid_dir = Path(tmp) / "evidence"
            evid_dir.mkdir()
            ev = {"profile": "test", "check": "polygraph", "result": {"status": "green"}}
            (evid_dir / "poly-run.json").write_text(json.dumps(ev))
            files = hb.collect_evidence_files(Path(tmp), "test", 5)
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0]["check"], "polygraph")

    def test_skips_unrelated_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            evid_dir = Path(tmp) / "evidence"
            evid_dir.mkdir()
            ev = {"profile": "other", "check": "polygraph", "result": {"status": "green"}}
            (evid_dir / "poly-run.json").write_text(json.dumps(ev))
            files = hb.collect_evidence_files(Path(tmp), "test", 5)
            self.assertEqual(len(files), 0)


class TestConfigWindow(TestCase):
    """Test that window is configurable and defaults to 168h."""

    def test_default_window(self):
        self.assertEqual(hb.WINDOW_DEFAULT_HOURS, 168)

    def test_classify_respects_custom_window(self):
        """With a 100h window, a 120h-old run should be yellow (stale)."""
        now = datetime.now(tz=timezone.utc)
        stale_ts = int((now - timedelta(hours=120)).timestamp())
        edge_100 = now - timedelta(hours=100)
        status, reason = hb.classify_heartbeat(
            last_run_ts=stale_ts,
            turns=[],
            evidence_files=[],
            window_hours=100.0,
            now=now,
            window_edge=edge_100,
        )
        self.assertEqual(status, "yellow")


class TestCheckProfile(TestCase):
    """Integration test: full check_profile with temp DB and files."""

    def test_green_with_real_db(self):
        """Profile with a recent run + fresh turn → green."""
        with tempfile.TemporaryDirectory() as tmp:
            # Create kanban DB
            db_path = Path(tmp) / "kanban.db"
            now = datetime.now(tz=timezone.utc)
            con = sqlite3.connect(str(db_path))
            con.execute(
                "CREATE TABLE task_runs "
                "(rowid INTEGER PRIMARY KEY, profile TEXT, outcome TEXT, started_at INTEGER)"
            )
            con.execute(
                "INSERT INTO task_runs (profile, outcome, started_at) VALUES (?, ?, ?)",
                ("test_profile", "completed", int(now.timestamp())),
            )
            con.commit()
            con.close()

            # Create session dump
            sess_dir = Path(tmp) / "profiles" / "test_profile" / "sessions"
            sess_dir.mkdir(parents=True)
            _write_dump(str(sess_dir), "request_dump_001.json", 1)

            # Create dummy evidence dir
            evid_dir = Path(tmp) / "team_health"
            evid_dir.mkdir()

            result = hb.check_profile(
                "test_profile",
                db_path,
                Path(tmp),
                evid_dir,
                window_hours=hb.WINDOW_DEFAULT_HOURS,
                runs_limit=50,
                turns_n=5,
                evidence_n=5,
            )
            self.assertEqual(result["result"]["status"], "green")

    def test_red_no_data(self):
        """Profile with nothing → red."""
        with tempfile.TemporaryDirectory() as tmp:
            # Empty kanban DB
            db_path = Path(tmp) / "kanban.db"
            con = sqlite3.connect(str(db_path))
            con.execute(
                "CREATE TABLE task_runs "
                "(rowid INTEGER PRIMARY KEY, profile TEXT, outcome TEXT, started_at INTEGER)"
            )
            con.commit()
            con.close()

            # No sessions, no evidence
            sess_dir = Path(tmp) / "profiles" / "gone_profile" / "sessions"
            sess_dir.mkdir(parents=True)
            evid_dir = Path(tmp) / "team_health"
            evid_dir.mkdir()

            result = hb.check_profile(
                "gone_profile",
                db_path,
                Path(tmp),
                evid_dir,
                window_hours=hb.WINDOW_DEFAULT_HOURS,
                runs_limit=50,
                turns_n=5,
                evidence_n=5,
            )
            self.assertEqual(result["result"]["status"], "red")


class TestSchemaCompliance(TestCase):
    """Verify evidence output matches the shared schema from health-rules.json."""

    def test_required_fields_present(self):
        now = datetime.now(tz=timezone.utc)
        ev = hb.build_evidence(
            profile="node-2",
            last_run_ts=int(now.timestamp()),
            turns=[{"mtime": now.timestamp()}],
            evidence_files=[],
            window_hours=hb.WINDOW_DEFAULT_HOURS,
            now=now,
            total_dumps=1,
            status="green",
            reason="fresh",
        )
        # Schema requires: profile, scope, check, result, time
        self.assertIsInstance(ev["profile"], str)
        self.assertIsInstance(ev["scope"], str)
        self.assertIsInstance(ev["check"], str)
        self.assertIsInstance(ev["time"], (str, datetime))
        self.assertIn(ev["result"]["status"], ("green", "yellow", "red"))
        self.assertIn("details", ev["result"])
        self.assertIn("metrics", ev["result"])


if __name__ == "__main__":
    main(verbosity=2)
