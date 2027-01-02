"""Tests for verify_landing.py and scan_false_done.py."""
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import verify_landing

VERIFY = Path(__file__).resolve().parent / "verify_landing.py"
SCAN = Path(__file__).resolve().parent / "scan_false_done.py"


def write_fixture(path: Path, **over):
    data = {
        "issue": {"number": 25, "state": "CLOSED", "title": "gate"},
        "default_branch": "main",
        "landing": {"sha": "a" * 40, "message": "fix gate (#25)"},
        "ci": "success",
        "has_ci": True,
        "prs": [],
    }
    data.update(over)
    path.write_text(json.dumps(data), encoding="utf-8")


def run_verify(fixture: Path, kind="own"):
    return subprocess.run(
        [sys.executable, str(VERIFY), "--repo", "BuboTheWise/Aedifico",
         "--issue", "25", "--repo-kind", kind, "--fixture", str(fixture), "--json"],
        capture_output=True, text=True,
    )


def test_landing_pass(tmp_path):
    fixture = tmp_path / "ok.json"
    write_fixture(fixture)
    proc = run_verify(fixture)
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["ok"] is True


def test_not_landed(tmp_path):
    fixture = tmp_path / "noland.json"
    write_fixture(fixture, landing=None)
    proc = run_verify(fixture)
    assert proc.returncode == 1
    assert json.loads(proc.stdout)["reason"] == "not_landed"


def test_ci_not_green(tmp_path):
    fixture = tmp_path / "ci.json"
    write_fixture(fixture, ci="failure")
    proc = run_verify(fixture)
    assert json.loads(proc.stdout)["reason"] == "ci_not_green"


def test_issue_open(tmp_path):
    fixture = tmp_path / "open.json"
    write_fixture(fixture, issue={"number": 25, "state": "OPEN", "title": "gate"})
    proc = run_verify(fixture)
    assert json.loads(proc.stdout)["reason"] == "issue_not_closed"


def test_scan_flags_false_done(tmp_path):
    db = tmp_path / "kanban.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE tasks (id TEXT, body TEXT, status TEXT)")
    con.execute(
        "INSERT INTO tasks VALUES (?,?,?)",
        ("t_bad", "repo: BuboTheWise/Aedifico\nissue: 25\nrepo_kind: own\n", "done"),
    )
    con.commit()
    con.close()
    fixtures = tmp_path / "fx"
    fixtures.mkdir()
    write_fixture(fixtures / "t_bad.json", landing=None)
    proc = subprocess.run(
        [sys.executable, str(SCAN), "--db", str(db), "--fixture-dir", str(fixtures)],
        capture_output=True, text=True,
    )
    assert proc.returncode == 1
    assert "FALSE_DONE t_bad" in proc.stdout


def test_search_finds_commit_beyond_last_30(monkeypatch):
    calls = []

    def fake_gh(args):
        calls.append(args)
        joined = " ".join(args)
        if args[:3] == ["api", "-X", "GET"] and "search/commits" in args:
            return {
                "items": [{
                    "sha": "b" * 40,
                    "commit": {"message": "land the gate (#25)\n\nolder than 30 commits"},
                }]
            }
        if "compare/" in joined:
            return {"status": "ahead"}
        if args[:2] == ["pr", "list"]:
            return []
        if "timeline" in joined:
            return []
        if "/commits?" in joined:
            return []
        raise AssertionError(args)

    monkeypatch.setattr(verify_landing, "gh_json", fake_gh)
    found = verify_landing.find_landing_commit("BuboTheWise/Aedifico", 25, "main")
    assert found is not None
    assert found["sha"] == "b" * 40
    assert any("search/commits" in " ".join(c) for c in calls)


def test_paginate_finds_issue_commit_on_later_page(monkeypatch):
    pages = {
        1: [{"sha": "c" * 40, "commit": {"message": "unrelated"}}] * 100,
        2: [{"sha": "d" * 40, "commit": {"message": "fix issue 25"}}],
    }

    def fake_gh(args):
        joined = " ".join(args)
        if "search/commits" in joined:
            return {"items": []}
        if args[:2] == ["pr", "list"]:
            return []
        if "timeline" in joined:
            return []
        if "/commits?" in joined:
            page = 1
            if "page=2" in joined:
                page = 2
            return pages.get(page, [])
        raise AssertionError(args)

    monkeypatch.setattr(verify_landing, "gh_json", fake_gh)
    found = verify_landing.find_landing_commit("BuboTheWise/Aedifico", 25, "main")
    assert found is not None
    assert found["sha"] == "d" * 40


def test_merged_pr_merge_commit_counts(monkeypatch):
    def fake_gh(args):
        joined = " ".join(args)
        if "search/commits" in joined:
            return {"items": []}
        if args[:2] == ["pr", "list"]:
            return [{
                "number": 9,
                "title": "gate #25",
                "body": "closes #25",
                "state": "MERGED",
                "mergedAt": "2026-12-01T00:00:00Z",
                "mergeCommit": {"oid": "e" * 40},
            }]
        if "compare/" in joined:
            return {"status": "identical"}
        if "timeline" in joined:
            return []
        if "/commits?" in joined:
            return []
        raise AssertionError(args)

    monkeypatch.setattr(verify_landing, "gh_json", fake_gh)
    found = verify_landing.find_landing_commit("BuboTheWise/Aedifico", 25, "main")
    assert found["sha"] == "e" * 40
