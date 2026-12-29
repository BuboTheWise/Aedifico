#!/usr/bin/env python3
"""capability_evidence.py — per-profile capability evidence generator.

Emits one `capability-<profile>-<YYYYMMDD>.json` per pool profile into an
evidence directory (default <repo>/team-health/evidence, --evidence-dir to
override), in the shape stable/capability-router/scripts/capability_router.py
reads via load_evidence():

    {"result": {"metrics": {<check>: "green"|"yellow"|"red", ...},
                "status": "green"|"yellow"}}

Metric values MUST be lowercase band STRINGS: the router's scorer counts only
"green"/"yellow"/"red" strings — numeric metrics (as in the stale 20261211
evidence files) score as zero. Older dated evidence files are never deleted or
overwritten (data history); the router glob-sorts and picks the newest date, so
a fresh file supersedes them. Per card spec (t_8db0d005) top-level `status` is
limited to green|yellow; a red metric still appears in `metrics` for humans and
caps status at yellow.

Sources (all read-only):
  * kanban board history (~/.hermes/kanban.db, --db override): tasks/task_runs
    within a trailing window (--window-days, default 14) feed the work-content
    metrics.
  * stable/daily-project-sweep/scripts/idle_balance_check.pool_states(): single
    source of truth for idle/load balance — the same module capability_router.py
    imports; this generator never re-derives "idle".
  * team-health/scripts/check_communication.load_dm_records(): DM delivery
    evidence from each sender's own transcript. Included only when records exist
    for the profile inside the window ("delivery from communication evidence if
    present").

Metric definitions + band thresholds (capability-router skill, Layer D4):
  completion           Task-level success rate over tasks with runs in window.
                        Per-task outcome: success if any run succeeded; else
                        failure if any counted failure occurred; else neutral.
                        Successes: completed/review_requested. Counted failures:
                        crashed/timed_out/gave_up/changes_requested. Excluded
                        from the ratio (neutral): blocked/rate_limited/
                        reclaimed/running and any unknown outcome. Bands:
                        green >= 0.80 (check_completion.py GREEN_MIN_PCT),
                        yellow >= 0.50, red < 0.50; no eligible tasks -> yellow
                        ("insufficient data", not a fault).
  first_pass           Among tasks that reached a success run in window, the
                        share whose first success was un-preceded by any counted
                        failure run (a blocked wait is input-waiting, not rework;
                        neutral outcomes never disqualify). Bands as above; no
                        successful tasks -> yellow.
  idle_load_balance    Direct mapping of idle_balance_check pool status:
                        green = active or own work in flight (balanced),
                        yellow = idle with the whole pool quiet,
                        red = idle while other members hold ready/running work.
  communication        DM delivery rate delivered/(delivered+failed) from the
                        sender's transcript, window-filtered; unknown outcomes
                        excluded from the ratio. Omitted entirely when there are
                        no in-window records for the profile.

Overall `status`: "green" only when at least one metric exists and every emitted
metric is green; otherwise "yellow".

Exit codes: 0 ok · 2 environment error (board DB missing/unreadable).

Usage:
  capability_evidence.py [--db PATH] [--evidence-dir DIR]
                         [--profiles NAME ...] [--window-days N] [--dry-run]

Unit tests: test_capability_evidence.py with golden fixture
fixtures/capability_evidence_sample.json. Live evidence generation and the
router "non-zero varying scores" check are owned by QA gate t_79f37f4f, not by
this script's own run at commit time.
"""

from __future__ import annotations

import argparse
import json
import os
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


SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]  # team-health/scripts/x.py -> repo root

DEFAULT_DB = Path(os.path.expanduser("~/.hermes/kanban.db"))
DEFAULT_EVIDENCE_DIR = REPO_ROOT / "team-health" / "evidence"
PROFILING_CONFIG = Path(os.path.expanduser("~/.hermes/config/profiling.json"))
DEFAULT_POOL = [_profile(n) for n in ("node-1", "gpu-host", "node-2")]

GREEN_MIN_PCT = 0.80  # check_completion.py GREEN_MIN_PCT
YELLOW_MIN_PCT = 0.50

SUCCESS_OUTCOMES = ("completed", "review_requested")
FAILURE_OUTCOMES = ("crashed", "timed_out", "gave_up", "changes_requested")
NEUTRAL_OUTCOMES = ("blocked", "rate_limited", "reclaimed", "running")
# Fallback when a run row carries no outcome: lifecycle status -> outcome.
STATUS_FALLBACK = {
    "crashed": "crashed",
    "timed_out": "timed_out",
    "blocked": "blocked",
    "running": "running",
}


def norm_profile(name: str) -> str:
    """Board-normalized profile name (strip leading @, lowercase)."""
    return (name or "").strip().lstrip("@").lower()


def classify_outcome(value) -> str:
    """Effective outcome string -> 'success' | 'failure' | 'neutral'.

    Unknown values are neutral: never penalize a signal this generator does not
    understand, and report it in `detail` for human review.
    """
    v = (value or "").strip().lower()
    if v in SUCCESS_OUTCOMES:
        return "success"
    if v in FAILURE_OUTCOMES:
        return "failure"
    return "neutral"  # blocked/rate_limited/reclaimed/running + unknowns


