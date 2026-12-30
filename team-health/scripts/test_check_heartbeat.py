#!/usr/bin/env python3
"""Tests for check_heartbeat.py — profile liveness probe (spec v2, t_3e13ef5e).

Spec §5 coverage:
  (a) dead endpoint + stale completion        -> RED
  (b) dead endpoint + fresh completion        -> AMBER
  (c) live endpoint                           -> GREEN
  (d) missing profile config                  -> RED with clear reason
  plus: probe timeout must not block the whole check > 10s total,
  completed-run signal keys off successful outcomes only, and the
  down-list gate output (§4).

Tests run against a temporary kanban DB with controlled data, synthetic
session dumps, and deterministic timestamps. No real network access.
"""

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import TestCase, main
from unittest import mock

# Ensure the module is importable (tests run from team-health/scripts/)
import check_heartbeat as hb


def _make_fake_db(db_path: str) -> sqlite3.Connection:
    """Create a task_runs table matching the real schema's relevant columns."""
    con = sqlite3.connect(db_path)
    con.execute(
        "CREATE TABLE IF NOT EXISTS task_runs ("
        "rowid INTEGER PRIMARY KEY, profile TEXT, outcome TEXT, "
        "started_at INTEGER, ended_at INTEGER)"
    )
    return con


def _insert_run(con, profile: str, outcome: str, started_hours_ago: float,
                ended_hours_ago=None) -> None:
    now = time.time()
    con.execute(
        "INSERT INTO task_runs (profile, outcome, started_at, ended_at) VALUES (?, ?, ?, ?)",
        (profile, outcome, int(now - started_hours_ago * 3600),
         None if ended_hours_ago is None else int(now - ended_hours_ago * 3600)),
    )


def _write_dump(session_dir: str, name: str, offset_hours: float) -> None:
    """Write a synthetic request_dump_*.json with the given mtime offset."""
    now = time.time()
    mtime = now - (offset_hours * 3600)
    dump = Path(session_dir) / name
    dump.write_text(json.dumps({"turn": "test", "content": "hello"}))
    os.utime(dump, (mtime, mtime))


def _probe_result(reachable: bool, error: str | None = None, config_error: bool = False) -> dict:
    return {"reachable": reachable, "status_code": 200 if reachable else None,
            "probe_ms": 5, "error": error, "config_error": config_error}


class TempDirMixin:
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hb_test_")
        self.db_path = Path(self.tmp) / "kanban.db"
        self.base = Path(self.tmp) / "hermes_home"
        self.th_dir = Path(self.tmp) / "team_health"
        (self.th_dir / "evidence").mkdir(parents=True)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Completed-run signal (§2)
# ---------------------------------------------------------------------------

class TestCompletedRunSignal(TempDirMixin, TestCase):
    def test_keys_off_completion_not_start(self):
        """A run that started 1h ago but never completed must NOT count."""
        con = _make_fake_db(self.db_path)
        _insert_run(con, "ghost", "reclaimed", started_hours_ago=1)
        self.db_path2 = None
        con.commit(); con.close()
        con = hb.connect(self.db_path)
        self.assertIsNone(hb.last_completed_run(con, "ghost"))

    def test_successful_completion_counts(self):
        con = _make_fake_db(self.db_path)
        _insert_run(con, "worker", "completed", started_hours_ago=5, ended_hours_ago=4.9)
        con.commit(); con.close()
        con = hb.connect(self.db_path)
        ts = hb.last_completed_run(con, "worker")
        self.assertIsNotNone(ts)
        # ~4.9h ago
        self.assertAlmostEqual(ts, time.time() - 4.9 * 3600, delta=120)

    def test_review_requested_counts_as_success(self):
        con = _make_fake_db(self.db_path)
        _insert_run(con, "rev", "review_requested", started_hours_ago=2, ended_hours_ago=1.9)
        con.commit(); con.close()
        con = hb.connect(self.db_path)
        self.assertIsNotNone(hb.last_completed_run(con, "rev"))

    def test_stale_completion_detected(self):
        con = _make_fake_db(self.db_path)
        _insert_run(con, "old", "completed", started_hours_ago=200, ended_hours_ago=199)
        con.commit(); con.close()
        con = hb.connect(self.db_path)
        ts = hb.last_completed_run(con, "old")
        self.assertIsNotNone(ts)
        self.assertLess(ts, time.time() - hb.WINDOW_DEFAULT_HOURS * 3600)

    def test_read_only_connection(self):
        """connect() must open with mode=ro."""
        con = _make_fake_db(self.db_path)
        con.commit(); con.close()
        ro = hb.connect(self.db_path)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                ro.execute("INSERT INTO task_runs (profile) VALUES ('x')")
        finally:
            ro.close()


# ---------------------------------------------------------------------------
# Classification matrix (§3, §5 a–d)
# ---------------------------------------------------------------------------

