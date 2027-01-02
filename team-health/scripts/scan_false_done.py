#!/usr/bin/env python3
"""scan_false_done.py — flag recently completed cards that fail landing checks.

Reads the board read-only. Optional --apply comments and blocks through
``hermes kanban``. Never writes kanban.db.

Usage:
  scan_false_done.py --db PATH [--limit 50] [--fixture-dir DIR] [--apply]
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
VERIFY = SCRIPT_DIR / "verify_landing.py"
REPO_RE = re.compile(r"(?im)^repo:\s+(\S+/\S+)\s*$")
ISSUE_RE = re.compile(r"(?im)^issue:\s+([0-9]+)\s*$")
KIND_RE = re.compile(r"(?im)^repo_kind:\s+(own|third-party)\s*$")


def hermes_bin() -> str:
    return os.environ.get("HERMES_BIN") or shutil.which("hermes") or "hermes"


def field(body: str, regex: re.Pattern, default: str = "") -> str:
    m = regex.search(body or "")
    return m.group(1) if m else default


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", required=True)
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--fixture-dir")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)

    con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    rows = con.execute(
        "SELECT id, body FROM tasks WHERE status = 'done' "
        "ORDER BY rowid DESC LIMIT ?",
        (args.limit,),
    ).fetchall()
    con.close()

    bad = 0
    checked = 0
    for task_id, body in rows:
        repo = field(body, REPO_RE)
        issue = field(body, ISSUE_RE)
        if not repo or not issue:
            continue
        checked += 1
        cmd = [
            sys.executable, str(VERIFY),
            "--repo", repo, "--issue", issue,
            "--repo-kind", field(body, KIND_RE, "own"),
        ]
        if args.fixture_dir:
            fixture = Path(args.fixture_dir) / f"{task_id}.json"
            if fixture.is_file():
                cmd.extend(["--fixture", str(fixture)])
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode == 0:
            print(f"OK {task_id}")
            continue
        bad += 1
        print(f"FALSE_DONE {task_id} {(proc.stdout or proc.stderr).strip()}")
        if args.apply:
            subprocess.run(
                [hermes_bin(), "kanban", "comment", task_id,
                 "verify_landing reject: false_done"],
                capture_output=True, text=True, timeout=60,
            )
            subprocess.run(
                [hermes_bin(), "kanban", "block", task_id,
                 "--reason", "verify_landing reject: false_done"],
                capture_output=True, text=True, timeout=60,
            )
    print(f"checked={checked} false_done={bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
