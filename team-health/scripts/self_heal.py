#!/usr/bin/env python3
"""self_heal.py — worker crash-loop detection + bounded auto-reclaim.

Spec:     specs/self-healing.md (ce87c34) — "Worker self-healing (bounded
          auto-reclaim)"
Incident: 2026-12-30 glaux crash-loop (t_89e126db, dispatcher breaker tripped,
          compression contention; 12+ consecutive crashed runs).

Design (spec, non-negotiable):
  * Read-mostly: the board (kanban.db) is scanned for failure signatures and
    remediation is the ONLY write surface. Health never touches another
    profile's model, skills, MemChorus config, or the dispatcher.
  * Bounded: at most 3 reclaims per 24h per (profile, signature) pair.
  * Judgment blocks (block_kind 'needs_input' / 'capability') are never
    auto-reclaimed — a worker's deliberate block is a human gate.
  * No reclaim into a red endpoint: the profile's model endpoint is probed
    first; red => hold + escalate (re-probed next run).
  * Budget exhausted => exactly ONE [HEALTH] card per (profile, signature);
    reclaiming stops. The card is deduped on the board itself (idempotency
    key + open-status check), so a lost state file cannot flood the queue.
  * Evidence every run: {profile, scope, check, result, time} per profile;
    remediations are appended to breaker.log (same pattern as the other
    team-health breakers).

Exit codes (spec):
  0  green  — no crash-loop candidates found
  1  yellow — candidates found; reclaimed or held (no new escalation)
  2  red    — escalated (a new [HEALTH] card was opened)
  3  check failed to run (bad args, DB unreadable, ...)

Board writes use direct SQLite (works from cron / no-agent contexts — the
hermes kanban CLI is guarded in child contexts and is not used here).
Assignees may appear on the board as `name` or `@name`; both forms are
treated as the same profile (normalization in profile_key()).

Usage:
  self_heal.py [--db PATH] [--profiles a b c] [--budget N] [--window-hours H]
               [--failure-limit N] [--state PATH] [--breaker-log PATH]
               [--evidence-dir PATH] [--team-health-dir DIR]
               [--profiles-root PATH] [--escalate-assignee NAME]
               [--probe-timeout S] [--no-board] [--now EPOCH] [--json]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Constants (spec)
# ---------------------------------------------------------------------------

SCOPE = "worker-crashloop"
CHECK = "self-heal"
AUTHOR = "self-heal"

# Must mirror hermes_cli.kanban_constants.DEFAULT_FAILURE_LIMIT (the
# dispatcher's default trip point). It is 2 — NOT 5. A per-task override is
# honoured in detect_candidates() via tasks.max_retries (see there), so this
# default only covers tasks that don't set one.
DEFAULT_FAILURE_LIMIT = 2
DEFAULT_BUDGET = 3             # max reclaims / 24h / (profile, signature)
DEFAULT_WINDOW_HOURS = 24
DEFAULT_PROFILES = ("bubo", "cthugha", "glaux")   # dev pool (spec)
DEFAULT_PROBE_TIMEOUT_S = 3.0
DEFAULT_ESCALATE_ASSIGNEE = "nyarlathotep"         # orchestrator (spec author)

# Candidate task statuses: blocked (breaker tripped / worker stopped) or
# ready (re-queued after a crashed run, about to loop again).
CANDIDATE_STATUSES = ("blocked", "ready")
# A worker's deliberate block (human gate) — never auto-reclaimed (spec).
# Checked on block_kind alone: a task that was unblocked to `ready` can
# still carry the judgment block_kind, and "never touch judgment" is the
# stricter, safer reading.
JUDGMENT_BLOCK_KINDS = ("needs_input", "capability")
# Failed run outcomes that count as crash-loop evidence (spec).
FAILED_RUN_OUTCOMES = ("crashed", "timed_out", "spawn_failed")
# Board statuses that count as an open escalation card.
OPEN_CARD_STATUSES = ("todo", "ready", "running", "blocked", "review",
                      "triage", "scheduled")

# Signature classification (spec Detection table). Order matters: the
# endpoint patterns include "timeout.*endpoint", so they must win over the
# bare timeout pattern.
COMP_RE = re.compile(
    r"context compression is already running|compression.*lock|turn deferred",
    re.I)
ENDPOINT_RE = re.compile(
    r"connection refused|timeout.*endpoint|ollama.*error", re.I)
TIMEOUT_RE = re.compile(r"timed_out|timeout", re.I)

EXIT_GREEN, EXIT_YELLOW, EXIT_RED, EXIT_FAILED = 0, 1, 2, 3


def classify_signature(error_text: Optional[str]) -> str:
    """Classify a failure message into a signature (spec taxonomy).

    compression | endpoint | timeout | crash. Unknown / empty text with a
    failed run is a `crash` (spec: "anything else non-zero").
    """
    e = (error_text or "").strip()
    if not e:
        return "crash"
    if COMP_RE.search(e):
        return "compression"
    if ENDPOINT_RE.search(e):
        return "endpoint"
    if TIMEOUT_RE.search(e):
        return "timeout"
    return "crash"


def profile_key(assignee: str) -> str:
    """`@cthugha` and `cthugha` are the same profile (board variants)."""
    return (assignee or "").lstrip("@")


def load_valid_profiles(profiles_root: Path) -> set[str]:
    """Load all valid profiles from the roster directory.
    
    Returns a set of lowercase profile names (e.g. {'bubo', 'cthugha', ...}).
    Matches what self-heal.py does internally: checks for config.yaml in each
    subdirectory of the profiles root.
    """
    profiles = set()
    if not profiles_root.exists():
        return profiles
    for entry in sorted(profiles_root.iterdir()):
        if not entry.is_dir():
            continue
        cfg_path = entry / "config.yaml"
        if cfg_path.exists():
            profiles.add(entry.name.lower())
    return profiles


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def utcnow_epoch() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def new_task_id(slug: str) -> str:
    return "t_" + hashlib.sha1(slug.encode("utf-8")).hexdigest()[:8]


def connect(db_path: str) -> sqlite3.Connection:
    p = Path(db_path).expanduser()
    con = sqlite3.connect(f"file:{p}", uri=True, timeout=20)
    con.row_factory = sqlite3.Row
    return con


def load_state(path: Path) -> dict:
    try:
        with open(path) as f:
            state = json.load(f)
        state.setdefault("reclaims", [])
        state.setdefault("escalations", [])
        return state
    except (OSError, json.JSONDecodeError):
        return {"version": 1, "reclaims": [], "escalations": []}


def save_state(path: Path, state: dict) -> None:
    state["version"] = 1
    state["updated"] = iso(utcnow_epoch())
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def reclaims_in_window(state: dict, profile: str, signature: str,
                       now: int, window_s: int) -> list:
    return [r for r in state.get("reclaims", [])
            if r.get("profile") == profile
            and r.get("signature") == signature
            and now - int(r.get("at", 0)) <= window_s]


def append_breaker_log(log_path: Path, ts: int, profile: str, action: str,
                       detail: str) -> None:
    """Append one remediation line, same format as the other breakers:
    ``<ts>  <profile>:<scope>:<check>: - -> <action>  (<detail>)``.
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a") as f:
        f.write(f"{iso(ts)}  {profile}:{SCOPE}:{CHECK}: - -> {action}  "
                f"({detail})\n")


