"""End-to-end third-party chain: lint, QA ACCEPT, landing, false-done scan."""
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
VERIFY = SCRIPT_DIR / "verify_landing.py"
SCAN = SCRIPT_DIR / "scan_false_done.py"


def write_card(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


def implement_body(kind: str = "third-party") -> str:
    return f"""lint: PASS — 1 coherent change, body <4KB, ~/Projects/Aedifico

repo: example/upstream
issue: 12
repo_kind: {kind}
chain_step: implement
type: FIX

## Acceptance
- One checkable condition

### exit_check
End with kanban_request_review so the separate QA card can run.
"""


def qa_body(kind: str = "third-party") -> str:
    return f"""lint: PASS — 1 coherent change, body <4KB, ~/Projects/Aedifico

repo: example/upstream
issue: 12
repo_kind: {kind}
chain_step: qa
type: RUN

## Acceptance
- Tests recorded on the card

### exit_check
If any test failed, send-back and create a rework card.
If QA ACCEPT, release the landing card.
"""


def landing_body(kind: str = "third-party") -> str:
    return f"""lint: PASS — 1 coherent change, body <4KB, ~/Projects/Aedifico

repo: example/upstream
issue: 12
pr: 9
repo_kind: {kind}
chain_step: landing
type: RUN

## Acceptance
- Our PR is submitted, complete, CI not red, and linked on this card
- gh pr view 9 --repo example/upstream shows state OPEN

### exit_check
Run python3 team-health/scripts/verify_landing.py --repo example/upstream --issue 12 --repo-kind third-party.
Confirm the open PR is linked on the card. Complete only on exit 0.
Do not merge upstream.
"""


def open_pr_fixture(**over):
    data = {
        "issue": {"number": 12, "state": "OPEN", "title": "upstream bug"},
        "default_branch": "main",
        "landing": None,
        "ci": "success",
        "has_ci": True,
        "repo": "example/upstream",
        "prs": [{
            "number": 9,
            "title": "Fix upstream bug #12",
            "body": "Fixes #12",
            "state": "OPEN",
            "mergedAt": None,
            "isDraft": False,
            "url": "https://github.com/example/upstream/pull/9",
            "ci": "success",
        }],
    }
    data.update(over)
    return data


def test_third_party_cards_pass_lint(tmp_path):
    for name, body in (
        ("implement.md", implement_body()),
        ("qa.md", qa_body()),
        ("landing.md", landing_body()),
        ("implement_us.md", implement_body("third_party")),
    ):
        path = write_card(tmp_path, name, body)
        assert card_lint.lint(str(path)) == [], name


def test_third_party_landing_waiting_for_merge_fails_lint(tmp_path):
    body = landing_body() + "\nWait for the maintainer to merge.\n"
    path = write_card(tmp_path, "wait.md", body)
    fails = card_lint.lint(str(path))
    assert any("maintainer" in f or "merge" in f for f in fails)


def test_verify_open_unmerged_pr_passes(tmp_path):
    fixture = tmp_path / "open.json"
    fixture.write_text(json.dumps(open_pr_fixture()), encoding="utf-8")
    card = write_card(tmp_path, "landing.md", landing_body())
    proc = subprocess.run(
        [sys.executable, str(VERIFY), "--repo", "example/upstream", "--issue", "12",
         "--repo-kind", "third_party", "--pr", "9", "--card-body", str(card),
         "--fixture", str(fixture), "--json"],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    result = json.loads(proc.stdout)
    assert result["ok"] is True
    assert result["detail"] == "third-party PR submitted"


def test_verify_unlinked_pr_fails(tmp_path):
    fixture = tmp_path / "open.json"
    fixture.write_text(json.dumps(open_pr_fixture()), encoding="utf-8")
    card = write_card(tmp_path, "nolink.md", landing_body().replace("pr: 9\n", ""))
    proc = subprocess.run(
        [sys.executable, str(VERIFY), "--repo", "example/upstream", "--issue", "12",
         "--repo-kind", "third-party", "--card-body", str(card),
         "--fixture", str(fixture), "--json"],
        capture_output=True, text=True,
    )
    assert proc.returncode == 1
    assert json.loads(proc.stdout)["reason"] == "pr_not_linked"


def test_verify_red_ci_fails(tmp_path):
    fixture = tmp_path / "red.json"
    data = open_pr_fixture()
    data["prs"][0]["ci"] = "failure"
    data["ci"] = "failure"
    fixture.write_text(json.dumps(data), encoding="utf-8")
    card = write_card(tmp_path, "landing.md", landing_body())
    proc = subprocess.run(
        [sys.executable, str(VERIFY), "--repo", "example/upstream", "--issue", "12",
         "--repo-kind", "third-party", "--card-body", str(card),
         "--fixture", str(fixture), "--json"],
        capture_output=True, text=True,
    )
    assert proc.returncode == 1
    assert json.loads(proc.stdout)["reason"] == "ci_red"


def test_scan_does_not_flag_unmerged_third_party_pr(tmp_path):
    db = tmp_path / "kanban.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE tasks (id TEXT, body TEXT, status TEXT)")
    con.execute(
        "INSERT INTO tasks VALUES (?,?,?)",
        ("t_up", landing_body(), "done"),
    )
    con.commit()
    con.close()
    fixtures = tmp_path / "fx"
    fixtures.mkdir()
    (fixtures / "t_up.json").write_text(json.dumps(open_pr_fixture()), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(SCAN), "--db", str(db), "--fixture-dir", str(fixtures)],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "OK t_up" in proc.stdout
    assert "FALSE_DONE" not in proc.stdout


def test_qa_accept_creates_third_party_landing(tmp_path):
    stub = tmp_path / "hermes"
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "log = os.environ['HERMES_STUB_LOG']\n"
        "with open(log, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps(sys.argv) + '\\n')\n"
        "if sys.argv[1:3] == ['kanban', 'create']:\n"
        "    body_file = sys.argv[sys.argv.index('--body-file') + 1]\n"
        "    Path(os.environ['HERMES_STUB_BODY']).write_text(\n"
        "        Path(body_file).read_text(encoding='utf-8'), encoding='utf-8')\n"
        "    print(json.dumps({'id': 't_land'}))\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    handoff = tmp_path / "handoff.txt"
    handoff.write_text("pytest: 12 passed\nexit_status: 0\nQA ACCEPT\n", encoding="utf-8")
    env = os.environ.copy()
    env["HERMES_BIN"] = str(stub)
    env["HERMES_STUB_LOG"] = str(tmp_path / "hermes.log")
    env["HERMES_STUB_BODY"] = str(tmp_path / "created.md")
    proc = subprocess.run(
        [sys.executable, str(QA), "--handoff", str(handoff),
         "--repo", "example/upstream", "--issue", "12", "--parent", "t_qa",
         "--apply", "--repo-kind", "third_party",
         "--db", str(tmp_path / "missing.db")],
        capture_output=True, text=True, env=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    created = (tmp_path / "created.md").read_text(encoding="utf-8")
    assert "repo_kind: third-party" in created
    assert "verify_landing.py --repo example/upstream" in created
    assert "--repo-kind third-party" in created
    assert "Never merge" in created
    assert card_lint.lint(str(tmp_path / "created.md")) == []
