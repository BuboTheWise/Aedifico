#!/usr/bin/env python3
"""Idle-member balance check — nightly workload report for the daily-project-sweep.

Reads the shared kanban board READ-ONLY and reports per-profile activity over
a trailing window for the dev pool. Flags members who are IDLE (no claimed or
completed tasks in the window, and nothing of their own on the board) while
ready/running work exists on other pool members' queues, and emits a
rebalance recommendation.

This check REPORTS. It does not dispatch, route, or mutate board state.
It exposes `pool_states()` as the idle-balance data source consumed by
capability-router's ACTIVE ASSIGNMENT (the router performs the routing and
the board mutation; this module owns the idle definition).

Definitions
-----------
idle (member)   : claimed+completed activity in window == 0
                    AND no own work in any non-terminal status
                    (ready / running / todo / blocked)
flagged (red)   : idle AND ready+running work exists on OTHER pool members' queues
                    → rebalance recommendation: prefer this member for new ready work
flagged (yellow): idle AND the whole pool is quiet (no ready+running anywhere)
                    → informational; nothing to rebalance yet, note for next intake
green           : member not idle (some activity, or own work in flight)

Usage:
  idle_balance_check.py [--db PATH] [--pool NAME ...] [--window-days N]
                        [--profile NAME] [--json]

Exit codes: 0 = no idle flags (green) · 1 = idle member(s) flagged (red or yellow)
            2 = environment error (board missing, unreadable, sqlite unavailable)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

def _load_profile_mapper():
    import importlib.util
    from pathlib import Path as _Path
    candidates = [p / "aedifico_profiles.py" for p in _Path(__file__).resolve().parents]
    candidates.append(_Path.home() / "Projects" / "Aedifico" / "aedifico_profiles.py")
    for candidate in candidates:
        if candidate.is_file():
            spec = importlib.util.spec_from_file_location("_aedifico_profiles", candidate)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    return None

_profile_mapper = _load_profile_mapper()

def _profile(alias):
    return _profile_mapper.profile(alias) if _profile_mapper else alias


DEFAULT_POOL = [_profile(n) for n in ("node-1", "gpu-host", "node-2")]
DEFAULT_WINDOW_DAYS = 7
NON_TERMINAL_STATUSES = ("ready", "running", "todo", "blocked")
ACTIVITY_KINDS = ("claimed", "completed")


def load_router_defaults() -> dict:
    """Load power_class config from capability-router's defaults.json.

    Reads the ordinal power class per dev-pool profile for QRP metering.
    Default unconfigured members get power_class=0 (QRP).
    """
    # Three levels up: scripts/ -> daily-project-sweep/ -> stable/ (sibling skill dir)
    path = Path(__file__).resolve().parent.parent.parent / "capability-router" / "config" / "defaults.json"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        # Strip // JSONC comments before parsing
        data = json.loads(re.sub(r"\s*//.*$", "", text, flags=re.M))
    except json.JSONDecodeError:
        return {}
    # Extract power_class mapping or default to empty
    values = data.get("power_class", {})
    return _profile_mapper.power_classes(values) if _profile_mapper else values


def as_tilde(value: str) -> str:
    """Record a path in evidence in ~/ form (OPSEC: no absolute home paths).

    Replaces this user's absolute home prefix with ``~`` wherever it occurs.
    Built from Path.home() — no literal home path in the code, so the OPSEC
    gate can never match this sanitizer itself (self-match convention).
    """
    home = str(Path.home())
    return value.replace(home + "/", "~/").replace(home, "~")


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso(ts: int | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def norm(assignee: str | None) -> str:
    """Normalize a board assignee: strip leading '@' and lowercase ('@gpu-host' == 'gpu-host')."""
    a = (assignee or "").strip()
    if a.startswith("@"):
        a = a[1:]
    return a.lower()


def connect_ro(db: Path) -> sqlite3.Connection:
    """Open the shared board read-only (WAL-safe alongside the live dispatcher)."""
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def member_state(con: sqlite3.Connection, profile: str, cutoff: int) -> dict:
    """Per-member activity + queue snapshot for one (normalized) profile."""
    q = con.execute(
        """
        SELECT e.kind AS kind, COUNT(*) AS n
        FROM task_events e
        JOIN tasks t ON t.id = e.task_id
        WHERE e.kind IN ('claimed', 'completed')
          AND e.created_at >= ?
          AND lower(replace(t.assignee, '@', '')) = ?
        GROUP BY e.kind
        """,
        (cutoff, profile),
    ).fetchall()
    activity = {"claimed": 0, "completed": 0}
    for row in q:
        activity[row["kind"]] = row["n"]

    queue_rows = con.execute(
        """
        SELECT status, COUNT(*) AS n
        FROM tasks
        WHERE status IN ('ready', 'running', 'todo', 'blocked')
          AND lower(replace(assignee, '@', '')) = ?
        GROUP BY status
        """,
        (profile,),
    ).fetchall()
    queue = {s: 0 for s in NON_TERMINAL_STATUSES}
    for row in queue_rows:
        queue[row["status"]] = row["n"]

    last_row = con.execute(
        """
        SELECT MAX(e.created_at) AS ts
        FROM task_events e
        JOIN tasks t ON t.id = e.task_id
        WHERE e.kind IN ('claimed', 'completed')
          AND lower(replace(t.assignee, '@', '')) = ?
        """,
        (profile,),
    ).fetchone()

    return {
        "activity_window": activity,
        "own_queue": queue,
        "last_activity": iso(last_row["ts"] if last_row else None),
    }


def evaluate(members: dict[str, dict]) -> dict[str, dict]:
    """Apply the flag rules over the pool and attach per-member status/recommendation."""
    def busy_others(mine: str) -> int:
        return sum(
            m["state"]["own_queue"]["ready"] + m["state"]["own_queue"]["running"]
            for name, m in members.items()
            if name != mine
        )

    for name, entry in members.items():
        st = entry["state"]
        activity = st["activity_window"]["claimed"] + st["activity_window"]["completed"]
        own_work = sum(st["own_queue"].values())
        idle = activity == 0 and own_work == 0
        work_elsewhere = busy_others(name)

        entry["idle"] = idle
        entry["work_elsewhere"] = work_elsewhere
        if not idle:
            entry["status"] = "green"
            entry["recommendation"] = None
        elif work_elsewhere > 0:
            entry["status"] = "red"
            entry["recommendation"] = (
                f"Prefer {name} for new ready work: idle in window while "
                f"{work_elsewhere} ready/running task(s) sit on other members' queues."
            )
        else:
            entry["status"] = "yellow"
            entry["recommendation"] = (
                f"{name} idle and pool quiet — nothing to rebalance; note for next intake."
            )
    return members


def overall_status(members: dict[str, dict]) -> str:
    statuses = [m["status"] for m in members.values()]
    if "red" in statuses:
        return "red"
    if "yellow" in statuses:
        return "yellow"
    return "green"


def pool_states(db: Path, pool: list[str], window_days: int) -> dict[str, dict]:
    """Idle-balance data source for a member pool (consumed by capability-router).

    Single source of truth for the idle definition (team-dev-process Workload
    Balance): zero claimed/completed in the trailing window AND no non-terminal
    work of their own. Returns {member: {activity_window, own_queue, load,
    last_activity, idle, status, power_class}}.
    """
    cutoff = int(datetime.now(timezone.utc).timestamp()) - window_days * 86400
    con = connect_ro(db)
    try:
        members = {name: {"state": member_state(con, norm(name), cutoff)} for name in pool}
    finally:
        con.close()
    evaluate(members)

    # Load power_class config from capability-router
    power_map = load_router_defaults()
    # Default unconfigured to 0 (QRP), then override from config
    power_class_func = lambda n: power_map.get(n, 0)

    for name in members:
        members[name]["power_class"] = power_class_func(name)

    return {
        name: {
            "activity_window": m["state"]["activity_window"],
            "own_queue": m["state"]["own_queue"],
            "load": sum(m["state"]["own_queue"].values()),
            "last_activity": m["state"]["last_activity"],
            "idle": m["idle"],
            "status": m["status"],
            "power_class": m["power_class"],
        }
        for name, m in members.items()
    }


def build_report(db: Path, pool: list[str], window_days: int, profile: str) -> dict:
    cutoff = int(datetime.now(timezone.utc).timestamp()) - window_days * 86400
    con = connect_ro(db)
    try:
        members = {name: {"state": member_state(con, name, cutoff)} for name in pool}
    finally:
        con.close()
    evaluate(members)

    # Load power_class config from capability-router (needed when build_report is used directly)
    power_map = load_router_defaults()
    for name in members:
        members[name]["power_class"] = power_map.get(name, 0)

    flagged = [n for n, m in members.items() if m["idle"]]
    reds = [n for n, m in members.items() if m["status"] == "red"]
    status = overall_status(members)
    if reds:
        details = (
            f"{len(flagged)} idle member(s) in the last {window_days}d with work elsewhere: "
            + ", ".join(reds)
            + ". " + "; ".join(r for r in (members[n]["recommendation"] for n in reds) if r)
        )
    elif flagged:
        details = (
            f"{len(flagged)} idle member(s) in the last {window_days}d but pool is quiet: "
            + ", ".join(flagged)
            + " — no rebalance needed."
        )
    else:
        details = (
            f"No idle members: all {len(pool)} pool member(s) show activity or own work "
            f"in the last {window_days}d."
        )

    return {
        "profile": profile,
        "scope": "idle-balance",
        "check": "idle-balance",
        "result": {
            "status": status,
            "details": details,
            "metrics": {
                "window_days": window_days,
                "pool": pool,
                "flagged": flagged,
                "members": {
                    n: {
                        "status": m["status"],
                        "idle": m["idle"],
                        "activity_window": m["state"]["activity_window"],
                        "own_queue": m["state"]["own_queue"],
                        "work_elsewhere": m["work_elsewhere"],
                        "last_activity": m["state"]["last_activity"],
                        "recommendation": m["recommendation"],
                        "power_class": m["power_class"],
                    }
                    for n, m in members.items()
                },
            },
        },
        "time": now_utc(),
        "_evidence": {
            "source": "kanban board (read-only sqlite)",
            "db": as_tilde(str(db)),
            "window_days": window_days,
            "idle_definition": "claimed+completed == 0 in window AND no own ready/running/todo/blocked work",
            "note": "report only — no dispatch, routing, or board mutation (loop MVP D2 consumes this)",
        },
    }


def human_report(report: dict) -> str:
    m = report["result"]["metrics"]
    lines = [
        "=== Idle-Member Balance Check ===",
        f"Window: last {m['window_days']}d · Pool: {', '.join(m['pool'])}",
        f"STATUS: {report['result']['status'].upper()}",
    ]
    for name, mm in m["members"].items():
        act = mm["activity_window"]
        q = mm["own_queue"]
        lines.append(
            f"  {name:<14} {mm['status']:<6} class{mm['power_class']} "
            f"activity(7d)=claimed:{act['claimed']},completed:{act['completed']} "
            f"queue=ready:{q['ready']},running:{q['running']},todo:{q['todo']},blocked:{q['blocked']} "
            f"last={mm['last_activity'] or 'never'}"
        )
        if mm["recommendation"]:
            lines.append(f"    → {mm['recommendation']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=str(Path.home() / ".hermes" / "kanban.db"),
                    help="Path to the shared kanban board (read-only open). Default: ~/.hermes/kanban.db")
    ap.add_argument("--pool", nargs="+", default=DEFAULT_POOL,
                    help=f"Dev pool to check (default: {' '.join(DEFAULT_POOL)})")
    ap.add_argument("--window-days", type=int, default=DEFAULT_WINDOW_DAYS,
                    help=f"Trailing activity window in days (default: {DEFAULT_WINDOW_DAYS})")
    ap.add_argument("--profile", default=os.environ.get("HERMES_PROFILE", "orchestrator"),
                    help="Profile name for the shared evidence schema (default: $HERMES_PROFILE or 'orchestrator')")
    ap.add_argument("--json", action="store_true", help="Emit shared-schema JSON instead of the human report")
    args = ap.parse_args(argv)

    db = Path(args.db).expanduser()
    if not db.exists():
        print(f"env error: board not found at {db}", file=sys.stderr)
        return 2
    if args.window_days < 1:
        print("env error: --window-days must be >= 1", file=sys.stderr)
        return 2
    pool = [norm(n) for n in args.pool]
    if not pool:
        print("env error: pool is empty", file=sys.stderr)
        return 2

    try:
        report = build_report(db, pool, args.window_days, args.profile)
    except sqlite3.Error as e:
        print(f"env error: cannot read board: {e}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(human_report(report))
    return 1 if report["result"]["status"] in ("red", "yellow") else 0


if __name__ == "__main__":
    sys.exit(main())