# ---------------------------------------------------------------------------
# Endpoint probe (spec: no reclaim into a dead endpoint — probe first)
# ---------------------------------------------------------------------------

def read_base_url(profiles_root: Path, profile: str) -> Optional[str]:
    """Read model.base_url from the profile's config.yaml (no yaml dep)."""
    p = Path(profiles_root) / profile / "config.yaml"
    try:
        text = p.read_text()
    except OSError:
        return None
    m = re.search(r"base_url\s*:\s*['\"]?(\S+?)['\"]?\s*$", text, re.M)
    return m.group(1).strip() if m else None


def probe_url(base: str) -> str:
    """base_url is an OpenAI-compatible root (e.g. http://box:11434/v1).
    Probe the model list endpoint either way."""
    b = base.rstrip("/")
    if b.endswith("/v1"):
        return b + "/models"
    return b + "/v1/models"


def probe_endpoint(url: str, timeout_s: float = DEFAULT_PROBE_TIMEOUT_S) -> str:
    """GET the model-list endpoint. Returns 'up' or 'down' (conservative:
    any error is 'down')."""
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return "up" if 200 <= resp.status < 500 else "down"
    except (urllib.error.URLError, OSError, ValueError):
        return "down"


def resolve_probe(profile: str, profiles_root: Path,
                  probe_timeout_s: float) -> str:
    base = read_base_url(profiles_root, profile)
    if not base:
        return "down"
    return probe_endpoint(probe_url(base), probe_timeout_s)


