#!/usr/bin/env python3
"""Daily reliability and efficiency metrics from kanban.db.

Read-only against the board. GitHub landing checks reuse verify_landing.py
when --github is set (the default). Tests pass --fixture-dir or --no-github.

Usage:
  team_metrics.py [--db PATH] [--days N] [--json] [--no-github]
                  [--fixture-dir DIR]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
VERIFY = SCRIPT_DIR / "verify_landing.py"

CHAIN_STEP_RE = re.compile(r"(?im)^chain_step:\s+(\S+)\s*$")
REPO_RE = re.compile(r"(?im)^repo:\s+(\S+/\S+)\s*$")
ISSUE_RE = re.compile(r"(?im)^issue:\s+([0-9]+)\s*$")
KIND_RE = re.compile(r"(?im)^repo_kind:\s+(own|third-party|third_party)\s*$")
ACCEPT_RE = re.compile(r"\b(QA ACCEPT|ACCEPT|APPROVED)\b")
SEND_BACK_RE = re.compile(r"\b(send[-_ ]back|QA FAIL|rework)\b", re.I)
REJECT_RE = re.compile(r"\breject(ed|ion)?\b", re.I)

CRASH_OUTCOMES = {
    "crashed", "timed_out", "spawn_failed", "gave_up", "failed", "error",
}
CRASH_STATUSES = {"crashed", "failed", "error", "timed_out"}


def default_db() -> str:
    return os.environ.get("HERMES_KANBAN_DB") or str(Path.home() / ".hermes" / "kanban.db")


def connect_ro(db: str) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def columns(con: sqlite3.Connection, table: str) -> List[str]:
    try:
        return [r[1] for r in con.execute(f"PRAGMA table_info({table})")]
    except sqlite3.Error:
        return []


def table_exists(con: sqlite3.Connection, name: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return bool(row)


def field(body: str, regex: re.Pattern, default: str = "") -> str:
    match = regex.search(body or "")
    return match.group(1) if match else default


def day_of(ts: Any) -> str:
    if ts is None or ts == "":
        return "unknown"
    try:
        value = float(ts)
        if value > 1e12:
            value = value / 1000.0
        return datetime.fromtimestamp(value, tz=timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError):
        text = str(ts)
        return text[:10] if len(text) >= 10 else "unknown"


def epoch_of(ts: Any) -> Optional[float]:
    if ts is None or ts == "":
        return None
    try:
        value = float(ts)
        if value > 1e12:
            value = value / 1000.0
        return value
    except (TypeError, ValueError):
        try:
            return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None


def is_crash(row: sqlite3.Row, run_cols: Sequence[str]) -> bool:
    outcome = (row["outcome"] if "outcome" in row.keys() else "") or ""
    status = (row["status"] if "status" in row.keys() else "") or ""
    error = (row["error"] if "error" in run_cols and "error" in row.keys() else "") or ""
    if str(outcome).lower() in CRASH_OUTCOMES:
        return True
    if str(status).lower() in CRASH_STATUSES:
        return True
    if str(error).strip():
        return True
    return False


def load_tasks(con: sqlite3.Connection) -> Dict[str, sqlite3.Row]:
    cols = columns(con, "tasks")
    wanted = [c for c in ("id", "title", "body", "status", "assignee", "created_by",
                          "created_at", "result") if c in cols]
    if "id" not in wanted:
        return {}
    rows = con.execute(f"SELECT {', '.join(wanted)} FROM tasks").fetchall()
    return {str(r["id"]): r for r in rows}


def load_comments(con: sqlite3.Connection) -> Dict[str, str]:
    if not table_exists(con, "task_comments"):
        return {}
    blobs: Dict[str, List[str]] = defaultdict(list)
    for row in con.execute("SELECT task_id, body FROM task_comments"):
        blobs[str(row["task_id"])].append(row["body"] or "")
    return {k: "\n".join(v) for k, v in blobs.items()}


def task_text(task: Optional[sqlite3.Row], comments: Dict[str, str]) -> str:
    if task is None:
        return ""
    parts = []
    for key in ("title", "body", "result"):
        if key in task.keys() and task[key]:
            parts.append(str(task[key]))
    parts.append(comments.get(str(task["id"]), ""))
    return "\n".join(parts)


def landing_ok(task: sqlite3.Row, fixture_dir: Optional[str], use_github: bool,
               cache: Dict[Tuple[str, str], bool]) -> Optional[bool]:
    body = task["body"] if "body" in task.keys() else ""
    repo = field(body or "", REPO_RE)
    issue = field(body or "", ISSUE_RE)
    if not repo or not issue:
        return None
    key = (repo, issue)
    if key in cache:
        return cache[key]
    cmd = [
        sys.executable, str(VERIFY),
        "--repo", repo, "--issue", issue,
        "--repo-kind", field(body or "", KIND_RE, "own").replace("_", "-"),
        "--json",
    ]
    if fixture_dir:
        fixture = Path(fixture_dir) / f"{task['id']}.json"
        if not fixture.is_file():
            fixture = Path(fixture_dir) / f"{repo.replace('/', '_')}_{issue}.json"
        if fixture.is_file():
            cmd.extend(["--fixture", str(fixture)])
        elif not use_github:
            cache[key] = False
            return False
    elif not use_github:
        cache[key] = False
        return False
    proc = subprocess.run(cmd, capture_output=True, text=True)
    ok = proc.returncode == 0
    cache[key] = ok
    return ok


def empty_bucket() -> Dict[str, Any]:
    return {
        "runs_attempted": 0,
        "crashed_or_errored": 0,
        "crash_rate": 0.0,
        "qa_first_pass": 0,
        "qa_send_backs": 0,
        "qa_first_pass_rate": 0.0,
        "rework_cards_created": 0,
        "landed_issues": 0,
        "wasted_runs": 0,
    }


def finalize(bucket: Dict[str, Any]) -> Dict[str, Any]:
    runs = bucket["runs_attempted"]
    bucket["crash_rate"] = round(bucket["crashed_or_errored"] / runs, 4) if runs else 0.0
    qa_total = bucket["qa_first_pass"] + bucket["qa_send_backs"]
    bucket["qa_first_pass_rate"] = (
        round(bucket["qa_first_pass"] / qa_total, 4) if qa_total else 0.0
    )
    return bucket


def compute(db: str, days: int, fixture_dir: Optional[str] = None,
            use_github: bool = True, now: Optional[datetime] = None) -> Dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=max(1, days))).timestamp()
    con = connect_ro(db)
    try:
        tasks = load_tasks(con)
        comments = load_comments(con)
        run_cols = columns(con, "task_runs")
        if not run_cols:
            runs = []
        else:
            select = [c for c in ("id", "task_id", "profile", "status", "outcome",
                                  "error", "started_at", "metadata") if c in run_cols]
            runs = con.execute(f"SELECT {', '.join(select)} FROM task_runs").fetchall()
    finally:
        con.close()

    rows: Dict[Tuple[str, str], Dict[str, Any]] = defaultdict(empty_bucket)
    landing_cache: Dict[Tuple[str, str], bool] = {}
    landed_seen: Dict[Tuple[str, str], set] = defaultdict(set)

    false_done: Dict[str, bool] = {}
    rejected: Dict[str, bool] = {}
    for task_id, task in tasks.items():
        status = str(task["status"] if "status" in task.keys() else "").lower()
        text = task_text(task, comments)
        rejected[task_id] = status == "rejected" or bool(REJECT_RE.search(text))
        body = task["body"] if "body" in task.keys() else ""
        step = field(body or "", CHAIN_STEP_RE)
        if status == "done" and (step in ("landing", "implement", "") or field(body or "", REPO_RE)):
            ok = landing_ok(task, fixture_dir, use_github, landing_cache)
            false_done[task_id] = ok is False
        else:
            false_done[task_id] = False

    for run in runs:
        started = epoch_of(run["started_at"] if "started_at" in run.keys() else None)
        if started is None or started < cutoff:
            continue
        task_id = str(run["task_id"])
        task = tasks.get(task_id)
        profile = (run["profile"] if "profile" in run.keys() else None) or (
            task["assignee"] if task is not None and "assignee" in task.keys() else None
        ) or "unassigned"
        day = day_of(run["started_at"] if "started_at" in run.keys() else None)
        bucket = rows[(str(profile), day)]
        bucket["runs_attempted"] += 1
        if is_crash(run, run_cols):
            bucket["crashed_or_errored"] += 1
        status = str(task["status"] if task is not None and "status" in task.keys() else "").lower()
        wasted = (
            status == "archived"
            or rejected.get(task_id, False)
            or false_done.get(task_id, False)
        )
        if wasted:
            bucket["wasted_runs"] += 1

    # QA first-pass, rework cards, landed issues — attributed to profile + day.
    qa_groups: Dict[Tuple[str, str], List[sqlite3.Row]] = defaultdict(list)
    for task in tasks.values():
        body = task["body"] if "body" in task.keys() else ""
        step = field(body or "", CHAIN_STEP_RE)
        created = epoch_of(task["created_at"] if "created_at" in task.keys() else None)
        in_window = created is None or created >= cutoff
        profile = (task["assignee"] if "assignee" in task.keys() else None) or (
            task["created_by"] if "created_by" in task.keys() else None
        ) or "unassigned"
        day = day_of(task["created_at"] if "created_at" in task.keys() else None)
        repo = field(body or "", REPO_RE)
        issue = field(body or "", ISSUE_RE)
        if step == "qa" and repo and issue:
            qa_groups[(repo, issue)].append(task)
        if step == "rework" and in_window:
            rows[(str(profile), day)]["rework_cards_created"] += 1
        if step == "landing" or (str(task["status"] if "status" in task.keys() else "") == "done" and repo and issue):
            ok = landing_ok(task, fixture_dir, use_github, landing_cache)
            if ok and repo and issue and in_window:
                key = (str(profile), day)
                if issue not in landed_seen[key]:
                    landed_seen[key].add(issue)
                    rows[key]["landed_issues"] += 1

    for (_repo, _issue), cards in qa_groups.items():
        ordered = sorted(
            cards,
            key=lambda t: epoch_of(t["created_at"] if "created_at" in t.keys() else 0) or 0,
        )
        first = ordered[0]
        created = epoch_of(first["created_at"] if "created_at" in first.keys() else None)
        if created is not None and created < cutoff:
            continue
        text = task_text(first, comments)
        status = str(first["status"] if "status" in first.keys() else "").lower()
        if status not in ("done", "archived", "blocked") and not ACCEPT_RE.search(text) and not SEND_BACK_RE.search(text):
            continue
        profile = (first["assignee"] if "assignee" in first.keys() else None) or "unassigned"
        day = day_of(first["created_at"] if "created_at" in first.keys() else None)
        bucket = rows[(str(profile), day)]
        later_rework = any(
            field((t["body"] if "body" in t.keys() else "") or "", CHAIN_STEP_RE) == "rework"
            for t in tasks.values()
            if field((t["body"] if "body" in t.keys() else "") or "", REPO_RE) == _repo
            and field((t["body"] if "body" in t.keys() else "") or "", ISSUE_RE) == _issue
        )
        if ACCEPT_RE.search(text) and not SEND_BACK_RE.search(text) and not later_rework:
            bucket["qa_first_pass"] += 1
        else:
            bucket["qa_send_backs"] += 1

    table = []
    for (profile, day) in sorted(rows):
        item = finalize(rows[(profile, day)])
        item["profile"] = profile
        item["day"] = day
        table.append(item)

    totals = empty_bucket()
    for item in table:
        for key in empty_bucket():
            if key.endswith("_rate"):
                continue
            totals[key] += item[key]
    finalize(totals)
    return {
        "days": days,
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rows": table,
        "totals": totals,
    }


def render_table(report: Dict[str, Any]) -> str:
    headers = (
        "profile", "day", "runs", "crash", "crash%", "qa1st%",
        "rework", "landed", "wasted",
    )
    lines = ["  ".join(f"{h:>8}" if h != "profile" else f"{h:<12}" for h in headers)]
    for row in report["rows"]:
        lines.append(
            f"{row['profile']:<12}  {row['day']:>8}  {row['runs_attempted']:>8}  "
            f"{row['crashed_or_errored']:>8}  {row['crash_rate']*100:7.1f}%  "
            f"{row['qa_first_pass_rate']*100:7.1f}%  {row['rework_cards_created']:>8}  "
            f"{row['landed_issues']:>8}  {row['wasted_runs']:>8}"
        )
    totals = report["totals"]
    lines.append(
        f"{'TOTAL':<12}  {'':>8}  {totals['runs_attempted']:>8}  "
        f"{totals['crashed_or_errored']:>8}  {totals['crash_rate']*100:7.1f}%  "
        f"{totals['qa_first_pass_rate']*100:7.1f}%  {totals['rework_cards_created']:>8}  "
        f"{totals['landed_issues']:>8}  {totals['wasted_runs']:>8}"
    )
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=default_db())
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--github", dest="github", action="store_true", default=True)
    parser.add_argument("--no-github", dest="github", action="store_false")
    parser.add_argument("--fixture-dir")
    args = parser.parse_args(argv)
    if not Path(args.db).is_file():
        print(f"team_metrics: kanban db not found: {args.db}", file=sys.stderr)
        return 2
    report = compute(
        args.db, args.days, fixture_dir=args.fixture_dir, use_github=args.github
    )
    if args.json:
        json.dump(report, sys.stdout, indent=2, sort_keys=True)
        sys.stdout.write("\n")
    else:
        print(render_table(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
