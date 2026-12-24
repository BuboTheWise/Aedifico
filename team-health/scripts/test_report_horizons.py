#!/usr/bin/env python3
"""Offline integration tests: horizon columns in daily_team_report.py (A2).

Verifies, without touching the live kanban store or network:
  1. collect_horizon_report() reads a synthetic DB read-only and resolves the
     expected per-profile dispositions (mirrors A1's five_profile_fixture
     expectations: alpha=upgrade, bravo=downgrade, charlie=fence,
     delta=downgrade, echo=hold).
  2. Report generation performs NO writes: DB file mtime/bytes unchanged, no
     cadence state persisted anywhere.
  3. render_horizon_section() emits the Fast/Medium/Slow column headers and a
     badge for every disposition class.
  4. Fail-soft: a missing/unreadable DB degrades to a warning note; the rest of
     the report still renders (Open PRs section intact).
  5. resolve_kanban_db() precedence: cfg override > $HERMES_KANBAN_DB > default.

Run: python -m pytest team-health/scripts/test_report_horizons.py -v
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import daily_team_report as dtr  # noqa: E402
import multi_horizon as mh  # noqa: E402

NOW = datetime.now(tz=timezone.utc)


def ts(hours_ago: float) -> int:
    return int((NOW - timedelta(hours=hours_ago)).timestamp())


def make_fixture_db(path: Path, runs: dict[str, list[tuple[str, float, str]]]) -> None:
    """Synthetic kanban store mirroring test_multi_horizon.make_fixture_db."""
    con = sqlite3.connect(str(path))
    con.executescript(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY, title TEXT, assignee TEXT, status TEXT,
            created_at INTEGER, completed_at INTEGER, priority INTEGER DEFAULT 0
        );
        CREATE TABLE task_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, profile TEXT,
            started_at INTEGER, ended_at INTEGER, outcome TEXT
        );
        CREATE TABLE task_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT,
            payload TEXT, created_at INTEGER
        );
        """
    )
    tasks: dict[str, tuple[str, int]] = {}
    inserts: list[tuple[str, str, int, str]] = []
    for profile, entries in runs.items():
        for task_id, hours_ago, outcome in entries:
            t = ts(hours_ago)
            if task_id not in tasks:
                tasks[task_id] = (profile, t)
            inserts.append((task_id, profile, t, outcome))
    for task_id, (profile, t) in tasks.items():
        con.execute(
            "INSERT INTO tasks (id, title, assignee, status, created_at) VALUES (?,?,?,?,?)",
            (task_id, f"fixture {task_id}", profile, "done", t),
        )
    for task_id, profile, t, outcome in inserts:
        con.execute(
            "INSERT INTO task_runs (task_id, profile, started_at, ended_at, outcome) "
            "VALUES (?,?,?,?,?)",
            (task_id, profile, t, t + 60, outcome),
        )
    con.commit()
    con.close()


def five_profile_fixture() -> dict[str, list[tuple[str, float, str]]]:
    return {
        "alpha": [(f"alpha-task-{i}", h, "completed") for i, h in enumerate(
            (100, 200, 300, 400, 500, 550, 650, 700))],
        "bravo": [("bravo-a", 10, "completed"), ("bravo-b", 20, "crashed"),
                  ("bravo-c", 30, "timed_out")],
        "charlie": [("charlie-a", 10, "completed"), ("charlie-b", 15, "crashed"),
                    ("charlie-c", 20, "crashed"), ("charlie-d", 25, "crashed"),
                    ("charlie-e", 30, "crashed")],
        "delta": [("delta-a", 10, "completed"), ("delta-b", 40, "crashed"),
                  ("delta-b", 30, "completed"), ("delta-c", 20, "timed_out")],
        "echo": [("echo-a", 10, "completed")],
    }


