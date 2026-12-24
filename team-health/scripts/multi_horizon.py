#!/usr/bin/env python3
"""Multi-horizon disposition — windows, asymmetric authority, backoff cadence, chaos budget.

Mechanical implementation of specs/multi-horizon-disposition.md and the
"Multi-horizon evidence" + "Reliability first, efficiency second" blocks in
stable/team-dev-process/SKILL.md.

Evidence store
--------------
The kanban DB (task_runs / tasks / task_events, timestamped) IS the evidence
store — no second database. This script opens it READ-ONLY and slices three
rolling windows per profile: fast (48h), medium (168h), slow (720h). Windows
are query slices, never new storage.

Metrics per profile x window
----------------------------
- first_pass_rate   : tasks whose first-ever run started in-window and
                      succeeded (completed / review_requested) / such tasks
- rework_rate       : tasks with >1 in-window run, or a fail-then-succeed
                      pattern in-window / tasks with runs in-window
- failure_mix       : non-successful runs classified as timeout,
                      context_death (crashed), blocked, rework
                      (changes_requested), transient (reclaimed / spawn_failed
                      / gave_up / rate_limited) or other
- throughput        : successful runs per day of window

Asymmetric authority (enforced in code)
---------------------------------------
The fast window may ONLY emit downgrade / fence / hold. Upgrade dispositions
require slow-window evidence: `evaluate_window` constrains each horizon to its
allowed set (fast never returns upgrade) and `assert_authority` raises
GateError if a disposition is finalized without the horizon-level evidence it
needs. A fast-lane mistake costs a day; a slow-lane mistake costs a rating.

Backoff cadence (exponential, per profile)
------------------------------------------
Runtime state in team-health/evidence/cadence.json (untracked, schema below in
`load_cadence`). Stable observations double the analysis interval up to a
monthly cap (720h); any fast-window tripwire resets that profile to the
fastest horizon (48h). Healthy fleet = rare analysis; rogue node = tight
sampling until it steadies.

Chaos budget
------------
One cycle may emit at most N (default 2) rating-change proposals (dispositions
other than hold); the remainder batches to the slow horizon, ordered
reliability-first (fence before downgrade before upgrade; within a severity,
most unstable first). The loop may not generate more chaos than it removes.
Budget is config (--budget) and evidence-updatable (a "budget" field in the
cadence state overrides the default).

Profile discovery
-----------------
Profiles are discovered from the DB (any profile with runs), not a hardcoded
pool. 50 disparate systems produce 50 disposition rows and the same loop runs
unchanged.

Usage
-----
    python3 multi_horizon.py [--kanban-db PATH] [--budget N]
                             [--cadence-file PATH] [--no-cadence-write]
                             [--out FILE] [--pretty]

Exit codes: 0 = no instability detected, 2 = tripwire fired or a
downgrade/fence was proposed, 3 = could not run (DB missing/unreadable).
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

# ---------------------------------------------------------------------------
# Constants (spec: specs/multi-horizon-disposition.md)
# ---------------------------------------------------------------------------

# Rolling windows in hours: fast 48h / medium 7d / slow 30d.
WINDOW_HOURS = {"fast": 48, "medium": 168, "slow": 720}
HORIZONS = ("fast", "medium", "slow")  # fastest first

# Asymmetric authority: which dispositions each horizon may emit.
# Fast may ONLY downgrade / fence / hold — never upgrade.
ALLOWED_DISPOSITIONS = {
    "fast": ("downgrade", "fence", "hold"),
    "medium": ("downgrade", "fence", "hold"),
    "slow": ("downgrade", "fence", "hold", "upgrade"),
}

# Backoff cadence: tripwire reset interval ("fastest horizon") and monthly cap.
FAST_INTERVAL_HOURS = 48
MONTHLY_CAP_HOURS = 720

# Chaos budget default (config, evidence-updatable via cadence state).
DEFAULT_CHAOS_BUDGET = 2

# A horizon needs this many in-window runs before it may emit a real signal;
# below that the evidence is insufficient and the disposition is hold.
MIN_RUNS_FOR_SIGNAL = 3

# Run outcomes that count as success.
SUCCESS_OUTCOMES = {"completed", "review_requested"}

# Failure-mix classification (non-successful outcomes only).
FAILURE_CLASSES = {
    "timeout": {"timed_out"},
    "context_death": {"crashed"},
    "blocked": {"blocked"},
    "rework": {"changes_requested"},
    "transient": {"reclaimed", "spawn_failed", "gave_up", "rate_limited"},
}

# Instability thresholds (unstable => downgrade/fence on that horizon).
UNSTABLE_FIRST_PASS_BELOW = 0.50
UNSTABLE_REWORK_ABOVE = 0.50
UNSTABLE_HARD_FAILURES_MIN = 2   # non-success runs needed before share counts
UNSTABLE_HARD_SHARE_ABOVE = 0.5  # (timeout + context_death) / non-success

# Severity (unstable + severe => fence).
SEVERE_FIRST_PASS_BELOW = 0.25
SEVERE_NON_SUCCESS_RUNS = 4

# Slow-window stability bar for an UPGRADE proposal.
UPGRADE_FIRST_PASS_AT_LEAST = 0.75
UPGRADE_REWORK_AT_MOST = 0.25
UPGRADE_MAX_NON_SUCCESS = 0

# Reliability-first ordering rank (lower = more reliability-critical = emitted first).
SEVERITY_RANK = {"fence": 0, "downgrade": 1, "upgrade": 2}

SCOPE = "team-health"
CHECK = "multi-horizon-disposition"


class GateError(RuntimeError):
    """Asymmetric-authority gate violation."""


# ---------------------------------------------------------------------------
# Evidence store access (read-only)
# ---------------------------------------------------------------------------

def connect(db_path: Path) -> sqlite3.Connection:
    """Open the kanban store READ-ONLY; windows are query slices, never writes."""
    if not db_path.is_file():
        raise FileNotFoundError(f"kanban DB not found: {db_path}")
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def discover_profiles(con: sqlite3.Connection) -> list[str]:
    """Data-driven profile discovery: any profile with runs (no hardcoded pool)."""
    rows = con.execute(
        "SELECT DISTINCT profile FROM task_runs "
        "WHERE profile IS NOT NULL AND profile != '' ORDER BY profile"
    ).fetchall()
    return [r["profile"] for r in rows]


def classify_failure(outcome: str | None) -> str:
    """Classify a non-successful run outcome into a failure-mix bucket."""
    for cls, outcomes in FAILURE_CLASSES.items():
        if outcome in outcomes:
            return cls
    return "other"


def window_metrics(con: sqlite3.Connection, profile: str, horizon: str,
                   now: datetime) -> dict:
    """Slice one rolling window for one profile and compute the four metrics."""
    window_start = int((now - timedelta(hours=WINDOW_HOURS[horizon])).timestamp())
    runs = con.execute(
        "SELECT task_id, outcome, started_at FROM task_runs "
        "WHERE profile=? AND started_at>=? ORDER BY started_at",
        (profile, window_start),
    ).fetchall()

    by_task: dict[str, list[sqlite3.Row]] = {}
    for r in runs:
        by_task.setdefault(r["task_id"], []).append(r)

    tasks_in_window = len(by_task)
    first_run_candidates = 0
    first_pass = 0
    rework_tasks = 0
    non_success = 0
    successes = 0
    mix = {"timeout": 0, "context_death": 0, "blocked": 0, "rework": 0,
           "transient": 0, "other": 0}

    for task_id in sorted(by_task):
        task_runs = sorted(by_task[task_id], key=lambda r: r["started_at"])
        first = task_runs[0]

        # First pass only applies to tasks whose FIRST-EVER run is in-window.
        earlier = con.execute(
            "SELECT 1 FROM task_runs WHERE task_id=? AND started_at<? LIMIT 1",
            (task_id, first["started_at"]),
        ).fetchone()
        if earlier is None:
            first_run_candidates += 1
            if first["outcome"] in SUCCESS_OUTCOMES:
                first_pass += 1

        task_outcomes = [r["outcome"] for r in task_runs]
        if len(task_runs) > 1 or (
            task_outcomes[0] not in SUCCESS_OUTCOMES
            and any(o in SUCCESS_OUTCOMES for o in task_outcomes)
        ):
            rework_tasks += 1

        for r in task_runs:
            if r["outcome"] in SUCCESS_OUTCOMES:
                successes += 1
            else:
                non_success += 1
                mix[classify_failure(r["outcome"])] += 1

    first_pass_rate = (first_pass / first_run_candidates) if first_run_candidates else 0.0
    rework_rate = (rework_tasks / tasks_in_window) if tasks_in_window else 0.0
    window_days = WINDOW_HOURS[horizon] / 24.0
    throughput = successes / window_days

    return {
        "horizon": horizon,
        "window_hours": WINDOW_HOURS[horizon],
        "window_start": window_start,
        "runs": len(runs),
        "tasks_in_window": tasks_in_window,
        "first_run_candidates": first_run_candidates,
        "first_pass": first_pass,
        "first_pass_rate": round(first_pass_rate, 4),
        "rework_tasks": rework_tasks,
        "rework_rate": round(rework_rate, 4),
        "successes": successes,
        "non_success_runs": non_success,
        "failure_mix": mix,
        "throughput_per_day": round(throughput, 4),
    }


# ---------------------------------------------------------------------------
# Asymmetric-authority gate
# ---------------------------------------------------------------------------

def assert_authority(disposition: str, supported_by: set[str]) -> None:
    """Gate: a disposition is legal only if backed by horizon-level evidence.

    - upgrade        : requires the SLOW horizon's support (fast/medium cannot
                       support an upgrade — fast-lane mistakes cost a day,
                       slow-lane mistakes cost a rating).
    - downgrade/fence: requires at least one horizon's support (fast is
                       sufficient — that is the tripwire's authority).
    - hold           : always allowed (no rating change, no evidence needed).
    """
    if disposition == "hold":
        return
    if disposition == "upgrade":
        if "slow" not in supported_by:
            raise GateError(
                f"upgrade proposed without slow-window evidence "
                f"(supported_by={sorted(supported_by)}); "
                f"fast/medium windows may only downgrade/fence/hold"
            )
        return
    if disposition in ("downgrade", "fence"):
        if not supported_by:
            raise GateError(
                f"{disposition} proposed with no horizon evidence "
                f"(supported_by={sorted(supported_by)})"
            )
        return
    raise GateError(f"unknown disposition: {disposition!r}")


def evaluate_window(metrics: dict, horizon: str) -> dict:
    """Evaluate one horizon's metrics -> {signal, disposition, reasons}.

    The fast window can ONLY emit downgrade/fence/hold: its allowed set
    excludes upgrade by construction, and the stable branch maps to hold.
    """
    allowed = ALLOWED_DISPOSITIONS[horizon]
    runs = metrics.get("runs", 0)
    fp = metrics.get("first_pass_rate", 0.0)
    rework = metrics.get("rework_rate", 0.0)
    non_success = metrics.get("non_success_runs", 0)
    hard = (metrics.get("failure_mix", {}).get("timeout", 0)
            + metrics.get("failure_mix", {}).get("context_death", 0))

    if runs < MIN_RUNS_FOR_SIGNAL or metrics.get("first_run_candidates", 0) == 0:
        return {
            "signal": "insufficient",
            "disposition": "hold",
            "reasons": [
                f"{runs} runs in {horizon} window "
                f"(< {MIN_RUNS_FOR_SIGNAL} required for a signal)"
            ],
        }

    unstable_reasons: list[str] = []
    if fp < UNSTABLE_FIRST_PASS_BELOW:
        unstable_reasons.append(f"first-pass rate {fp} < {UNSTABLE_FIRST_PASS_BELOW}")
    if rework > UNSTABLE_REWORK_ABOVE:
        unstable_reasons.append(f"rework rate {rework} > {UNSTABLE_REWORK_ABOVE}")
    if non_success >= UNSTABLE_HARD_FAILURES_MIN and (hard / non_success) > UNSTABLE_HARD_SHARE_ABOVE:
        unstable_reasons.append(
            f"hard failures dominate mix ({hard}/{non_success} timeout+context-death)"
        )

    severe = (fp < SEVERE_FIRST_PASS_BELOW) or (non_success >= SEVERE_NON_SUCCESS_RUNS)

    if unstable_reasons:
        disposition = "fence" if severe else "downgrade"
        reasons = unstable_reasons + (["severe instability -> fence"] if severe else [])
    else:
        # Stable: only the slow horizon may convert stability into an upgrade.
        if horizon == "slow":
            meets_bar = (
                fp >= UPGRADE_FIRST_PASS_AT_LEAST
                and rework <= UPGRADE_REWORK_AT_MOST
                and non_success <= UPGRADE_MAX_NON_SUCCESS
            )
            disposition = "upgrade" if meets_bar else "hold"
            reasons = (
                [f"stable over 30d (first-pass {fp}, rework {rework}, "
                 f"non-success {non_success}) -> upgrade proposal"]
                if meets_bar else
                [f"stable but below upgrade bar (first-pass {fp}, rework {rework}, "
                 f"non-success {non_success}) -> hold"]
            )
        else:
            disposition = "hold"
            reasons = [
                f"stable over {horizon} window, but {horizon} may not upgrade "
                f"(asymmetric authority: upgrades require slow-window evidence)"
            ]

    if disposition not in allowed:  # belt and braces: the set above already constrains
        raise GateError(
            f"horizon {horizon} may not emit {disposition!r} "
            f"(allowed: {list(allowed)})"
        )
    signal = "severe" if (disposition == "fence") else ("unstable" if unstable_reasons else "stable")
    return {"signal": signal, "disposition": disposition, "reasons": reasons}


def resolve_disposition(evals: dict[str, dict]) -> dict:
    """Combine per-horizon evaluations into ONE final disposition, gate-checked.

    Precedence: fence (earliest horizon) > downgrade (earliest) > upgrade
    (slow only — refused otherwise) > hold. Every final disposition passes
    `assert_authority`, so a fast-lane upgrade can never be emitted.
    """
    for h in HORIZONS:  # fastest first
        if evals[h]["disposition"] == "fence":
            return _finalize("fence", {h}, [f"{h}-window fence: " + "; ".join(evals[h]["reasons"])])

    for h in HORIZONS:
        if evals[h]["disposition"] == "downgrade":
            return _finalize("downgrade", {h},
                             [f"{h}-window downgrade: " + "; ".join(evals[h]["reasons"])])

    upgraders = [h for h in HORIZONS if evals[h]["disposition"] == "upgrade"]
    if upgraders and "slow" in upgraders:
        return _finalize("upgrade", {"slow"},
                         ["slow-window upgrade: " + "; ".join(evals["slow"]["reasons"])])

    if upgraders:
        # Constructible only if a non-slow horizon somehow proposed upgrade.
        try:
            assert_authority("upgrade", set(upgraders))
        except GateError as exc:
            return _finalize(
                "hold", set(),
                [f"upgrade refused by asymmetric-authority gate: {exc}"],
            )
    return _finalize("hold", set(),
                     [f"{h}: {e['disposition']} ({e['reasons'][0]})" for h, e in evals.items()])


def _finalize(disposition: str, supported_by: set[str], reasons: list[str]) -> dict:
    assert_authority(disposition, supported_by)
    return {"disposition": disposition, "supported_by": sorted(supported_by), "reasons": reasons}


# ---------------------------------------------------------------------------
# Backoff cadence (per profile, exponential with monthly cap)
# ---------------------------------------------------------------------------

def next_cadence_interval(current_hours: int, tripwire_fired: bool) -> int:
    """Stable => double the interval (capped at the monthly cap); tripwire => reset."""
    if tripwire_fired:
        return FAST_INTERVAL_HOURS
    return min(current_hours * 2, MONTHLY_CAP_HOURS)


def load_cadence(path: Path) -> dict:
    """Load cadence state.

    Schema (team-health/evidence/cadence.json, untracked runtime state):
        {
          "version": 1,
          "budget": 2,                       # optional; evidence-updatable chaos budget
          "profiles": {
            "<profile>": {
              "interval_hours": 48,
              "state": "stable" | "unstable",
              "last_updated": "<iso-8601>"
            }
          }
        }
    """
    if path.is_file():
        try:
            data = json.loads(path.read_text())
            if isinstance(data, dict) and isinstance(data.get("profiles"), dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass  # corrupt state: start fresh rather than crash the cycle
    return {"version": 1, "profiles": {}}


def save_cadence(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2) + "\n")


def update_profile_cadence(state: dict, profile: str, tripwire_fired: bool,
                           now: datetime) -> dict:
    """Apply one observation to a profile's cadence; returns its new entry."""
    entry = state["profiles"].get(profile) or {"interval_hours": FAST_INTERVAL_HOURS,
                                               "state": "stable"}
    interval = next_cadence_interval(entry.get("interval_hours", FAST_INTERVAL_HOURS),
                                     tripwire_fired)
    entry = {
        "interval_hours": interval,
        "state": "unstable" if tripwire_fired else "stable",
        "last_updated": now.isoformat(timespec="seconds"),
    }
    state["profiles"][profile] = entry
    return entry


