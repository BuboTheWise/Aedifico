#!/usr/bin/env python3
"""Tests for self_heal.py — crash-loop detection + bounded auto-reclaim.

Spec (specs/self-healing.md) acceptance mapping:
  (1) Detects the glaux crash-loop and reclaims *exactly the infra* tasks,
      leaving judgment blocks untouched                     -> test_glaux_*
  (2) Budget exhaustion opens *exactly one* [HEALTH] card
      per (profile, signature), and only once               -> test_budget_*
  (3) No reclaim into a red endpoint (probe first)          -> test_endpoint_*
  (4) Tests pass against seeded fixture DBs (no live board) -> all of these
  Exit codes 0/1/2 (green/yellow/red)                       -> asserted below
  Bounded budget 3 reclaims / 24h / (profile, signature)    -> test_budget_*
  Signature taxonomy compression/endpoint/timeout/crash     -> test_classify_*
  Breaker-trip mirrors the dispatcher (max_retries override)-> test_breaker_*

All tests are hermetic: they run ``self_heal.run`` against a temporary
kanban.db with the real schema's relevant columns, inject the endpoint
probe (``probe_state``), and point every file sink (state, breaker log,
evidence dir, profiles root) at a tempdir. No real network, no live board.
"""

import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from unittest import TestCase, main

import self_heal as sh


# A fixed "now" for deterministic window arithmetic.
T0 = 1_767_225_600            # 2026-01-01T00:00:00Z
HOUR = 3600
DAY = 24 * HOUR

# The glaux crash-loop error strings from 2026-12-30 (spec's motivating case).
COMP_RE = "Context compression is already running for this session. " \
          "Please retry in a moment."
ENDPOINT_RE = "connection refused"
TIMEOUT_RE = "worker timed_out after 3600s"

SCHEMA = """
CREATE TABLE tasks (
  id TEXT PRIMARY KEY,
  title TEXT, body TEXT, assignee TEXT, status TEXT,
  priority INTEGER DEFAULT 0, created_by TEXT, created_at INTEGER,
  workspace_kind TEXT DEFAULT 'scratch', idempotency_key TEXT,
  consecutive_failures INTEGER DEFAULT 0, last_failure_error TEXT,
  max_retries INTEGER, block_kind TEXT, block_recurrences INTEGER DEFAULT 0,
  goal_mode INTEGER DEFAULT 0
);
CREATE TABLE task_runs (
  id INTEGER PRIMARY KEY, task_id TEXT, profile TEXT, status TEXT,
  started_at INTEGER, ended_at INTEGER, outcome TEXT, summary TEXT, error TEXT
);
CREATE TABLE task_comments (
  id INTEGER PRIMARY KEY, task_id TEXT, author TEXT, body TEXT, created_at INTEGER
);
CREATE TABLE task_events (
  id INTEGER PRIMARY KEY, task_id TEXT, run_id INTEGER, kind TEXT,
  payload TEXT, created_at INTEGER
);
"""


def make_db(path: Path) -> None:
    if path.exists():
        path.unlink()
    con = sqlite3.connect(str(path))
    con.executescript(SCHEMA)
    con.commit()
    con.close()


