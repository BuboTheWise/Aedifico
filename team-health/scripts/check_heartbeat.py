#!/usr/bin/env python3
"""Check per-profile liveness for team health reports.

Spec v2 (task t_3e13ef5e): a profile is only as alive as its LLM endpoint AND
its last SUCCESSFUL kanban run. Kanban `started_at` alone is blind to a profile
whose workers get spawned but die on every attempt — started_at stays fresh by
construction while the profile is dead (e.g. Cthugha: Ollama at
http://cthugha:11434 unreachable, card sat in `running`, worker died silently).

Liveness signals per dev-pool profile:

  1. **Endpoint probe**: read the profile's configured LLM `base_url` from
     ~/.hermes/profiles/<name>/config.yaml (model.base_url) and GET
     <base_url>/models with a 3s timeout, recorded per profile. Probes run in
     parallel with a hard total budget of 10s so a dead tailnet node never
     blocks the whole check.
  2. **Completed-run signal**: the liveness window keys off the last run whose
     outcome counts as success (`completed` / `review_requested`), using the
     completion timestamp column (`completed_at` if present in this schema
     version, else `ended_at`). A profile with runs that started but never
     completed is suspect.
  3. **Corroborating evidence** (kept from v1): request_dump_*.json mtime
     recency + team-health evidence files, surfaced in metrics only — the
     endpoint probe and completed-run signal drive the verdict.

Verdicts (§3):
  GREEN  — endpoint reachable AND last successful completion within window
           (or --no-probe with a fresh completion).
  YELLOW — endpoint reachable but no successful completion inside window
           (alive, idle / suspect dispatch pattern), or endpoint unprobed and
           the completion signal is stale.
  AMBER  — endpoint UNreachable but a recent successful completion exists
           (recovered-from-recent-death; needs re-probe before trusting).
  RED    — endpoint unreachable AND no successful run completed within window
           (suspected down), or profile config / base_url missing/unreadable.

Gate output (§4): every run writes a machine-readable down-list to
team-health/state/down-profiles.json (override with --down-out) so future
dispatch-side gating can consume it. This script never touches hermes core
dispatch.

Exit codes: 0 = all green; 1 = any yellow or amber; 2 = any red;
3 = could not run the check at all (DB/filesystem unreadable).

Read-only: kanban DB opened via `mode=ro`; no writes anywhere except the
evidence file (--out), down-list JSON, and board delivery (best effort).
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

WINDOW_DEFAULT_HOURS = 168  # 7 days (default per spec §2.2 D2)
PROBE_TIMEOUT_S = 3.0       # per-endpoint timeout (§1: 3s)
PROBE_TOTAL_BUDGET_S = 10.0  # hard wall-clock cap across all probes (§5d)
# Outcomes that count as a successful completion for the liveness signal.
SUCCESSFUL_OUTCOMES = ("completed", "review_requested")

SCOPE = "team-health"
CHECK = "profile-heartbeat"


def _now() -> int:
    return int(time.time())


def connect(db_path: Path) -> sqlite3.Connection:
    """Open the shared kanban DB read-only."""
    if not db_path.exists():
        raise FileNotFoundError(f"kanban DB not found: {db_path}")
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


# ---------------------------------------------------------------------------
# Completed-run signal (spec §2)
# ---------------------------------------------------------------------------

def _completion_column(con: sqlite3.Connection) -> str | None:
    """Completion timestamp column actually present in task_runs.

    The spec names `task_runs.completed_at`; some schema versions carry the
    end timestamp as `ended_at`. Prefer completed_at, fall back to ended_at so
    both layouts work; return None if neither exists (caller degrades).
    """
    cols = {row["name"] for row in con.execute("PRAGMA table_info(task_runs)")}
    for candidate in ("completed_at", "ended_at"):
        if candidate in cols:
            return candidate
    return None


def last_completed_run(con: sqlite3.Connection, profile: str) -> int | None:
    """Timestamp (unix seconds) of the last SUCCESSFUL run for a profile.

    Keys off outcome ∈ SUCCESSFUL_OUTCOMES — runs that started but never
    completed do not count (that is the whole point: fresh `started_at` with
    no completion is a suspect pattern, not evidence of life). Returns None
    when there are none.
    """
    col = _completion_column(con)
    if col is None:
        return None
    placeholders = ",".join("?" * len(SUCCESSFUL_OUTCOMES))
    sql = (
        f"SELECT MAX({col}) AS ts FROM task_runs "
        f"WHERE profile = ? AND outcome IN ({placeholders})"
    )
    row = con.execute(sql, (profile, *SUCCESSFUL_OUTCOMES)).fetchone()
    return row["ts"] if row and row["ts"] is not None else None


def last_started_run(con: sqlite3.Connection, profile: str) -> int | None:
    """Newest `started_at` for a profile — diagnostic only, never the verdict."""
    try:
        row = con.execute(
            "SELECT MAX(started_at) AS ts FROM task_runs WHERE profile = ?",
            (profile,),
        ).fetchone()
    except sqlite3.Error:
        return None
    return row["ts"] if row else None


# ---------------------------------------------------------------------------
# Endpoint probe (spec §1, §5d)
# ---------------------------------------------------------------------------

def profile_config_path(base: Path, profile: str) -> Path:
    """Config file for a profile; `default` lives at the HERMES_HOME root."""
    if profile == "default":
        return base / "config.yaml"
    return base / "profiles" / profile / "config.yaml"


def read_llm_base_url(cfg_path: Path) -> tuple[str | None, str | None]:
    """Extract the configured LLM `base_url` from a profile config.

    Returns (base_url, error). Exactly one of the two is non-None:
      - missing file        -> error "profile config not found: <path>"
      - unparseable YAML    -> error mentioning parse failure
      - no model.base_url   -> error "no model.base_url configured"
      - success             -> (url, None); url normalized without trailing '/'
    """
    if not cfg_path.exists():
        return None, f"profile config not found: {cfg_path}"
    try:
        import yaml  # noqa: WPS433 — optional dependency, guarded
    except ImportError as exc:
        return None, f"yaml unavailable for config parse ({exc})"
    try:
        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001 — surface any parse error verbatim
        return None, f"profile config unparseable ({cfg_path}): {exc}"
    if not isinstance(cfg, dict):
        return None, f"profile config is not a mapping: {cfg_path}"
    model = cfg.get("model") or {}
    base_url = model.get("base_url") if isinstance(model, dict) else None
    if not base_url or not isinstance(base_url, str):
        return None, f"no model.base_url configured in {cfg_path}"
    return base_url.rstrip("/"), None


def probe_endpoint(base_url: str, timeout: float = PROBE_TIMEOUT_S) -> dict:
    """GET <base_url>/models; any HTTP response means the endpoint is up.

    A connection failure / timeout means unreachable — that is the Cthugha
    case (dead tailnet node answering nothing). 4xx/5xx still count as
    reachable (something answered) but the status code is recorded.
    """
    url = base_url.rstrip("/") + "/models"
    started = time.monotonic()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310
            code = getattr(resp, "status", 200)
            return {
                "reachable": True,
                "status_code": code,
                "probe_ms": int((time.monotonic() - started) * 1000),
                "error": None,
            }
    except urllib.error.HTTPError as exc:
        # HTTP error response = endpoint alive but answering badly.
        return {
            "reachable": True,
            "status_code": exc.code,
            "probe_ms": int((time.monotonic() - started) * 1000),
            "error": f"HTTP {exc.code}",
        }
    except (urllib.error.URLError, socket.timeout, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return {
            "reachable": False,
            "status_code": None,
            "probe_ms": int((time.monotonic() - started) * 1000),
            "error": f"{type(reason).__name__}: {reason}",
        }


def probe_all(base_urls: dict[str, str | None], budget_s: float = PROBE_TOTAL_BUDGET_S) -> dict[str, dict]:
    """Probe every profile's endpoint in parallel under a wall-clock budget.

    Profiles with no base_url (config missing/unreadable) are NOT probed —
    their error is carried through as `reachable=False` with the config
    reason so check_profile can emit a clear RED (§5d). Returns a mapping of
    profile -> probe result dict; every input key is present in the result
    even if its probe never finished inside the budget (filled with a
    timeout placeholder), so callers always get one entry per profile.

    §5d implementation note: each probe runs on its own *daemon* thread and
    the caller only waits `budget_s` wall clock at most — a ThreadPoolExecutor
    would still join its workers on exit, letting a handful of hung endpoints
    serialize the check past the budget (the exact failure mode this guards).
    Daemon threads also guarantee a runaway probe can never block interpreter
    exit. Late results may still land in the returned dict after the deadline;
    that is harmless because every key already holds a valid placeholder.
    """
    out: dict[str, dict] = {}
    lock = threading.Lock()

    def _run(profile: str, url: str) -> None:
        try:
            res = probe_endpoint(url)
        except Exception as exc:  # noqa: BLE001 — a probe must never kill the check
            res = {"reachable": False, "status_code": None, "probe_ms": 0,
                   "error": f"{type(exc).__name__}: {exc}"}
        with lock:
            out[profile] = res

    threads: list[threading.Thread] = []
    for p, url in base_urls.items():
        if not url:
            out[p] = {"reachable": False, "status_code": None, "probe_ms": 0,
                      "error": "no endpoint to probe (see profile config error)"}
            continue
        th = threading.Thread(target=_run, args=(p, url), daemon=True, name=f"hb-probe-{p}")
        threads.append(th)
        th.start()

    deadline = time.monotonic() + max(budget_s, 0.5)
    while threads and time.monotonic() < deadline:
        alive = [t for t in threads if t.is_alive()]
        if not alive:
            break
        time.sleep(min(0.25, deadline - time.monotonic()))

    # Anything unfinished when the budget expired gets a timeout placeholder.
    for p, url in base_urls.items():
        if url and p not in out:
            out[p] = {"reachable": False, "status_code": None, "probe_ms": 0,
                      "error": f"probe exceeded {budget_s:.0f}s total budget"}
    return out


# ---------------------------------------------------------------------------
# Corroborating evidence (kept from v1 — metrics only)
# ---------------------------------------------------------------------------

def collect_turns(profile: str, n: int, base: Path) -> tuple[list[dict], int]:
    """Find request_dump_*.json under <profile>/sessions/, newest first."""
    home = base if profile == "default" else base / "profiles" / profile
    sessions_dir = home / "sessions"
    turns: list[dict] = []
    total = 0
    if not sessions_dir.is_dir():
        return [], 0
    pattern = "request_dump_*.json"
    candidates = sorted(sessions_dir.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    total = len(candidates)
    for path in candidates[:n]:
        st = path.stat()
        turns.append({
            "file": str(path),
            "mtime": int(st.st_mtime),
            "mtime_iso": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
        })
    return turns, total


def collect_evidence_files(team_health_dir: Path, profile: str, n: int = 5) -> list[dict]:
    """Newest evidence files for a profile under <team-health>/evidence/."""
    evidence_dir = team_health_dir / "evidence"
    if not evidence_dir.is_dir():
        return []
    out: list[dict] = []
    for path in sorted(evidence_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:n]:
        st = path.stat()
        out.append({
            "file": str(path),
            "mtime": int(st.st_mtime),
            "mtime_iso": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
        })
    return out


# ---------------------------------------------------------------------------
# Verdict logic (spec §3)
# ---------------------------------------------------------------------------

def classify_heartbeat(
    endpoint_reachable: bool | None,
    last_completed_ts: int | None,
    turns: list[dict],
    evidence_files: list[dict],
    window_hours: int,
    now: int,
    window_edge: int,
) -> tuple[str, str]:
    """Return (status, reason). Statuses: green / yellow / amber / red.

    endpoint_reachable: True/False from the probe; None when the probe was
    skipped (--no-probe) or the profile has no probed endpoint — then only the
    completed-run signal speaks.

    Amber semantics: endpoint DOWN but a completion inside the window means
    the profile died recently and recovered (or the worker crashed between
    start and report); gate it as suspect rather than silently green.
    """
    fresh_completion = last_completed_ts is not None and last_completed_ts >= window_edge
    if endpoint_reachable is True:
        if fresh_completion:
            return "green", f"endpoint reachable; last successful run {now - (last_completed_ts or 0)}s ago inside window"
        return "yellow", "endpoint reachable but no successful completion within window — alive, idle/suspect dispatch pattern"

    if endpoint_reachable is False:
        if fresh_completion:
            return "amber", f"endpoint unreachable but last successful completion inside window — recovered from recent death; re-probe before trusting"
        return "red", "endpoint unreachable AND no successful run completed within window — suspected down"

    # No probe (--no-probe or unconfigured): judge by completion signal alone.
    if fresh_completion:
        return "green", f"endpoint unprobed; last successful run inside window (completion-signal only)"
    return "yellow", "endpoint unprobed and no successful completion within window — stale, not definitively gone"


def build_evidence(
    profile: str,
    status: str,
    reason: str,
    *,
    last_run_ts: int | None = None,
    endpoint: dict | None = None,
    turns: list[dict] | None = None,
    evidence_files: list[dict] | None = None,
    window_hours: int = WINDOW_DEFAULT_HOURS,
    now: int | None = None,
) -> dict:
    """Emit a single profile's result in the team-health evidence schema."""
    turns = turns or []
    evidence_files = evidence_files or []
    now = now if now is not None else _now()
    window_edge = now - window_hours * 3600
    last_run_iso = (
        datetime.fromtimestamp(last_run_ts, tz=timezone.utc).isoformat()
        if last_run_ts is not None else None
    )
    metrics = {
        "window_hours": window_hours,
        "last_completed_run": last_run_iso,
        "endpoint_probe": endpoint or {},
        "captured_turns_recent": [t for t in turns if t["mtime"] >= window_edge][:5],
        "evidence_files_recent": [f for f in evidence_files if f["mtime"] >= window_edge][:5],
    }
    return {
        "profile": profile,
        "scope": SCOPE,
        "check": CHECK,
        "result": {"status": status, "details": reason, "metrics": metrics},
        "time": datetime.fromtimestamp(now, tz=timezone.utc).isoformat(),
    }


