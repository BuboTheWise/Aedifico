#!/usr/bin/env python3
"""check_pr_comment_status.py — third-party PR reply-delinquency check (team health).

Pillar: pr-comment-status.

For each monitored third-party repo (pr-comment-monitor's repos.json), lists OUR
open PRs and classifies reply status per PR:
  - last third-party comment vs our last reply  -> delinquent or answered
  - pending age of the newest unanswered third-party comment

Verdicts:
  GREEN  — no delinquent PRs (every third-party comment has a newer our-reply)
  YELLOW — 1-2 delinquent PRs, OR any API/auth error fetching (degraded, not failed)
  RED    — >2 delinquent PRs, OR any pending third-party comment older than
           --red-age-hours (default 168h = 7 days)

Evidence schema: {profile, scope, check, result, time} (+ metrics, prs).
Exit codes: 0=green, 1=yellow, 2=red, 3=could not run.

Usage:
  python3 check_pr_comment_status.py                 # table + evidence file
  python3 check_pr_comment_status.py --pretty        # pretty-print evidence JSON
  python3 check_pr_comment_status.py --repos-file F  # explicit repos.json
  python3 check_pr_comment_status.py --no-evidence   # skip evidence write
"""
from __future__ import annotations

import argparse
import json
import os  # Added for identity discovery chain (env vars)
import subprocess
import sys
import time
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


SCRIPT = Path(__file__).resolve()
# Installed layout: .../skills/aedifico/team-health/scripts/check_pr_comment_status.py
SKILL_ROOT = SCRIPT.parents[1]          # .../aedifico/team-health
AEDIFICO_ROOT = SKILL_ROOT.parent       # .../aedifico (the repo checkout)

DEFAULT_REPOS = ["MemPalace/mempalace", "NousResearch/hermes-agent"]

# Identity discovery: env → git config fallback → neutral (empty)
def _discover_own_logins():
    """Return own logins via environment or git config, fall back to empty."""
    # Check environment variable first (comma-separated logins supported;
    # e.g. AEDIFICO_OWN_LOGINS="qauser1,qauser2" → {'qauser1', 'qauser2'})
    env_login = os.environ.get("AEDIFICO_OWN_LOGINS")
    if env_login:
        return {part.strip() for part in env_login.split(",") if part.strip()}
    
    # Try git config fallback
    try:
        result = subprocess.run(["git", "config", "--get", "user.name"], capture_output=True, text=True, timeout=2)
        if result.returncode == 0 and result.stdout.strip():
            return {result.stdout.strip().lower()}
    except Exception:
        pass
    
    # Neutral fallback: empty set (no filtering when identity can't be discovered)
    return set()

OUR_LOGINS_DEFAULT = _discover_own_logins()


def find_repos_config(explicit: str | None) -> tuple[list[str], set[str]]:
    """Resolve monitored repos + our logins from pr-comment-monitor config."""
    candidates = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    # Installed sibling skill: .../aedifico/stable/pr-comment-monitor/config/repos.json
    candidates.append(AEDIFICO_ROOT / "stable" / "pr-comment-monitor" / "config" / "repos.json")
    # Fallback: default-profile install location
    candidates.append(Path.home() / ".hermes" / "skills" / "pr-comment-monitor" / "config" / "repos.json")

    for path in candidates:
        try:
            if path.exists():
                with open(path) as f:
                    cfg = json.load(f)
                repos = cfg.get("repos") or DEFAULT_REPOS
                skip = {s.lower() for s in cfg.get("skip_authors", [])} | OUR_LOGINS_DEFAULT
                return repos, skip
        except (json.JSONDecodeError, OSError):
            continue
    return DEFAULT_REPOS, OUR_LOGINS_DEFAULT


def gh_api(path: str, timeout: int = 30):
    """GET a GitHub API path via gh CLI. Returns (data, error)."""
    try:
        r = subprocess.run(
            ["gh", "api", path],
            capture_output=True, text=True, timeout=timeout,
        )
    except FileNotFoundError:
        return None, "gh CLI not found"
    except subprocess.TimeoutExpired:
        return None, f"timeout: {path}"
    if r.returncode != 0:
        return None, (r.stderr.strip()[:200] or f"exit {r.returncode}")
    try:
        return json.loads(r.stdout or "[]"), None
    except json.JSONDecodeError as e:
        return None, f"bad JSON: {e}"


