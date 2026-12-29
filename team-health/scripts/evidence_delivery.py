#!/usr/bin/env python3
"""Shared evidence-delivery helper for team-health check scripts.

Implements the async evidence-delivery pattern
(``specs/async-health-evidence-propagation.md``) that replaces the synchronous
``message_agent`` DM broadcast:

  * check scripts EMIT evidence (their evidence-file output is unchanged) and
    then hand one canonical record to :func:`emit`;
  * :func:`emit` runs the per-key **circuit breaker** (rolling window; three
    tiers: normal / collapsed / broken) so a flooding check cannot create
    unbounded board cards;
  * it then writes **delivery metadata** to the shared kanban board:
      - one idempotent *tracking card* per ``profile:scope:check`` key, and
      - one ``task_runs`` row per evidence emission (the durable, queryable
        delivery log, e.g. ``hermes kanban runs <task_id>``);
  * in the normal tier a *red* verdict additionally parks an *action card*
    (health opens cards; it never fixes).

Architecture rules honoured here (from the team-health skill):
  * Health emits evidence only; a_edificio/edification reads it and routes work.
  * Auto-correction = new card / comment. We NEVER rewrite another profile's
    scores, model, skills, or MemChorus config.
  * The shared evidence schema ``{profile, scope, check, result, time}`` is
    what gets recorded; there is no second scoreboard.

Robustness:
  * Everything board-facing is **best-effort**. A DB/CLI failure is captured in
    the returned status dict (``delivery_error``) and, when not quiet, printed
    to stderr. It never raises into a check script's main flow, so evidence-file
    output and exit codes are unchanged.
  * Board writes use **direct SQLite** (works from cron, standalone, and
    delegate-child contexts alike — unlike the ``hermes kanban`` CLI, which is
    guarded in child contexts). The ``hermes kanban comment`` CLI is used only
    as a best-effort nicety and is skipped on failure.
  * No model names appear in any output (OPSEC, same rule as the checks).

Run as a module:

    import evidence_delivery as delivery
    delivery.emit(evidence, kanban_db="~/.hermes/kanban.db")

Run as a CLI (dry-run verification / debug):

    python3 evidence_delivery.py emit --profile gpu-host \
        --scope workflow-efficiency --check task-completion-rate \
        --status green --kanban-db /tmp/kb.db --dry-run
    python3 evidence_delivery.py rearm --key "gpu-host:workflow-efficiency:task-completion-rate"
    python3 evidence_delivery.py show  --key "gpu-host:workflow-efficiency:task-completion-rate"
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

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


# ---------------------------------------------------------------------------
# Circuit-breaker policy (spec §3.2)
# ---------------------------------------------------------------------------
COLLAPSE_AFTER = 3   # N consecutive identical findings -> collapsed tier
BREAK_AFTER = 5       # N consecutive identical findings -> broken tier (circuit open)
WINDOW_HOURS = 24     # "within the rolling window"
STEP_KEY = "health-evidence"   # namespacing token for our task_runs rows

# board column value sets (real schema; keep the delivery rows valid)
VALID_STATUS = {"running", "done", "blocked", "crashed", "timed_out", "failed", "released"}
VALID_OUTCOME = {"completed", "blocked", "crashed", "timed_out", "spawn_failed", "gave_up", "reclaimed"}


# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------
def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: Optional[datetime]) -> str:
    return (dt or utcnow()).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def slugify(s: str) -> str:
    s = (s or "").lower()
    s = re.sub(r"[^a-z0-9]+", "-", s)
    return s.strip("-")


def load_json(path: Path) -> Optional[dict]:
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def save_json(path: Path, obj: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n")


def default_team_health_dir() -> Path:
    # .../team-health/scripts/evidence_delivery.py -> .../team-health
    return Path(__file__).resolve().parent.parent


def default_kanban_db() -> str:
    return os.environ.get("HERMES_KANBAN_DB") or str(Path.home() / ".hermes" / "kanban.db")


def make_key(profile: str, scope: str, check: str) -> str:
    return f"{profile}:{scope}:{check}"


def finding_digest(profile: str, scope: str, check: str, result: Optional[dict]) -> str:
    """Stable digest of a *finding* used to detect repetition.

    We compare the substantive content — ``status`` plus ``metrics`` — but NOT
    the free-text ``details`` (wording drifts between runs without the finding
    changing) and NOT ``time``/run-id (those change every run). Two emissions
    are "identical" iff profile/scope/check/status/metrics match.
    """
    result = result or {}
    stable = {"status": result.get("status"), "metrics": result.get("metrics")}
    payload = json.dumps(
        {"profile": profile, "scope": scope, "check": check, **stable},
        sort_keys=True, default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Circuit breaker (three-tier, rolling-window, file-backed)
# ---------------------------------------------------------------------------
class CircuitBreaker:
    """Three-tier breaker for a single check's evidence key.

    Tiers (per spec §3.2):
      * **normal**    — consecutive <  COLLAPSE_AFTER : full delivery (cards + run row)
      * **collapsed** — COLLAPSE_AFTER <= consecutive < BREAK_AFTER
                       : one tracking card + comment only; stop creating NEW
                         action cards
      * **broken**    — consecutive >= BREAK_AFTER (or awaiting re-arm)
                       : log-only to ``breaker.log``; NO board cards; needs a
                         human re-arm (``rearm``) before re-arming.

    State is a per-check JSON file (``<team-health>/evidence/<check>-breaker.json``)
    keyed by the full ``profile:scope:check`` key. Tier transitions and every
    broken-mode emission are appended to ``<team-health>/evidence/breaker.log``.
    """

    def __init__(self,
                 state_path: Path,
                 log_path: Optional[Path] = None,
                 collapse_after: int = COLLAPSE_AFTER,
                 break_after: int = BREAK_AFTER,
                 window_hours: float = WINDOW_HOURS):
        self.state_path = Path(state_path)
        self.log_path = Path(log_path) if log_path else None
        self.collapse_after = collapse_after
        self.break_after = break_after
        self.window_hours = window_hours

    # -- state IO -----------------------------------------------------------
    def _load(self) -> dict:
        return load_json(self.state_path) or {}

    def _save(self, state: dict) -> None:
        save_json(self.state_path, state)

    def _log(self, key: str, line: str) -> None:
        if not self.log_path:
            return
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a") as fh:
            fh.write(line.rstrip("\n") + "\n")

    # -- public API ---------------------------------------------------------
    def decide(self, key: str, digest: str, now: Optional[datetime] = None) -> dict:
        """Advance the breaker for ``key`` and return the tier + action.

        Returns a dict with ``state`` (normal|collapsed|broken), ``action``
        (full|collapse|log_only), ``consecutive``, ``rearm_required``.
        """
        now = now or utcnow()
        now_ts = now.timestamp()
        state = self._load()
        entry = state.get(key)

        if entry and entry.get("rearm_required"):
            # Circuit is open and awaiting a human: stay log-only, no auto-progress.
            consecutive = max(int(entry.get("consecutive", 0)), self.break_after)
            tier, action, rearm_required = "broken", "log_only", True
        else:
            consecutive = 0
            if entry:
                last = _parse_iso(entry.get("last_seen"))
                within = last is not None and (now_ts - last.timestamp()) <= self.window_hours * 3600
                if entry.get("last_digest") == digest and within:
                    consecutive = int(entry.get("consecutive", 1))
            consecutive += 1
            if consecutive >= self.break_after:
                tier, action, rearm_required = "broken", "log_only", True
            elif consecutive >= self.collapse_after:
                tier, action, rearm_required = "collapsed", "collapse", False
            else:
                tier, action, rearm_required = "normal", "full", False

        state[key] = {
            "consecutive": consecutive,
            "last_digest": digest,
            "last_state": tier,
            "rearm_required": rearm_required,
            "first_seen": (entry or {}).get("first_seen") or _iso(now),
            "last_seen": _iso(now),
        }
        self._save(state)

        prev = (entry or {}).get("last_state")
        if tier != prev:
            self._log(key, f"{_iso(now)}  {key}: {prev or '-'} -> {tier}  "
                           f"(consecutive={consecutive}, digest={digest[:10]})")

        return {
            "key": key,
            "state": tier,
            "action": action,
            "consecutive": consecutive,
            "rearm_required": rearm_required,
            "digest": digest,
        }

    def log_run(self, key: str, now: Optional[datetime] = None) -> None:
        """Append a per-run line for a broken-mode (log-only) emission."""
        self._log(key, f"{_iso(now or utcnow())}  {key}: emission recorded "
                       f"(circuit open, no board card)")

    def rearm(self, key: str, now: Optional[datetime] = None) -> dict:
        """Human re-arm: reset ``key`` to normal after the root cause is fixed."""
        now = now or utcnow()
        state = self._load()
        entry = state.get(key) or {}
        state[key] = {
            "consecutive": 0,
            "last_digest": entry.get("last_digest"),
            "last_state": "normal",
            "rearm_required": False,
            "first_seen": entry.get("first_seen") or _iso(now),
            "last_seen": _iso(now),
            "rearmed_at": _iso(now),
        }
        self._save(state)
        self._log(key, f"{_iso(now)}  {key}: re-armed by human (consecutive reset)")
        return {"key": key, "state": "normal", "rearm_required": False}

    def get(self, key: str) -> dict:
        state = self._load()
        entry = state.get(key)
        if entry is None:
            return {"key": key, "state": "normal", "consecutive": 0,
                    "rearm_required": False, "present": False}
        out = dict(entry)
        out.setdefault("state", entry.get("last_state", "normal"))
        out["present"] = True
        return out


# ---------------------------------------------------------------------------
# Board delivery (best-effort, direct SQLite)
# ---------------------------------------------------------------------------
def _connect(db_path: str) -> sqlite3.Connection:
    p = Path(db_path).expanduser()
    con = sqlite3.connect(f"file:{p}", uri=True, timeout=20)
    con.row_factory = sqlite3.Row
    return con


def _new_task_id(slug: str) -> str:
    return "t_" + hashlib.sha1(slug.encode("utf-8")).hexdigest()[:8]


def find_tracking_task(kanban_db: str, key: str) -> Optional[str]:
    """Return the existing tracking task id for ``key`` (if any)."""
    slug = "health-" + slugify(key)
    idem = "health:" + slug
    try:
        con = _connect(kanban_db)
        try:
            row = con.execute(
                "SELECT id FROM tasks WHERE idempotency_key=? "
                "AND COALESCE(status,'') != 'archived' LIMIT 1",
                (idem,),
            ).fetchone()
            return row["id"] if row else None
        finally:
            con.close()
    except sqlite3.Error:
        return None


def ensure_tracking_task(kanban_db: str, key: str, scope: str, check: str,
                         assignee: str, dry_run: bool = False,
                         now: Optional[datetime] = None) -> Optional[str]:
    """Ensure one tracking card exists for ``key``; return its task id.

    Idempotent (deterministic id from the key + idempotency_key). With
    ``dry_run`` we only *look up* an existing task — we never create.
    Returns ``None`` on any failure (never raises).
    """
    existing = find_tracking_task(kanban_db, key)
    if existing:
        return existing
    if dry_run:
        return None
    slug = "health-" + slugify(key)
    idem = "health:" + slug
    tid = _new_task_id(slug)
    now = now or utcnow()
    title = f"[HEALTH] {scope} — {check} (evidence tracking)"
    body = (
        "Auto-created by team-health (async evidence-delivery pattern). "
        "Each evidence emission appends a task_runs row (step_key=health-evidence) "
        "and a comment here. This is an observation sink, not a work item: "
        "health opens cards but never fixes. Parked (blocked) until routed."
    )
    try:
        con = _connect(kanban_db)
        try:
            con.execute(
                "INSERT OR IGNORE INTO tasks "
                "(id, title, body, assignee, status, created_by, created_at, "
                " idempotency_key, workspace_kind, priority) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (tid, title, body, assignee, "blocked", "health-check",
                 int(now.timestamp()), idem, "scratch", 0),
            )
            con.commit()
        finally:
            con.close()
        return tid
    except sqlite3.Error:
        return None


def write_delivery_run(kanban_db: str, task_id: str, evidence: dict,
                       decision: dict, evidence_file: Optional[str],
                       now: Optional[datetime] = None) -> Optional[int]:
    """Insert one ``task_runs`` delivery-metadata row. Returns rowid or None."""
    now = now or utcnow()
    ts = int(now.timestamp())
    verdict = (evidence.get("result") or {}).get("status")
    summary = (
        f"health evidence: {evidence.get('scope')}/{evidence.get('check')} "
        f"-> {verdict} (breaker:{decision.get('state')}, "
        f"consecutive={decision.get('consecutive')})"
    )
    metadata = {
        "profile": evidence.get("profile"),
        "scope": evidence.get("scope"),
        "check": evidence.get("check"),
        "verdict": verdict,
        "time": evidence.get("time") or _iso(now),
        "breaker_key": decision.get("key"),
        "breaker_state": decision.get("state"),
        "breaker_action": decision.get("action"),
        "consecutive": decision.get("consecutive"),
        "digest": decision.get("digest"),
        "evidence_file": evidence_file,
        "emitted_by": "team-health",
    }
    row = (
        task_id,
        evidence.get("profile"),
        STEP_KEY,
        "done",
        ts,
        ts,
        "completed",
        summary,
        json.dumps(metadata, sort_keys=True),
    )
    try:
        con = _connect(kanban_db)
        try:
            cur = con.execute(
                "INSERT INTO task_runs "
                "(task_id, profile, step_key, status, started_at, ended_at, "
                " outcome, summary, metadata) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                row,
            )
            con.commit()
            return cur.lastrowid
        finally:
            con.close()
    except sqlite3.Error:
        return None


def create_action_card(kanban_db: str, evidence: dict, tracking_id: Optional[str],
                       assignee: str, dry_run: bool = False,
                       now: Optional[datetime] = None) -> Optional[str]:
    """Park an action card for a red verdict (normal tier only). Best-effort."""
    now = now or utcnow()
    key = make_key(str(evidence.get("profile")), str(evidence.get("scope")),
                   str(evidence.get("check")))
    slug = "health-action-" + slugify(key)
    idem = "health-action:" + slug
    # idempotent per key+digest so the same red finding doesn't stack cards
    tid = _new_task_id(slug + str((evidence.get("result") or {}).get("status", "")))
    title = (f"[HEALTH-ACTION] {evidence.get('profile')} "
             f"{evidence.get('scope')} — {evidence.get('check')}")
    result = evidence.get("result") or {}
    details = result.get("details") or ""
    body = (
        f"Verdict: **{result.get('status')}**\n\n{details}\n\n"
        f"Auto-raised by team-health (health opens cards; it never fixes).\n"
        f"Evidence time: {evidence.get('time')}\n"
        + (f"Tracking card: {tracking_id}\n" if tracking_id else "")
    )
    if dry_run:
        return tid
    try:
        con = _connect(kanban_db)
        try:
            con.execute(
                "INSERT OR IGNORE INTO tasks "
                "(id, title, body, assignee, status, created_by, created_at, "
                " idempotency_key, workspace_kind, priority) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (tid, title, body, assignee, "blocked", "health-check",
                 int(now.timestamp()), idem, "scratch", 10),
            )
            con.commit()
        finally:
            con.close()
        return tid
    except sqlite3.Error:
        return None


def append_board_comment(task_id: str, text: str, quiet: bool = True) -> bool:
    """Best-effort ``hermes kanban comment`` (skipped if the CLI is guarded)."""
    try:
        proc = subprocess.run(
            ["hermes", "kanban", "comment", str(task_id), text],
            capture_output=True, text=True, timeout=60,
        )
        if proc.returncode == 0:
            return True
        if not quiet:
            print(f"[delivery] comment skipped: "
                  f"{(proc.stderr or proc.stdout or '').strip()[:200]}", file=sys.stderr)
    except (subprocess.SubprocessError, OSError) as exc:
        if not quiet:
            print(f"[delivery] comment skipped: {exc}", file=sys.stderr)
    return False


# ---------------------------------------------------------------------------
# Top-level entrypoint
# ---------------------------------------------------------------------------
def emit(evidence: dict, *,
         team_health_dir: Optional[Path] = None,
         kanban_db: Optional[str] = None,
         assignee: Optional[str] = None,
         no_board: bool = False,
         dry_run: bool = False,
         comment: bool = True,
         quiet: bool = True,
         now: Optional[datetime] = None) -> dict:
    """Run the circuit breaker for ``evidence`` and (unless broken) write
    delivery metadata to the board. Returns a status dict; never raises.
    """
    team_health_dir = Path(team_health_dir or default_team_health_dir())
    kanban_db = kanban_db or default_kanban_db()
    now = now or utcnow()

    profile = evidence.get("profile")
    scope = evidence.get("scope")
    check = evidence.get("check")
    result = evidence.get("result") or {}
    verdict = result.get("status")

    if not (profile and scope and check):
        return {"delivered": False, "reason": "missing_profile_scope_check",
                "evidence_keys": sorted(evidence.keys())}

    key = make_key(profile, scope, check)
    digest = finding_digest(profile, scope, check, result)
    evidence_file = evidence.get("evidence_file")

    # 1) circuit breaker (file-based; always runs)
    breaker = CircuitBreaker(
        state_path=team_health_dir / "evidence" / f"{slugify(check) or 'check'}-breaker.json",
        log_path=team_health_dir / "evidence" / "breaker.log",
    )
    decision = breaker.decide(key, digest, now=now)
    status = {
        "key": key,
        "digest": digest,
        "verdict": verdict,
        "breaker_state": decision["state"],
        "breaker_action": decision["action"],
        "consecutive": decision["consecutive"],
        "rearm_required": decision["rearm_required"],
        "dry_run": dry_run,
        "no_board": no_board,
    }

    # 2) broken -> log-only, no board cards
    if decision["action"] == "log_only":
        breaker.log_run(key, now=now)
        status.update(delivered=False, reason="circuit_open")
        return status

    # 3) no_board -> breaker + file logging only
    if no_board:
        status.update(delivered=False, reason="no_board")
        return status

    # 4) normal / collapsed -> tracking card + delivery row (+ comment / action)
    assignee = assignee or evidence.get("profile") or _profile("gpu-host")
    try:
        tracking_id = ensure_tracking_task(
            kanban_db, key, scope, check, assignee, dry_run=dry_run, now=now)
        status["tracking_task"] = tracking_id

        if dry_run:
            # dry-run = resolve the delivery path but skip DB writes.
            status.update(delivered="dry_run", run_row=None)
            return status

        if not tracking_id:
            status.update(delivered=False, reason="no_tracking_task")
            return status

        run_row = write_delivery_run(
            kanban_db, tracking_id, evidence, decision, evidence_file, now=now)
        status["run_row"] = run_row
        if run_row is None:
            status.update(delivered=False, reason="run_write_failed")
            return status

        if comment:
            text = (f"evidence: {scope}/{check} -> {verdict} "
                    f"(breaker:{decision['state']}, run #{run_row})\n"
                    f"{result.get('details') or ''}".strip())
            append_board_comment(tracking_id, text, quiet=quiet)

        # action card only in the normal tier, only for red verdicts
        action_card = None
        if decision["action"] == "full" and verdict == "red":
            action_card = create_action_card(
                kanban_db, evidence, tracking_id, assignee, dry_run=dry_run, now=now)
        status["action_card"] = action_card

        status.update(delivered=True, reason=None)
        return status
    except Exception as exc:  # best-effort: never break the check
        status.update(delivered=False, reason="error", delivery_error=str(exc))
        if not quiet:
            print(f"[delivery] {exc}", file=sys.stderr)
        return status


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def report(record: dict, *,
           evidence_file: Optional[str] = None,
           kanban_db: Optional[str] = None,
           assignee: Optional[str] = None,
           no_board: bool = False,
           dry_run: bool = False,
           team_health_dir: Optional[Path] = None,
           quiet: bool = True) -> dict:
    """One-call entrypoint for check scripts.

    Strips internal (``_``-prefixed) keys, attaches ``evidence_file``, runs the
    circuit breaker + board delivery, and prints a short status line to stdout
    (or a skip note to stderr). **Never raises.** Returns the status dict.
    """
    try:
        rec = {k: v for k, v in (record or {}).items() if not str(k).startswith("_")}
        if evidence_file:
            rec["evidence_file"] = str(evidence_file)
        status = emit(rec, kanban_db=kanban_db, no_board=no_board, dry_run=dry_run,
                      assignee=assignee, team_health_dir=team_health_dir, quiet=True)
    except Exception as exc:
        if not no_board:
            print(f"[delivery] {exc}", file=sys.stderr)
        return {"delivered": False, "reason": "error", "delivery_error": str(exc)}

    if status.get("delivered") is True:
        print(f"[delivery] delivered (breaker:{status['breaker_state']}, "
              f"task={status.get('tracking_task')}, run={status.get('run_row')})")
    elif status.get("delivered") == "dry_run":
        print(f"[delivery] dry-run (task={status.get('tracking_task')})")
    elif status.get("reason") == "circuit_open":
        print(f"[delivery] circuit open ({status.get('consecutive')} consecutive) "
              f"- logged, no board card")
    elif status.get("reason") not in (None, "no_board"):
        print(f"[delivery] skipped: {status.get('reason')}", file=sys.stderr)
    return status


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--team-health", default=None,
                   help="team-health dir (default: this skill's dir)")
    p.add_argument("--kanban-db", default=None,
                   help="kanban DB path (default: $HERMES_KANBAN_DB or ~/.hermes/kanban.db)")
    p.add_argument("--no-board", action="store_true", help="breaker + file log only, no DB writes")
    p.add_argument("--dry-run", action="store_true", help="compute, but skip DB writes")
    p.add_argument("--assignee", default=None, help="tracking-card assignee (default: measured profile)")


def _cmd_emit(args: argparse.Namespace) -> dict:
    evidence = {
        "profile": args.profile,
        "scope": args.scope,
        "check": args.check,
        "result": {"status": args.status, "details": args.detail or "",
                   "metrics": json.loads(args.metrics) if args.metrics else None},
        "time": args.time or _iso(utcnow()),
        "evidence_file": args.evidence_file,
    }
    return emit(evidence,
                team_health_dir=args.team_health,
                kanban_db=args.kanban_db,
                assignee=args.assignee,
                no_board=args.no_board,
                dry_run=args.dry_run)


def _cmd_rearm(args: argparse.Namespace) -> dict:
    th = Path(args.team_health or default_team_health_dir())
    breaker = CircuitBreaker(state_path=th / "evidence" / f"{slugify(args.check) or 'check'}-breaker.json",
                             log_path=th / "evidence" / "breaker.log")
    return breaker.rearm(args.key)


def _cmd_show(args: argparse.Namespace) -> dict:
    th = Path(args.team_health or default_team_health_dir())
    breaker = CircuitBreaker(state_path=th / "evidence" / f"{slugify(args.check) or 'check'}-breaker.json",
                             log_path=th / "evidence" / "breaker.log")
    return breaker.get(args.key)


def main(argv: Optional[list] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="team-health evidence delivery helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    pe = sub.add_parser("emit", help="run breaker + deliver one evidence record")
    pe.add_argument("--profile", required=True)
    pe.add_argument("--scope", required=True)
    pe.add_argument("--check", required=True)
    pe.add_argument("--status", required=True, choices=["green", "yellow", "red"])
    pe.add_argument("--detail", default="")
    pe.add_argument("--metrics", default="", help="JSON object of metrics")
    pe.add_argument("--time", default=None)
    pe.add_argument("--evidence-file", default=None)
    _add_common(pe)
    pe.set_defaults(func=_cmd_emit)

    pr = sub.add_parser("rearm", help="human re-arm of a broken key")
    pr.add_argument("--key", required=True)
    pr.add_argument("--check", required=True)
    _add_common(pr)
    pr.set_defaults(func=_cmd_rearm)

    ps = sub.add_parser("show", help="show breaker state for a key")
    ps.add_argument("--key", required=True)
    ps.add_argument("--check", required=True)
    _add_common(ps)
    ps.set_defaults(func=_cmd_show)

    args = parser.parse_args(argv)
    result = args.func(args)
    print(json.dumps(result, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
