#!/usr/bin/env python3
"""reclaim_blocked.py — blocked-task recovery watchdog (no-agent cron, orchestrator placement).

Rule (mechanical, conservative): unblock tasks where status='blocked',
block_kind is NULL/'dependency'/'transient', the task has >=1 parent,
and EVERY parent is done. Human gates (block_kind 'needs_input'/'capability')
are NEVER auto-unblocked — those surface via the daily team-health report
and triage instead.

Silent when balanced; prints one line when it moves cards.
Canonical source: Aedifico repo stable/team-cron-registry/scripts/ (git-tracked).
Registry-first: keep config/registry.json in the same commit as live-job changes.
"""
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path


def hermes_bin() -> str:
    return (
        os.environ.get("HERMES_BIN")
        or shutil.which("hermes")
        or str(Path.home() / ".hermes" / "hermes-agent" / ".hermes" / "bin" / "hermes")
    )


def main() -> int:
    db = os.environ.get("HERMES_KANBAN_DB") or str(Path.home() / ".hermes" / "kanban.db")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    rows = con.execute(
        """
        SELECT t.id, t.title FROM tasks t
        WHERE t.status = 'blocked'
          AND (t.block_kind IS NULL OR t.block_kind IN ('dependency', 'transient'))
          AND EXISTS (SELECT 1 FROM task_links l WHERE l.child_id = t.id)
          AND NOT EXISTS (
                SELECT 1 FROM task_links l2 JOIN tasks p ON p.id = l2.parent_id
                WHERE l2.child_id = t.id AND p.status != 'done'
          )
        """
    ).fetchall()
    con.close()

    if not rows:
        return 0  # silent when balanced

    ids = [r[0] for r in rows]
    labels = ", ".join(f"{i} ({t[:48]})" for i, t in rows)
    proc = subprocess.run(
        [hermes_bin(), "kanban", "unblock", *ids, "--reason",
         "auto-reclaim: all parent tasks done (blocked-task-reclaimer)"],
        capture_output=True, text=True, timeout=120,
    )
    if proc.returncode != 0:
        print(f"blocked-task-reclaimer: ERROR unblocking {ids}: {proc.stderr.strip()[:200]}")
        return 1
    print(f"blocked-task-reclaimer: reclaimed {len(ids)}: {labels}")
    return 0


if __name__ == "__main__":
    sys.exit(main())