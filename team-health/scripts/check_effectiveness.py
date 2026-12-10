#!/usr/bin/env python3
"""E7 model attribution check (team-health, report-only per spec D4).

Answers: "what models were actually in use by each agent profile, and which
model ran which completed task?"

Evidence sources (ALL read-only):
  1. ~/.hermes/kanban.db — tasks, task_runs (task_runs.metadata JSON may
     carry worker_session_id for per-task attribution).
  2. Per-profile state.db — session_model_usage (the authoritative record of
     models ACTUALLY used: model, endpoint, api calls, tokens, first/last seen).

Why state.db and not config.yaml: config defaults drift from reality
(see specs/team-effectiveness-metrics.md, E7 section). session_model_usage
is ground truth for "what model ran this".

Output: JSON to stdout. No writes anywhere. Model names appear in OUTPUT
only for reporting; capability scoring (check_capability.py) must never
consume this file (spec non-goal: model names are not a capability input).

Usage: python3 check_effectiveness.py [--window-days 14]
"""
import argparse
import glob
import json
import os
import sqlite3
import sys
import time

HERMES = os.path.expanduser("~/.hermes")
KANBAN_DB = os.path.join(HERMES, "kanban.db")
PROFILES_GLOB = os.path.join(HERMES, "profiles", "*", "state.db")

TRANSIENT_OUTCOMES = {"crashed", "timed_out", "rate_limited", "reclaimed", "spawn_failed", "gave_up"}
CONTENT_OUTCOMES = {"blocked", "changes_requested"}
FIX_TITLE_WORDS = ("fix", "repair", "restore", "broken", "regression", "revert")


def rows(db, sql, args=()):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def discover_profiles():
    out = {}
    for db in sorted(glob.glob(PROFILES_GLOB)):
        name = os.path.basename(os.path.dirname(db))
        out[name] = db
    return out


def session_model_usage(db, since):
    """Per (model, endpoint): sessions, api calls, tokens, window bounds."""
    try:
        rs = rows(db, """
            SELECT model, billing_provider, RTRIM(billing_base_url, '/') AS endpoint,
                   COUNT(DISTINCT session_id),
                   SUM(api_call_count),
                   SUM(input_tokens), SUM(output_tokens),
                   MIN(first_seen), MAX(last_seen)
            FROM session_model_usage
            WHERE last_seen >= ?
            GROUP BY model, endpoint
            ORDER BY 4 DESC
        """, (since,))
    except sqlite3.OperationalError:
        return []
    return [{
        "model": r[0], "provider": r[1], "endpoint": r[2],
        "sessions": r[3], "api_calls": r[4],
        "input_tokens": r[5], "output_tokens": r[6],
        "first_seen": r[7], "last_seen": r[8],
    } for r in rs]


def task_model_attribution(kanban_since):
    """Per-task model attribution via task_runs.metadata.worker_session_id.

    Task-level: a done task counts as attributed if ANY of its runs has a
    worker_session_id that maps to a session_model_usage row. Runs counted
    separately in run_outcomes (deduped by task_id).

    Returns {profile: {attributed, unattributed, by_model}} keyed by RUN profile.
    """
    profile_dbs = discover_profiles()
    usage_index = {}  # (profile, session_id) -> set of models
    for prof, db in profile_dbs.items():
        try:
            for r in rows(db, """
                    SELECT DISTINCT session_id, model FROM session_model_usage
                """):
                usage_index.setdefault((prof, r[0]), set()).add(r[1])
        except sqlite3.OperationalError:
            continue
    stats = {}
    run_rows = rows(KANBAN_DB, """
            SELECT tr.profile, tr.metadata, t.id
            FROM task_runs tr JOIN tasks t ON t.id = tr.task_id
            WHERE t.status = 'done' AND t.completed_at >= ?
        """, (kanban_since,))
    per_task = {}  # task_id -> {attributed: bool, models: set}
    for profile, meta, task_id in run_rows:
        s = stats.setdefault(profile, {"attributed": 0, "unattributed": 0, "by_model": {}})
        sess = None
        if meta:
            try:
                sess = json.loads(meta).get("worker_session_id")
            except (ValueError, TypeError):
                sess = None
        models = usage_index.get((profile, sess)) if sess else None
        t = per_task.setdefault(task_id, {"attributed": False, "models": set()})
        if models:
            t["attributed"] = True
            t["models"] |= models
    # roll task-level attribution back up per profile (first profile seen wins)
    task_profiles = {}
    for profile, _meta, task_id in run_rows:
        task_profiles.setdefault(task_id, profile)
    for task_id, t in per_task.items():
        prof = task_profiles[task_id]
        s = stats[prof]
        if t["attributed"]:
            s["attributed"] += 1
            for m in t["models"]:
                s["by_model"][m] = s["by_model"].get(m, 0) + 1
        else:
            s["unattributed"] += 1
    return stats


