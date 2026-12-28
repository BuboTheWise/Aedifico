#!/usr/bin/env python3
"""Pillar 4 check - Capability scorer (derive-on-demand, per spec D1).

Derives per-profile capability scores from team-health evidence files +
kanban run history (outcomes, rework, follow-up-fix density).
No persistent ledger file. No model names anywhere in scoring input/output.
Weights and thresholds are team-specific config, not code.

Evidence sources:
  1. team-health evidence files (completion, communication, recall,
     heartbeat/ liveness) — {profile, scope, check, result, time} schema.
  2. Kanban run history — task_runs outcomes + task_events for
     blocked/changing-runs metrics.

Scoring sketch (team-agnostic; weights + thresholds are config):
  - Completion quality (from check_completion.py evidence):
    green → 1.0, yellow → 0.5, red → 0.0 (completion rate weight).
  - Communication delivery rate (from check_communication.py evidence):
    green → 1.0, yellow → 0.5, red → 0.0 (communication weight).
  - Recall consistency (from check_recall.py evidence):
    green → 1.0, yellow → 0.5, red → 0.0 (recall weight).
  - Liveness / staleness (from heartbeat evidence):
    green → 1.0, yellow → 0.5, red → 0.0 (liveness weight).
  - Work-content issue rate (from kanban run history, infra-only):
    (1 - content_issue_rate) × 1.0 (follow-up-fix density bonus).

  Composite = weighted sum of all component scores × freshness decay.

Freshness decay: evidence older than 168h (default) gets linearly
  lower weight; >336h is treated as stale and excluded.

Dry-run mode (--dry-run): prints per-profile capability scores and
  qualification verdict for auditability. No board mutation.

Exit codes: 0 = check ran and produced a verdict; 1 = check could not run
  (evidence dirs missing, DB unreadable).

Evidence schema (identical to sibling checks):
  { profile, scope, check, result: { status, details, metrics }, time }
  metrics: { composite_score, components, qualified }
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone, timedelta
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


SCOPE = "capability"
CHECK = "derive-on-demand"

# Default weights (team-specific config — override via --weights JSON)
DEFAULT_WEIGHTS = {
    "completion": 0.35,
    "communication": 0.25,
    "recall": 0.20,
    "liveness": 0.10,
    "infra_isolation": 0.10,
}

# Freshness defaults (hours)
DEFAULT_WINDOW_HOURS = 168  # 7 days — matches D2 liveness window
STALE_HOURS = 336           # 14 days — evidence too old to score

# Component score mapping: verdict status → score
VERDICT_SCORE = {"green": 1.0, "yellow": 0.5, "red": 0.0}


def connect(db_path: Path) -> sqlite3.Connection:
    """Open the kanban store READ-ONLY."""
    if not db_path.is_file():
        raise FileNotFoundError(f"kanban DB not found: {db_path}")
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def load_evidence(team_health_dir: Path) -> dict[str, dict]:
    """Load all evidence files from team-health/evidence.

    Returns dict mapping evidence filename → parsed JSON.
    Each evidence file has {profile, scope, check, result, time}.
    """
    evidence_dir = team_health_dir / "evidence"
    if not evidence_dir.is_dir():
        return {}

    all_evidence = {}
    for fpath in evidence_dir.glob("*.json"):
        try:
            data = json.loads(fpath.read_text())
            if "profile" in data and "result" in data:
                all_evidence[fpath.name] = data
        except (json.JSONDecodeError, OSError):
            continue
    return all_evidence


def load_profile_evidence(team_health_dir: Path) -> dict[str, list]:
    """Group evidence files by profile → list of evidence dicts."""
    by_profile = {}
    for data in load_evidence(team_health_dir).values():
        profile = data["profile"]
        by_profile.setdefault(profile, []).append(data)
    return by_profile


def fetch_recent_task_runs(con: sqlite3.Connection,
                           hours: int,
                           limit: int = 50) -> list[dict]:
    """Recent task_runs within the window, by profile.

    Returns list of {profile, outcome, task_id, started_at, task_title}.
    """
    cutoff = int(datetime.now(timezone.utc).timestamp() - hours * 3600)
    runs = []
    for r in con.execute(
        """SELECT profile, outcome, task_id, started_at,
                   (SELECT title FROM tasks WHERE tasks.id = task_runs.task_id) as task_title
           FROM task_runs
           WHERE started_at >= ?
           ORDER BY started_at DESC
           LIMIT ?""",
        (cutoff, limit),
    ):
        runs.append({
            "profile": r["profile"],
            "outcome": r["outcome"],
            "task_id": r["task_id"],
            "started_at": r["started_at"],
            "task_title": r["task_title"],
        })
    return runs


def fetch_blocked_events(con: sqlite3.Connection,
                         hours: int) -> list[dict]:
    """Recent blocked/needs_input events."""
    cutoff = int(datetime.now(timezone.utc).timestamp() - hours * 3600)
    events = []
    for r in con.execute(
        """SELECT task_id, kind, payload, created_at
           FROM task_events
           WHERE kind = 'blocked' AND created_at >= ?
           ORDER BY created_at DESC""",
        (cutoff,),
    ):
        events.append({
            "task_id": r["task_id"],
            "kind": r["kind"],
            "payload": r["payload"],
            "created_at": r["created_at"],
        })
    return events


def compute_component_scores(profile: str,
                             profile_evidence: list[dict],
                             recent_runs: list[dict],
                             recent_blocked: list[dict],
                             weights: dict) -> dict:
    """Compute per-component scores for a single profile.

    Returns {completion, communication, recall, liveness, infra_isolation}
    each a score 0.0-1.0.
    """
    # 1. Completion score from check_completion evidence
    completion_score = 0.0
    completion_count = 0
    for ev in profile_evidence:
        if ev.get("scope") == "workflow-efficiency" and \
           ev.get("check") == "task-completion-rate":
            status = ev["result"].get("status", "yellow")
            completion_score += VERDICT_SCORE.get(status, 0.5)
            completion_count += 1

    if completion_count > 0:
        completion_score = round(completion_score / completion_count, 4)
    else:
        completion_score = 0.5  # neutral when no evidence

    # 2. Communication score from check_communication evidence
    comm_score = 0.0
    comm_count = 0
    for ev in profile_evidence:
        if ev.get("scope") == "communication" and \
           ev.get("check") == "delivery-rate":
            status = ev["result"].get("status", "yellow")
            comm_score += VERDICT_SCORE.get(status, 0.5)
            comm_count += 1

    if comm_count > 0:
        comm_score = round(comm_score / comm_count, 4)
    else:
        comm_score = 0.5

    # 3. Recall score from check_recall evidence
    recall_score = 0.0
    recall_count = 0
    for ev in profile_evidence:
        if ev.get("scope") == "memory" and \
           ev.get("check") == "recall-consistency":
            status = ev["result"].get("status", "yellow")
            recall_score += VERDICT_SCORE.get(status, 0.5)
            recall_count += 1

    if recall_count > 0:
        recall_score = round(recall_score / recall_count, 4)
    else:
        recall_score = 0.5

    # 4. Liveness score from heartbeat evidence
    liveness_score = 0.0
    liveness_count = 0
    for ev in profile_evidence:
        if ev.get("scope") == "liveness" and \
           ev.get("check") == "profile-heartbeat":
            status = ev["result"].get("status", "yellow")
            liveness_score += VERDICT_SCORE.get(status, 0.5)
            liveness_count += 1

    if liveness_count > 0:
        liveness_score = round(liveness_score / liveness_count, 4)
    else:
        liveness_score = 1.0  # no heartbeat evidence = assumed alive

    # 5. Infra-isolation score (from kanban run history)
    #    Count infrastructure outcomes (crashed, reclaimed, timed_out)
    #    vs work-content outcomes (blocked, changes_requested)
    #    vs total runs. Infra-isolation = 1 - content_issue_rate.
    INFRA_OUTCOMES = {"crashed", "reclaimed", "timed_out"}
    CONTENT_OUTCOMES = {"blocked", "changes_requested"}

    profile_runs = [r for r in recent_runs if r["profile"] == profile]
    total_runs = len(profile_runs)
    content_issues = sum(
        1 for r in profile_runs
        if r["outcome"] in CONTENT_OUTCOMES
    )
    infra_issues = sum(
        1 for r in profile_runs
        if r["outcome"] in INFRA_OUTCOMES
    )

    if total_runs > 0:
        content_issue_rate = content_issues / total_runs
        infra_isolation = round(max(0.0, 1.0 - content_issue_rate), 4)
    else:
        infra_isolation = 1.0  # no history = assume clean

    return {
        "completion": completion_score,
        "communication": comm_score,
        "recall": recall_score,
        "liveness": liveness_score,
        "infra_isolation": infra_isolation,
    }


def compute_composite(scores: dict,
                      weights: dict,
                      freshness: float) -> float:
    """Weighted composite of component scores × freshness decay."""
    composite = sum(scores[k] * weights.get(k, 0) for k in weights)
    return round(composite * freshness, 4)


def freshness_decay(evidence_time: str, now: str) -> float:
    """Linear decay: 1.0 for fresh evidence, 0.5 at window edge, 0.0 stale."""
    try:
        ev_time = datetime.fromisoformat(evidence_time.replace("Z", "+00:00"))
        ref = datetime.fromisoformat(now.replace("Z", "+00:00"))
        age = ref - ev_time
        age_hours = age.total_seconds() / 3600
    except (ValueError, TypeError):
        return 0.0  # can't parse = stale

    if age_hours > STALE_HOURS:
        return 0.0
    if age_hours > DEFAULT_WINDOW_HOURS:
        # Linear decay between window and stale
        return round(0.5 * (STALE_HOURS - age_hours) / (STALE_HOURS - DEFAULT_WINDOW_HOURS), 4)
    return 1.0


def determine_qualified(score: float, threshold: float) -> str:
    """Determine if a profile meets the qualification threshold."""
    return "qualified" if score >= threshold else "unqualified"


def build_evidence(profile: str,
                   scores: dict,
                   composite: float,
                   qualified: str,
                   freshness: float,
                   weights: dict,
                   now: str) -> dict:
    """Build the standard evidence schema for a profile."""
    metrics = {
        "composite_score": composite,
        "components": scores,
        "weights_applied": weights,
        "freshness": freshness,
        "qualified": qualified,
    }

    details = (
        f"composite {composite} ({qualified}); "
        f"completion {scores['completion']}, "
        f"communication {scores['communication']}, "
        f"recall {scores['recall']}, "
        f"liveness {scores['liveness']}, "
        f"infra_isolation {scores['infra_isolation']}; "
        f"weights {weights}; "
        f"freshness {freshness}"
    )

    return {
        "profile": profile,
        "scope": SCOPE,
        "check": CHECK,
        "result": {"status": "green" if qualified == "qualified" else "yellow",
                    "details": details, "metrics": metrics},
        "time": now,
        "_evidence": {
            "score_source": "derive-on-demand",
            "scores": scores,
            "composite": composite,
            "threshold": None,  # team-specific config
            "tasks": [],
        },
    }


def dry_run(profiles: list[str],
            team_health_dir: Path,
            db_path: Path,
            weights: dict,
            window_hours: int,
            now: str) -> dict:
    """Dry-run mode: compute scores for all profiles, print, return results."""
    con = connect(db_path)
    try:
        recent_runs = fetch_recent_task_runs(con, window_hours)
        recent_blocked = fetch_blocked_events(con, window_hours)
        profile_evidence = load_profile_evidence(team_health_dir)
    finally:
        con.close()

    results = {}
    print("\n=== Capability Scorer — Dry Run ===\n", file=sys.stderr)

    for profile in sorted(profiles):
        pevidence = profile_evidence.get(profile, [])
        scores = compute_component_scores(
            profile, pevidence, recent_runs, recent_blocked, weights)

        # Compute freshness from most recent evidence timestamp
        freshness = 1.0
        for ev in pevidence:
            fd = freshness_decay(ev.get("time", ""), now)
            if fd < freshness:
                freshness = fd
        # Include heartbeat from recent runs (profile runs within window)
        profile_runs = [r for r in recent_runs if r["profile"] == profile]
        if profile_runs:
            # If profile has recent runs, it's fresh
            freshness = max(freshness, 1.0)

        composite = compute_composite(scores, weights, freshness)

        # Threshold config — use 0.45 as default (team-specific)
        threshold = 0.45
        qualified = determine_qualified(composite, threshold)

        results[profile] = {
            "composite": composite,
            "scores": scores,
            "qualified": qualified,
            "freshness": freshness,
        }

        # Print per-profile scores for auditability
        print(f"\nProfile: {profile}", file=sys.stderr)
        print(f"  Composite: {composite} [{qualified}]", file=sys.stderr)
        for comp, val in sorted(scores.items()):
            print(f"    {comp}: {val}", file=sys.stderr)
        print(f"  Freshness: {freshness}", file=sys.stderr)

    print("\n=== End Dry Run ===\n", file=sys.stderr)
    return results


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Pillar 4 - Derive-on-demand capability scorer")
    ap.add_argument("--kanban-db",
                    default=os.environ.get("HERMES_KANBAN_DB",
                                          os.path.expanduser("~/.hermes/kanban.db")),
                    help="Path to kanban SQLite store")
    ap.add_argument("--team-health-dir",
                    default=str(Path(__file__).resolve().parent.parent),
                    help="Path to team-health directory (evidence/)")
    ap.add_argument("--weights",
                    default=None,
                    help="JSON weights dict {component: weight}")
    ap.add_argument("--window-hours",
                    type=int, default=DEFAULT_WINDOW_HOURS,
                    help="Freshness window in hours (default 168)")
    ap.add_argument("--threshold",
                    type=float, default=0.45,
                    help="Qualification threshold (default 0.45)")
    ap.add_argument("--dry-run",
                    action="store_true",
                    help="Print per-profile scores and exit (no evidence write)")
    ap.add_argument("--profiles",
                    default=None,
                    help="Comma-separated list of profiles to score")
    ap.add_argument("--profile",
                    default=None,
                    help="Single profile to score (mutually exclusive with --profiles)")
    ap.add_argument("--evidence-out",
                    default=None,
                    help="Write evidence JSON (default: team-health/evidence/)")
    ap.add_argument("--no-board", action="store_true",
                    help="run circuit breaker only; skip kanban delivery writes")
    ap.add_argument("--no-delivery-write", action="store_true",
                    help="resolve delivery tracking task, but skip the task_runs write")
    args = ap.parse_args()

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Resolve weights
    weights = dict(DEFAULT_WEIGHTS)
    if args.weights:
        try:
            weights = json.loads(args.weights)
        except json.JSONDecodeError:
            print(f"[check_capability] invalid weights JSON: {args.weights}",
                  file=sys.stderr)
            return 1

    # Resolve profiles
    if args.profile:
        profiles = [args.profile]
    elif args.profiles:
        profiles = [p.strip() for p in args.profiles.split(",")]
    else:
        # Default: all profiles that have evidence or runs
        profiles = [_profile(n) for n in ("node-1", "gpu-host", "node-2", "orchestrator-host")]

    # Dry-run mode
    if args.dry_run:
        results = dry_run(profiles, Path(args.team_health_dir),
                          Path(args.kanban_db), weights,
                          args.window_hours, now)
        # Exit 0 if at least one qualified
        qualified_count = sum(1 for r in results.values()
                              if r["qualified"] == "qualified")
        return 0 if qualified_count >= 1 else 1

    # Standard evidence-writing mode
    con = None
    try:
        con = connect(Path(args.kanban_db))
    except FileNotFoundError:
        print(f"[check_capability] cannot read kanban DB: {args.kanban_db}",
              file=sys.stderr)
        return 1

    try:
        recent_runs = fetch_recent_task_runs(con, args.window_hours)
        recent_blocked = fetch_blocked_events(con, args.window_hours)
        profile_evidence = load_profile_evidence(Path(args.team_health_dir))
    except sqlite3.Error as exc:
        print(f"[check_capability] query failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if con:
            con.close()

    # Build evidence for each profile
    evidence = {}
    for profile in profiles:
        pevidence = profile_evidence.get(profile, [])
        scores = compute_component_scores(
            profile, pevidence, recent_runs, recent_blocked, weights)

        freshness = 1.0
        for ev in pevidence:
            fd = freshness_decay(ev.get("time", ""), now)
            if fd < freshness:
                freshness = fd
        profile_runs = [r for r in recent_runs if r["profile"] == profile]
        if profile_runs:
            freshness = max(freshness, 1.0)

        composite = compute_composite(scores, weights, freshness)
        qualified = determine_qualified(composite, args.threshold)

        evidence[profile] = build_evidence(
            profile, scores, composite, qualified,
            freshness, weights, now)

    # Write evidence
    out_dir = None
    if args.evidence_out:
        out_dir = Path(args.evidence_out)
        out_dir.parent.mkdir(parents=True, exist_ok=True)
    else:
        out_dir = Path(args.team_health_dir).expanduser() / "evidence"
        out_dir.mkdir(parents=True, exist_ok=True)

    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    for profile, data in evidence.items():
        fname = f"capability-{profile}-{day}.json"
        out_file = out_dir / fname
        out_file.write_text(json.dumps(data, indent=2) + "\n")
        print(f"[evidence] wrote {out_file}", file=sys.stderr)

    # Print canonical evidence
    canonical = {k: v for k, v in evidence.items()}
    print(json.dumps(canonical, indent=2))

    # Async evidence-delivery (spec: async-health-evidence-propagation.md):
    # one delivery record per profile, gated by the per-key circuit breaker.
    # Best-effort: a board failure never changes this check's output/exit code.
    try:
        import evidence_delivery
        for profile, data in evidence.items():
            ev_file = str(out_dir / f"capability-{profile}-{day}.json")
            evidence_delivery.report(data, evidence_file=ev_file,
                                     kanban_db=args.kanban_db,
                                     no_board=args.no_board,
                                     dry_run=args.no_delivery_write)
    except Exception as exc:
        if not args.no_board:
            print(f"[delivery] {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