class TestClassifyHeartbeat(TestCase):
    NOW = int(datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc).timestamp())
    EDGE = NOW - hb.WINDOW_DEFAULT_HOURS * 3600

    def _fresh(self):
        return self.NOW - 3600  # 1h ago — inside window

    def test_a_dead_endpoint_stale_completion_red(self):
        status, reason = hb.classify_heartbeat(
            endpoint_reachable=False,
            last_completed_ts=self.EDGE - 3600,  # just outside window
            turns=[], evidence_files=[],
            window_hours=hb.WINDOW_DEFAULT_HOURS, now=self.NOW, window_edge=self.EDGE,
        )
        self.assertEqual(status, "red")
        self.assertIn("unreachable", reason)

    def test_a_dead_endpoint_no_completion_red(self):
        status, _ = hb.classify_heartbeat(
            endpoint_reachable=False, last_completed_ts=None,
            turns=[], evidence_files=[],
            window_hours=hb.WINDOW_DEFAULT_HOURS, now=self.NOW, window_edge=self.EDGE,
        )
        self.assertEqual(status, "red")

    def test_b_dead_endpoint_fresh_completion_amber(self):
        status, reason = hb.classify_heartbeat(
            endpoint_reachable=False, last_completed_ts=self._fresh(),
            turns=[], evidence_files=[],
            window_hours=hb.WINDOW_DEFAULT_HOURS, now=self.NOW, window_edge=self.EDGE,
        )
        self.assertEqual(status, "amber")
        self.assertIn("recovered", reason.lower())

    def test_c_live_endpoint_fresh_completion_green(self):
        status, reason = hb.classify_heartbeat(
            endpoint_reachable=True, last_completed_ts=self._fresh(),
            turns=[], evidence_files=[],
            window_hours=hb.WINDOW_DEFAULT_HOURS, now=self.NOW, window_edge=self.EDGE,
        )
        self.assertEqual(status, "green")

    def test_live_endpoint_stale_completion_yellow(self):
        status, reason = hb.classify_heartbeat(
            endpoint_reachable=True, last_completed_ts=self.EDGE - 3600,
            turns=[], evidence_files=[],
            window_hours=hb.WINDOW_DEFAULT_HOURS, now=self.NOW, window_edge=self.EDGE,
        )
        self.assertEqual(status, "yellow")

    def test_unprobed_fresh_completion_green(self):
        status, _ = hb.classify_heartbeat(
            endpoint_reachable=None, last_completed_ts=self._fresh(),
            turns=[], evidence_files=[],
            window_hours=hb.WINDOW_DEFAULT_HOURS, now=self.NOW, window_edge=self.EDGE,
        )
        self.assertEqual(status, "green")

    def test_unprobed_stale_completion_yellow(self):
        status, _ = hb.classify_heartbeat(
            endpoint_reachable=None, last_completed_ts=self.EDGE - 3600,
            turns=[], evidence_files=[],
            window_hours=hb.WINDOW_DEFAULT_HOURS, now=self.NOW, window_edge=self.EDGE,
        )
        self.assertEqual(status, "yellow")


# ---------------------------------------------------------------------------
# Profile discovery — hidden dirs excluded, 'default' deduped (§5d)
# ---------------------------------------------------------------------------

