#!/usr/bin/env python3
"""Pillar 2 check — Profile liveness heartbeat (team-health).

Lightweight liveness probe independent of tool availability.

Infers "maybe gone" from:
  - Kanban run-history freshness (last task_runs.started_at per profile)
  - Captured-turn recency (request_dump_*.json mtime in <HERMES_HOME>/sessions/)

Evidence source
---------------
- Kanban run-history: ``task_runs`` in the shared ``kanban.db``, read-only.
  Each profile's last run is the timestamp of the most recent ``started_at``
  across all ``task_runs`` rows whose ``profile`` column matches.
- Captured turns: ``request_dump_*.json`` under
  ``<HERMES_HOME>/sessions/`` (same mechanism ``check_recall.py`` uses).
  Absence of dumps = "unverifiable" (never "gone").
- Health-probe evidence files: ``<team-health>/evidence/*.json`` for the
  profile. A recent probe emission means the profile was alive at check
  time even if kanban was quiet.

Verdict
-------
- GREEN   : last kanban run within window AND (captured-turn or evidence file
            present inside window).
- YELLOW  : last kanban run outside window OR captured-turn / evidence file
            outside window (stale but not definitively gone).
- RED     : no kanban runs AND no captured turns AND no evidence files
            found in the entire database / filesystem — profile has no
            recorded activity (possibly never existed for this team).

Default window: 168h (7 days). Configurable via ``--window``.

Evidence schema (identical to team-health/health-rules.json):
  { profile, scope, check, result: { status, details, metrics }, time }

Exit codes: 0 = green, 1 = yellow, 2 = red, 3 = could not run (DB/filesystem
            unreadable or profile directory missing).
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

WINDOW_DEFAULT_HOURS = 168  # 7 days — per spec §2.2 D2

SCOPE = "team-health"
CHECK = "profile-heartbeat"


def connect(db_path: Path) -> sqlite3.Connection:
    """Open the kanban store READ-ONLY."""
    if not db_path.is_file():
        raise FileNotFoundError(f"kanban DB not found: {db_path}")
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def last_run_window(con: sqlite3.Connection, profile: str, limit: int = 50) -> int | None:
    """Last N distinct task_runs.started_at for this profile, newest first."""
    rows = con.execute(
        "SELECT started_at FROM task_runs "
        "WHERE profile=? ORDER BY started_at DESC LIMIT ?",
        (profile, limit),
    ).fetchall()
    if not rows:
        return None
    # Return the NEWEST started_at (most recent run) as the timestamp to check against window edge
    return int(rows[0]["started_at"])


def collect_turns(profile: str, n: int, base: Path) -> tuple[list[dict], int]:
    """Return newest N request_dump_*.json for this profile + total count."""
    home = base if profile == "default" else base / "profiles" / profile
    sess = home / "sessions"
    if not sess.is_dir():
        return [], 0
    dumps = sorted(
        sess.glob("request_dump_*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    out = []
    for d in dumps[:n]:
        out.append({
            "file": d.name,
            "mtime": d.stat().st_mtime,
            "mtime_iso": datetime.fromtimestamp(
                d.stat().st_mtime, tz=timezone.utc
            ).isoformat(timespec="seconds"),
        })
    return out, len(dumps)


def collect_evidence_files(team_health_dir: Path, profile: str, n: int) -> list[dict]:
    """Evidence files from team-health/evidence/ for this profile."""
    evid = team_health_dir / "evidence"
    if not evid.is_dir():
        return []
    files = sorted(evid.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    out = []
    for f in files[:n]:
        try:
            data = json.loads(f.read_text())
            # Check if this evidence belongs to this profile or is team-level
            ep = data.get("profile", "")
            if ep == profile or ep == "default" or ep == "":
                out.append({
                    "file": f.name,
                    "mtime": f.stat().st_mtime,
                    "mtime_iso": datetime.fromtimestamp(
                        f.stat().st_mtime, tz=timezone.utc
                    ).isoformat(timespec="seconds"),
                    "check": data.get("check", "unknown"),
                    "status": data.get("result", {}).get("status", "unknown"),
                })
        except Exception:
            pass
    return out


def classify_heartbeat(
    last_run_ts: int | None,
    turns: list[dict],
    evidence_files: list[dict],
    window_hours: float,
    now: datetime,
    window_edge: datetime,
) -> tuple[str, str]:
    """Return (status, reason) per the spec."""
    runs_ok = False
    turns_ok = False
    evidence_ok = False

    if last_run_ts:
        run_dt = datetime.fromtimestamp(last_run_ts, tz=timezone.utc)
        runs_ok = run_dt >= window_edge

    if turns:
        newest = max(t["mtime"] for t in turns)
        if datetime.fromtimestamp(newest, tz=timezone.utc) >= window_edge:
            turns_ok = True

    if evidence_files:
        newest = max(e["mtime"] for e in evidence_files)
        if datetime.fromtimestamp(newest, tz=timezone.utc) >= window_edge:
            evidence_ok = True

    # GREEN: kanban run fresh AND (turns or evidence fresh)
    if runs_ok and (turns_ok or evidence_ok):
        return "green", "last kanban run within window; captured-turns or evidence fresh"

    # YELLOW: staleness but not absence — something was found
    if last_run_ts or turns or evidence_files:
        parts = []
        if not runs_ok:
            run_dt = datetime.fromtimestamp(last_run_ts, tz=timezone.utc) if last_run_ts else None
            parts.append(f"last kanban run {run_dt} outside {int(window_hours)}h window")
        if not turns_ok:
            parts.append("captured-turns outside window")
        if not evidence_ok:
            parts.append("evidence files outside window")
        return "yellow", "; ".join(parts)

    # RED: nothing found at all
    return "red", "no kanban runs, captured turns, or evidence files found"


def build_evidence(
    profile: str,
    last_run_ts: int | None,
    turns: list[dict],
    evidence_files: list[dict],
    window_hours: float,
    now: datetime,
    total_dumps: int,
    status: str,
    reason: str,
) -> dict:
    window_edge = now - timedelta(hours=window_hours)
    total_evidence = len(evidence_files)
    status_from_last_run = "none"
    if last_run_ts:
        run_dt = datetime.fromtimestamp(last_run_ts, tz=timezone.utc)
        status_from_last_run = run_dt.isoformat(timespec="seconds")

    turns_status = "none"
    if turns:
        newest = max(t["mtime"] for t in turns)
        ts = datetime.fromtimestamp(newest, tz=timezone.utc)
        age_h = round((now - ts).total_seconds() / 3600, 1)
        turns_status = f"last turn {ts.isoformat(timespec='seconds')} ({age_h}h old)"
    elif total_dumps > 0:
        turns_status = f"no captured turns in {total_dumps} dumps on disk"

    evidence_status = f"{total_evidence} evidence file(s)" if evidence_files else "no evidence files"

    metrics = {
        "profile": profile,
        "window_hours": window_hours,
        "window_edge": window_edge.isoformat(timespec="seconds"),
        "last_kanban_run": status_from_last_run,
        "captured_turns": len(turns),
        "total_dumps_on_disk": total_dumps,
        "turns_status": turns_status,
        "evidence_files": total_evidence,
        "evidence_status": evidence_status,
        "maybe_gone": status == "red" or status == "yellow",
        "verdict": status,
    }

    return {
        "profile": profile,
        "scope": SCOPE,
        "check": CHECK,
        "result": {"status": status, "details": reason, "metrics": metrics},
        "time": now,
    }


def check_profile(
    profile: str,
    db_path: Path,
    base: Path,
    team_health_dir: Path,
    window_hours: float,
    runs_limit: int,
    turns_n: int,
    evidence_n: int,
) -> dict:
    now = datetime.now(tz=timezone.utc)
    window_edge = now - timedelta(hours=window_hours)

    # Step 1: Kanban run history
    try:
        con = connect(db_path)
        last_run_ts = last_run_window(con, profile, runs_limit)
        con.close()
    except FileNotFoundError:
        last_run_ts = None
    except sqlite3.Error:
        last_run_ts = None

    # Step 2: Captured turns
    turns, total_dumps = collect_turns(profile, turns_n, base)

    # Step 3: Evidence files
    evidence_files = collect_evidence_files(team_health_dir, profile, evidence_n)

    # Classify
    status, reason = classify_heartbeat(
        last_run_ts, turns, evidence_files, window_hours, now, window_edge
    )

    now_iso = now.isoformat(timespec="seconds")
    build = build_evidence(
        profile, last_run_ts, turns, evidence_files,
        window_hours, now, total_dumps, status, reason,
    )
    build["time"] = now_iso
    return build


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Pillar 2: Profile liveness heartbeat (kanban runs + captured turns)"
    )
    ap.add_argument("--kanban-db",
                    default=os.environ.get(
                        "HERMES_KANBAN_DB",
                        os.path.expanduser("~/.hermes/kanban.db"),
                    ),
                    help="Path to the shared kanban SQLite store")
    ap.add_argument("--base",
                    default=os.environ.get("HERMES_HOME",
                                           os.path.expanduser("~/.hermes")),
                    help="Base directory for profiles/sessions (default: $HERMES_HOME)")
    ap.add_argument("--window",
                    type=float, default=WINDOW_DEFAULT_HOURS,
                    help=f"Freshness window in hours (default: {WINDOW_DEFAULT_HOURS})")
    ap.add_argument("--profile",
                    action="append", default=None,
                    help="Profile name (repeatable); default profile = 'default'")
    ap.add_argument("--all",
                    action="store_true",
                    help="Check every profile found under <base>/profiles (+ 'default')")
    ap.add_argument("--runs-limit", type=int, default=50,
                    help="Max task_runs to scan per profile (default 50)")
    ap.add_argument("--turns", type=int, default=5,
                    help="Max captured turns to inspect per profile (default 5)")
    ap.add_argument("--evidence-limit", type=int, default=5,
                    help="Max evidence files to inspect (default 5)")
    ap.add_argument("--out", default=None,
                    help="Write JSON result to this file")
    ap.add_argument("--pretty", action="store_true", help="Pretty-print JSON")
    ap.add_argument("--no-board", action="store_true",
                    help="run circuit breaker only; skip kanban delivery writes")
    ap.add_argument("--dry-run", action="store_true",
                    help="resolve delivery, but skip the task_runs write")
    args = ap.parse_args()

    base = Path(args.base).expanduser()
    db_path = Path(args.kanban_db).expanduser()

    # Bug 2 fix: if base/profiles doesn't exist but base.parent/profiles does, fall back to parent
    profiles_base = base / "profiles"
    if not profiles_base.is_dir() and (base.parent / "profiles").is_dir():
        profiles_base = base.parent / "profiles"
        print(f"[base resolution] resolved base: {base} -> {profiles_base}", file=sys.stderr)

    # Resolve team-health directory (sibling of this script, one level up)
    script_dir = Path(__file__).resolve().parent.parent
    team_health_dir = script_dir

    profiles: list[str] = []
    if args.all:
        if profiles_base.is_dir():
            profiles += sorted(
                p.name for p in profiles_base.iterdir()
                if p.is_dir() and not p.name.startswith(".")
            )
        profiles.append("default")
    elif args.profile:
        profiles = args.profile
    else:
        profiles = ["default"]

    results = []
    for p in profiles:
        try:
            result = check_profile(
                p, db_path, base, team_health_dir,
                args.window, args.runs_limit, args.turns, args.evidence_limit,
            )
            results.append(result)
        except Exception as exc:
            results.append({
                "profile": p,
                "scope": SCOPE,
                "check": CHECK,
                "result": {
                    "status": "red",
                    "details": f"check failed: {exc.__class__.__name__}: {exc}",
                    "metrics": {},
                },
                "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            })

    out = results if len(results) > 1 else results[0]
    text = json.dumps(out, indent=2 if args.pretty else None)
    print(text)

    if args.out:
        outp = Path(args.out)
        outp.parent.mkdir(parents=True, exist_ok=True)
        outp.write_text(text + "\n")
    evidence_file = str(outp) if args.out and len(results) == 1 else None

    # Async evidence-delivery (spec: async-health-evidence-propagation.md):
    # one delivery record per profile, gated by the per-key circuit breaker.
    # Best-effort: never changes this check's exit code (evidence output unchanged).
    try:
        import evidence_delivery
        for rec in results:
            evidence_delivery.report(rec, evidence_file=evidence_file,
                                     kanban_db=str(db_path),
                                     no_board=args.no_board, dry_run=args.dry_run)
    except Exception as exc:
        if not args.no_board:
            print(f"[delivery] {exc}", file=sys.stderr)

    # Exit code: 0=green, 1=yellow, 2=red
    statuses = [r["result"]["status"] for r in results]
    if any(s == "red" for s in statuses):
        return 2
    if any(s == "yellow" for s in statuses):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
