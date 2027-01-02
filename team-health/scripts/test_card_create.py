"""Tests for the lint-checked card create wrapper and the todo/ready guard."""
import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CREATE = SCRIPT_DIR / "card_create.py"
GUARD = SCRIPT_DIR / "guard_card_lint.py"
AEDIFICIO = SCRIPT_DIR.parents[1] / "scripts" / "aedifico"
FIXTURE_BAD = SCRIPT_DIR / "fixtures" / "opsis_bad_card.md"


def valid_card() -> str:
    return """lint: PASS — 1 coherent change, body <4KB, ~/Projects/Aedifico

repo: BuboTheWise/Aedifico
issue: 25
repo_kind: own
chain_step: implement
type: FIX

## Acceptance
- One checkable condition

### exit_check
End with kanban_request_review so the separate QA card can run.
"""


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


def run_create(tmp_path, body: str, title: str = "FIX: gate", extra=None):
    body_file = tmp_path / "card.md"
    body_file.write_text(body, encoding="utf-8")
    stub = write_stub(tmp_path)
    log = tmp_path / "hermes.log"
    env = os.environ.copy()
    env["HERMES_BIN"] = str(stub)
    env["HERMES_STUB_LOG"] = str(log)
    cmd = [sys.executable, str(CREATE), title, "--body-file", str(body_file), "--json"]
    if extra:
        cmd.extend(extra)
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env)
    calls = []
    if log.exists():
        calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    return proc, calls


def test_valid_dev_card_calls_hermes_with_positional_title(tmp_path):
    proc, calls = run_create(
        tmp_path, valid_card(), extra=["--parent", "t_parent", "--priority", "2",
                                       "--idempotency-key", "k1"]
    )
    assert proc.returncode == 0, proc.stderr
    assert calls, "hermes was not invoked"
    argv = calls[0]
    assert argv[1:4] == ["kanban", "create", "FIX: gate"]
    assert "--title" not in argv
    assert "--body-file" in argv
    assert "--parent" in argv and "t_parent" in argv
    assert "--priority" in argv and "2" in argv
    assert "--idempotency-key" in argv and "k1" in argv
    assert "--json" in argv


def test_failing_dev_card_is_refused(tmp_path):
    proc, calls = run_create(tmp_path, FIXTURE_BAD.read_text(encoding="utf-8"),
                             title="FIX: opsis")
    assert proc.returncode == 1
    assert "REFUSE" in proc.stderr
    assert calls == []


def test_non_dev_card_skips_lint(tmp_path):
    proc, calls = run_create(tmp_path, "rotate logs\n", title="[HEALTH] disk check")
    assert proc.returncode == 0, proc.stderr
    assert calls and calls[0][3] == "[HEALTH] disk check"


def test_aedifico_cli_create(tmp_path):
    body_file = tmp_path / "card.md"
    body_file.write_text(valid_card(), encoding="utf-8")
    stub = write_stub(tmp_path)
    log = tmp_path / "hermes.log"
    env = os.environ.copy()
    env["HERMES_BIN"] = str(stub)
    env["HERMES_STUB_LOG"] = str(log)
    proc = subprocess.run(
        [sys.executable, str(AEDIFICIO), "card", "create", "FIX: gate",
         "--body-file", str(body_file), "--json"],
        capture_output=True, text=True, env=env,
    )
    assert proc.returncode == 0, proc.stderr
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert calls[0][1:4] == ["kanban", "create", "FIX: gate"]


def _make_board(path: Path, rows):
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE tasks (id TEXT, title TEXT, body TEXT, status TEXT)")
    con.executemany("INSERT INTO tasks VALUES (?,?,?,?)", rows)
    con.commit()
    con.close()


def test_guard_blocks_failing_ready_dev_card(tmp_path):
    db = tmp_path / "kanban.db"
    _make_board(db, [
        ("t_bad", "FIX: bad", FIXTURE_BAD.read_text(encoding="utf-8"), "ready"),
        ("t_ok", "FIX: good", valid_card(), "todo"),
        ("t_health", "[HEALTH] disk", "rotate logs", "ready"),
        ("t_done", "FIX: done", FIXTURE_BAD.read_text(encoding="utf-8"), "done"),
    ])
    stub = write_stub(tmp_path)
    log = tmp_path / "hermes.log"
    env = os.environ.copy()
    env["HERMES_BIN"] = str(stub)
    env["HERMES_STUB_LOG"] = str(log)
    proc = subprocess.run(
        [sys.executable, str(GUARD), "--db", str(db)],
        capture_output=True, text=True, env=env,
    )
    assert proc.returncode == 0, proc.stderr
    assert "BLOCK t_bad" in proc.stdout
    assert "t_ok" not in proc.stdout
    assert "t_health" not in proc.stdout
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    kinds = [c[2] for c in calls]
    assert "comment" in kinds
    assert "block" in kinds
    block = next(c for c in calls if c[2] == "block")
    assert "--kind" in block and "needs_input" in block
    assert "t_bad" in block


def test_guard_dry_run_does_not_call_hermes(tmp_path):
    db = tmp_path / "kanban.db"
    _make_board(db, [
        ("t_bad", "FIX: bad", FIXTURE_BAD.read_text(encoding="utf-8"), "todo"),
    ])
    stub = write_stub(tmp_path)
    log = tmp_path / "hermes.log"
    env = os.environ.copy()
    env["HERMES_BIN"] = str(stub)
    env["HERMES_STUB_LOG"] = str(log)
    proc = subprocess.run(
        [sys.executable, str(GUARD), "--db", str(db), "--dry-run"],
        capture_output=True, text=True, env=env,
    )
    assert proc.returncode == 0
    assert "BLOCK t_bad" in proc.stdout
    assert not log.exists()
