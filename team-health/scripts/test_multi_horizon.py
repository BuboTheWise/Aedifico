#!/usr/bin/env python3
"""Offline tests for multi_horizon.py — synthetic kanban DB fixture, no live writes.

Covers the spec's acceptance criteria (specs/multi-horizon-disposition.md):
  1. tests pass offline against a synthetic DB fixture; no live-DB writes
  2. asymmetric gate unit-tested: fast-only evidence never upgrades; slow can
  3. backoff doubling to cap + tripwire reset unit-tested
  4. chaos budget > N batches overflow to the slow horizon, reliability-first
  5. 5-profile fixture yields 5 disposition rows (data-driven discovery)
  6. path hygiene: verified at repo level (git grep -lE '/home/[a-z]' == 0)

Run: python -m pytest team-health/scripts/test_multi_horizon.py -v
"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

import multi_horizon as mh

NOW = datetime.now(tz=timezone.utc)


def ts(hours_ago: float) -> int:
    return int((NOW - timedelta(hours=hours_ago)).timestamp())


def make_fixture_db(path: Path, runs: dict[str, list[tuple[str, float, str]]]) -> None:
    """Build a synthetic kanban store: {profile: [(task_id, hours_ago, outcome), ...]}.

    Task ids are deduped so a task may have multiple runs (rework).
    """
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
    """5 profiles spanning all five disposition/hold paths."""
    return {
        # 8 fresh tasks, all completed, spread over the 30d window -> slow upgrade
        "alpha": [(f"alpha-task-{i}", h, "completed") for i, h in enumerate(
            (100, 200, 300, 400, 500, 550, 650, 700))],
        # fast-window instability: 1 pass + 1 crash + 1 timeout -> downgrade
        "bravo": [("bravo-a", 10, "completed"), ("bravo-b", 20, "crashed"),
                  ("bravo-c", 30, "timed_out")],
        # fast-window severity: 4/5 context deaths -> fence
        "charlie": [("charlie-a", 10, "completed"), ("charlie-b", 15, "crashed"),
                    ("charlie-c", 20, "crashed"), ("charlie-d", 25, "crashed"),
                    ("charlie-e", 30, "crashed")],
        # first-pass/rework metric profile: fail-then-succeed rework -> downgrade
        "delta": [("delta-a", 10, "completed"), ("delta-b", 40, "crashed"),
                  ("delta-b", 30, "completed"), ("delta-c", 20, "timed_out")],
        # one quiet run -> insufficient evidence -> hold
        "echo": [("echo-a", 10, "completed")],
    }


class WindowSlicingTests(unittest.TestCase):
    def test_windows_are_rolling_slices_of_the_same_rows(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "kanban.db"
            make_fixture_db(db, {"slicer": [("s1", 10, "completed"), ("s2", 70, "completed"),
                                            ("s3", 240, "completed"), ("s4", 600, "completed")]})
            con = mh.connect(db)
            try:
                fast = mh.window_metrics(con, "slicer", "fast", NOW)
                medium = mh.window_metrics(con, "slicer", "medium", NOW)
                slow = mh.window_metrics(con, "slicer", "slow", NOW)
            finally:
                con.close()
            self.assertEqual(fast["runs"], 1, "fast (48h) sees only the 10h run")
            self.assertEqual(medium["runs"], 2, "medium (7d) sees 10h + 70h")
            self.assertEqual(slow["runs"], 4, "slow (30d) sees all four")
            self.assertEqual(fast["window_hours"], 48)
            self.assertEqual(medium["window_hours"], 168)
            self.assertEqual(slow["window_hours"], 720)

    def test_first_pass_rework_and_failure_mix_metrics(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "kanban.db"
            make_fixture_db(db, {"metrics": [
                ("m-a", 10, "completed"),          # first-pass success
                ("m-b", 40, "crashed"),            # first run fails (context death)
                ("m-b", 20, "completed"),          # rework succeeds
                ("m-c", 30, "timed_out"),          # first-pass failure, timeout
            ]})
            con = mh.connect(db)
            try:
                m = mh.window_metrics(con, "metrics", "fast", NOW)
            finally:
                con.close()
            self.assertEqual(m["runs"], 4)
            self.assertEqual(m["tasks_in_window"], 3)
            self.assertEqual(m["first_run_candidates"], 3)
            self.assertEqual(m["first_pass"], 1)
            self.assertAlmostEqual(m["first_pass_rate"], 1 / 3, places=4)
            self.assertEqual(m["rework_tasks"], 1)
            self.assertAlmostEqual(m["rework_rate"], 1 / 3, places=4)
            self.assertEqual(m["non_success_runs"], 2)
            self.assertEqual(m["failure_mix"]["context_death"], 1)
            self.assertEqual(m["failure_mix"]["timeout"], 1)
            self.assertEqual(m["failure_mix"]["blocked"], 0)
            # 2 successes over 48h = 1 day
            self.assertAlmostEqual(m["throughput_per_day"], 1.0, places=4)


class AsymmetricGateTests(unittest.TestCase):
    def test_fast_window_stable_yields_hold_not_upgrade(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "kanban.db"
            make_fixture_db(db, {"stable": [(f"st-{i}", 2 + i, "completed") for i in range(6)]})
            con = mh.connect(db)
            try:
                m = mh.window_metrics(con, "stable", "fast", NOW)
            finally:
                con.close()
            ev = mh.evaluate_window(m, "fast")
            self.assertEqual(ev["disposition"], "hold")
            self.assertNotIn("upgrade", mh.ALLOWED_DISPOSITIONS["fast"],
                             "fast window's allowed set must exclude upgrade")

    def test_gate_refuses_upgrade_supported_only_by_fast_or_medium(self):
        with self.assertRaises(mh.GateError):
            mh.assert_authority("upgrade", {"fast"})
        with self.assertRaises(mh.GateError):
            mh.assert_authority("upgrade", {"fast", "medium"})
        # downgrade/fence need at least fast-level evidence; hold is free
        mh.assert_authority("downgrade", {"fast"})
        mh.assert_authority("fence", {"fast"})
        mh.assert_authority("hold", set())
        with self.assertRaises(mh.GateError):
            mh.assert_authority("fence", set())

    def test_slow_window_stable_can_upgrade(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "kanban.db"
            make_fixture_db(db, {"stable": [(f"st-{i}", 100 + i * 80, "completed")
                                            for i in range(8)]})
            con = mh.connect(db)
            try:
                m = mh.window_metrics(con, "stable", "slow", NOW)
            finally:
                con.close()
            ev = mh.evaluate_window(m, "slow")
            self.assertEqual(ev["disposition"], "upgrade")
            mh.assert_authority("upgrade", {"slow"})

    def test_resolve_disposition_prefers_fence_then_downgrade(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "kanban.db"
            make_fixture_db(db, {"severe": [
                ("fence-a", 10, "completed"), ("fence-b", 15, "crashed"),
                ("fence-c", 20, "crashed"), ("fence-d", 25, "crashed"),
                ("fence-e", 30, "crashed"),
            ]})
            con = mh.connect(db)
            try:
                rows = {h: mh.window_metrics(con, "severe", h, NOW) for h in mh.HORIZONS}
            finally:
                con.close()
            evals = {h: mh.evaluate_window(rows[h], h) for h in mh.HORIZONS}
            resolved = mh.resolve_disposition(evals)
            self.assertEqual(resolved["disposition"], "fence")
            self.assertIn("fast", resolved["supported_by"])

    def test_resolve_refuses_medium_only_upgrade(self):
        # Belt-and-braces path: a non-slow upgrade signal must be refused.
        evals = {
            "fast": {"signal": "stable", "disposition": "hold", "reasons": ["ok"]},
            "medium": {"signal": "stable", "disposition": "upgrade", "reasons": ["hand-built"]},
            "slow": {"signal": "insufficient", "disposition": "hold", "reasons": ["few runs"]},
        }
        resolved = mh.resolve_disposition(evals)
        self.assertEqual(resolved["disposition"], "hold")
        self.assertTrue(any("refus" in r or "gate" in r for r in resolved["reasons"]))


class CadenceTests(unittest.TestCase):
    def test_stable_doubles_interval_to_monthly_cap(self):
        state = {"version": 1, "profiles": {}}
        intervals = []
        for _ in range(6):
            entry = mh.update_profile_cadence(state, "worker", tripwire_fired=False, now=NOW)
            intervals.append(entry["interval_hours"])
        self.assertEqual(intervals, [96, 192, 384, 720, 720, 720],
                         "stable windows double the interval up to the monthly cap")
        self.assertEqual(state["profiles"]["worker"]["state"], "stable")

    def test_tripwire_resets_profile_to_fastest_horizon(self):
        state = {"version": 1, "profiles": {
            "worker": {"interval_hours": 720, "state": "stable", "last_updated": "x"}}}
        entry = mh.update_profile_cadence(state, "worker", tripwire_fired=True, now=NOW)
        self.assertEqual(entry["interval_hours"], 48)
        self.assertEqual(entry["state"], "unstable")
        self.assertEqual(mh.next_cadence_interval(720, True), 48)
        self.assertEqual(mh.next_cadence_interval(48, False), 96)

    def test_cadence_state_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cadence.json"
            state = {"version": 1, "budget": 3,
                     "profiles": {"w": {"interval_hours": 96, "state": "stable",
                                       "last_updated": "2026-01-01T00:00:00"}}}
            mh.save_cadence(path, state)
            self.assertEqual(mh.load_cadence(path), state)
            self.assertEqual(mh.load_cadence(Path(td) / "missing.json"),
                             {"version": 1, "profiles": {}})


class ChaosBudgetTests(unittest.TestCase):
    def _proposal(self, profile, disposition, worst_fp):
        return {"profile": profile, "disposition": disposition, "supported_by": ["fast"],
                "rationale": [], "windows": {h: {"first_pass_rate": worst_fp,
                                                  "non_success_runs": 1, "runs": 3}
                                             for h in mh.HORIZONS}}

    def test_overflow_batches_to_slow_reliability_first(self):
        proposals = [
            self._proposal("p-up", "upgrade", 0.9),
            self._proposal("p-down-bad", "downgrade", 0.1),
            self._proposal("p-fence", "fence", 0.2),
            self._proposal("p-down-ok", "downgrade", 0.4),
        ]
        out = mh.apply_chaos_budget(proposals, budget=2)
        self.assertEqual(out["budget"], 2)
        self.assertEqual([p["profile"] for p in out["emit"]], ["p-fence", "p-down-bad"],
                         "fence first, then the most-unstable downgrade (reliability-first)")
        self.assertEqual([p["profile"] for p in out["batched_to_slow"]],
                         ["p-down-ok", "p-up"], "remainder batches to the slow horizon")

    def test_within_budget_emits_all(self):
        proposals = [self._proposal("a", "downgrade", 0.3), self._proposal("b", "upgrade", 0.9)]
        out = mh.apply_chaos_budget(proposals, budget=2)
        self.assertEqual(len(out["emit"]), 2)
        self.assertEqual(out["batched_to_slow"], [])


class OfflineFixtureTests(unittest.TestCase):
    """AC1/AC4/AC5: full cycle against a synthetic fixture, no live-DB writes."""

    def _fixture(self, td: str) -> tuple[Path, dict]:
        db = Path(td) / "kanban.db"
        runs = five_profile_fixture()
        make_fixture_db(db, runs)
        return db, runs

    def test_discovery_is_data_driven_5_profiles_5_rows(self):
        with tempfile.TemporaryDirectory() as td:
            db, runs = self._fixture(td)
            report = mh.run_cycle(db, NOW, Path(td) / "cadence.json", budget=2)
            self.assertEqual(len(report["profiles"]), 5)
            self.assertEqual({r["profile"] for r in report["profiles"]}, set(runs))
            for row in report["profiles"]:
                self.assertEqual(set(row["windows"]), {"fast", "medium", "slow"})
                for w in row["windows"].values():
                    for key in ("first_pass_rate", "rework_rate", "failure_mix",
                                "throughput_per_day"):
                        self.assertIn(key, w)

    def test_report_dispositions_and_budget_outcome(self):
        with tempfile.TemporaryDirectory() as td:
            db, _ = self._fixture(td)
            report = mh.run_cycle(db, NOW, Path(td) / "cadence.json", budget=2)
            by = {r["profile"]: r for r in report["profiles"]}
            self.assertEqual(by["alpha"]["disposition"], "upgrade")
            self.assertIn("slow", by["alpha"]["supported_by"])
            self.assertEqual(by["bravo"]["disposition"], "downgrade")
            self.assertEqual(by["charlie"]["disposition"], "fence")
            self.assertEqual(by["delta"]["disposition"], "downgrade")
            self.assertEqual(by["echo"]["disposition"], "hold")
            # trips: the two fast-unstable profiles
            self.assertTrue(by["bravo"]["tripwire"])
            self.assertTrue(by["charlie"]["tripwire"])
            self.assertFalse(by["alpha"]["tripwire"])
            self.assertFalse(by["echo"]["tripwire"])
            # chaos budget: 4 proposals, budget 2 -> 2 emit / 2 batch, reliability-first
            props = report["proposals"]
            self.assertEqual(props["budget"], 2)
            self.assertEqual([p["profile"] for p in props["emit"]],
                             ["charlie", "bravo"],
                             "fence (charlie) before downgrades (reliability-first)")
            self.assertEqual([p["profile"] for p in props["batched_to_slow"]],
                             ["delta", "alpha"])
            # cadence: tripped profiles reset to 48h; calm ones doubled to 96h
            self.assertEqual(by["bravo"]["cadence"]["interval_hours"], 48)
            self.assertEqual(by["charlie"]["cadence"]["interval_hours"], 48)
            self.assertEqual(by["delta"]["cadence"]["interval_hours"], 48)
            self.assertEqual(by["alpha"]["cadence"]["interval_hours"], 96)
            self.assertEqual(by["echo"]["cadence"]["interval_hours"], 96)
            # cadence state persisted for the next cycle (evidence-updatable budget)
            state = mh.load_cadence(Path(td) / "cadence.json")
            self.assertEqual(set(state["profiles"]), set(by))

    def test_budget_override_from_cadence_state(self):
        with tempfile.TemporaryDirectory() as td:
            db, _ = self._fixture(td)
            cadence = Path(td) / "cadence.json"
            mh.save_cadence(cadence, {"version": 1, "budget": 3, "profiles": {}})
            report = mh.run_cycle(db, NOW, cadence, budget=None)
            self.assertEqual(report["proposals"]["budget"], 3)
            self.assertEqual(len(report["proposals"]["emit"]), 3)
            self.assertEqual(len(report["proposals"]["batched_to_slow"]), 1)

    def test_no_writes_to_the_kanban_db(self):
        with tempfile.TemporaryDirectory() as td:
            db, _ = self._fixture(td)
            before = db.read_bytes()
            mh.run_cycle(db, NOW, Path(td) / "cadence.json", budget=2)
            self.assertEqual(db.read_bytes(), before, "cycle must be read-only against the DB")
            con = mh.connect(db)
            with self.assertRaises(sqlite3.OperationalError):
                con.execute("INSERT INTO tasks (id) VALUES ('write-attempt')")
            con.close()


class CliTests(unittest.TestCase):
    def _cli_args(self, db: Path, td: str) -> list[str]:
        return ["--kanban-db", str(db), "--cadence-file", str(Path(td) / "cadence.json"),
                "--no-cadence-write"]

    def test_exit_code_2_when_instability_detected(self):
        with tempfile.TemporaryDirectory() as td:
            db, _ = OfflineFixtureTests._fixture(self, td)
            with redirect_stdout(__import__("io").StringIO()) as out:
                code = mh.main(self._cli_args(db, td))
            self.assertEqual(code, 2)
            self.assertIn('"tripwire": true', out.getvalue())

    def test_exit_code_3_when_db_missing(self):
        import io
        with tempfile.TemporaryDirectory() as td:
            with redirect_stdout(io.StringIO()) as out:
                code = mh.main(["--kanban-db", str(Path(td) / "nope.db"),
                                "--cadence-file", str(Path(td) / "cadence.json"),
                                "--no-cadence-write"])
            self.assertEqual(code, 3)
            self.assertIn("could-not-run", out.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