# ---------------------------------------------------------------------------
# Per-profile check (endpoint probe injected; testable)
# ---------------------------------------------------------------------------

def check_profile(
    profile: str,
    db_path: Path,
    base: Path,
    team_health_dir: Path,
    window_hours: int = WINDOW_DEFAULT_HOURS,
    runs_limit: int = 50,
    turns_n: int = 20,
    evidence_n: int = 5,
    endpoint: dict | None = None,
    probe_if_missing: bool = True,
) -> dict:
    """Collect signals for one profile and return the evidence record.

    `endpoint` is the pre-computed probe result (from probe_all). When None:
    a missing/unreadable profile config still yields a definitive RED (§5d),
    but an actual network probe only runs when `probe_if_missing` is True —
    main() sets it False under --no-probe so single-profile callers/tests
    stay honest without ever probing.
    """
    now = _now()
    window_edge = now - window_hours * 3600

    try:
        con = connect(db_path)
    except FileNotFoundError as exc:
        return {"profile": profile, "error": str(exc), "result": {
            "status": "red", "details": f"kanban DB unreadable: {exc}", "metrics": {}}}

    last_completed_ts = None
    try:
        last_completed_ts = last_completed_run(con, profile)
    except sqlite3.Error as exc:
        print(f"[warn] task_runs query failed for {profile}: {exc}", file=sys.stderr)
    finally:
        con.close()

    if endpoint is None:
        cfg_path = profile_config_path(base, profile)
        base_url, cfg_error = read_llm_base_url(cfg_path)
        if cfg_error is not None:
            # Definitive RED reason (§5d) — no point probing anything.
            endpoint = {"reachable": False, "status_code": None, "probe_ms": 0,
                        "error": cfg_error, "config_error": True}
        elif probe_if_missing and base_url is not None:
            endpoint = probe_endpoint(base_url)
        # else: stay unprobed (endpoint=None) — classify falls back to the
        # completed-run signal alone.

    turns, turns_total = collect_turns(profile, turns_n, base)
    evidence_files = collect_evidence_files(team_health_dir, profile, evidence_n)

    status, reason = classify_heartbeat(
        endpoint_reachable=endpoint.get("reachable") if endpoint else None,
        last_completed_ts=last_completed_ts,
        turns=turns,
        evidence_files=evidence_files,
        window_hours=window_hours,
        now=now,
        window_edge=window_edge,
    )
    # A missing/unreadable profile config (no endpoint to probe) is RED with a
    # clear reason (§5d), regardless of completion freshness.
    if endpoint and endpoint.get("config_error"):
        status = "red"
        reason = endpoint["error"]

    return {
        "profile": profile,
        "evidence": build_evidence(
            profile=profile,
            status=status,
            reason=reason,
            last_run_ts=last_completed_ts,
            endpoint=endpoint,
            turns=turns,
            evidence_files=evidence_files,
            window_hours=window_hours,
            now=now,
        ),
        "counts": {"turns_total": turns_total, "turns_recent": len(turns),
                   "evidence_recent": len(evidence_files)},
        "signals": {
            "endpoint_reachable": (endpoint or {}).get("reachable"),
            "last_completed_run": last_completed_ts,
        },
    }


