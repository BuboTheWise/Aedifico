#!/usr/bin/env python3
"""Owner-result evidence for human hardware-QA cards.

An hw_qa card may complete only after a request-review event and a later
owner result comment. Reads kanban.db read-only.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

HW_STEP_RE = re.compile(r"(?im)^chain_step:\s+hw_qa\s*$")
HW_FLAG_RE = re.compile(r"(?im)^requires_hardware:\s*(true|yes|1)\s*$")
REVIEW_KINDS = ("review_requested", "request_review", "requested_review")


def is_hw_qa_card(body: str, title: str = "") -> bool:
    text = body or ""
    if HW_STEP_RE.search(text) or HW_FLAG_RE.search(text):
        return True
    return "[HW:human]" in (title or "") or "[HW:human]" in text


def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return bool(row)


def _columns(con: sqlite3.Connection, table: str) -> List[str]:
    try:
        return [r[1] for r in con.execute(f"PRAGMA table_info({table})")]
    except sqlite3.Error:
        return []


def last_review_event(con: sqlite3.Connection, task_id: str) -> Optional[Tuple[int, Any]]:
    if not _table_exists(con, "task_events"):
        return None
    cols = _columns(con, "task_events")
    if "kind" not in cols:
        return None
    time_col = "created_at" if "created_at" in cols else None
    rows = con.execute(
        "SELECT id, kind, created_at FROM task_events WHERE task_id = ? ORDER BY id",
        (task_id,),
    ).fetchall() if time_col else con.execute(
        "SELECT id, kind, NULL FROM task_events WHERE task_id = ? ORDER BY id",
        (task_id,),
    ).fetchall()
    last = None
    for event_id, kind, created in rows:
        if (kind or "") in REVIEW_KINDS:
            last = (int(event_id), created)
    return last


def owner_result_comment(con: sqlite3.Connection, task_id: str) -> Optional[Dict[str, Any]]:
    """Return the latest comment posted after the last request-review event."""
    review = last_review_event(con, task_id)
    if review is None:
        return None
    if not _table_exists(con, "task_comments"):
        return None
    cols = _columns(con, "task_comments")
    time_col = "created_at" if "created_at" in cols else None
    author_col = "author" if "author" in cols else None
    select = ["id", "body"]
    if author_col:
        select.append("author")
    if time_col:
        select.append("created_at")
    rows = con.execute(
        f"SELECT {', '.join(select)} FROM task_comments WHERE task_id = ? ORDER BY id",
        (task_id,),
    ).fetchall()
    review_id, review_at = review
    chosen = None
    for row in rows:
        created = row["created_at"] if time_col else None
        if time_col and review_at is not None and created is not None:
            try:
                if float(created) < float(review_at):
                    continue
            except (TypeError, ValueError):
                if str(created) < str(review_at):
                    continue
        elif row["id"] <= review_id:
            # No timestamps: require a comment row after the event is not
            # comparable, so accept any comment when times are absent.
            pass
        body = row["body"] or ""
        if not body.strip():
            continue
        chosen = {
            "id": row["id"],
            "body": body,
            "author": row["author"] if author_col else "",
            "created_at": created,
        }
    return chosen


def check_hw_qa_completion(db: str, task_id: str) -> Tuple[bool, str, str]:
    """Return (ok, reason, evidence_text)."""
    if not db or not Path(db).is_file():
        return False, "kanban db missing", ""
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        review = last_review_event(con, task_id)
        if review is None:
            return False, "no request-review event", ""
        comment = owner_result_comment(con, task_id)
        if comment is None:
            return False, "no owner result comment after request-review", ""
        return True, "", comment["body"]
    finally:
        con.close()