EXPECTED_FINAL = {
    "alpha": "upgrade",
    "bravo": "downgrade",
    "charlie": "fence",
    "delta": "downgrade",
    "echo": "hold",
}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class CollectTests(unittest.TestCase):
    def test_dispositions_match_a1_expectations_readonly(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "kanban.db"
            make_fixture_db(db, five_profile_fixture())
            before_mtime = db.stat().st_mtime_ns
            before_hash = digest(db)

            report, error = dtr.collect_horizon_report(db, now=NOW)

            self.assertEqual(error, "")
            self.assertIsNotNone(report)
            by = {row["profile"]: row for row in report["profiles"]}
            self.assertEqual(set(by), set(EXPECTED_FINAL))
            for profile, expected in EXPECTED_FINAL.items():
                self.assertEqual(by[profile]["disposition"], expected,
                                 f"profile {profile}")

            # read-only: byte-identical DB, mtime untouched
            self.assertEqual(digest(db), before_hash)
            self.assertEqual(db.stat().st_mtime_ns, before_mtime)
            self.assertEqual(sorted(os.listdir(td)), ["kanban.db"])


class RenderTests(unittest.TestCase):
    def test_columns_headers_and_every_badge(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "kanban.db"
            make_fixture_db(db, five_profile_fixture())
            report, error = dtr.collect_horizon_report(db, now=NOW)
            self.assertEqual(error, "")

            html_out = dtr.render_horizon_section(report)
            for header in ("Fast (48h)", "Medium (168h)", "Slow (720h)"):
                self.assertIn(header, html_out)
            self.assertIn("Multi-Horizon Disposition", html_out)
            for profile in EXPECTED_FINAL:
                self.assertIn(f"<strong>{profile}</strong>", html_out)
            for cls in ("disp-upgrade", "disp-downgrade", "disp-fence", "disp-hold"):
                self.assertIn(cls, html_out)

    def test_fail_soft_renders_warning_not_crash(self):
        section = dtr.render_horizon_section(None, error="FileNotFoundError: gone")
        self.assertIn("Multi-Horizon Disposition", section)
        self.assertIn("gone", section)
        self.assertNotIn("<table>", section)


class FullReportTests(unittest.TestCase):
    def test_report_contains_columns_and_survives_bad_db(self):
        cfg_ok = {"no_api": True, "kanban_db": str(Path(tempfile.gettempdir()) / "definitely-missing.db")}
        html_out = dtr.generate_html_report(cfg_ok)
        self.assertIn("Daily Team Health Report", html_out)
        self.assertIn("Open PRs", html_out)
        self.assertIn("Multi-Horizon Disposition", html_out)
        # fail-soft notice, not a crash or empty report
        self.assertIn("horizon columns omitted", html_out)

    def test_report_with_real_fixture_db(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "kanban.db"
            make_fixture_db(db, five_profile_fixture())
            html_out = dtr.generate_html_report({"no_api": True, "kanban_db": str(db)})
            for profile in EXPECTED_FINAL:
                self.assertIn(f"<strong>{profile}</strong>", html_out)
            self.assertNotIn("horizon columns omitted", html_out)


class ResolveDbTests(unittest.TestCase):
    def test_precedence(self):
        env_key = dtr.DEFAULT_KANBAN_DB_ENV
        saved = os.environ.pop(env_key, None)
        try:
            # cfg override wins over everything
            got = dtr.resolve_kanban_db({"kanban_db": "/cfg/override.db"})
            self.assertEqual(str(got), "/cfg/override.db")

            # env second
            os.environ[env_key] = "/env/path.db"
            got = dtr.resolve_kanban_db()
            self.assertEqual(str(got), "/env/path.db")

            # default third
            os.environ.pop(env_key)
            got = dtr.resolve_kanban_db()
            self.assertEqual(str(got), str(Path.home() / ".hermes" / "kanban.db"))
        finally:
            if saved is not None:
                os.environ[env_key] = saved


if __name__ == "__main__":
    unittest.main()