#!/usr/bin/env python3
"""Tests for the async evidence-delivery circuit breaker + board write.

Spec: specs/async-health-evidence-propagation.md (Aedifico @ 8eea5a0).

Set TEST_KANBAN_DB to the board path (defaults to ~/.hermes/kanban.db):
    TEST_KANBAN_DB=$HOME/.hermes/kanban.db python3 test_evidence_delivery.py

Hermetic: every test copies the real board schema+rows into a fresh scratch
db, asserts *deltas* in task_runs (the real board already carries legitimate
health-evidence rows), and disables the best-effort ``hermes kanban comment``
subprocess (``comment=False``) so no test touches the shared board via CLI.
"""
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS)
import evidence_delivery as ed  # noqa: E402

REAL_DB = os.environ.get("TEST_KANBAN_DB",
                         os.path.expanduser("~/.hermes/kanban.db"))


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def copy_board(src, dst):
    """Copy the board schema+rows into a fresh scratch db (sqlite backup)."""
    s = sqlite3.connect(src)
    d = sqlite3.connect(dst)
    s.backup(d)
    s.close()
    d.close()


def digest_of(profile="gpu-host", scope="s", check="c", status="yellow", rate=65.0):
    return ed.finding_digest(
        profile, scope, check,
        {"status": status, "details": "x", "metrics": {"completion_rate": rate}})


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ed_test_")
        self.db = os.path.join(self.dir, "kanban.db")
        copy_board(REAL_DB, self.db)
        self.breaker = ed.CircuitBreaker(
            state_path=os.path.join(self.dir, "breaker.json"),
            log_path=os.path.join(self.dir, "breaker.log"),
        )
        self.baseline_rows = self.health_rows_count()

    def ev(self, status="yellow", profile="gpu-host", scope="s", check="c",
           rate=65.0, t="2026-12-12T12:00:00Z"):
        return {"profile": profile, "scope": scope, "check": check,
                "result": {"status": status, "details": "x",
                           "metrics": {"completion_rate": rate}},
                "time": t}

    def key(self, profile="gpu-host", scope="s", check="c"):
        return f"{profile}:{scope}:{check}"

    def health_rows_count(self):
        con = sqlite3.connect(self.db)
        n = con.execute(
            "SELECT count(*) FROM task_runs WHERE step_key='health-evidence'").fetchone()[0]
        con.close()
        return n

    def health_rows(self):
        con = sqlite3.connect(self.db)
        con.row_factory = sqlite3.Row
        out = [dict(r) for r in con.execute(
            "SELECT * FROM task_runs WHERE step_key='health-evidence'")]
        con.close()
        return out

    def health_task(self, key):
        con = sqlite3.connect(self.db)
        con.row_factory = sqlite3.Row
        r = con.execute(
            "SELECT * FROM tasks WHERE idempotency_key=?",
            ("health:health-" + ed.slugify(key),)).fetchone()
        con.close()
        return dict(r) if r else None


class BreakerTiers(Base):
    def test_normal_then_collapsed_then_broken(self):
        d = digest_of()
        s = [self.breaker.decide("k", d, now=ts(f"2026-12-12T12:{1+i:02d}:00Z"))
             for i in range(5)]
        self.assertEqual([x["state"] for x in s],
                         ["normal", "normal", "collapsed", "collapsed", "broken"])
        self.assertEqual([x["consecutive"] for x in s], [1, 2, 3, 4, 5])
        self.assertTrue(s[-1]["rearm_required"])

    def test_digest_change_resets_consecutive(self):
        self.breaker.decide("k", digest_of(status="red"), now=ts("2026-12-12T12:01:00Z"))
        self.breaker.decide("k", digest_of(status="red"), now=ts("2026-12-12T12:02:00Z"))
        s = self.breaker.decide("k", digest_of(status="yellow"),
                                now=ts("2026-12-12T12:03:00Z"))
        self.assertEqual(s["consecutive"], 1)
        self.assertEqual(s["state"], "normal")

    def test_metrics_change_resets_consecutive(self):
        self.breaker.decide("k", digest_of(rate=60.0), now=ts("2026-12-12T12:01:00Z"))
        self.breaker.decide("k", digest_of(rate=60.0), now=ts("2026-12-12T12:02:00Z"))
        s = self.breaker.decide("k", digest_of(rate=90.0),
                                now=ts("2026-12-12T12:03:00Z"))
        self.assertEqual(s["consecutive"], 1)
        self.assertEqual(s["state"], "normal")

    def test_window_expiry_resets(self):
        self.breaker.decide("k", "d1", now=ts("2026-12-12T12:01:00Z"))
        self.breaker.decide("k", "d2", now=ts("2026-12-12T12:02:00Z"))
        self.breaker.decide("k", "d3", now=ts("2026-12-12T12:03:00Z"))
        s = self.breaker.decide("k", "d4", now=ts("2026-12-13T09:00:00Z"))
        self.assertEqual(s["consecutive"], 1)
        self.assertEqual(s["state"], "normal")

    def test_broken_sets_rearm_flag(self):
        d = digest_of()
        for i in range(5):
            self.breaker.decide("k", d, now=ts(f"2026-12-12T12:{1+i:02d}:00Z"))
        st = self.breaker.get("k")
        self.assertTrue(st["present"])
        self.assertEqual(st["state"], "broken")
        self.assertTrue(st["rearm_required"])

    def test_rearm_resets_to_normal(self):
        d = digest_of()
        for i in range(5):
            self.breaker.decide("k", d, now=ts(f"2026-12-12T12:{1+i:02d}:00Z"))
        out = self.breaker.rearm("k", now=ts("2026-12-12T13:00:00Z"))
        self.assertEqual(out["state"], "normal")
        s = self.breaker.decide("k", d, now=ts("2026-12-12T13:01:00Z"))
        self.assertEqual(s["state"], "normal")
        self.assertEqual(s["consecutive"], 1)
        self.assertFalse(s["rearm_required"])

    def test_broken_stays_log_only_until_rearmed(self):
        d = digest_of()
        for i in range(5):
            self.breaker.decide("k", d, now=ts(f"2026-12-12T12:{1+i:02d}:00Z"))
        # while awaiting re-arm, further identical emissions stay log-only
        s = self.breaker.decide("k", d, now=ts("2026-12-12T13:00:00Z"))
        self.assertEqual(s["action"], "log_only")
        self.assertTrue(s["rearm_required"])


