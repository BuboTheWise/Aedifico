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
import tempfile
from pathlib import Path
from typing import List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import hw_qa_evidence  # noqa: E402

VERIFY = SCRIPT_DIR / "verify_landing.py"
REPO_RE = re.compile(r"(?im)^repo:\s+(\S+/\S+)\s*$")
ISSUE_RE = re.compile(r"(?im)^issue:\s+([0-9]+)\s*$")
KIND_RE = re.compile(r"(?im)^repo_kind:\s+(own|third-party|third_party)\s*$")
PR_RE = re.compile(r"(?im)^pr:\s+([0-9]+)\s*$")


def hermes_bin() -> str:
    return os.environ.get("HERMES_BIN") or shutil.which("hermes") or "hermes"


def field(body: str, regex: re.Pattern, default: str = "") -> str:
    m = regex.search(body or "")
    return m.group(1) if m else default


def normalize_repo_kind(value: str) -> str:
    return (value or "own").strip().lower().replace("_", "-")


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
        if hw_qa_evidence.is_hw_qa_card(body or ""):
            checked += 1
            ok, reason, _evidence = hw_qa_evidence.check_hw_qa_completion(args.db, task_id)
            if not ok:
                bad += 1
                print(f"FALSE_DONE {task_id} hw_qa {reason}")
                if args.apply:
                    subprocess.run(
                        [hermes_bin(), "kanban", "comment", task_id,
                         f"hw_qa false_done: {reason}"],
                        capture_output=True, text=True, timeout=60,
                    )
                    subprocess.run(
                        [hermes_bin(), "kanban", "block", task_id,
                         "--reason", f"hw_qa false_done: {reason}",
                         "--kind", "needs_input"],
                        capture_output=True, text=True, timeout=60,
                    )
                continue
            print(f"OK {task_id}")
            continue
        if not repo or not issue:
            continue
        checked += 1
        kind = normalize_repo_kind(field(body, KIND_RE, "own"))
        cmd = [
            sys.executable, str(VERIFY),
            "--repo", repo, "--issue", issue,
            "--repo-kind", kind,
        ]
        pr = field(body, PR_RE)
        if pr:
            cmd.extend(["--pr", pr])
        body_path = None
        if kind == "third-party":
            handle = tempfile.NamedTemporaryFile(
                "w", suffix=".md", delete=False, encoding="utf-8"
            )
            handle.write(body or "")
            handle.close()
            body_path = handle.name
            cmd.extend(["--card-body", body_path])
        if args.fixture_dir:
            fixture = Path(args.fixture_dir) / f"{task_id}.json"
            if fixture.is_file():
                cmd.extend(["--fixture", str(fixture)])
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if body_path:
            Path(body_path).unlink(missing_ok=True)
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
