#!/usr/bin/env python3
"""Derive on-demand capability scores from team-health evidence and routing rules.

Reads profile state stores (state.db / events.jsonl), the team-health evidence
directory, and the team config. It does not mutate board state or dispatch
work in report-only mode (the default).

ACTIVE ASSIGNMENT (--assign): resolves no-assignee cards to idle qualified
pool members before dispatch (team-dev-process Workload Balance). It is the
only mode that mutates the board: UPDATE tasks plus an 'assigned' task event
(same shape as the dispatcher's default_assignee fill, distinguishable via
source). Every routing decision is logged (member + idle score + scope check):
on the board (task_events) and appended to
<evidence-dir>/capability-router/routing-decisions.jsonl.

Output (report-only mode) is a single JSON document on stdout with
per-profile scores, liveness status, and an aggregate team score.

Usage examples:
  # report-only capability + liveness (legacy behavior)
  python3 capability_router.py

  # card-creation flow: route one no-assignee card to an idle qualified member
  python3 capability_router.py --assign --task t_abc123 --scope dev_work

  # sweep all unassigned ready/todo cards on the board
  python3 capability_router.py --assign --evidence-dir ~/Projects/Aedifico/team-health/evidence

  # preview decisions without writing
  python3 capability_router.py --assign --dry-run
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

DEFAULT_POOL = ["bubo", "cthugha", "glaux"]
NON_TERMINAL = ["ready", "running", "todo", "blocked"]

# --- active assignment (idle-pick routing) ----------------------------------
DEFAULT_DB = Path.home() / ".hermes" / "kanban.db"
ASSIGNABLE_STATUSES = ("ready", "todo")
ASSIGN_SOURCE = "capability-router.idle-pick"


def load_config(path: Path | None) -> dict:
    """Load team config. If no path is given, try default locations."""
    candidates = [path] if path else [
        Path.home() / ".hermes" / "profiles" / "config" / "profiling.json",
        Path.home() / ".hermes" / "team" / "config" / "profiling.json",
        Path.home() / ".hermes" / "config" / "profiling.json",
    ]
    for c in candidates:
        try:
            return json.loads(c.read_text(encoding="utf-8"))
        except Exception:
            continue
    return {}


def load_evidence(evidence_dir: Path, profile: str) -> dict:
    """Load a single profile's evidence file (capability-<profile>-<date>.json).

    Returns the 'result' dict, or {} if not found.
    """
    # Find the latest evidence file for this profile
    try:
        files = sorted(evidence_dir.glob(f"capability-{profile}-*.json"), reverse=True)
    except OSError:
        return {}
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "result" in data:
                return data["result"]
        except Exception:
            continue
    return {}


def compute_capability_score(evidence: dict) -> tuple[float, float, float]:
    """Derive (completion, delivery, score) from evidence result dict.

    - completion: ratio of 'green' to (green+yellow+red) in metrics
    - delivery:   1.0 if status == 'green', 0.5 if 'yellow', 0.0 otherwise
    - score:      0.7 * completion + 0.3 * delivery
    """
    metrics = evidence.get("metrics", {})
    green = yellow = red = 0
    for v in metrics.values():
        if isinstance(v, str):
            if v == "green":
                green += 1
            elif v == "yellow":
                yellow += 1
            elif v == "red":
                red += 1
    total = green + yellow + red
    completion = (green / total) if total > 0 else 0.0
    status = evidence.get("status", "")
    delivery = 1.0 if status == "green" else (0.5 if status == "yellow" else 0.0)
    score = round(0.7 * completion + 0.3 * delivery, 4)
    return round(completion, 4), round(delivery, 4), score


def compute_all_scores(profiles: list[str], evidence_dir: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for p in profiles:
        ev = load_evidence(evidence_dir, p)
        if not ev:
            out[p] = {"completion": 0.0, "delivery": 0.0, "score": 0.0, "evidence": None}
            continue
        c, d, s = compute_capability_score(ev)
        out[p] = {
            "completion": c,
            "delivery": d,
            "score": s,
            "evidence": ev,
        }
    return out


def is_profile_online(profile_dir: Path, profile: str, max_age_s: int = 300) -> bool:
    """A profile is online if it has a recent heartbeat or active run."""
    base = profile_dir / profile
    # Check events.jsonl for recent activity
    events = base / "state" / "events.jsonl"
    if events.exists():
        try:
            with events.open("r", encoding="utf-8") as fh:
                last_line = None
                for line in fh:
                    if line.strip():
                        last_line = line.strip()
                if last_line:
                    ev = json.loads(last_line)
                    ts = ev.get("ts") or ev.get("timestamp") or 0
                    if ts and (time.time() - float(ts)) < max_age_s:
                        return True
        except Exception:
            pass
    # Check running run files
    runs = base / "runs"
    if runs.exists():
        try:
            for f in runs.iterdir():
                if f.suffix == ".json":
                    try:
                        data = json.loads(f.read_text(encoding="utf-8"))
                        if data.get("status") == "running":
                            return True
                    except Exception:
                        pass
        except OSError:
            pass
    return False


# ---------------------------------------------------------------------------
# Active assignment: no-assignee cards -> idle qualified pool members
# ---------------------------------------------------------------------------

def load_pool_members(team_config: dict | None, scope: str) -> tuple[list[str], str]:
    """Routing pool for a scope. Returns (pool, source label for the decision log).

    The pool itself is the scope fence (AC3): a member outside it is not
    eligible for this card. Falls back to the default dev pool when the team
    config has no rule for the scope.
    """
    rules = (team_config or {}).get("routing_pool_rules") or {}
    pool = rules.get(scope) or rules.get("dev_work") or DEFAULT_POOL
    pool = [str(p) for p in pool if p]
    source = f"routing_pool_rules[{scope}]" if rules.get(scope) else "default_pool(dev_work)"
    return pool, source


def _sweep_scripts_dir() -> Path:
    # stable/capability-router/scripts/ -> stable/daily-project-sweep/scripts/
    return Path(__file__).resolve().parent.parent.parent / "daily-project-sweep" / "scripts"


def compute_pool_states(db: Path, pool: list[str], window_days: int) -> dict[str, dict]:
    """Per-member idle state from the daily-project-sweep idle-balance data source.

    Single source of truth for the idle definition (team-dev-process Workload
    Balance): zero claimed/completed in the trailing window AND no non-terminal
    work of their own. The router consumes it; it never re-derives idle.
    """
    scripts = _sweep_scripts_dir()
    if not scripts.is_dir():
        raise SystemExit(
            f"capability-router: idle-balance data source missing at {scripts} — "
            "stable/daily-project-sweep/scripts must sit alongside this skill"
        )
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    import idle_balance_check as ibc  # noqa: PLC0415  (sibling skill data source)

    return ibc.pool_states(db, pool, window_days)


def rank_pool(pool: list[str], states: dict[str, dict]) -> list[dict]:
    """Rank pool members for one card (AC2: busy members defer to idle ones).

    Order: idle first, then lowest load, then stable pool order. Every
    candidate carries its idle signal + load so the decision log shows the
    full ranking, not just the winner.
    """
    ranked = []
    for name in pool:
        st = states.get(name)
        if st is None:
            continue
        idle = bool(st.get("idle"))
        ranked.append({
            "member": name,
            "idle": idle,
            "idle_score": 1.0 if idle else 0.0,
            "load": int(st.get("load", 0)),
            "status": st.get("status"),
        })
    ranked.sort(key=lambda r: (not r["idle"], r["load"], pool.index(r["member"])))
    return ranked


def collect_unassigned(db: Path, task_id: str | None) -> list[dict]:
    """Cards the router may own: unassigned, dispatchable lanes only.

    'ready' (dispatches now) and 'todo' (dispatches once parents close).
    Never touches 'running' — in-flight work keeps its worker.
    """
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        if task_id:
            rows = con.execute(
                "SELECT id, title, status, assignee FROM tasks WHERE id = ?",
                (task_id,),
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT id, title, status, assignee FROM tasks "
                "WHERE (assignee IS NULL OR trim(assignee) = '') AND status IN ('ready', 'todo') "
                "ORDER BY priority DESC, created_at ASC, id ASC"
            ).fetchall()
    finally:
        con.close()
    out = []
    for r in rows:
        if (r["assignee"] is None or r["assignee"].strip() == "") and r["status"] in ASSIGNABLE_STATUSES:
            out.append({"id": r["id"], "title": r["title"], "status": r["status"]})
    return out


def assign_card(db: Path, task_id: str, member: str, detail: dict) -> bool:
    """Persist the routing decision on the board (canonical shape, dispatcher-compatible).

    UPDATE tasks + an 'assigned' task event. The event payload is the AC3
    record: member + idle score + scope check + source. Returns False when a
    concurrent assignment won the row (no phantom write).
    """
    con = sqlite3.connect(f"file:{db}", uri=True, timeout=10)
    try:
        con.execute("BEGIN IMMEDIATE")
        cur = con.execute(
            "UPDATE tasks SET assignee = ? WHERE id = ? AND (assignee IS NULL OR assignee = '')",
            (member, task_id),
        )
        applied = cur.rowcount == 1
        if applied:
            con.execute(
                "INSERT INTO task_events (task_id, kind, payload, created_at) "
                "VALUES (?, 'assigned', ?, ?)",
                (
                    task_id,
                    json.dumps({"assignee": member, "source": ASSIGN_SOURCE, **detail}),
                    int(time.time()),
                ),
            )
        con.commit()
        return applied
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def append_decision_log(evidence_dir: Path, entry: dict) -> Path | None:
    """Append the routing decision to <evidence-dir>/capability-router/routing-decisions.jsonl."""
    try:
        out = evidence_dir / "capability-router"
        out.mkdir(parents=True, exist_ok=True)
        path = out / "routing-decisions.jsonl"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return path
    except OSError:
        return None


def run_assignment(
    args: argparse.Namespace,
    team_config: dict,
) -> dict:
    """Idle-pick routing pass over the board. Returns the assignment report dict."""
    pool, pool_source = load_pool_members(team_config, args.scope)
    states = compute_pool_states(args.db, pool, args.window_days)
    cards = collect_unassigned(args.db, args.task)
    decisions: list[dict] = []

    for card in cards:
        ranked = rank_pool(pool, states)
        if not ranked:
            entry = {
                "ts": int(time.time()), "task_id": card["id"], "title": card["title"],
                "status": card["status"], "unresolved": "no pool member available",
                "scope": args.scope, "scope_source": pool_source, "pool": pool,
                "dry_run": args.dry_run,
            }
            append_decision_log(args.evidence_dir, entry)
            decisions.append(entry)
            print(f"SKIP    {card['id']}  (no eligible pool member)")
            continue
        top = ranked[0]
        runner_up = ranked[1] if len(ranked) > 1 else None
        detail = {
            "idle_score": top["idle_score"],
            "idle": top["idle"],
            "load": top["load"],
            "scope": args.scope,
            "scope_source": pool_source,
            "window_days": args.window_days,
            "runner_up": runner_up,
            "ranking": ranked,
        }
        applied = False
        if not args.dry_run:
            applied = assign_card(args.db, card["id"], top["member"], detail)
        entry = {
            "ts": int(time.time()), "task_id": card["id"], "title": card["title"],
            "status": card["status"], "member": top["member"],
            "idle_score": top["idle_score"], "load": top["load"],
            "scope": args.scope, "scope_source": pool_source,
            "window_days": args.window_days, "runner_up": runner_up,
            "applied": applied, "dry_run": args.dry_run,
            "source": ASSIGN_SOURCE,
        }
        append_decision_log(args.evidence_dir, entry)
        decisions.append(entry)
        tag = "ASSIGN" if applied else ("PREVIEW" if args.dry_run else "CONFLICT")
        ru = f"runner_up={runner_up['member']}" if runner_up else "runner_up=-"
        print(f"{tag} {card['id']} -> {top['member']}  "
              f"(idle={top['idle_score']:.1f} load={top['load']} scope={args.scope} {ru})",
              file=sys.stderr)

    if not cards and args.task:
        print(f"NOTE  {args.task}: not found, already assigned, or not in an assignable lane (ready/todo)")

    return {
        "mode": "dry-run" if args.dry_run else "applied",
        "scope": args.scope,
        "scope_source": pool_source,
        "pool": pool,
        "window_days": args.window_days,
        "db": str(args.db),
        "decisions": decisions,
    }


def report(
    scores: dict[str, dict], threshold: float,
    liveness: dict[str, dict], online: dict[str, bool],
    assignment: dict | None = None,
) -> dict:
    qualified = {p: s for p, s in scores.items() if s["score"] >= threshold}
    out: dict[str, Any] = {
        "profiles": {
            p: {
                "score": s["score"],
                "completion": s["completion"],
                "delivery": s["delivery"],
                "qualified": s["score"] >= threshold,
                "online": online.get(p, False),
                "liveness": liveness.get(p, {}),
            }
            for p, s in scores.items()
        },
        "qualified_profiles": list(qualified.keys()),
        "team_avg_score": round(
            sum(s["score"] for s in scores.values()) / len(scores), 4
        ) if scores else 0.0,
        "threshold": threshold,
    }
    if assignment is not None:
        out["assignment"] = assignment
    return out


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--evidence-dir", type=Path, default=Path.home() / ".hermes" / "evidence",
                   help="Directory containing team-health capability evidence JSON files.")
    p.add_argument("--profile-dir", type=Path, default=Path.home() / ".hermes" / "profiles",
                   help="Directory containing profile subdirectories.")
    p.add_argument("--team-config", type=Path, default=None,
                   help="Explicit path to team profiling.json (overrides search).")
    p.add_argument("--threshold", type=float, default=0.6,
                   help="Minimum capability score for routing eligibility (default: 0.6).")
    p.add_argument("--json", action="store_true",
                   help="Emit full JSON report (default: human-readable summary).")
    p.add_argument("--dry-run", action="store_true", default=False,
                   help="With --assign: show routing decisions without writing to the board.")
    p.add_argument("--db", type=Path, default=DEFAULT_DB,
                   help="Kanban board to route on (default: ~/.hermes/kanban.db).")
    p.add_argument("--assign", action="store_true",
                   help="Apply ACTIVE ASSIGNMENT: route unassigned ready/todo cards to "
                        "idle qualified pool members before dispatch (default: report-only).")
    p.add_argument("--task", type=str, default=None,
                   help="With --assign: restrict to one card id (card-creation flow).")
    p.add_argument("--scope", type=str, default="dev_work",
                   help="Card scope for the routing-pool lookup (default: dev_work).")
    p.add_argument("--window-days", type=int, default=7,
                   help="Idle-qualification window in days (default: 7, per team-dev-process).")
    args = p.parse_args()

    # Load team config to get pool
    team_config = load_config(args.team_config)
    profiles = team_config.get("profiles") or DEFAULT_POOL

    scores = compute_all_scores(profiles, args.evidence_dir)

    liveness: dict[str, dict] = {}
    online: dict[str, bool] = {}
    for prof in profiles:
        base = args.profile_dir / prof
        state = base / "state" / "state.db"
        online[prof] = is_profile_online(base, prof)
        liveness[prof] = {
            "has_state_db": state.exists(),
            "online": online[prof],
        }

    assignment: dict | None = None
    if args.assign:
        try:
            assignment = run_assignment(args, team_config)
        except SystemExit:
            raise
        except sqlite3.Error as exc:
            raise SystemExit(f"capability-router: cannot read board {args.db}: {exc}")

    report_dict = report(scores, args.threshold, liveness, online, assignment)

    if args.json:
        print(json.dumps(report_dict, indent=2, ensure_ascii=False))
    else:
        # Human-readable summary
        print(f"Capability Router (threshold={args.threshold})")
        print("-" * 40)
        for prof, data in report_dict["profiles"].items():
            mark = "OK" if data["qualified"] else "--"
            on = "on" if data["online"] else "off"
            print(f"  [{mark}] {prof:<12} score={data['score']:.3f}  online={on}")
        print("-" * 40)
        print(f"  Team avg: {report_dict['team_avg_score']:.3f}")
        print(f"  Qualified: {', '.join(report_dict['qualified_profiles']) or '(none)'}")
        if assignment is not None:
            print("-" * 40)
            mode = assignment["mode"]
            print(f"  Assignment ({mode}, scope={assignment['scope']}):")
            for d in assignment["decisions"]:
                if d.get("unresolved"):
                    print(f"    {d['task_id']}  UNRESOLVED ({d['unresolved']})")
                else:
                    print(f"    {d['task_id']}  ->  {d['member']}  "
                          f"(idle={d['idle_score']:.1f} load={d['load']} applied={d['applied']})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
