#!/usr/bin/env python3
"""Block todo/ready development cards that fail card_lint.

No-agent cron guard. Reads kanban.db read-only. Mutations go through
``hermes kanban comment`` and ``hermes kanban block --kind needs_input``.
Never writes kanban.db. Silent when every dispatchable dev card passes.

Usage:
  guard_card_lint.py [--db PATH] [--dry-run] [--limit N]
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import card_gate  # noqa: E402
import hw_qa_evidence  # noqa: E402

DEFAULT_DB = Path.home() / ".hermes" / "kanban.db"
DISPATCH_STATUSES = ("todo", "ready")


def default_db() -> str:
    return os.environ.get("HERMES_KANBAN_DB") or str(DEFAULT_DB)


def load_done_hw(db: str, limit: int) -> List[Tuple[str, str, str]]:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT id, title, body FROM tasks WHERE status = 'done' "
            "ORDER BY rowid DESC LIMIT ?",
            (limit,),
        ).fetchall()
    finally:
        con.close()
    out = []
    for task_id, title, body in rows:
        if hw_qa_evidence.is_hw_qa_card(body or "", title or ""):
            out.append((task_id, title or "", body or ""))
    return out


def load_candidates(db: str, limit: int) -> List[Tuple[str, str, str]]:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT id, title, body FROM tasks "
            "WHERE status IN ('todo', 'ready') "
            "ORDER BY rowid ASC LIMIT ?",
            (limit,),
        ).fetchall()
    finally:
        con.close()
    return [(r[0], r[1] or "", r[2] or "") for r in rows]


def block_card(task_id: str, reason: str) -> None:
    hermes = card_gate.hermes_bin()
    subprocess.run(
        [hermes, "kanban", "comment", task_id, reason],
        capture_output=True, text=True, timeout=60,
    )
    proc = subprocess.run(
        [hermes, "kanban", "block", task_id, reason, "--kind", "needs_input"],
        capture_output=True, text=True, timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or "block failed")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=default_db())
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--limit", type=int, default=500)
    args = parser.parse_args(argv)

    if not Path(args.db).is_file():
        print(f"guard_card_lint: kanban db not found: {args.db}", file=sys.stderr)
        return 2

    blocked = 0
    try:
        candidates = load_candidates(args.db, args.limit)
        done_hw = load_done_hw(args.db, args.limit)
    except sqlite3.Error as exc:
        print(f"guard_card_lint: {exc}", file=sys.stderr)
        return 2

    for task_id, title, body in done_hw:
        ok, reason, _evidence = hw_qa_evidence.check_hw_qa_completion(args.db, task_id)
        if ok:
            continue
        msg = f"hw_qa completed without owner result: {reason}"
        print(f"REOPEN {task_id} {msg}")
        blocked += 1
        if args.dry_run:
            continue
        try:
            block_card(task_id, msg)
        except RuntimeError as exc:
            print(f"guard_card_lint: {task_id}: {exc}", file=sys.stderr)
            return 1

    for task_id, title, body in candidates:
        if not card_gate.is_dev_card(title, body):
            continue
        fails = card_gate.lint_body(body, label=task_id)
        if not fails:
            continue
        reason = "card_lint failed: " + "; ".join(fails)[:800]
        print(f"BLOCK {task_id} {reason}")
        blocked += 1
        if args.dry_run:
            continue
        try:
            block_card(task_id, reason)
        except RuntimeError as exc:
            print(f"guard_card_lint: {task_id}: {exc}", file=sys.stderr)
            return 1
    return 0 if blocked >= 0 else 1


if __name__ == "__main__":
    sys.exit(main())