def effective_outcome(row: dict) -> str:
    """Classify one run row, falling back to its lifecycle status."""
    outcome = (row.get("outcome") or "").strip()
    if outcome:
        return classify_outcome(outcome)
    return classify_outcome(STATUS_FALLBACK.get((row.get("status") or "").strip().lower(), ""))


def band_ratio(good: int, total: int):
    """Green/yellow/red band for a rate; None when there is no evidence."""
    if total <= 0:
        return None
    ratio = good / total
    if ratio >= GREEN_MIN_PCT:
        return "green"
    if ratio >= YELLOW_MIN_PCT:
        return "yellow"
    return "red"


def run_rows(con: sqlite3.Connection, profile: str, cutoff: int) -> list[dict]:
    """Runs of one profile inside the window, ordered per task by (started_at, id)."""
    rows = con.execute(
        """SELECT id, task_id, status, outcome, started_at
           FROM task_runs
           WHERE started_at IS NOT NULL AND started_at >= ?
             AND lower(profile) = ?
           ORDER BY task_id, started_at, id""",
        (cutoff, profile),
    ).fetchall()
    return [dict(r) for r in rows]


def completion_stats(rows: list[dict]) -> dict:
    """Task-level outcome counts + raw per-run outcome counts.

    Per-task outcome (matches check_completion.py's any-completed-run spirit):
    success if any run succeeded; else failure if any counted failure occurred;
    else neutral. Unknown outcomes never count as failure.
    """
    by_task: dict[str, list[dict]] = {}
    for r in rows:
        by_task.setdefault(r["task_id"], []).append(r)

    final = {"success": 0, "failure": 0, "neutral": 0}
    runs_by_cls = {"success": 0, "failure": 0, "neutral": 0}
    for task_runs in by_task.values():
        classes = {effective_outcome(r) for r in task_runs}
        if "success" in classes:
            final["success"] += 1
        elif "failure" in classes:
            final["failure"] += 1
        else:
            final["neutral"] += 1
        for r in task_runs:
            runs_by_cls[effective_outcome(r)] += 1

    return {
        "tasks": len(by_task),
        "final_success": final["success"],
        "final_failure": final["failure"],
        "final_neutral": final["neutral"],
        "run_success": runs_by_cls["success"],
        "run_failure": runs_by_cls["failure"],
        "run_neutral": runs_by_cls["neutral"],
    }


def first_pass_stats(rows: list[dict]) -> dict:
    """Clean-first-pass counts among tasks that reached a success in window."""
    by_task: dict[str, list[dict]] = {}
    for r in rows:
        by_task.setdefault(r["task_id"], []).append(r)

    successful = clean = 0
    for task_runs in by_task.values():
        failed_before = False
        found_success = False
        for r in task_runs:
            if found_success:
                break  # only the first success run decides
            cls = effective_outcome(r)
            if cls == "success":
                found_success = True
                successful += 1
                clean += 0 if failed_before else 1
            elif cls == "failure":
                failed_before = True
    return {"first_pass_clean": clean, "first_pass_successful": successful}


def overall_status(metric_values: list[str]) -> str:
    """Card-spec status: green only when every emitted metric is green."""
    if not metric_values:
        return "yellow"
    return "green" if all(v == "green" for v in metric_values) else "yellow"


def load_pool(profiles_arg: list[str] | None) -> list[str]:
    """CLI pool > team profiling config (dev_work rule) > default pool."""
    if profiles_arg:
        return [norm_profile(p) for p in profiles_arg if norm_profile(p)]
    if PROFILING_CONFIG.is_file():
        try:
            cfg = json.loads(PROFILING_CONFIG.read_text(encoding="utf-8"))
            rules = cfg.get("routing_pool_rules") or {}
            pool = rules.get("dev_work") or cfg.get("profiles")
            if isinstance(pool, list) and pool:
                return [norm_profile(p) for p in pool]
        except Exception:
            pass  # fall through to the default pool on unreadable config
    return list(DEFAULT_POOL)


def idle_status_map(db_path: Path, pool: list[str], window_days: int) -> dict[str, str]:
    """idle_load_balance bands straight from idle_balance_check.pool_states()."""
    sweep_scripts = REPO_ROOT / "stable" / "daily-project-sweep" / "scripts"
    if not sweep_scripts.is_dir():
        raise SystemExit(
            f"capability_evidence: idle-balance data source missing at {sweep_scripts} — "
            "stable/daily-project-sweep/scripts must sit alongside this skill"
        )
    if str(sweep_scripts) not in sys.path:
        sys.path.insert(0, str(sweep_scripts))
    import idle_balance_check as ibc  # noqa: PLC0415

    states = ibc.pool_states(db_path, pool, window_days)
    return {norm_profile(name): states[norm_profile(name)]["status"] for name in pool}