class TestDiscoverProfiles(TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.base = Path(self.tmp)
        # Real profiles: state markers present.
        (self.base / "profiles" / "glaux").mkdir(parents=True)
        (self.base / "profiles" / "glaux" / "sessions").mkdir()
        (self.base / "profiles" / "cthugha").mkdir(parents=True)
        (self.base / "profiles" / "cthugha" / "config.yaml").write_text("model: {}\n")
        # Junk that must never enter the down-list.
        (self.base / "profiles" / ".deleted").mkdir(parents=True)          # hidden dir
        (self.base / "profiles" / "aedifico-ph2-src").mkdir(parents=True)  # stray source checkout
        (self.base / "profiles" / "default").mkdir(parents=True)           # dir but seeded first

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_default_first_and_junk_excluded(self):
        names = hb.discover_profiles(self.base)
        self.assertEqual(names[0], "default")
        self.assertIn("glaux", names)
        self.assertIn("cthugha", names)
        self.assertNotIn(".deleted", names)
        self.assertNotIn("aedifico-ph2-src", names)
        # 'default' appears exactly once even though a directory exists for it
        self.assertEqual(names.count("default"), 1)

    def test_stateless_dir_skipped_but_explicit_list_still_works(self):
        """Discovery skips state-less dirs; check_profile still reports
        missing config as RED with a clear reason (spec §5d)."""
        self.assertNotIn("aedifico-ph2-src", hb.discover_profiles(self.base))

    def test_dedupe_preserves_order(self):
        self.assertEqual(hb.dedupe(["b", "a", "b", "c"]), ["b", "a", "c"])


# ---------------------------------------------------------------------------
# Endpoint probe (§1) — no real network except localhost
# ---------------------------------------------------------------------------

class _ModelsHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path == "/v1/models":
            body = b'{"data":[{"id":"qwen3:8b"}]}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args):
        pass


class TestEndpointProbe(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _ModelsHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.live_url = f"http://127.0.0.1:{cls.server.server_port}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def test_live_endpoint_reachable(self):
        res = hb.probe_endpoint(self.live_url, timeout=2)
        self.assertTrue(res["reachable"])
        self.assertEqual(res["status_code"], 200)
        self.assertIsNone(res["error"])

    def test_dead_endpoint_unreachable_fast(self):
        # Port 1 on loopback: connection refused immediately.
        t0 = time.monotonic()
        res = hb.probe_endpoint("http://127.0.0.1:1/v1", timeout=hb.PROBE_TIMEOUT_S)
        elapsed = time.monotonic() - t0
        self.assertFalse(res["reachable"])
        self.assertIsNotNone(res["error"])
        self.assertLess(elapsed, 5.0)

    def test_probe_total_budget_under_10s(self):
        """§5d: many hung endpoints must not block the whole check > 10s."""
        urls = {f"p{i}": "http://127.0.0.1:1/v1" for i in range(16)}
        # Patch probe_endpoint to hang past any sane timeout (simulates a black-holed route).
        def hung_probe(url, timeout=hb.PROBE_TIMEOUT_S):
            time.sleep(timeout + 5)
            return _probe_result(True)

        with mock.patch.object(hb, "probe_endpoint", hung_probe):
            t0 = time.monotonic()
            out = hb.probe_all(urls, budget_s=hb.PROBE_TOTAL_BUDGET_S)
            elapsed = time.monotonic() - t0
        self.assertLess(elapsed, hb.PROBE_TOTAL_BUDGET_S + 2.0)
        self.assertEqual(len(out), 16)

    def test_config_missing_profiles_not_probed(self):
        out = hb.probe_all({"ok": None, "fine": "http://127.0.0.1:1/v1"})
        self.assertFalse(out["ok"]["reachable"])
        self.assertIn("no endpoint", out["ok"]["error"])


class TestProfileConfigRead(TempDirMixin, TestCase):
    def test_missing_profile_config_red_reason(self):
        path = hb.profile_config_path(self.base, "cthugha")
        url, err = hb.read_llm_base_url(path)
        self.assertIsNone(url)
        self.assertIn("not found", err)
        self.assertTrue(str(path).endswith("profiles/cthugha/config.yaml"))

    def test_valid_config_extracts_base_url(self):
        cfg_dir = self.base / "profiles" / "glaux"
        cfg_dir.mkdir(parents=True)
        (cfg_dir / "config.yaml").write_text(
            "model:\n  default: qwen3.5:9b\n  base_url: http://glaux:11434/v1/\n")
        url, err = hb.read_llm_base_url(hb.profile_config_path(self.base, "glaux"))
        self.assertIsNone(err)
        self.assertEqual(url, "http://glaux:11434/v1")  # trailing slash stripped

    def test_config_without_base_url_errors(self):
        cfg_dir = self.base / "profiles" / "nourl"
        cfg_dir.mkdir(parents=True)
        (cfg_dir / "config.yaml").write_text("model:\n  default: qwen3.5:9b\n")
        url, err = hb.read_llm_base_url(hb.profile_config_path(self.base, "nourl"))
        self.assertIsNone(url)
        self.assertIn("base_url", err)

    def test_unparseable_config_errors(self):
        cfg_dir = self.base / "profiles" / "broken"
        cfg_dir.mkdir(parents=True)
        (cfg_dir / "config.yaml").write_text("\tnot: [valid: yaml")
        url, err = hb.read_llm_base_url(hb.profile_config_path(self.base, "broken"))
        self.assertIsNone(url)
        self.assertIn("unparseable", err)


# ---------------------------------------------------------------------------
# check_profile integration (§5 a–d) with injected probe results
# ---------------------------------------------------------------------------

class TestCheckProfile(TempDirMixin, TestCase):
    def _seed_db(self):
        con = _make_fake_db(self.db_path)
        _insert_run(con, "worker", "completed", started_hours_ago=2, ended_hours_ago=1)
        con.commit(); con.close()

    def test_d_missing_profile_config_is_red_with_reason(self):
        self._seed_db()
        rec = hb.check_profile("cthugha", self.db_path, self.base, self.th_dir,
                               window_hours=hb.WINDOW_DEFAULT_HOURS)
        ev = rec["evidence"]
        self.assertEqual(ev["result"]["status"], "red")
        self.assertIn("not found", ev["result"]["details"])

    def test_a_dead_endpoint_stale_completion_is_red(self):
        con = _make_fake_db(self.db_path)
        _insert_run(con, "worker", "completed", started_hours_ago=300, ended_hours_ago=299)
        con.commit(); con.close()
        rec = hb.check_profile("worker", self.db_path, self.base, self.th_dir,
                               window_hours=hb.WINDOW_DEFAULT_HOURS,
                               endpoint=_probe_result(False, error="Connection refused"))
        ev = rec["evidence"]
        self.assertEqual(ev["result"]["status"], "red")
        self.assertFalse(rec["signals"]["endpoint_reachable"])

    def test_b_dead_endpoint_fresh_completion_is_amber(self):
        self._seed_db()
        rec = hb.check_profile("worker", self.db_path, self.base, self.th_dir,
                               window_hours=hb.WINDOW_DEFAULT_HOURS,
                               endpoint=_probe_result(False, error="timed out"))
        ev = rec["evidence"]
        self.assertEqual(ev["result"]["status"], "amber")

    def test_c_live_endpoint_green(self):
        self._seed_db()
        rec = hb.check_profile("worker", self.db_path, self.base, self.th_dir,
                               window_hours=hb.WINDOW_DEFAULT_HOURS,
                               endpoint=_probe_result(True))
        ev = rec["evidence"]
        self.assertEqual(ev["result"]["status"], "green")

    def test_evidence_schema_compliance(self):
        self._seed_db()
        rec = hb.check_profile("worker", self.db_path, self.base, self.th_dir,
                               window_hours=hb.WINDOW_DEFAULT_HOURS,
                               endpoint=_probe_result(True))
        ev = rec["evidence"]
        for field in ("profile", "scope", "check", "result", "time"):
            self.assertIn(field, ev)
        res = ev["result"]
        self.assertIn(res["status"], ("green", "yellow", "amber", "red"))
        self.assertIsInstance(res["details"], str)
        self.assertIn("endpoint_probe", res["metrics"])


# ---------------------------------------------------------------------------
# Down-list gate output (§4)
# ---------------------------------------------------------------------------

class TestDownList(TempDirMixin, TestCase):
    def _rec(self, profile, status):
        ev = hb.build_evidence(
            profile=profile, status=status, reason="test",
            last_run_ts=int(time.time()) - 3600,
            endpoint=_probe_result(status != "green"),
            window_hours=hb.WINDOW_DEFAULT_HOURS,
        )
        return {"profile": profile, "evidence": ev}

    def test_red_goes_to_down_amber_to_suspect(self):
        results = [self._rec("cthugha", "red"), self._rec("grok", "amber"),
                   self._rec("bubo", "green")]
        out = self.th_dir / "state" / "down-profiles.json"
        written = hb.write_down_list(results, out, hb.WINDOW_DEFAULT_HOURS)
        self.assertEqual(written, out)
        data = json.loads(out.read_text())
        self.assertEqual([e["profile"] for e in data["down"]], ["cthugha"])
        self.assertEqual([e["profile"] for e in data["suspect"]], ["grok"])
        self.assertTrue(data["generated_at"])

    def test_unwritable_down_list_does_not_raise(self):
        results = [self._rec("cthugha", "red")]
        bad = Path(self.tmp) / "no-such" / "x.json"
        # Parent dirs get created; point at a file where a dir must be instead.
        blocker = Path(self.tmp) / "blocker"
        blocker.write_text("i am a file")
        with mock.patch.object(Path, "mkdir", side_effect=OSError("nope")):
            written = hb.write_down_list(results, blocker / "state" / "down-profiles.json",
                                         hb.WINDOW_DEFAULT_HOURS)
        self.assertIsNone(written)


# ---------------------------------------------------------------------------
# Legacy helper coverage (unchanged v1 behaviour kept for metrics)
# ---------------------------------------------------------------------------

class TestCorroboratingEvidence(TempDirMixin, TestCase):
    def test_collect_turns_sorted_newest_first(self):
        sess = self.base / "profiles" / "worker" / "sessions"
        sess.mkdir(parents=True)
        _write_dump(str(sess), "request_dump_001.json", 2.0)
        _write_dump(str(sess), "request_dump_002.json", 0.5)
        turns, total = hb.collect_turns("worker", 20, self.base)
        self.assertEqual(total, 2)
        # newest first => largest mtime first
        self.assertGreaterEqual(turns[0]["mtime"], turns[1]["mtime"])

    def test_collect_turns_missing_dir(self):
        turns, total = hb.collect_turns("nobody", 20, self.base)
        self.assertEqual((turns, total), ([], 0))

    def test_evidence_files_collected(self):
        (self.th_dir / "evidence" / "probe-worker.json").write_text("{}")
        files = hb.collect_evidence_files(self.th_dir, "worker", 5)
        self.assertEqual(len(files), 1)


if __name__ == "__main__":
    main()