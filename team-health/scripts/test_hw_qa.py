"""Tests for human hardware-QA cards."""
import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import card_lint

SCRIPT_DIR = Path(__file__).resolve().parent
QA = SCRIPT_DIR / "qa_gate.py"
SCAN = SCRIPT_DIR / "scan_false_done.py"
GUARD = SCRIPT_DIR / "guard_card_lint.py"


def hw_body() -> str:
    return """lint: PASS — 1 coherent change, body <4KB, ~/Projects/Aedifico

repo: BuboTheWise/Aedifico
issue: 25
repo_kind: own
chain_step: hw_qa
requires_hardware: true
type: RUN

## Acceptance
- Owner records pass/fail for each numbered step

### QA steps
1. Run the listed command on the hardware host.
2. Look for the expected device string.
3. PASS if the string appears; FAIL otherwise.
4. Paste command output in a card comment.

### exit_check
Post the numbered steps, then hermes kanban request-review. Do not complete.
"""


def write_card(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "hw.md"
    path.write_text(body, encoding="utf-8")
    return path


def make_db(path: Path, *, done: bool, owner_comment: bool, review: bool) -> None:
    con = sqlite3.connect(str(path))
    con.executescript(
        """
        CREATE TABLE tasks (id TEXT, title TEXT, body TEXT, status TEXT);
        CREATE TABLE task_events (
            id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER
        );
        CREATE TABLE task_comments (
            id INTEGER PRIMARY KEY, task_id TEXT, author TEXT, body TEXT, created_at INTEGER
        );
        """
    )
    status = "done" if done else "ready"
    con.execute(
        "INSERT INTO tasks VALUES (?,?,?,?)",
        ("t_hw", "[HW:human] vulkan trial", hw_body(), status),
    )
    if review:
        con.execute(
            "INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?,?,?,?)",
            ("t_hw", "review_requested", "{}", 100),
        )
    con.execute(
        "INSERT INTO task_comments (task_id, author, body, created_at) VALUES (?,?,?,?)",
        ("t_hw", "worker", "1. numbered steps posted", 90),
    )
    if owner_comment:
        con.execute(
            "INSERT INTO task_comments (task_id, author, body, created_at) VALUES (?,?,?,?)",
            ("t_hw", "owner", "12 passed\nexit_status: 0\nQA ACCEPT", 110),
        )
    con.commit()
    con.close()


def write_stub(tmp_path: Path) -> Path:
    stub = tmp_path / "hermes"
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "log = os.environ['HERMES_STUB_LOG']\n"
        "with open(log, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps(sys.argv) + '\\n')\n"
        "if sys.argv[1:3] == ['kanban', 'create']:\n"
        "    print(json.dumps({'id': 't_created'}))\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    return stub


def test_hw_qa_card_passes_lint(tmp_path):
    path = write_card(tmp_path, hw_body())
    assert card_lint.lint(str(path)) == []


def test_hw_qa_complete_without_request_review_fails_lint(tmp_path):
    body = hw_body().replace(
        "Post the numbered steps, then hermes kanban request-review. Do not complete.",
        "Call kanban_complete when the plan is written.",
    )
    path = write_card(tmp_path, body)
    fails = card_lint.lint(str(path))
    assert fails
    joined = "\n".join(fails)
    assert "request-review" in joined or "complete" in joined


def test_requires_hardware_needs_hw_qa_step(tmp_path):
    body = hw_body().replace("chain_step: hw_qa", "chain_step: qa")
    path = write_card(tmp_path, body)
    fails = card_lint.lint(str(path))
    assert any("hw_qa" in f for f in fails)


def test_qa_gate_reads_owner_comment(tmp_path):
    db = tmp_path / "kanban.db"
    make_db(db, done=False, owner_comment=True, review=True)
    proc = subprocess.run(
        [sys.executable, str(QA), "--from-card", "t_hw",
         "--repo", "BuboTheWise/Aedifico", "--issue", "25", "--parent", "t_hw",
         "--db", str(db)],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.startswith("accept:")


def test_qa_gate_rejects_missing_owner_comment(tmp_path):
    db = tmp_path / "kanban.db"
    make_db(db, done=False, owner_comment=False, review=True)
    proc = subprocess.run(
        [sys.executable, str(QA), "--from-card", "t_hw",
         "--repo", "BuboTheWise/Aedifico", "--issue", "25", "--parent", "t_hw",
         "--db", str(db)],
        capture_output=True, text=True,
    )
    assert proc.returncode == 1
    assert "owner result comment" in proc.stdout


def test_scan_flags_hw_qa_done_without_owner_comment(tmp_path):
    db = tmp_path / "kanban.db"
    make_db(db, done=True, owner_comment=False, review=True)
    proc = subprocess.run(
        [sys.executable, str(SCAN), "--db", str(db)],
        capture_output=True, text=True,
    )
    assert proc.returncode == 1
    assert "FALSE_DONE t_hw" in proc.stdout
    assert "hw_qa" in proc.stdout


def test_scan_accepts_hw_qa_with_owner_comment(tmp_path):
    db = tmp_path / "kanban.db"
    make_db(db, done=True, owner_comment=True, review=True)
    proc = subprocess.run(
        [sys.executable, str(SCAN), "--db", str(db), "--fixture-dir", str(tmp_path)],
        capture_output=True, text=True,
    )
    proc = subprocess.run(
        [sys.executable, str(SCAN), "--db", str(db)],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "OK t_hw" in proc.stdout


def test_guard_flags_done_hw_qa_without_owner_comment(tmp_path):
    db = tmp_path / "kanban.db"
    make_db(db, done=True, owner_comment=False, review=False)
    stub = write_stub(tmp_path)
    env = os.environ.copy()
    env["HERMES_BIN"] = str(stub)
    env["HERMES_STUB_LOG"] = str(tmp_path / "hermes.log")
    proc = subprocess.run(
        [sys.executable, str(GUARD), "--db", str(db)],
        capture_output=True, text=True, env=env,
    )
    assert proc.returncode == 0, proc.stderr
    assert "REOPEN t_hw" in proc.stdout