class Delivery(Base):
    def test_normal_red_writes_tracking_action_and_row(self):
        e = self.ev(status="red", scope="workflow-efficiency",
                    check="task-completion-rate")
        s = ed.emit(e, kanban_db=self.db, team_health_dir=Path(self.dir),
                    comment=False, quiet=False)
        self.assertTrue(s["delivered"])
        self.assertEqual(s["breaker_state"], "normal")
        self.assertIsNotNone(s.get("action_card"))
        self.assertIsNotNone(s.get("run_row"))
        self.assertEqual(self.health_rows_count(), self.baseline_rows + 1)
        t = self.health_task(self.key(scope="workflow-efficiency",
                                      check="task-completion-rate"))
        self.assertIsNotNone(t)
        self.assertEqual(t["assignee"], "gpu-host")
        self.assertIn("evidence tracking", t["title"])

    def test_normal_green_no_action_card(self):
        e = self.ev(status="green", scope="s", check="c")
        s = ed.emit(e, kanban_db=self.db, team_health_dir=Path(self.dir),
                    comment=False, quiet=False)
        self.assertTrue(s["delivered"])
        self.assertIsNone(s.get("action_card"))
        self.assertEqual(self.health_rows_count(), self.baseline_rows + 1)

    def test_idempotent_tracking_task(self):
        e = self.ev(scope="s", check="c")
        ed.emit(e, kanban_db=self.db, team_health_dir=Path(self.dir), comment=False)
        ed.emit(e, kanban_db=self.db, team_health_dir=Path(self.dir), comment=False)
        self.assertEqual(self.health_rows_count(), self.baseline_rows + 2)
        con = sqlite3.connect(self.db)
        n = con.execute(
            "SELECT count(*) c FROM tasks WHERE idempotency_key=?",
            ("health:health-" + ed.slugify(self.key()),)).fetchone()[0]
        con.close()
        self.assertEqual(n, 1)

    def test_collapsed_stops_action_cards(self):
        e = self.ev(status="red", scope="s", check="c")
        r1 = ed.emit(e, kanban_db=self.db, team_health_dir=Path(self.dir), comment=False)
        r2 = ed.emit(e, kanban_db=self.db, team_health_dir=Path(self.dir), comment=False)
        r3 = ed.emit(e, kanban_db=self.db, team_health_dir=Path(self.dir), comment=False)
        self.assertIsNotNone(r1.get("action_card"))
        self.assertEqual(r1["breaker_state"], "normal")
        self.assertEqual(r2["breaker_state"], "normal")
        self.assertEqual(r3["breaker_state"], "collapsed")
        self.assertIsNone(r3.get("action_card"))

    def test_no_board_writes_nothing(self):
        e = self.ev(scope="s", check="c")
        s = ed.emit(e, kanban_db=self.db, team_health_dir=Path(self.dir),
                    no_board=True, comment=False, quiet=False)
        self.assertFalse(s["delivered"])
        self.assertEqual(s["reason"], "no_board")
        self.assertEqual(self.health_rows_count(), self.baseline_rows)

    def test_dry_run_skips_row_write(self):
        e = self.ev(scope="s", check="c")
        s = ed.emit(e, kanban_db=self.db, team_health_dir=Path(self.dir),
                    dry_run=True, comment=False, quiet=False)
        self.assertEqual(s["delivered"], "dry_run")
        self.assertEqual(self.health_rows_count(), self.baseline_rows)

    def test_broken_tier_writes_no_row(self):
        e = self.ev(scope="s", check="c")
        for _ in range(5):  # exhaust the breaker to the broken tier
            ed.emit(e, kanban_db=self.db, team_health_dir=Path(self.dir), comment=False)
        s = ed.emit(e, kanban_db=self.db, team_health_dir=Path(self.dir), comment=False)
        self.assertEqual(s["breaker_state"], "broken")
        self.assertFalse(s["delivered"])
        self.assertEqual(s["reason"], "circuit_open")
        # 4 full/collapsed rows, then log-only — no extra row on the 6th
        self.assertEqual(self.health_rows_count(), self.baseline_rows + 4)


class Report(Base):
    def test_report_bad_db_never_raises(self):
        e = self.ev(scope="s", check="c")
        bad = os.path.join(self.dir, "not-a-db.txt")
        with open(bad, "w") as f:
            f.write("hello")
        status = ed.report(e, kanban_db=bad, no_board=False,
                           team_health_dir=Path(self.dir))
        self.assertIn(status["reason"], ("error", "no_tracking_task"))
        self.assertFalse(status["delivered"])

    def test_report_strips_internal_keys(self):
        e = self.ev(scope="s", check="c")
        e["_evidence"] = {"secret": "should-not-be-delivered"}
        s = ed.emit(e, kanban_db=self.db, team_health_dir=Path(self.dir),
                    comment=False, quiet=False)
        self.assertTrue(s["delivered"])
        rows = self.health_rows()
        row = max(rows, key=lambda r: r["id"])  # newest = ours (id PK = rowid)
        self.assertNotIn("secret", row["metadata"])
        self.assertNotIn("secret", row["summary"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