# ---------------------------------------------------------------------------
# Detection (spec Detection table)
# ---------------------------------------------------------------------------

def _assignee_ph(profiles: List[str]) -> Tuple[str, List[str]]:
    """Placeholder + values matching both `name` and `@name` board forms."""
    vals: List[str] = []
    for p in profiles:
        p = profile_key(p)
        if p not in vals:
            vals.append(p)
        if "@" + p not in vals:
            vals.append("@" + p)
    return ",".join("?" * len(vals)), vals


def latest_failed_run_error(con: sqlite3.Connection, task_id: str) -> Optional[str]:
    row = con.execute(
        "SELECT error FROM task_runs "
        "WHERE task_id = ? AND outcome IN ('crashed','timed_out','spawn_failed') "
        "ORDER BY rowid DESC LIMIT 1", (task_id,)).fetchone()
    return row["error"] if row else None


def detect_candidates(con: sqlite3.Connection, profiles: List[str],
                      failure_limit: int, cutoff: int
                      ) -> List[Tuple[dict, str]]:
    """Return [(task_row_dict, why)] for crash-loop candidates.

    why is 'breaker-trip' (consecutive_failures >= limit AND blocked) or
    'repeated' (>=2 failed runs in the window sharing one signature).
    A task matching both is reported once, as 'breaker-trip'.
    """
    ph, vals = _assignee_ph(profiles)
    base = (
        f"SELECT id, title, assignee, status, block_kind, "
        f"consecutive_failures, last_failure_error "
        f"FROM tasks "
        f"WHERE assignee IN ({ph}) AND status IN ('blocked','ready')"
    )

    found: Dict[str, Tuple[str, dict]] = {}

    # 1) breaker-tripped tasks (spec row 1). Mirror the dispatcher's
    #    effective limit: the per-task ``max_retries`` override wins, else the
    #    dispatcher default (DEFAULT_FAILURE_LIMIT = 2).
    for r in con.execute(
            base + " AND consecutive_failures >= COALESCE(max_retries, ?)",
            vals + [failure_limit]):
        found[r["id"]] = ("breaker-trip", dict(r))

    # 2) repeated identical failures (spec row 2)
    for r in con.execute(
            base +
            """ AND id IN (
                   SELECT task_id FROM task_runs
                   WHERE outcome IN ('crashed','timed_out','spawn_failed')
                     AND started_at >= ?
                   GROUP BY task_id HAVING COUNT(*) >= 2
               )""",
            vals + [cutoff]):
        found.setdefault(r["id"], ("repeated", dict(r)))

    out: List[Tuple[dict, str]] = []
    for tid in sorted(found,
                      key=lambda t: (profile_key(found[t][1]["assignee"]), t)):
        why, task = found[tid]
        if why == "repeated":
            # "identical error signature" = >=2 runs classifying to the same
            # signature (PIDs/timestamps differ run-to-run, so exact text
            # equality is too strict).
            runs = con.execute(
                "SELECT error FROM task_runs "
                "WHERE task_id = ? AND outcome IN "
                "('crashed','timed_out','spawn_failed') AND started_at >= ? "
                "ORDER BY rowid DESC", (tid, cutoff)).fetchall()
            counts: Dict[str, int] = {}
            for run in runs:
                sig = classify_signature(run["error"])
                counts[sig] = counts.get(sig, 0) + 1
            if not counts or max(counts.values()) < 2:
                continue
        out.append((task, why))
    return out