class HealTestBase(TestCase):
    """Shared scaffolding: tempdir + fixture DB + Cfg factory."""

    profiles = ("glaux",)
    budget = 3

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="self-heal-test-")
        self.tmp = Path(self._tmp.name)
        self.db = self.tmp / "kanban.db"
        make_db(self.db)
        self.state_file = self.tmp / "state" / "self-heal-breaker.json"
        self.breaker_log = self.tmp / "state" / "breaker.log"
        self.evidence_dir = self.tmp / "evidence"
        self.profiles_root = self.tmp / "profiles"
        # Seed the task tables here.

    def tearDown(self):
        self._tmp.cleanup()

    def mkcfg(self, **over):
        kw = dict(
            db=str(self.db),
            profiles=list(self.profiles),
            budget=self.budget,
            window_hours=24.0,
            failure_limit=sh.DEFAULT_FAILURE_LIMIT,   # 2
            state=str(self.state_file),
            breaker_log=str(self.breaker_log),
            evidence_dir=str(self.evidence_dir),
            team_health_dir=str(self.tmp),
            profiles_root=str(self.profiles_root),
            escalate_assignee="nyarlathotep",
            probe_timeout_s=0.5,
            no_board=False,
            now=T0,
        )
        kw.update(over)
        return sh.Cfg(**kw)

    # -- seed helpers ------------------------------------------------------
    def add_task(self, tid, assignee="glaux", status="blocked", cf=0,
                 error=None, block_kind=None, max_retries=None):
        con = sqlite3.connect(str(self.db))
        con.execute(
            "INSERT INTO tasks (id, title, body, assignee, status, created_by,"
            " created_at, consecutive_failures, last_failure_error, max_retries,"
            " block_kind) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (tid, f"task {tid}", "body", assignee, status, "seed", T0,
             cf, error, max_retries, block_kind))
        con.commit()
        con.close()

    def add_run(self, tid, outcome, error, started_at):
        con = sqlite3.connect(str(self.db))
        con.execute(
            "INSERT INTO task_runs (task_id, profile, status, started_at,"
            " outcome, error) VALUES (?,?,?,?,?,?)",
            (tid, "glaux", "failed", started_at, outcome, error))
        con.commit()
        con.close()

    def heal(self, probe_state=None, **cfg_over):
        return sh.run(self.mkcfg(**cfg_over), probe_state=probe_state)

    # -- read helpers ------------------------------------------------------
    def task(self, tid):
        con = sqlite3.connect(str(self.db))
        con.row_factory = sqlite3.Row
        row = con.execute(
            "SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone()
        con.close()
        return dict(row) if row else None

    def health_cards(self):
        con = sqlite3.connect(str(self.db))
        rows = con.execute(
            "SELECT id, status, title, assignee FROM tasks "
            "WHERE idempotency_key LIKE 'self-heal-escalation:%'").fetchall()
        con.close()
        return rows

    def comments_for(self, tid):
        con = sqlite3.connect(str(self.db))
        rows = con.execute(
            "SELECT body FROM task_comments WHERE task_id = ?", (tid,)).fetchall()
        con.close()
        return [r[0] for r in rows]


# ===========================================================================
# Signature taxonomy
# ===========================================================================
class TestSignature(HealTestBase):
    def test_compression(self):
        self.assertEqual(sh.classify_signature(COMP_RE), "compression")

    def test_endpoint(self):
        self.assertEqual(sh.classify_signature(ENDPOINT_RE), "endpoint")

    def test_endpoint_beats_bare_timeout(self):
        self.assertEqual(
            sh.classify_signature("timeout waiting for endpoint"), "endpoint")

    def test_timeout(self):
        self.assertEqual(sh.classify_signature(TIMEOUT_RE), "timeout")

    def test_crash_unknown(self):
        self.assertEqual(sh.classify_signature("segfault at 0x0"), "crash")

    def test_empty_is_crash(self):
        self.assertEqual(sh.classify_signature(None), "crash")
        self.assertEqual(sh.classify_signature(""), "crash")


# ===========================================================================
# (1) glaux pattern: exactly the infra tasks reclaimed, judgment untouched
# ===========================================================================
class TestGlauxPattern(HealTestBase):
    def setUp(self):
        super().setUp()
        # Two infra crash-loop tasks (compression, breaker-tripped, untyped).
        self.add_task("t_glaux_infra_1", status="blocked", cf=2,
                      error=COMP_RE, block_kind=None)
        self.add_task("t_glaux_infra_2", status="blocked", cf=2,
                      error=COMP_RE, block_kind=None)
        # A judgment block that ALSO looks like a crash-loop by the numbers
        # (has failed runs + cf) but carries a worker's deliberate reason —
        # it must be left completely untouched.
        self.add_task("t_glaux_judgment", status="blocked", cf=2,
                      error="waiting on schema decision", block_kind="needs_input")
        self.add_run("t_glaux_judgment", "crashed", "crashed", T0 - HOUR)
        self.add_run("t_glaux_judgment", "crashed", "crashed", T0 - HOUR // 2)

    def test_infra_reclaimed_judgment_untouched(self):
        s = self.heal()
        self.assertEqual(s["verdict"], "yellow")
        self.assertEqual(s["exit_code"], 1)

        # Infra tasks: reclaimed (ready, counters + error cleared).
        for tid in ("t_glaux_infra_1", "t_glaux_infra_2"):
            t = self.task(tid)
            self.assertEqual(t["status"], "ready")
            self.assertEqual(t["consecutive_failures"], 0)
            self.assertIsNone(t["last_failure_error"])
            self.assertIsNone(t["block_kind"])
            # Spec-mandated comment is present.
            self.assertTrue(
                any("self-heal: reclaimed" in c and "signature=compression" in c
                    for c in self.comments_for(tid)),
                f"missing reclaim comment on {tid}: {self.comments_for(tid)}")

        # Judgment block: completely untouched.
        j = self.task("t_glaux_judgment")
        self.assertEqual(j["status"], "blocked")
        self.assertEqual(j["block_kind"], "needs_input")
        self.assertEqual(j["consecutive_failures"], 2)   # counter not cleared
        self.assertEqual(self.comments_for("t_glaux_judgment"), [])

        # No escalation card (budget was not exhausted).
        self.assertEqual(len(self.health_cards()), 0)

    def test_no_candidate_for_done_tasks(self):
        # A 'done' task with high cf is not a crash-loop candidate.
        self.add_task("t_done", status="done", cf=5, error=COMP_RE)
        s = self.heal()
        # The 3 original candidates still act; t_done is ignored.
        self.assertNotIn("t_done", s["profiles"][0]["result"]["reclaimed"][0].keys()
                         if s["profiles"][0]["result"]["reclaimed"] else [])
        t = self.task("t_done")
        self.assertEqual(t["status"], "done")
        self.assertEqual(t["consecutive_failures"], 5)


# ===========================================================================
# (2) Budget exhaustion -> exactly one [HEALTH] card, once
# ===========================================================================
class TestBudgetExhaustion(HealTestBase):
    def setUp(self):
        super().setUp()
        self.budget = 3
        # Four infra crash-loop tasks, same profile+signature -> the 4th must
        # exhaust the 3-reclaim budget and escalate.
        for i in range(4):
            self.add_task(f"t_budget_{i}", status="blocked", cf=2,
                          error=COMP_RE, block_kind=None)

    def test_three_reclaimed_one_escalation_one_card(self):
        s = self.heal()
        self.assertEqual(s["verdict"], "red")
        self.assertEqual(s["exit_code"], 2)

        reclaimed = [r["task_id"] for r in
                     s["profiles"][0]["result"]["reclaimed"]]
        held = [h["task_id"] for h in s["profiles"][0]["result"]["held"]]
        self.assertEqual(len(reclaimed), 3)
        self.assertEqual(len(held), 1)
        # Exactly one [HEALTH] card.
        cards = self.health_cards()
        self.assertEqual(len(cards), 1)
        self.assertIn("[HEALTH]", cards[0][2])
        self.assertEqual(cards[0][3], "nyarlathotep")
        self.assertEqual(cards[0][1], "ready")
        # The held task was not reclaimed (still blocked).
        held_tid = held[0]
        self.assertEqual(self.task(held_tid)["status"], "blocked")

    def test_second_run_opens_no_second_card(self):
        self.heal()
        s2 = self.heal()
        # Budget still exhausted (3 reclaims within the window) -> the existing
        # open card is deduped, so NO new card is opened this run.
        cards = self.health_cards()
        self.assertEqual(len(cards), 1)
        self.assertIsNone(s2["profiles"][0]["result"]["new_escalation"])
        self.assertEqual(len(s2["profiles"][0]["result"]["reclaimed"]), 0)

    def test_reclaims_in_window_filter(self):
        state = {"reclaims": [
            {"profile": "glaux", "signature": "compression", "at": T0 - HOUR},
            {"profile": "glaux", "signature": "compression", "at": T0 - 25 * HOUR},
            {"profile": "bubo", "signature": "compression", "at": T0 - HOUR},
            {"profile": "glaux", "signature": "timeout", "at": T0 - HOUR},
        ]}
        got = sh.reclaims_in_window(state, "glaux", "compression", T0, DAY)
        self.assertEqual(len(got), 1)      # only the in-window glaux/compression


# ===========================================================================
# (3) Endpoint probe gate: no reclaim into a red endpoint
# ===========================================================================
class TestEndpointGate(HealTestBase):
    def setUp(self):
        super().setUp()
        self.add_task("t_endpoint", status="blocked", cf=2,
                      error=ENDPOINT_RE, block_kind=None)

    def test_red_endpoint_holds_and_escalates(self):
        s = self.heal(probe_state={"glaux": "down"})
        self.assertEqual(s["verdict"], "red")
        self.assertEqual(s["exit_code"], 2)
        t = self.task("t_endpoint")
        self.assertEqual(t["status"], "blocked")        # not reclaimed
        self.assertEqual(t["consecutive_failures"], 2)  # counter preserved
        self.assertEqual(len(s["profiles"][0]["result"]["reclaimed"]), 0)
        self.assertEqual(len(self.health_cards()), 1)

    def test_green_endpoint_reclaims(self):
        s = self.heal(probe_state={"glaux": "up"})
        self.assertEqual(s["verdict"], "yellow")
        self.assertEqual(s["exit_code"], 1)
        t = self.task("t_endpoint")
        self.assertEqual(t["status"], "ready")
        self.assertEqual(t["consecutive_failures"], 0)
        self.assertEqual(len(self.health_cards()), 0)


# ===========================================================================
# Exit code 0 (green) — no candidates
# ===========================================================================
class TestGreen(HealTestBase):
    def test_no_candidates_green(self):
        # Only a 'done' task -> no crash-loop candidates at all.
        self.add_task("t_done", status="done", cf=9, error=COMP_RE)
        s = self.heal()
        self.assertEqual(s["verdict"], "green")
        self.assertEqual(s["exit_code"], 0)
        self.assertEqual(len(s["profiles"][0]["result"]["reclaimed"]), 0)
        self.assertEqual(len(s["profiles"][0]["result"]["held"]), 0)


# ===========================================================================
# Breaker-trip mirrors the dispatcher (per-task max_retries override)
# ===========================================================================
class TestBreakerTrip(HealTestBase):
    def test_default_limit_two(self):
        self.assertEqual(sh.DEFAULT_FAILURE_LIMIT, 2)

    def test_task_max_retries_override(self):
        # max_retries=1 -> trips at cf>=1 (dispatcher honours the override).
        self.add_task("t_override", status="blocked", cf=1,
                      error=COMP_RE, max_retries=1)
        s = self.heal()
        reclaimed = [r["task_id"] for r in
                     s["profiles"][0]["result"]["reclaimed"]]
        self.assertIn("t_override", reclaimed)

    def test_below_limit_not_breaker_trip(self):
        # cf=1 with no max_retries (default limit 2) is NOT a breaker-trip,
        # and has no repeated failed runs -> not a candidate at all.
        self.add_task("t_low", status="blocked", cf=1, error=COMP_RE)
        s = self.heal()
        self.assertEqual(s["verdict"], "green")
        self.assertEqual(self.task("t_low")["status"], "blocked")

    def test_repeated_runs_candidate(self):
        # Not breaker-tripped (cf below limit) but 2+ failed runs in window
        # with an identical signature -> 'repeated' crash-loop candidate.
        self.add_task("t_repeat", status="blocked", cf=1, error=COMP_RE)
        self.add_run("t_repeat", "crashed", COMP_RE, T0 - HOUR)
        self.add_run("t_repeat", "crashed", COMP_RE, T0 - HOUR // 2)
        s = self.heal()
        reclaimed = [r["task_id"] for r in
                     s["profiles"][0]["result"]["reclaimed"]]
        self.assertIn("t_repeat", reclaimed)


# ===========================================================================
# no_board: detect-only, no board mutation
# ===========================================================================
class TestNoBoard(HealTestBase):
    def setUp(self):
        super().setUp()
        self.add_task("t_nb", status="blocked", cf=2, error=COMP_RE)

    def test_detect_only_no_mutation(self):
        s = self.heal(no_board=True)
        # Candidate detected and would-be-reclaimed, but DB untouched.
        self.assertEqual(len(s["profiles"][0]["result"]["reclaimed"]), 1)
        t = self.task("t_nb")
        self.assertEqual(t["status"], "blocked")        # still blocked
        self.assertEqual(t["consecutive_failures"], 2)
        self.assertEqual(self.comments_for("t_nb"), [])
        self.assertEqual(len(self.health_cards()), 0)


# ===========================================================================
# Evidence + breaker log are written (spec: evidence every run)
# ===========================================================================
class TestEvidence(HealTestBase):
    def setUp(self):
        super().setUp()
        self.add_task("t_ev", status="blocked", cf=2, error=COMP_RE)

    def test_evidence_and_breaker_log(self):
        s = self.heal()
        self.assertIn("evidence_file", s)
        ev = Path(s["evidence_file"])
        self.assertTrue(ev.exists())
        data = json.loads(ev.read_text())
        self.assertEqual(data["scope"], "worker-crashloop")
        self.assertEqual(data["check"], "self-heal")
        self.assertIn("result", data["profiles"][0])

        bl = Path(self.breaker_log)
        self.assertTrue(bl.exists())
        line = bl.read_text().strip().splitlines()[-1]
        self.assertIn("glaux:worker-crashloop:self-heal", line)
        self.assertIn("reclaimed", line)


if __name__ == "__main__":
    main(verbosity=2)