def communication_metric(profile: str, cutoff: int, profiles_dir: str | None = None):
    """DM delivery band + counts from check_communication evidence, or None.

    Returns (band, {"delivered": n, "failed": n}) when the profile has any
    in-window record with a known outcome; None means 'no communication
    evidence' and the metric is omitted entirely.
    """
    try:
        if str(SCRIPT_DIR) not in sys.path:
            sys.path.insert(0, str(SCRIPT_DIR))
        import check_communication as cc  # noqa: PLC0415

        records, _scanned = cc.load_dm_records(
            profiles_dir if profiles_dir else cc.DEFAULT_PROFILES_DIR, include_shared=False
        )
    except Exception:
        return None

    delivered = failed = 0
    for rec in records:
        if norm_profile(rec.get("sender", "")) != profile:
            continue
        try:
            ts = float(rec.get("ts"))
        except (TypeError, ValueError):
            continue
        if ts < cutoff:
            continue
        outcome = rec.get("outcome")
        if outcome == "delivered":
            delivered += 1
        elif outcome == "failed":
            failed += 1
    total = delivered + failed
    if total == 0:
        return None
    return band_ratio(delivered, total), {"delivered": delivered, "failed": failed}


def assemble_document(profile: str, window_days: int, metrics: dict, detail: dict, source: str) -> dict:
    """The evidence document in the shape capability_router.load_evidence reads."""
    now = datetime.now(timezone.utc)
    return {
        "profile": profile,
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window_days": window_days,
        "source": source,
        "result": {
            "metrics": metrics,
            "status": overall_status(list(metrics.values())),
        },
        "detail": detail,
    }


def tilde_path(path) -> str:
    """Home-relative display path — keeps absolute home paths out of evidence."""
    text = str(path)
    home = str(Path.home())
    return "~" + text[len(home):] if text.startswith(home) else text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--db", default=str(DEFAULT_DB), help="kanban board DB (read-only)")
    parser.add_argument("--evidence-dir", default=str(DEFAULT_EVIDENCE_DIR),
                        help="output directory for capability-*.json")
    parser.add_argument("--profiles", nargs="*", default=None,
                        help="pool members (default: team profiling config / " + ",".join(DEFAULT_POOL) + ")")
    parser.add_argument("--window-days", type=int, default=14, help="trailing analysis window (default 14)")
    parser.add_argument("--dry-run", action="store_true", help="print documents to stdout; write nothing")
    args = parser.parse_args(argv)

    db_path = Path(os.path.expanduser(args.db))
    if not db_path.is_file():
        print(f"capability_evidence: kanban DB not found at {tilde_path(db_path)}", file=sys.stderr)
        return 2

    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        print(f"capability_evidence: cannot read {tilde_path(db_path)}: {exc}", file=sys.stderr)
        return 2

    cutoff = int(datetime.now(timezone.utc).timestamp()) - args.window_days * 86400
    pool = load_pool(args.profiles)
    try:
        idle_map = idle_status_map(db_path, pool, args.window_days)
    except SystemExit as exc:
        print(f"capability_evidence: {exc}", file=sys.stderr)
        return 2

    evidence_dir = Path(os.path.expanduser(args.evidence_dir))
    date_stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    source = f"{tilde_path(db_path)} (read-only, window {args.window_days}d)"

    written: list[str] = []
    for profile in pool:
        rows = run_rows(con, profile, cutoff)
        stats = completion_stats(rows)
        fp = first_pass_stats(rows)

        metrics: dict[str, str] = {}
        detail: dict = {"runs_in_window": len(rows)}
        completion_band = band_ratio(stats["final_success"],
                                     stats["final_success"] + stats["final_failure"])
        if completion_band is None:
            # No done/failed tasks in window — insufficient data, not a fault.
            completion_band = "yellow"
        metrics["completion"] = completion_band

        first_pass_band = band_ratio(fp["first_pass_clean"], fp["first_pass_successful"])
        metrics["first_pass"] = first_pass_band if first_pass_band is not None else "yellow"

        idle_band = idle_map.get(profile, "yellow")
        metrics["idle_load_balance"] = idle_band if idle_band in ("green", "yellow", "red") else "yellow"

        comms = communication_metric(profile, cutoff)
        if comms is not None:
            band, counts = comms
            metrics["communication"] = band
            detail["communication"] = counts

        detail.update(stats)
        detail.update(fp)

        doc = assemble_document(profile, args.window_days, metrics, detail, source)

        if args.dry_run:
            print(json.dumps(doc, indent=2))
        else:
            evidence_dir.mkdir(parents=True, exist_ok=True)
            out_path = evidence_dir / f"capability-{profile}-{date_stamp}.json"
            out_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
            written.append(str(out_path))

        print(f"{profile}: " + ", ".join(f"{k}={v}" for k, v in metrics.items())
              + f" -> status={doc['result']['status']}")

    if not args.dry_run:
        print(f"wrote {len(written)} file(s) to {tilde_path(evidence_dir)}")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())