# ---------------------------------------------------------------------------
# Chaos budget
# ---------------------------------------------------------------------------

def order_proposals_reliability_first(proposals: list[dict]) -> list[dict]:
    """Reliability-first: fence < downgrade < upgrade; within a severity,
    most unstable first (lowest first-pass rate across windows)."""
    def instability(p: dict) -> float:
        windows = p.get("windows", {})
        # Only windows WITH runs count: a 0/0 window is "no evidence", not
        # "worst first-pass", so it must not drag a profile to the front.
        rates = [w.get("first_pass_rate", 1.0) for w in windows.values()
                 if w.get("runs", 0) > 0]
        return min(rates) if rates else 1.0

    return sorted(proposals, key=lambda p: (SEVERITY_RANK[p["disposition"]], instability(p)))


def apply_chaos_budget(proposals: list[dict],
                       budget: int = DEFAULT_CHAOS_BUDGET) -> dict:
    """At most `budget` rating changes may be emitted this cycle; the remainder
    batches to the slow horizon, ordered reliability-first."""
    ordered = order_proposals_reliability_first(proposals)
    return {
        "budget": budget,
        "emit": ordered[:budget],
        "batched_to_slow": ordered[budget:],
    }


# ---------------------------------------------------------------------------
# Report assembly
# ---------------------------------------------------------------------------