# ---------------------------------------------------------------------------
# Remediation (spec Bounded remediation)
# ---------------------------------------------------------------------------

def find_open_escalation(con: sqlite3.Connection, key: str) -> Optional[str]:
    """Board is the source of truth for dedupe: an open card with this
    idempotency key means the (profile, signature) is already escalated."""
    row = con.execute(
        "SELECT id, status FROM tasks WHERE idempotency_key = ? "
        "ORDER BY created_at DESC LIMIT 1", (key,)).fetchone()
    if row and row["status"] in OPEN_CARD_STATUSES:
        return row["id"]
    return None


def last_failures(con: sqlite3.Connection, profile: str, signature: str,
                  limit: int = 3) -> List[dict]:
    """Last N failed runs across the profile's tasks, for the card body."""
    ph, vals = _assignee_ph([profile])
    qph = ",".join("?" * len(FAILED_RUN_OUTCOMES))
    rows = con.execute(
        f"""SELECT r.task_id, r.outcome, r.error, r.started_at
            FROM task_runs r JOIN tasks t ON t.id = r.task_id
            WHERE t.assignee IN ({ph}) AND r.outcome IN ({qph})
            ORDER BY r.rowid DESC""",
        vals + list(FAILED_RUN_OUTCOMES)).fetchall()
    out = []
    for r in rows:
        if classify_signature(r["error"]) == signature:
            out.append({"task_id": r["task_id"], "outcome": r["outcome"],
                        "error": (r["error"] or "").strip()[:200],
                        "at": r["started_at"]})
        if len(out) >= limit:
            break
    return out


def open_escalation_card(con: sqlite3.Connection, profile: str,
                         signature: str, budget: int,
                         affected_tasks: List[str], assignee: str,
                         now: int) -> Tuple[Optional[str], bool]:
    """Open exactly one [HEALTH] card per (profile, signature).

    Returns (card_id, newly_created). Dedupe is board-native: if an open
    card with this key already exists, it is returned as-is. If a previous
    same-day card was completed (PK collision on re-insert), it is re-opened
    rather than silently dropped.
    """
    key = f"self-heal-escalation:{profile}:{signature}"
    existing = find_open_escalation(con, key)
    if existing:
        return existing, False

    tid = new_task_id(key + iso(now)[:10])  # day-bucketed: re-openable next day
    failures = last_failures(con, profile, signature)
    fail_lines = "\n".join(
        f"{i}. {iso(f['at'])} ({f['task_id']}, {f['outcome']}) — "
        f"\"{f['error'] or '(no error text)'}\""
        for i, f in enumerate(failures, 1)) or "1. (no failed runs on record)"
    body = (
        f"**Diagnosis.** Worker `{profile}` is in a crash loop "
        f"(signature: `{signature}`). Auto-reclaim budget "
        f"({budget}/24h for {profile}+{signature}) is exhausted; further "
        f"auto-reclaims are held until a human decides. This is a "
        f"deterministic failure and needs a human decision per "
        f"specs/self-healing.md.\n\n"
        f"**Last failure signatures.**\n{fail_lines}\n\n"
        f"**Affected tasks.** {', '.join(affected_tasks) or '(none recorded)'}\n\n"
        f"**To resolve.** Fix the root cause (endpoint / context pipeline / "
        f"model), then reclaim the task or let self-heal's next window "
        f"re-arm. Do not delete this card without a decision — it is the "
        f"escalation record.\n\n"
        f"Raised by team-health `self-heal` (health opens cards; it never "
        f"fixes). Evidence: team-health/evidence/self-heal-run-*.json"
    )
    title = (f"[HEALTH] self-heal — {profile} crash-loop "
             f"(signature={signature}) — reclaim budget exhausted")
    try:
        con.execute(
            "INSERT INTO tasks "
            "(id, title, body, assignee, status, created_by, created_at, "
            " idempotency_key, workspace_kind, priority) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (tid, title, body, assignee, "ready", AUTHOR, now,
             key, "scratch", 10))
        con.commit()
        return tid, True
    except sqlite3.Error as exc:
        msg = str(exc).upper()
        if "UNIQUE" in msg or "PRIMARY" in msg:
            # A completed same-day card collides on the day-bucketed id:
            # re-open it instead of dropping the escalation.
            row = con.execute(
                "SELECT id FROM tasks WHERE idempotency_key = ? "
                "ORDER BY created_at DESC LIMIT 1", (key,)).fetchone()
            if row:
                con.execute("UPDATE tasks SET status = 'ready' WHERE id = ?",
                            (row["id"],))
                con.commit()
                return row["id"], True
        print(f"[self-heal] escalation card insert failed: {exc}",
              file=sys.stderr)
        return None, False