def parse_ts(s: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def login_of(obj) -> str:
    """Extract author login from a comment/review object."""
    if isinstance(obj, dict):
        user = obj.get("user") or {}
        return (user.get("login") or "").lower()
    return ""


def scan_pr(repo: str, pr: dict, skip: set[str], now: datetime) -> dict:
    """Classify one open PR's reply status."""
    num = pr.get("number")
    title = (pr.get("title") or "")[:60]
    created = parse_ts(pr.get("created_at", ""))

    events = []  # (ts, is_ours, kind, author)
    errors = []

    # Issue comments
    data, err = gh_api(f"repos/{repo}/issues/{num}/comments?per_page=100")
    if err:
        errors.append(f"issue comments: {err}")
    else:
        for c in data or []:
            ts = parse_ts(c.get("created_at", ""))
            if ts:
                events.append((ts, login_of(c) in skip, "comment", login_of(c)))

    # Review comments (inline code feedback)
    data, err = gh_api(f"repos/{repo}/pulls/{num}/comments?per_page=100")
    if err:
        errors.append(f"review comments: {err}")
    else:
        for c in data or []:
            ts = parse_ts(c.get("created_at", ""))
            if ts:
                events.append((ts, login_of(c) in skip, "review-comment", login_of(c)))

    # Reviews with non-empty bodies (CHANGES_REQUESTED / COMMENTED feedback)
    data, err = gh_api(f"repos/{repo}/pulls/{num}/reviews?per_page=100")
    if err:
        errors.append(f"reviews: {err}")
    else:
        for rv in data or []:
            body = (rv.get("body") or "").strip()
            state = rv.get("state", "")
            if body and state in ("CHANGES_REQUESTED", "COMMENTED"):
                ts = parse_ts(rv.get("submitted_at", "") or "")
                if ts:
                    events.append((ts, login_of(rv) in skip, f"review:{state}", login_of(rv)))

    third = [e for e in events if not e[1]]
    ours = [e for e in events if e[1]]
    last_3rd = max(third)[0] if third else None
    last_ours = max(ours)[0] if ours else None

    delinquent = bool(last_3rd and (last_ours is None or last_3rd > last_ours))
    pending_age_h = None
    if delinquent and last_3rd:
        pending_age_h = round((now - last_3rd).total_seconds() / 3600, 1)

    return {
        "repo": repo,
        "pr": num,
        "title": title,
        "url": pr.get("html_url", ""),
        "pr_age_days": round((now - created).total_seconds() / 86400, 1) if created else None,
        "total_comments": len(events),
        "last_third_party": last_3rd.isoformat() if last_3rd else None,
        "last_ours": last_ours.isoformat() if last_ours else None,
        "delinquent": delinquent,
        "pending_age_hours": pending_age_h,
        "errors": errors,
    }


def classify_verdict(delinquent_rows: list, api_errors: int, red_age_hours: float) -> tuple[str, int]:
    """Pure verdict rule: (status, stale_count).

    RED   = >2 delinquent PRs, OR any pending third-party comment older than red_age_hours.
    YELLOW = 1-2 delinquent PRs, OR any API/auth error (degraded, not failed).
    GREEN  = 0 delinquent PRs and no API errors.
    """
    stale = [r for r in delinquent_rows if (r.get("pending_age_hours") or 0) > red_age_hours]
    if stale or len(delinquent_rows) > 2:
        return "red", len(stale)
    if delinquent_rows or api_errors:
        return "yellow", len(stale)
    return "green", 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repos-file", help="explicit repos.json (default: pr-comment-monitor config)")
    ap.add_argument("--red-age-hours", type=float, default=168.0, help="pending age (h) that forces RED (default 168 = 7d)")
    ap.add_argument("--pretty", action="store_true", help="pretty-print evidence JSON")
    ap.add_argument("--out", help="evidence file path (default: <team-health>/evidence/pr-comment-status-latest.json)")
    ap.add_argument("--no-evidence", action="store_true", help="do not write evidence file")
    ap.add_argument("--sleep", type=float, default=0.3, help="seconds between PR scans (rate-limit cushion)")
    args = ap.parse_args()

    repos, skip = find_repos_config(args.repos_file)
    now = datetime.now(timezone.utc)

    rows = []
    api_errors = 0
    for repo in repos:
        data, err = gh_api(f"repos/{repo}/pulls?state=open&per_page=100")
        if err:
            api_errors += 1
            rows.append({"repo": repo, "pr": None, "title": "", "url": "", "error": err,
                         "delinquent": False, "pending_age_hours": None})
            continue
        ours = [p for p in (data or []) if login_of(p) in skip]
        for pr in ours:
            rows.append(scan_pr(repo, pr, skip, now))
            if args.sleep:
                time.sleep(args.sleep)

    delinquent_rows = [r for r in rows if r.get("delinquent")]
    status, stale_count = classify_verdict(delinquent_rows, api_errors, args.red_age_hours)

    details = (
        f"{len(rows)} open third-party PR(s) scanned across {len(repos)} repo(s); "
        f"{len(delinquent_rows)} delinquent"
        + (f" ({stale_count} older than {args.red_age_hours:.0f}h)" if stale_count else "")
        + (f"; {api_errors} repo fetch error(s)" if api_errors else "")
    )

    evidence = {
        "profile": _profile("orchestrator-host"),
        "scope": "github-third-party-prs",
        "check": "pr-comment-status",
        "result": {"status": status, "details": details},
        "time": now.isoformat(),
        "metrics": {
            "repos": repos,
            "open_prs": len(rows),
            "delinquent": len(delinquent_rows),
            "stale_over_red_age": stale_count,
            "api_errors": api_errors,
        },
        "prs": rows,
    }

    # Human-readable table
    print(f"pr-comment-status: {status.upper()} — {details}\n")
    if rows:
        print(f"{'REPO':28} {'PR':>6} {'DELINQ':7} {'PENDING':>10}  TITLE")
        for r in sorted(rows, key=lambda x: (not x.get("delinquent"), -(x.get("pending_age_hours") or 0))):
            if r.get("error"):
                print(f"{r['repo']:28} {'ERR':>6}  —        —  {r['error'][:60]}")
                continue
            pend = f"{r['pending_age_hours']:.0f}h" if r.get("pending_age_hours") is not None else "—"
            print(f"{r['repo']:28} {r['pr']:>6} {'YES' if r.get('delinquent') else 'no':7} {pend:>10}  {r['title'][:50]}")
    else:
        print("(no open third-party PRs found)")

    if args.pretty:
        print(json.dumps(evidence, indent=2))

    if not args.no_evidence:
        out = Path(args.out) if args.out else SKILL_ROOT / "evidence" / "pr-comment-status-latest.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w") as f:
            json.dump(evidence, f, indent=2)
        print(f"\nevidence: {out}")

    return {"green": 0, "yellow": 1, "red": 2}[status]


if __name__ == "__main__":
    sys.exit(main())