def build_profile_row(con: sqlite3.Connection, profile: str, now: datetime,
                      cadence_state: dict) -> dict:
    """One disposition row for one profile: 3 windows, gate, tripwire, cadence."""
    windows = {h: window_metrics(con, profile, h, now) for h in HORIZONS}
    evals = {h: evaluate_window(windows[h], h) for h in HORIZONS}
    resolved = resolve_disposition(evals)

    # Fast-window tripwire: any instability on the fast horizon (spec: "any
    # instability event (fast-window tripwire fires) resets that profile").
    tripwire = evals["fast"]["signal"] in ("unstable", "severe")
    cadence_entry = update_profile_cadence(cadence_state, profile, tripwire, now)

    return {
        "profile": profile,
        "disposition": resolved["disposition"],
        "supported_by": resolved["supported_by"],
        "reasons": resolved["reasons"],
        "tripwire": tripwire,
        "windows": windows,
        "evaluations": evals,
        "cadence": cadence_entry,
    }


def build_report(con: sqlite3.Connection, now: datetime, cadence_state: dict,
                 budget: int) -> dict:
    """Full cycle: discover profiles, slice windows, gate, cadence, budget."""
    profiles = discover_profiles(con)
    rows = [build_profile_row(con, p, now, cadence_state) for p in profiles]

    proposals = []
    for row in rows:
        if row["disposition"] != "hold":
            proposals.append({
                "profile": row["profile"],
                "disposition": row["disposition"],
                "supported_by": row["supported_by"],
                "rationale": row["reasons"],
                "windows": {h: {"first_pass_rate": row["windows"][h]["first_pass_rate"],
                                "non_success_runs": row["windows"][h]["non_success_runs"],
                                "runs": row["windows"][h]["runs"]}
                            for h in HORIZONS},
            })
    proposals_out = apply_chaos_budget(proposals, budget)

    return {
        "scope": SCOPE,
        "check": CHECK,
        "generated_at": now.isoformat(timespec="seconds"),
        "spec": "specs/multi-horizon-disposition.md",
        "windows_hours": dict(WINDOW_HOURS),
        "profiles": rows,
        "proposals": proposals_out,
    }