def effectiveness(kanban_since):
    """E1-E5 per assignee over the window (tasks completed_at >= since).

    E1 first-pass rate: share of done tasks whose runs are ALL successful
       (outcome in SUCCESS_OUTCOMES).
    E2 failure split: transient/infra outcomes vs content-issue outcomes
       (vocabulary matches check_completion.py).
    E3 cycle time: median (completed_at - created_at) hours, done tasks.
    E4 rework density: total runs / done tasks.
    E5 fix-type density: share of done titles matching fix-ish words.
    """
    per = {}
    done = rows(KANBAN_DB, """
        SELECT id, assignee, title, created_at, completed_at
        FROM tasks WHERE status='done' AND completed_at >= ?
    """, (kanban_since,))
    runs_by_task = {}
    for tid, outcome in rows(KANBAN_DB, """
            SELECT task_id, outcome FROM task_runs
            WHERE task_id IN (SELECT id FROM tasks
                              WHERE status='done' AND completed_at >= ?)
        """, (kanban_since,)):
        runs_by_task.setdefault(tid, []).append(outcome)

    for tid, assignee, title, created, completed in done:
        p = per.setdefault(assignee or "(unassigned)", {
            "done": 0, "first_pass": 0, "runs": 0,
            "fail_transient": 0, "fail_content": 0,
            "cycle_hours": [], "fix_titles": 0,
        })
        p["done"] += 1
        outcomes = runs_by_task.get(tid, [])
        p["runs"] += len(outcomes)
        if outcomes and all(o in SUCCESS_OUTCOMES for o in outcomes):
            p["first_pass"] += 1
        for o in outcomes:
            if o in TRANSIENT_OUTCOMES:
                p["fail_transient"] += 1
            elif o in CONTENT_OUTCOMES:
                p["fail_content"] += 1
        if created and completed:
            p["cycle_hours"].append((completed - created) / 3600.0)
        tl = (title or "").lower()
        if any(w in tl for w in FIX_TITLE_WORDS):
            p["fix_titles"] += 1

    out = {}
    for assignee, p in sorted(per.items()):
        cycles = sorted(p["cycle_hours"])
        n = len(cycles)
        out[assignee] = {
            "done": p["done"],
            "first_pass_rate": round(p["first_pass"] / p["done"], 3) if p["done"] else None,
            "fail_transient": p["fail_transient"],
            "fail_content": p["fail_content"],
            "runs_per_task": round(p["runs"] / p["done"], 2) if p["done"] else None,
            "cycle_hours_median": round(cycles[n // 2], 1) if n else None,
            "fix_title_density": round(p["fix_titles"] / p["done"], 3) if p["done"] else None,
        }
    return out


SUCCESS_OUTCOMES = {"completed", "review_requested"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--window-days", type=float, default=14.0)
    args = ap.parse_args()

    now = time.time()
    since = now - args.window_days * 86400.0
    out = {
        "check": "effectiveness-model-attribution",
        "generated_at": now,
        "window_days": args.window_days,
        "window_start": since,
        "effectiveness": effectiveness(since),
        "profiles": {},
        "task_attribution": task_model_attribution(since),
    }

    # Per-profile actual usage (L2)
    for prof, db in discover_profiles().items():
        out["profiles"][prof] = session_model_usage(db, since)

    # Kanban-side done-task counts per assignee for context
    done_counts = dict(rows(KANBAN_DB, """
        SELECT assignee, COUNT(*) FROM tasks
        WHERE status = 'done' AND completed_at >= ?
        GROUP BY assignee
    """, (since,)))
    out["done_14d_by_assignee"] = done_counts

    json.dump(out, sys.stdout, indent=1, default=str)
    print()


if __name__ == "__main__":
    main()