# ---------------------------------------------------------------------------
# Down-list gate output (§4)
# ---------------------------------------------------------------------------

def write_down_list(results: list[dict], out_path: Path, window_hours: int,
                    urls_by_profile: dict[str, str | None] | None = None) -> Path | None:
    """Write the machine-readable down-list; returns the path or None on I/O error.

    Contains every RED profile (suspected down — gate dispatch away from these)
    and every AMBER profile (endpoint down but recently completed — suspect,
    re-probe before trusting). Never raises: a failed write is reported to
    stderr, it must not change exit semantics.
    """
    now = _now()
    payload = {
        "scope": SCOPE,
        "check": CHECK,
        "generated_at": datetime.fromtimestamp(now, tz=timezone.utc).isoformat(),
        "window_hours": window_hours,
        "down": [],
        "suspect": [],  # amber: endpoint down + recent completion
    }
    for rec in results:
        ev = rec.get("evidence") or {}
        status = ((ev.get("result") or {}).get("status"))
        if status not in ("red", "amber"):
            continue
        metrics = (ev.get("result") or {}).get("metrics") or {}
        endpoint = metrics.get("endpoint_probe") or {}
        entry = {
            "profile": rec["profile"],
            "status": status,
            "reason": (ev.get("result") or {}).get("details"),
            "endpoint_url": (urls_by_profile or {}).get(rec["profile"]),
            "last_completed_run": metrics.get("last_completed_run"),
        }
        if status == "red":
            payload["down"].append(entry)
        else:
            payload["suspect"].append(entry)
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return out_path
    except OSError as exc:
        print(f"[warn] could not write down-list {out_path}: {exc}", file=sys.stderr)
        return None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def discover_profiles(hermes_home: Path) -> list[str]:
    """Profiles to check: 'default' plus every directory that looks like a
    real Hermes profile.

    A real profile carries state (``config.yaml`` and/or ``sessions/``).
    Stray directories that match neither — e.g. a source checkout dumped in
    by mistake, or hidden dot-dirs like '.deleted' — are not profiles and
    must be skipped, so the down-list gate never carries phantom entries.
    Order is deterministic so reports are stable across runs.
    """
    out = ["default"]
    d = hermes_home / "profiles"
    if d.is_dir():
        for sub in sorted(d.iterdir()):
            if not sub.is_dir() or sub.name.startswith(".") or sub.name == "default":
                continue
            if (sub / "config.yaml").exists() or (sub / "sessions").is_dir():
                out.append(sub.name)
    return out