def run_cycle(db_path: Path, now: datetime, cadence_file: Path | None,
              budget: int | None, no_cadence_write: bool = False) -> dict:
    """One analysis cycle against a read-only kanban DB."""
    con = connect(db_path)
    try:
        cadence_state = load_cadence(cadence_file) if cadence_file else {"version": 1, "profiles": {}}
        effective_budget = budget if budget is not None else (
            cadence_state.get("budget", DEFAULT_CHAOS_BUDGET)
            if isinstance(cadence_state.get("budget"), int) else DEFAULT_CHAOS_BUDGET
        )
        report = build_report(con, now, cadence_state, effective_budget)
    finally:
        con.close()

    if cadence_file and not no_cadence_write:
        save_cadence(cadence_file, cadence_state)

    return report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Multi-horizon disposition: windows, asymmetric gate, "
                    "backoff cadence, chaos budget (spec: "
                    "specs/multi-horizon-disposition.md)"
    )
    ap.add_argument("--kanban-db",
                    default=os.environ.get(
                        "HERMES_KANBAN_DB",
                        os.path.join(os.path.expanduser("~"), ".hermes", "kanban.db"),
                    ),
                    help="Path to the shared kanban SQLite store (read-only)")
    ap.add_argument("--budget", type=int, default=None,
                    help=f"Chaos budget: max rating-change proposals per cycle "
                         f"(default {DEFAULT_CHAOS_BUDGET}, or 'budget' in cadence state)")
    default_cadence = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), os.pardir, "evidence", "cadence.json"
    )
    ap.add_argument("--cadence-file", default=os.path.normpath(default_cadence),
                    help="Cadence state file (untracked runtime state)")
    ap.add_argument("--no-cadence-write", action="store_true",
                    help="Compute but do not write cadence state (dry cycle)")
    ap.add_argument("--out", default=None, help="Write JSON report to this file")
    ap.add_argument("--pretty", action="store_true", help="Pretty-print JSON")
    args = ap.parse_args(argv)

    now = datetime.now(tz=timezone.utc)
    try:
        report = run_cycle(
            Path(args.kanban_db).expanduser(), now,
            Path(args.cadence_file).expanduser(), args.budget,
            no_cadence_write=args.no_cadence_write,
        )
    except (FileNotFoundError, sqlite3.Error) as exc:
        print(json.dumps({
            "scope": SCOPE, "check": CHECK,
            "result": {"status": "could-not-run", "details": str(exc)},
            "time": now.isoformat(timespec="seconds"),
        }, indent=2 if args.pretty else None))
        return 3

    text = json.dumps(report, indent=2 if args.pretty else None)
    print(text)
    if args.out:
        outp = Path(args.out).expanduser()
        outp.parent.mkdir(parents=True, exist_ok=True)
        outp.write_text(text + "\n")

    # Exit: 2 = instability detected (tripwire or rating-change proposed), 0 = calm.
    if any(r["tripwire"] for r in report["profiles"]):
        return 2
    if any(r["disposition"] in ("downgrade", "fence") for r in report["profiles"]):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
