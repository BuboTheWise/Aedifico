"""Tests for qa_gate.py judgment, create argv, and idempotent --apply."""
import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "qa_gate.py"


def run_gate(tmp_path, text: str, extra=None, env=None):
    handoff = tmp_path / "handoff.txt"
    handoff.write_text(text, encoding="utf-8")
    cmd = [sys.executable, str(SCRIPT), "--handoff", str(handoff),
           "--repo", "BuboTheWise/Aedifico", "--issue", "25", "--parent", "t_qa"]
    if extra:
        cmd.extend(extra)
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


def write_stub(tmp_path: Path) -> Path:
    stub = tmp_path / "hermes"
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "log = os.environ['HERMES_STUB_LOG']\n"
        "with open(log, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps(sys.argv) + '\\n')\n"
        "if sys.argv[1:3] == ['kanban', 'create']:\n"
        "    if '--title' in sys.argv:\n"
        "        sys.stderr.write('title must be positional\\n')\n"
        "        sys.exit(2)\n"
        "    print(json.dumps({'id': 't_created'}))\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    return stub


def landing_body() -> str:
    return (
        "lint: PASS — 1 coherent change, ~/Projects/Aedifico\n\n"
        "repo: BuboTheWise/Aedifico\nissue: 25\nrepo_kind: own\n"
        "chain_step: landing\ntype: FIX\n\n"
        "## Acceptance\n- verify_landing.py exits 0 for issue 25\n\n"
        "### exit_check\n"
        "python3 team-health/scripts/verify_landing.py --repo BuboTheWise/Aedifico --issue 25\n"
    )


def make_db(path: Path, landing_status: str = "blocked") -> None:
    con = sqlite3.connect(str(path))
    con.execute(
        "CREATE TABLE tasks (id TEXT, title TEXT, body TEXT, status TEXT)"
    )
    con.execute(
        "CREATE TABLE task_links (parent_id TEXT, child_id TEXT)"
    )
    con.execute(
        "INSERT INTO tasks VALUES (?,?,?,?)",
        ("t_qa", "QA: #25", "chain_step: qa\nrepo: BuboTheWise/Aedifico\nissue: 25\n", "running"),
    )
    con.execute(
        "INSERT INTO tasks VALUES (?,?,?,?)",
        ("t_land", "FIX: land #25", landing_body(), landing_status),
    )
    con.execute("INSERT INTO task_links VALUES (?,?)", ("t_qa", "t_land"))
    con.commit()
    con.close()


def stub_env(tmp_path: Path) -> dict:
    stub = write_stub(tmp_path)
    log = tmp_path / "hermes.log"
    env = os.environ.copy()
    env["HERMES_BIN"] = str(stub)
    env["HERMES_STUB_LOG"] = str(log)
    env["HERMES_KANBAN_DB"] = str(tmp_path / "missing.db")
    return env


def read_calls(tmp_path: Path):
    log = tmp_path / "hermes.log"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def test_failing_tests_send_back(tmp_path):
    proc = run_gate(tmp_path, "426 passed, 26 failed\nQA ACCEPT\n")
    assert proc.returncode == 1
    assert "send_back" in proc.stdout
    assert "failing tests" in proc.stdout


def test_no_evidence_send_back(tmp_path):
    proc = run_gate(tmp_path, "looks good, QA ACCEPT\n")
    assert proc.returncode == 1
    assert "no recorded test evidence" in proc.stdout


def test_clean_accept(tmp_path):
    proc = run_gate(tmp_path, "pytest: 12 passed\nexit_status: 0\nQA ACCEPT\n")
    assert proc.returncode == 0
    assert proc.stdout.startswith("accept:")


def test_apply_creates_with_positional_title(tmp_path):
    env = stub_env(tmp_path)
    proc = run_gate(
        tmp_path,
        "pytest: 12 passed\nexit_status: 0\nQA ACCEPT\n",
        extra=["--apply", "--db", str(tmp_path / "missing.db")],
        env=env,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    calls = read_calls(tmp_path)
    create = next(c for c in calls if c[1:3] == ["kanban", "create"])
    assert create[3] == "FIX: land #25"
    assert "--title" not in create
    assert "--body-file" in create
    assert "landing_card t_created" in proc.stdout


def test_apply_reuses_existing_landing_card(tmp_path):
    db = tmp_path / "kanban.db"
    make_db(db, landing_status="blocked")
    env = stub_env(tmp_path)
    proc = run_gate(
        tmp_path,
        "pytest: 12 passed\nexit_status: 0\nQA ACCEPT\n",
        extra=["--apply", "--db", str(db)],
        env=env,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "landing_card t_land released" in proc.stdout
    calls = read_calls(tmp_path)
    assert not any(c[1:3] == ["kanban", "create"] for c in calls)
    assert any(c[1:3] == ["kanban", "unblock"] and "t_land" in c for c in calls)


def test_apply_reports_ready_landing_without_second_create(tmp_path):
    db = tmp_path / "kanban.db"
    make_db(db, landing_status="ready")
    env = stub_env(tmp_path)
    proc = run_gate(
        tmp_path,
        "pytest: 12 passed\nexit_status: 0\nQA ACCEPT\n",
        extra=["--apply", "--db", str(db)],
        env=env,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "landing_card t_land existing" in proc.stdout
    calls = read_calls(tmp_path)
    assert not any(c[1:3] == ["kanban", "create"] for c in calls)