def dedupe(seq: list[str]) -> list[str]:
    """Order-preserving dedup (explicit --profiles lists may repeat names)."""
    return list(dict.fromkeys(seq))


def main() -> int:
    p = argparse.ArgumentParser(description="Team profile liveness heartbeat")
    p.add_argument("--profiles", nargs="*", default=None,
                   help="Profiles to check (default: discover from HERMES_HOME/profiles + 'default')")
    p.add_argument("--window", type=int, default=WINDOW_DEFAULT_HOURS)
    p.add_argument("--db", default=str(Path.home() / ".hermes" / "kanban.db"))
    p.add_argument("--base", default=str(Path.home() / ".hermes"))
    p.add_argument("--team-health-dir", default=None, help="Path to team-health/ dir (default: repo-relative)")
    p.add_argument("--runs-limit", type=int, default=50)
    p.add_argument("--turns-n", type=int, default=20)
    p.add_argument("--evidence-n", type=int, default=5)
    p.add_argument("--out", default=None, help="Write full JSON report to this path")
    p.add_argument("--down-out", default=None,
                   help=f"Down-list gate output (§4); default <team-health>/state/down-profiles.json")
    p.add_argument("--no-probe", action="store_true",
                   help="Skip endpoint probes; classify on completed-run signal only")
    p.add_argument("--no-board", action="store_true", help="Skip evidence board delivery")
    p.add_argument("--dry-run", action="store_true", help="Dry-run board delivery")
    p.add_argument("--pretty", action="store_true", help="Pretty-print JSON to stdout")
    args = p.parse_args()

    base = Path(args.base).expanduser().resolve()
    db_path = Path(args.db).expanduser().resolve()
    if args.team_health_dir:
        team_health_dir = Path(args.team_health_dir).expanduser().resolve()
    else:
        # Repo-relative default: script lives in <repo>/team-health/scripts/.
        team_health_dir = Path(__file__).resolve().parents[1]

    profiles = args.profiles
    if profiles is None:
        profiles = discover_profiles(base)
    profiles = dedupe(profiles)

    # 1) Resolve each profile's configured endpoint once (config read is cheap).
    base_urls: dict[str, str | None] = {}
    config_errors: dict[str, str] = {}
    for prof in profiles:
        cfg_path = profile_config_path(base, prof)
        url, err = read_llm_base_url(cfg_path)
        base_urls[prof] = url
        if err:
            config_errors[prof] = err

    # 2) Probe all endpoints in parallel under the wall-clock budget (§5d).
    if args.no_probe:
        endpoints = {p_: None for p_ in profiles}
    else:
        endpoints = probe_all(base_urls)
    for prof, err in config_errors.items():
        # Config failure is a definitive RED reason (§5d), not a timeout —
        # applies in both probe modes.
        endpoints[prof] = {"reachable": False, "status_code": None,
                           "probe_ms": 0, "error": err, "config_error": True}

    results: list[dict] = []
    for prof in profiles:
        r = check_profile(
            profile=prof, db_path=db_path, base=base, team_health_dir=team_health_dir,
            window_hours=args.window, runs_limit=args.runs_limit,
            turns_n=args.turns_n, evidence_n=args.evidence_n,
            endpoint=endpoints.get(prof),
            probe_if_missing=not args.no_probe,
        )
        results.append(r)

    evidence_list = [r["evidence"] for r in results]
    print(json.dumps(evidence_list, indent=2 if args.pretty else None))

    down_path = Path(args.down_out) if args.down_out else team_health_dir / "state" / "down-profiles.json"
    written = write_down_list(results, down_path, args.window, urls_by_profile=base_urls)
    if written:
        print(f"[down-list] wrote {written}", file=sys.stderr)

    if args.out:
        out_file = Path(args.out).expanduser()
        out_file.parent.mkdir(parents=True, exist_ok=True)
        evidence_file = str(out_file)
        # Serialize once — never wrap an already-encoded string in another dumps().
        out_file.write_text(
            json.dumps(evidence_list, indent=2 if args.pretty else None) + "\n",
            encoding="utf-8",
        )
    else:
        evidence_file = None

    # Board delivery (best-effort; never changes exit code).
    if not args.no_board and results:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        try:
            import evidence_delivery  # noqa: PLC0415

            for r in results:
                try:
                    evidence_delivery.report(
                        r["evidence"],
                        evidence_file=evidence_file,
                        kanban_db=str(db_path),
                        no_board=args.no_board,
                        dry_run=args.dry_run,
                    )
                except Exception as exc:  # noqa: BLE001 — delivery must not affect exit code
                    print(f"[delivery] {exc}", file=sys.stderr)
        except ImportError as exc:
            print(f"[warn] evidence_delivery unavailable: {exc}", file=sys.stderr)

    statuses = [r["evidence"]["result"]["status"] for r in results]
    if any(s == "red" for s in statuses):
        return 2
    if any(s in ("yellow", "amber") for s in statuses):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())