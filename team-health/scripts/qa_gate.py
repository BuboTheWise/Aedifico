#!/usr/bin/env python3
"""qa_gate.py — QA card exit check.

A QA handoff with any failing test, or with no recorded test evidence,
is a send-back: create a rework card through ``hermes kanban``.
QA ACCEPT creates or releases the landing card. Never writes kanban.db.

Usage:
  qa_gate.py --handoff PATH --repo OWNER/NAME --issue N --parent ID
             [--apply] [--assignee PROFILE]
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple

FAIL_RE = re.compile(
    r"\b([1-9]\d*)\s+failed\b|\bfailures?\s*[:=]\s*[1-9]|\bFAILED\b|\bexit(?:_status| code)?:\s*[1-9]",
    re.I,
)
EVIDENCE_RE = re.compile(
    r"\b\d+\s+passed\b|\bexit(?:_status| code)?:\s*0\b|\btest_exit:\s*0\b|pytest",
    re.I,
)
ACCEPT_RE = re.compile(r"\b(ACCEPT|APPROVED|QA ACCEPT)\b")


def hermes_bin() -> str:
    return os.environ.get("HERMES_BIN") or shutil.which("hermes") or "hermes"


def run_kanban(args: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [hermes_bin(), "kanban", *args], capture_output=True, text=True, timeout=60
    )


def judge(text: str) -> Tuple[str, str]:
    if not EVIDENCE_RE.search(text or ""):
        return "send_back", "no recorded test evidence"
    if FAIL_RE.search(text or ""):
        return "send_back", "handoff shows failing tests"
    if ACCEPT_RE.search(text or ""):
        return "accept", "QA ACCEPT"
    return "send_back", "no QA ACCEPT verdict"


def create_card(title: str, body: str, assignee: Optional[str]) -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as fh:
        fh.write(body)
        path = fh.name
    args = ["create", "--title", title, "--body-file", path]
    if assignee:
        args.extend(["--assignee", assignee])
    proc = run_kanban(args)
    Path(path).unlink(missing_ok=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr or proc.stdout or "kanban create failed")
    return (proc.stdout or "").strip().split()[-1]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--handoff", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--issue", required=True, type=int)
    parser.add_argument("--parent", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--assignee")
    args = parser.parse_args(argv)

    text = Path(args.handoff).read_text(encoding="utf-8")
    verdict, detail = judge(text)
    print(f"{verdict}: {detail}")
    if not args.apply:
        return 0 if verdict == "accept" else 1

    if verdict == "send_back":
        body = (
            f"lint: PASS — 1 coherent change, ~/Projects/Aedifico\n\n"
            f"repo: {args.repo}\nissue: {args.issue}\nrepo_kind: own\n"
            f"chain_step: rework\ntype: FIX\n\n"
            f"## Acceptance\n- Rework the QA send-back: {detail}\n\n"
            f"### exit_check\nRequest review so the QA card can run again.\n"
        )
        child = create_card(f"FIX: rework #{args.issue}", body, args.assignee)
        run_kanban(["link", args.parent, child])
        run_kanban(["comment", args.parent, f"qa send_back: {detail}"])
        print(f"rework_card {child}")
        return 1

    body = (
        f"lint: PASS — 1 coherent change, ~/Projects/Aedifico\n\n"
        f"repo: {args.repo}\nissue: {args.issue}\nrepo_kind: own\n"
        f"chain_step: landing\ntype: FIX\n\n"
        f"## Acceptance\n- verify_landing.py exits 0 for issue {args.issue}\n\n"
        f"### exit_check\n"
        f"python3 team-health/scripts/verify_landing.py --repo {args.repo} --issue {args.issue}\n"
    )
    child = create_card(f"FIX: land #{args.issue}", body, args.assignee)
    run_kanban(["link", args.parent, child])
    print(f"landing_card {child}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