def reclaim_task(con: sqlite3.Connection, task: dict, signature: str,
                 attempt: int, budget: int, now: int) -> bool:
    """Reset a crash-looped task: ready, counter cleared, error cleared,
    comment appended (spec: `self-heal: reclaimed (signature=<sig>,
    attempt=<n>/<budget>)`)."""
    ts = now
    cur = con.execute(
        "UPDATE tasks SET status = 'ready', consecutive_failures = 0, "
        "last_failure_error = NULL, block_kind = NULL "
        "WHERE id = ? AND status IN ('blocked','ready')", (task["id"],))
    con.execute(
        "INSERT INTO task_comments (task_id, author, body, created_at) "
        "VALUES (?,?,?,?)",
        (task["id"], AUTHOR,
         f"self-heal: reclaimed (signature={signature}, "
         f"attempt={attempt}/{budget})", ts))
    con.execute(
        "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
        "VALUES (?,?,?,?,?)",
        (task["id"], None, "self_heal_reclaim",
         json.dumps({"signature": signature, "attempt": attempt,
                     "budget": budget}), ts))
    con.commit()
    return bool(cur.rowcount)


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

class Cfg:
    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


def run(cfg: Cfg, probe_fn: Optional[Callable[[str, float], str]] = None,
        probe_state: Optional[Dict[str, str]] = None) -> dict:
    """Detect + remediate. Returns a summary dict (also written as the
    evidence file).

    ``probe_fn(url, timeout)`` is injectable for tests; ``probe_state`` is a
    {profile: 'up'|'down'} map that overrides probing entirely (hermetic
    tests with no config files to read).
    """
    probe_fn = probe_fn or probe_endpoint
    now = int(getattr(cfg, "now", 0) or utcnow_epoch())
    window_s = int(cfg.window_hours * 3600)
    cutoff = now - window_s

    state_path = Path(cfg.state)
    state = load_state(state_path)
    log_path = Path(cfg.breaker_log)

    con = connect(cfg.db)
    probes: Dict[str, str] = {}

    def probe(profile: str) -> str:
        key = profile_key(profile)
        if probe_state is not None and key in probe_state:
            probes[key] = probe_state[key]
            return probes[key]
        if key in probes:
            return probes[key]
        base = read_base_url(Path(cfg.profiles_root), key)
        probes[key] = ("down" if not base
                       else probe_fn(base, cfg.probe_timeout_s))
        return probes[key]

    candidates = detect_candidates(con, list(cfg.profiles),
                                   cfg.failure_limit, cutoff)

    per_profile: Dict[str, dict] = {
        profile_key(p): {"profile": profile_key(p), "scope": SCOPE,
            "check": CHECK,
            "result": {"status": "green", "candidates": 0, "reclaimed": [],
                       "held": [], "judgment": [], "new_escalation": None},
            "time": iso(now)}
        for p in cfg.profiles
    }

    new_escalations = 0
    actions = 0
    no_board = bool(cfg.no_board)

    for task, why in candidates:
        profile = profile_key(task["assignee"])
        rec = per_profile.get(profile)
        if rec is None:
            continue
        rec["result"]["candidates"] += 1

        # Judgment blocks: never auto-reclaimed (spec). Gated on
        # block_kind regardless of status — a task unblocked to `ready`
        # can still carry the judgment kind.
        if task["block_kind"] in JUDGMENT_BLOCK_KINDS:
            rec["result"]["judgment"].append(task["id"])
            continue

        error_text = task["last_failure_error"] or latest_failed_run_error(
            con, task["id"])
        signature = classify_signature(error_text)

        # Endpoint gate: no reclaim into a red endpoint (spec step 2).
        if signature == "endpoint":
            state_probe = probe(profile)
            if state_probe != "up":
                card_id = None
                newly = False
                if not no_board:
                    card_id, newly = open_escalation_card(
                        con, profile, signature, cfg.budget, [task["id"]],
                        cfg.escalate_assignee, now)
                else:
                    key = f"self-heal-escalation:{profile}:{signature}"
                    card_id = find_open_escalation(con, key)
                rec["result"]["held"].append(
                    {"task_id": task["id"], "signature": signature,
                     "reason": f"endpoint {state_probe}"})
                if newly:
                    new_escalations += 1
                    rec["result"]["new_escalation"] = card_id
                actions += 1
                if not no_board:
                    state.setdefault("escalations", []).append(
                        {"profile": profile, "signature": signature,
                         "card_id": card_id, "reason": f"endpoint {state_probe}",
                         "at": now})
                    append_breaker_log(
                        log_path, now, profile,
                        "escalated" if newly else "held",
                        f"task={task['id']}, signature={signature}, "
                        f"probe={state_probe}, card={card_id}")
                continue
            # probe up -> fall through to the budget path (reclaim proceeds)

        # Budget path (spec step 1).
        used = len(reclaims_in_window(state, profile, signature, now, window_s))
        if used < cfg.budget:
            attempt = used + 1
            ok = True
            if not no_board:
                ok = reclaim_task(con, task, signature, attempt,
                                  cfg.budget, now)
            if ok:
                rec["result"]["reclaimed"].append(
                    {"task_id": task["id"], "signature": signature,
                     "attempt": attempt})
                if not no_board:
                    state.setdefault("reclaims", []).append(
                        {"profile": profile, "signature": signature,
                         "task_id": task["id"], "attempt": attempt,
                         "at": now, "ts": iso(now)})
                    append_breaker_log(
                        log_path, now, profile, "reclaimed",
                        f"task={task['id']}, signature={signature}, "
                        f"attempt={attempt}/{cfg.budget}")
                actions += 1
            continue

        # Budget exhausted: escalate once, then hold (spec step 1b).
        card_id = None
        newly = False
        if not no_board:
            card_id, newly = open_escalation_card(
                con, profile, signature, cfg.budget, [task["id"]],
                cfg.escalate_assignee, now)
        else:
            key = f"self-heal-escalation:{profile}:{signature}"
            card_id = find_open_escalation(con, key)
        rec["result"]["held"].append(
            {"task_id": task["id"], "signature": signature,
             "reason": f"budget exhausted ({used}/{cfg.budget})"})
        if newly:
            new_escalations += 1
            rec["result"]["new_escalation"] = card_id
        actions += 1
        if not no_board:
            state.setdefault("escalations", []).append(
                {"profile": profile, "signature": signature,
                 "card_id": card_id,
                 "reason": f"budget exhausted ({used}/{cfg.budget})",
                 "at": now})
            append_breaker_log(
                log_path, now, profile,
                "escalated" if newly else "held",
                f"task={task['id']}, signature={signature}, "
                f"reclaims={used}/{cfg.budget}, card={card_id}")
    # ---------------------------------------------------------------------
    # PILLAR 6: Orphan-assignee check (t_5d3b5b14)
    # ---------------------------------------------------------------------
    # Detect ready/running tasks whose assignee is not in the roster.
    
    orphan_candidates = []
    valid_profiles_list = list(load_valid_profiles(Path(cfg.profiles_root)))

    if valid_profiles_list:
        # Build placeholders for NOT IN - need to pass as single tuple argument
        placeholders = ','.join(['?'] * len(valid_profiles_list))
        profiles_tuple = tuple(valid_profiles_list)
        
        cur = con.execute(f"""
            SELECT id, title, assignee, status, block_kind, created_at
            FROM tasks
            WHERE status IN ('ready', 'running')
              AND (assignee NOT IN ({placeholders}) 
                OR assignee LIKE '%|%' 
                OR NULLIF(assignee,'') = '')
            ORDER BY created_at DESC
        """, profiles_tuple)
        
        for r in cur:
            assignee_raw = r["assignee"]

            # Skip if assignee is empty or malformed (like the "name | @name" issue)
            if '|' in assignee_raw:
                continue

            profile_keyname = profile_key(assignee_raw)
            lower_profile = profile_keyname.lower()

            if lower_profile not in {p.lower() for p in valid_profiles_list}:
                orphan_candidates.append({
                    "task_id": r["id"],
                    "title": r["title"],
                    "assignee": assignee_raw,
                    "status": r["status"],
                    "created_at": r["created_at"]
                })

    # Flag orphans in the daily report and decide action
    for orphan in orphan_candidates:
        profile = orphan["assignee"].lower()
        rec = per_profile.get(profile)
        if rec is None:
            # New profile not tracked yet — add it
            per_profile[profile] = {
                "profile": profile, "scope": SCOPE,
                "check": "orphan-assignee",
                "result": {"status": "yellow", "orphans": []},
                "time": iso(now)
            }
            rec = per_profile[profile]

        rec["result"]["orphans"].append({
            "task_id": orphan["task_id"],
            "title": orphan["title"],
            "assignee": orphan["assignee"],
            "status": orphan["status"]
        })

    # Remediation: block with needs_input (don't auto-reclaim)
    no_board = bool(cfg.no_board)
    for orphan in orphan_candidates:
        if not no_board and orphan["status"] == "ready":
            profile = profile_key(orphan["assignee"])

            con.execute(f"UPDATE tasks SET status = ?, comment = ? WHERE id = ?", 
                        ("blocked", 
                         f"Orphan assignee: {orphan['assignee']!r} is not in the roster. "
                         f"Awaiting decision on reassignment.",
                         orphan["task_id"]))

            # Add to escalation record for tracking
            if profile.lower() not in [p.lower() for p in cfg.profiles]:
                per_profile[profile] = {
                    "profile": profile, "scope": SCOPE,
                    "check": "orphan-assignee",
                    "result": {"status": "yellow", "orphans": [orphan["task_id"]]},
                    "time": iso(now)
                }


    con.close()

    # Prune window-expired entries so the state file stays small.
    state["reclaims"] = [r for r in state.get("reclaims", [])
                         if now - int(r.get("at", 0)) <= window_s]
    state["escalations"] = [e for e in state.get("escalations", [])
                            if now - int(e.get("at", 0)) <= window_s * 2]

    if new_escalations:
        verdict, exit_code = "red", EXIT_RED
    elif actions:
        verdict, exit_code = "yellow", EXIT_YELLOW
    else:
        verdict, exit_code = "green", EXIT_GREEN

    for rec in per_profile.values():
        if rec["result"]["new_escalation"]:
            rec["result"]["status"] = "red"
        elif (rec["result"]["reclaimed"] or rec["result"]["held"]):
            rec["result"]["status"] = "yellow"

    summary = {
        "check": CHECK,
        "scope": SCOPE,
        "time": iso(now),
        "verdict": verdict,
        "exit_code": exit_code,
        "budget": cfg.budget,
        "failure_limit": cfg.failure_limit,
        "window_hours": cfg.window_hours,
        "orphans_found": sum(len(p.get("result", {}).get("orphans", [])) for p in per_profile.values()),
        "profiles": [per_profile[profile_key(p)] for p in cfg.profiles
                     if profile_key(p) in per_profile],
        "endpoints": probes,
    }

    if not no_board:
        save_state(state_path, state)
        evidence_file = (Path(cfg.evidence_dir)
                         / f"self-heal-run-{iso(now)[:10].replace('-', '')}.json")
        evidence_file.parent.mkdir(parents=True, exist_ok=True)
        with open(evidence_file, "w") as f:
            json.dump(summary, f, indent=2, sort_keys=True)
            f.write("\n")
        summary["evidence_file"] = str(evidence_file)

    return summary


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def default_team_health_dir() -> str:
    return str(Path(__file__).resolve().parent.parent)


