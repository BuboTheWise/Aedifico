"""Fixture tests for team_metrics.py."""
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "team_metrics.py"


def write_landing_fixture(path: Path, ok: bool = True):
    data = {
        "issue": {"number": 25, "state": "CLOSED" if ok else "OPEN", "title": "gate"},
        "default_branch": "main",
        "landing": {"sha": "a" * 40, "message": "fix (#25)"} if ok else None,
        "ci": "success",
        "has_ci": True,
        "prs": [],
    }
    path.write_text(json.dumps(data), encoding="utf-8")


def make_db(path: Path) -> None:
    now = int(time.time())
    con = sqlite3.connect(str(path))
    con.executescript(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY, title TEXT, body TEXT, status TEXT,
            assignee TEXT, created_by TEXT, created_at INTEGER, result TEXT
        );
        CREATE TABLE task_runs (
            id INTEGER PRIMARY KEY, task_id TEXT, profile TEXT, status TEXT,
            outcome TEXT, error TEXT, started_at INTEGER
        );
        CREATE TABLE task_comments (
            id INTEGER PRIMARY KEY, task_id TEXT, body TEXT
        );
        """
    )
    qa_body = (
        "repo: BuboTheWise/Aedifico\nissue: 25\nrepo_kind: own\n"
        "chain_step: qa\n"
    )
    land_body = (
        "repo: BuboTheWise/Aedifico\nissue: 25\nrepo_kind: own\n"
        "chain_step: landing\n"
    )
    rework_body = (
        "repo: BuboTheWise/Aedifico\nissue: 26\nrepo_kind: own\n"
        "chain_step: rework\n"
    )
    qa2_body = (
        "repo: BuboTheWise/Aedifico\nissue: 26\nrepo_kind: own\n"
        "chain_step: qa\n"
    )
    archived_body = "repo: BuboTheWise/Aedifico\nissue: 27\nchain_step: implement\n"
    tasks = [
        ("t_qa", "QA: #25", qa_body, "done", "node-1", "orch", now - 1000, "QA ACCEPT"),
        ("t_land", "FIX: land #25", land_body, "done", "node-1", "orch", now - 900, ""),
        ("t_qa2", "QA: #26", qa2_body, "done", "gpu-host", "orch", now - 800, "send-back"),
        ("t_rw", "FIX: rework #26", rework_body, "ready", "gpu-host", "orch", now - 700, ""),
        ("t_arch", "FIX: old", archived_body, "archived", "node-1", "orch", now - 600, ""),
        ("t_crash", "FIX: crash", archived_body, "ready", "node-1", "orch", now - 500, ""),
    ]
    con.executemany(
        "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?)", tasks
    )
    runs = [
        ("t_land", "node-1", "done", "completed", "", now - 400),
        ("t_crash", "node-1", "crashed", "crashed", "worker died", now - 300),
        ("t_arch", "node-1", "done", "completed", "", now - 200),
        ("t_qa2", "gpu-host", "done", "completed", "", now - 150),
        ("t_old", "node-1", "done", "completed", "", now - 20 * 86400),
    ]
    con.executemany(
        "INSERT INTO task_runs (task_id, profile, status, outcome, error, started_at) "
        "VALUES (?,?,?,?,?,?)",
        runs,
    )
    con.execute(
        "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?)",
        ("t_old", "FIX: old run", archived_body, "done", "node-1", "orch",
         now - 20 * 86400, ""),
    )
    con.execute(
        "INSERT INTO task_comments (task_id, body) VALUES (?,?)",
        ("t_qa", "QA ACCEPT with pytest 12 passed"),
    )
    con.commit()
    con.close()


def test_metrics_json_and_table(tmp_path):
    db = tmp_path / "kanban.db"
    make_db(db)
    fixtures = tmp_path / "fx"
    fixtures.mkdir()
    write_landing_fixture(fixtures / "t_land.json", ok=True)
    write_landing_fixture(fixtures / "BuboTheWise_Aedifico_25.json", ok=True)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--db", str(db), "--days", "7",
         "--json", "--no-github", "--fixture-dir", str(fixtures)],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    by = {(r["profile"], r["day"]): r for r in report["rows"]}
    node_rows = [r for r in report["rows"] if r["profile"] == "node-1"]
    gpu_rows = [r for r in report["rows"] if r["profile"] == "gpu-host"]
    assert node_rows and gpu_rows
    node = node_rows[0]
    assert node["runs_attempted"] == 3
    assert node["crashed_or_errored"] == 1
    assert node["crash_rate"] > 0
    assert node["wasted_runs"] >= 1
    assert node["landed_issues"] >= 1
    gpu = gpu_rows[0]
    assert gpu["rework_cards_created"] == 1
    assert gpu["qa_send_backs"] == 1
    totals = report["totals"]
    assert totals["runs_attempted"] == 4
    assert totals["qa_first_pass"] == 1

    table = subprocess.run(
        [sys.executable, str(SCRIPT), "--db", str(db), "--days", "7",
         "--no-github", "--fixture-dir", str(fixtures)],
        capture_output=True, text=True,
    )
    assert table.returncode == 0, table.stderr
    assert "profile" in table.stdout
    assert "node-1" in table.stdout
    assert "TOTAL" in table.stdout


def test_days_window_excludes_old_runs(tmp_path):
    db = tmp_path / "kanban.db"
    make_db(db)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--db", str(db), "--days", "1",
         "--json", "--no-github"],
        capture_output=True, text=True,
    )
    report = json.loads(proc.stdout)
    assert report["totals"]["runs_attempted"] == 4
