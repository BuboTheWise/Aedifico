#!/usr/bin/env python3
"""qa_gate.py — QA card exit check.

A QA handoff with any failing test, or with no recorded test evidence,
is a send-back: create a rework card through the lint-checked create wrapper.
QA ACCEPT releases the existing landing card when the chain already has one.
Never writes kanban.db.

Usage:
  qa_gate.py --handoff PATH --repo OWNER/NAME --issue N --parent ID
             [--apply] [--assignee PROFILE] [--db PATH]
             [--repo-kind own|third-party|third_party]
  qa_gate.py --from-card TASK --repo OWNER/NAME --issue N --parent ID
             --db PATH [--apply] [--repo-kind ...]
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import card_create  # noqa: E402
import card_gate  # noqa: E402
import hw_qa_evidence  # noqa: E402

FAIL_RE = re.compile(
    r"\b([1-9]\d*)\s+failed\b|\bfailures?\s*[:=]\s*[1-9]|\bFAILED\b|\bexit(?:_status| code)?:\s*[1-9]",
    re.I,
)
EVIDENCE_RE = re.compile(
    r"\b\d+\s+passed\b|\bexit(?:_status| code)?:\s*0\b|\btest_exit:\s*0\b|pytest",
    re.I,
)
ACCEPT_RE = re.compile(r"\b(ACCEPT|APPROVED|QA ACCEPT)\b")
CHAIN_STEP_RE = re.compile(r"(?im)^chain_step:\s+(\S+)\s*$")
REPO_RE = re.compile(r"(?im)^repo:\s+(\S+/\S+)\s*$")
ISSUE_RE = re.compile(r"(?im)^issue:\s+([0-9]+)\s*$")


def run_kanban(args: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [card_gate.hermes_bin(), "kanban", *args],
        capture_output=True, text=True, timeout=60,
    )


def judge(text: str) -> Tuple[str, str]:
    if not EVIDENCE_RE.search(text or ""):
        return "send_back", "no recorded test evidence"
    if FAIL_RE.search(text or ""):
        return "send_back", "handoff shows failing tests"
    if ACCEPT_RE.search(text or ""):
        return "accept", "QA ACCEPT"
    return "send_back", "no QA ACCEPT verdict"


def default_db() -> str:
    return os.environ.get("HERMES_KANBAN_DB") or str(Path.home() / ".hermes" / "kanban.db")


def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return bool(row)


def find_chain_card(db: Optional[str], parent: str, repo: str, issue: int,
                    chain_step: str) -> Optional[Tuple[str, str]]:
    """Return (task_id, status) for an existing chain card, if the DB is readable."""
    if not db or not Path(db).is_file():
        return None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        rows = []
        if _table_exists(con, "task_links"):
            rows = con.execute(
                "SELECT t.id, t.title, t.body, t.status FROM task_links l "
                "JOIN tasks t ON t.id = l.child_id WHERE l.parent_id = ?",
                (parent,),
            ).fetchall()
        if not rows:
            rows = con.execute(
                "SELECT id, title, body, status FROM tasks WHERE status != 'archived'"
            ).fetchall()
        for task_id, title, body, status in rows:
            body = body or ""
            step_m = CHAIN_STEP_RE.search(body)
            repo_m = REPO_RE.search(body)
            issue_m = ISSUE_RE.search(body)
            if not step_m or step_m.group(1) != chain_step:
                continue
            if repo_m and repo_m.group(1) != repo:
                continue
            if issue_m and int(issue_m.group(1)) != int(issue):
                continue
            if repo_m and issue_m:
                return str(task_id), str(status or "")
            title_l = (title or "").lower()
            if chain_step in title_l or (chain_step == "landing" and "land" in title_l):
                return str(task_id), str(status or "")
        return None
    except sqlite3.Error:
        return None
    finally:
        con.close()


def release_card(task_id: str, status: str, reason: str) -> str:
    status = (status or "").lower()
    if status == "done":
        return "already_done"
    if status in ("blocked",):
        proc = run_kanban(["unblock", task_id, "--reason", reason])
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr or proc.stdout or "unblock failed")
        return "released"
    return "existing"


def create_card(title: str, body: str, assignee: Optional[str],
                parent: Optional[str] = None, idem: Optional[str] = None) -> str:
    extra: List[str] = []
    if assignee:
        extra.extend(["--assignee", assignee])
    if parent:
        extra.extend(["--parent", parent])
    if idem:
        extra.extend(["--idempotency-key", idem])
    extra.append("--json")
    return card_create.create_checked(title, body, extra, force_lint=True)


def landing_body(repo: str, issue: int, repo_kind: str = "own") -> str:
    kind = card_gate.normalize_repo_kind(repo_kind)
    if kind == "third-party":
        return (
            f"lint: PASS — 1 coherent change, ~/Projects/Aedifico\n\n"
            f"repo: {repo}\nissue: {issue}\nrepo_kind: third-party\n"
            f"chain_step: landing\ntype: FIX\n\n"
            f"## Acceptance\n"
            f"- Our PR for issue {issue} is submitted, complete, CI not red, and linked on this card\n"
            f"- Confirm with API readback: gh pr view --repo {repo}\n"
            f"- Never merge or close anything upstream. Maintainer merge is not a gate.\n\n"
            f"### exit_check\n"
            f"python3 team-health/scripts/verify_landing.py --repo {repo} --issue {issue} "
            f"--repo-kind third-party\n"
            f"Complete only when the open PR is linked on the card and verify_landing.py exits 0.\n"
        )
    return (
        f"lint: PASS — 1 coherent change, ~/Projects/Aedifico\n\n"
        f"repo: {repo}\nissue: {issue}\nrepo_kind: own\n"
        f"chain_step: landing\ntype: FIX\n\n"
        f"## Acceptance\n- verify_landing.py exits 0 for issue {issue}\n\n"
        f"### exit_check\n"
        f"python3 team-health/scripts/verify_landing.py --repo {repo} --issue {issue}\n"
    )


def rework_body(repo: str, issue: int, detail: str, repo_kind: str = "own") -> str:
    kind = card_gate.normalize_repo_kind(repo_kind) or "own"
    return (
        f"lint: PASS — 1 coherent change, ~/Projects/Aedifico\n\n"
        f"repo: {repo}\nissue: {issue}\nrepo_kind: {kind}\n"
        f"chain_step: rework\ntype: FIX\n\n"
        f"## Acceptance\n- Rework the QA send-back: {detail}\n\n"
        f"### exit_check\nRequest review so the QA card can run again.\n"
    )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--handoff")
    parser.add_argument("--from-card")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--issue", required=True, type=int)
    parser.add_argument("--parent", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--assignee")
    parser.add_argument("--db", default=None)
    parser.add_argument(
        "--repo-kind", default="own", choices=("own", "third-party", "third_party")
    )
    args = parser.parse_args(argv)
    repo_kind = card_gate.normalize_repo_kind(args.repo_kind)

    if args.from_card:
        db = args.db or default_db()
        ok, reason, evidence = hw_qa_evidence.check_hw_qa_completion(db, args.from_card)
        if not ok:
            print(f"send_back: {reason}")
            return 1
        text = evidence
    elif args.handoff:
        text = Path(args.handoff).read_text(encoding="utf-8")
    else:
        print("qa_gate: --handoff or --from-card is required")
        return 2
    verdict, detail = judge(text)
    print(f"{verdict}: {detail}")
    if not args.apply:
        return 0 if verdict == "accept" else 1

    db = args.db or default_db()

    if verdict == "send_back":
        existing = find_chain_card(db, args.parent, args.repo, args.issue, "rework")
        if existing:
            task_id, status = existing
            action = release_card(task_id, status, f"qa send_back: {detail}")
            run_kanban(["comment", args.parent, f"qa send_back: {detail}"])
            print(f"rework_card {task_id} {action}")
            return 1
        child = create_card(
            f"FIX: rework #{args.issue}",
            rework_body(args.repo, args.issue, detail, repo_kind),
            args.assignee,
            parent=args.parent,
            idem=f"rework-{args.repo}-{args.issue}-{args.parent}",
        )
        run_kanban(["link", args.parent, child])
        run_kanban(["comment", args.parent, f"qa send_back: {detail}"])
        print(f"rework_card {child}")
        return 1

    existing = find_chain_card(db, args.parent, args.repo, args.issue, "landing")
    if existing:
        task_id, status = existing
        action = release_card(task_id, status, "QA ACCEPT: release landing card")
        print(f"landing_card {task_id} {action}")
        return 0

    child = create_card(
        f"FIX: land #{args.issue}",
        landing_body(args.repo, args.issue, repo_kind),
        args.assignee,
        parent=args.parent,
        idem=f"landing-{args.repo}-{args.issue}",
    )
    run_kanban(["link", args.parent, child])
    print(f"landing_card {child}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