def parse_args(argv: List[str]) -> Cfg:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=os.environ.get("HERMES_KANBAN_DB",
                                                   "~/.hermes/kanban.db"))
    ap.add_argument("--profiles", nargs="+", default=list(DEFAULT_PROFILES))
    ap.add_argument("--budget", type=int, default=DEFAULT_BUDGET)
    ap.add_argument("--window-hours", type=float, default=DEFAULT_WINDOW_HOURS)
    ap.add_argument("--failure-limit", type=int, default=DEFAULT_FAILURE_LIMIT)
    team_dir = default_team_health_dir()
    ap.add_argument("--state", default=str(Path(team_dir) / "evidence" /
                                           "self-heal-breaker.json"))
    # Spec names this the remediation log; the canonical shared breaker log
    # for all team-health breakers lives in evidence/ (reports/ holds PDFs/
    # HTML) — we follow the canonical location.
    ap.add_argument("--breaker-log", default=str(Path(team_dir) / "evidence" /
                                                 "breaker.log"))
    ap.add_argument("--evidence-dir", default=str(Path(team_dir) / "evidence"))
    ap.add_argument("--team-health-dir", default=team_dir)
    ap.add_argument("--profiles-root",
                    default=str(Path.home() / ".hermes" / "profiles"))
    ap.add_argument("--escalate-assignee", default=DEFAULT_ESCALATE_ASSIGNEE)
    ap.add_argument("--probe-timeout", type=float,
                    default=DEFAULT_PROBE_TIMEOUT_S)
    ap.add_argument("--no-board", action="store_true",
                    help="detect only: no status writes, comments, or cards")
    ap.add_argument("--now", type=int, default=0,
                    help="epoch override (tests / replay)")
    ap.add_argument("--json", action="store_true",
                    help="print the evidence JSON to stdout")
    a = ap.parse_args(argv)
    return Cfg(
        db=a.db, profiles=a.profiles, budget=a.budget,
        window_hours=a.window_hours, failure_limit=a.failure_limit,
        state=a.state, breaker_log=a.breaker_log, evidence_dir=a.evidence_dir,
        team_health_dir=a.team_health_dir, profiles_root=a.profiles_root,
        escalate_assignee=a.escalate_assignee,
        probe_timeout_s=a.probe_timeout, no_board=a.no_board, now=a.now,
        json=a.json)


def main(argv: Optional[List[str]] = None) -> int:
    try:
        cfg = parse_args(argv if argv is not None else sys.argv[1:])
        summary = run(cfg)
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"[self-heal] check failed to run: {exc}", file=sys.stderr)
        return EXIT_FAILED

    print(f"self-heal: {summary['verdict'].upper()} "
          f"(exit {summary['exit_code']}) "
          f"budget={summary['budget']} window={summary['window_hours']}h orphans={summary.get('orphans_found', 0)}")
    for rec in summary["profiles"]:
        r = rec["result"]
        bits = []
        if r["reclaimed"]:
            bits.append("reclaimed=" + ",".join(
                f"{x['task_id']}({x['signature']}:{x['attempt']})"
                for x in r["reclaimed"]))
        if r["held"]:
            bits.append("held=" + ",".join(
                f"{x['task_id']}:{x['reason']}" for x in r["held"]))
        if r["judgment"]:
            bits.append("judgment(untouched)=" + ",".join(r["judgment"]))
        if r["new_escalation"]:
            bits.append(f"ESCALATED card={r['new_escalation']}")
        print(f"  {rec['profile']}: {r['status']} candidates={r['candidates']} "
              f"{' '.join(bits)}")
    if getattr(cfg, "json", False):
        print(json.dumps(summary, indent=2, sort_keys=True))
    return summary["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
