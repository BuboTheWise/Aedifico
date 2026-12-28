#!/usr/bin/env python3
"""Pillar 5 - Branch hygiene check (team-dev-process v0.1.18 Autonomous Dev Cycle).

Question this check answers:
  "Do our own repos still hold exactly ONE remote branch (the default), as the
  Autonomous Dev Cycle requires? Work on own repos lands directly on the default
  branch - no remote branch is ever created - so a remote branch count > 1 is a
  process failure (a branch was left behind and never folded + deleted)."

Policy enforced (team-dev-process, 'Branch hygiene'):
  - Own repos land direct on the default branch; no remote branch is created.
  - End state for an own repo is exactly ONE remote branch (the default).
  - A branch count > 1 is a process failure: fold unmerged work and delete the
    extras the same day. Verify mechanically:
        gh api repos/BuboTheWise/<repo>/branches --jq '.[].name'
    must list only the default branch; the count is recorded in this evidence.

This check is READ-ONLY against GitHub (GET branches + repo metadata). It never
creates a branch, never deletes one, never opens or merges a PR. It reports, it
does not fix. Violations are surfaced as a red verdict so the daily sweep turns
them into a process-failure line and a cleanup card.

Verdict:
  green   - every listed own repo reports exactly 1 remote branch, and that
            branch is the repo's default branch.
  yellow  - at least one repo could not be verified (API/token/network failure)
            or its single branch is not the default branch (degraded, not failed).
  red     - at least one own repo reports a remote branch count != 1 (the
            Autonomous Dev Cycle end state is broken). Branch list is recorded.

Evidence schema (shared team-health contract):
  {profile, scope, check, result: {status, details, metrics}, time, _evidence}
Written to <team-health>/evidence/branch-hygiene-run-<date>.json by default.

CLI:
  python3 check_branch_hygiene.py
  python3 check_branch_hygiene.py --repos Aedifico,MemChorus,Polygraph,Pithos
  python3 check_branch_hygiene.py --owner BuboTheWise
  python3 check_branch_hygiene.py --profile gpu-host --evidence-out /tmp/bh.json
  python3 check_branch_hygiene.py --timeout 30
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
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


SCOPE = "branch-hygiene"
CHECK = "branch-hygiene"

DEFAULT_OWNER = "BuboTheWise"
DEFAULT_REPOS = ["Aedifico", "MemChorus", "Polygraph", "Pithos"]
# Known default branches (branch names are NOT assumed - verified live; this map
# is only a fallback label used when the repo metadata call itself fails).
KNOWN_DEFAULTS = {
    "Aedifico": "main",
    "MemChorus": "master",
    "Polygraph": "main",
    "Pithos": "main",
}


def resolve_token(profile: str) -> str | None:
    """Resolve a GitHub token for the REST fallback (gh CLI uses its own auth).

    Order: GH_TOKEN / GITHUB_TOKEN env, then the profile's .env, then the
    default profile's .env. Returns None when nothing is found.
    """
    for var in ("GH_TOKEN", "GITHUB_TOKEN"):
        tok = os.environ.get(var, "").strip()
        if tok:
            return tok
    for env_path in (
        Path.home() / ".hermes" / "profiles" / profile / ".env",
        Path.home() / ".hermes" / ".env",
    ):
        try:
            for line in env_path.read_text().splitlines():
                line = line.strip()
                for var in ("GH_TOKEN", "GITHUB_TOKEN"):
                    prefix = f"{var}="
                    if line.startswith(prefix) and not line.startswith("#"):
                        val = line[len(prefix):].strip().strip("'\"")
                        if val:
                            return val
        except (OSError, ValueError):
            continue
    return None


def _run(cmd: list[str], timeout: int, token: str | None, use_token: bool) -> tuple[int, str, str]:
    """Run a command. `use_token` gates whether we inject GH_TOKEN for gh-cli."""
    env = os.environ.copy()
    if use_token and token:
        env["GH_TOKEN"] = token
        env["GITHUB_TOKEN"] = token
    else:
        # Let gh-cli fall back to its configured/keyring auth.
        env.pop("GH_TOKEN", None)
        env.pop("GITHUB_TOKEN", None)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s"
    except FileNotFoundError as exc:
        return 127, "", str(exc)


def _parse_branch_list(raw: str) -> list[str] | None:
    """Accept either a JSON array of names or an array of {name: ...} objects."""
    raw = raw.strip()
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        # gh --jq '.[].name' without -r prints one name per line
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        return lines or None
    if isinstance(data, list):
        names = []
        for item in data:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict) and "name" in item:
                names.append(item["name"])
        return names or None
    return None


def fetch_repo_state(owner: str, repo: str, token: str | None, timeout: int) -> dict:
    """Return {branches, default_branch, method, error} for one repo.

    Tries, in order:
      1. gh-cli with configured/keyring auth (no forced token).
      2. gh-cli with the resolved token (portability for CI boxes).
      3. GitHub REST via curl with the token.
    """
    api_branches = f"repos/{owner}/{repo}/branches?per_page=100"
    branches: list[str] | None = None
    default_branch: str | None = None
    method = "none"
    error = None

    # --- branches -----------------------------------------------------------
    # (1) gh-cli, keyring/configured auth
    rc, out, err = _run(["gh", "api", api_branches, "--jq", "[.[].name]"], timeout, token, use_token=False)
    if rc == 0 and out:
        branches = _parse_branch_list(out)
        if branches is not None:
            method = "gh-cli"
    # (2) gh-cli with explicit token
    if branches is None and token:
        rc, out, err = _run(["gh", "api", api_branches, "--jq", "[.[].name]"], timeout, token, use_token=True)
        if rc == 0 and out:
            branches = _parse_branch_list(out)
            if branches is not None:
                method = "gh-cli(token)"
    # (3) REST
    if branches is None and token:
        rc, out, err = _run(
            [
                "curl", "-sS", "-H", f"Authorization: Bearer {token}",
                "-H", "Accept: application/vnd.github+json",
                f"https://api.github.com/{api_branches}",
            ],
            timeout, token, use_token=False,
        )
        if rc == 0 and out:
            branches = _parse_branch_list(out)
            if branches is not None:
                method = "rest"

    # --- default branch -----------------------------------------------------
    if method.startswith("gh"):
        rc, out, err2 = _run(["gh", "api", f"repos/{owner}/{repo}", "--jq", ".default_branch"],
                             timeout, token, use_token=(method == "gh-cli(token)"))
        if rc == 0 and out:
            default_branch = out.strip() or None
    elif method == "rest" and token:
        rc, out, err2 = _run(
            [
                "curl", "-sS", "-H", f"Authorization: Bearer {token}",
                "-H", "Accept: application/vnd.github+json",
                f"https://api.github.com/repos/{owner}/{repo}",
            ],
            timeout, token, use_token=False,
        )
        if rc == 0 and out:
            try:
                default_branch = json.loads(out).get("default_branch")
            except json.JSONDecodeError:
                default_branch = None

    if branches is None:
        error = err or error or "branch list unavailable (no auth or API error)"
    if default_branch is None and branches is not None:
        default_branch = KNOWN_DEFAULTS.get(repo)  # fallback label only
    return {
        "branches": branches,
        "default_branch": default_branch,
        "method": method,
        "error": error,
    }


def classify_repo(state: dict) -> str:
    """clean | violation | warning | unverified for one repo."""
    branches = state.get("branches")
    if branches is None:
        return "unverified"
    count = len(branches)
    default_branch = state.get("default_branch")
    if count != 1:
        return "violation"
    if default_branch and branches[0] != default_branch:
        return "warning"
    return "clean"


def build_evidence(profile: str, owner: str, results: list[dict], token_source: str, now: str) -> dict:
    violations = [r for r in results if r["verdict"] == "violation"]
    warnings = [r for r in results if r["verdict"] == "warning"]
    unverified = [r for r in results if r["verdict"] == "unverified"]

    if violations:
        status = "red"
        names = ", ".join(f"{r['repo']}={len(r['branches'])}" for r in violations)
        details = (f"Branch-hygiene PROCESS FAILURE: {len(violations)} own repo(s) hold more than one "
                   f"remote branch (Autonomous Dev Cycle end state is exactly ONE): {names}. "
                   f"Fold any unmerged work and delete the extra branches the same day.")
    elif unverified:
        status = "yellow"
        names = ", ".join(r["repo"] for r in unverified)
        details = (f"Could not verify remote branch count for {len(unverified)} repo(s) "
                   f"({names}) - auth/API/network issue. Re-run with a valid token; treat as "
                   f"indeterminate until the count is confirmed to be 1.")
    elif warnings:
        status = "yellow"
        names = ", ".join(
            f"{r['repo']} (branch '{r['branches'][0]}' != default '{r['default_branch']}')"
            for r in warnings
        )
        details = (f"Remote branch count is 1, but the sole branch is not the repo default: {names}. "
                   f"Verify the default branch was not renamed/deleted.")
    else:
        status = "green"
        details = (f"All {len(results)} own repos hold exactly one remote branch (the default branch). "
                   f"Autonomous Dev Cycle end state intact.")

    counts = {r["repo"]: len(r["branches"]) if r["branches"] is not None else None for r in results}
    total_extra = sum(max(0, len(r["branches"]) - 1) for r in results if r["branches"])
    metrics = {
        "repos_checked": len(results),
        "repos_clean": len(results) - len(violations) - len(warnings) - len(unverified),
        "violations": len(violations),
        "warnings": len(warnings),
        "unverified": len(unverified),
        "per_repo_branch_counts": counts,
        "total_extra_branches": total_extra,
        "owner": owner,
    }
    return {
        "profile": profile,
        "scope": SCOPE,
        "check": CHECK,
        "result": {"status": status, "details": details, "metrics": metrics},
        "time": now,
        "_evidence": {
            "source": "github-branches-api (read-only GET)",
            "owner": owner,
            "token_source": token_source,
            "policy": "team-dev-process v0.1.18 Autonomous Dev Cycle: own repos end with exactly ONE remote branch (the default); count > 1 is a process failure",
            "repos": results,
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Pillar 5 - Branch hygiene check (1-remote-branch end state)")
    ap.add_argument("--repos", default=",".join(DEFAULT_REPOS),
                    help="Comma-separated own repos to check (default: Aedifico,MemChorus,Polygraph,Pithos)")
    ap.add_argument("--owner", default=DEFAULT_OWNER,
                    help=f"GitHub owner of the own repos (default: {DEFAULT_OWNER})")
    ap.add_argument("--profile", default=os.environ.get("HERMES_PROFILE") or _profile("gpu-host"),
                    help="Agent profile name for the evidence record")
    ap.add_argument("--evidence-out", default=None,
                    help="Write evidence JSON to this path (default: <team-health>/evidence/branch-hygiene-run-<date>.json)")
    ap.add_argument("--timeout", type=int, default=30, help="Per-call timeout seconds (default 30)")
    ap.add_argument("--kanban-db",
                    default=os.environ.get("HERMES_KANBAN_DB",
                                          os.path.expanduser("~/.hermes/kanban.db")),
                    help="Path to the shared kanban SQLite store (delivery rows)")
    ap.add_argument("--no-board", action="store_true",
                    help="run circuit breaker only; skip kanban delivery writes")
    ap.add_argument("--dry-run", action="store_true",
                    help="resolve delivery, but skip the task_runs write")
    args = ap.parse_args()

    repos = [r.strip() for r in args.repos.split(",") if r.strip()]
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    token = resolve_token(args.profile)
    token_source = ("env" if os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
                    else ".env-file" if token else "none (gh-cli keyring only)")

    results = []
    for repo in repos:
        state = fetch_repo_state(args.owner, repo, token, args.timeout)
        verdict = classify_repo(state)
        branches = state["branches"]
        results.append({
            "repo": repo,
            "owner": args.owner,
            "branch_count": len(branches) if branches is not None else None,
            "branches": branches,
            "default_branch": state["default_branch"],
            "verdict": verdict,
            "method": state["method"],
            "error": state["error"],
        })

    evidence = build_evidence(args.profile, args.owner, results, token_source, now)

    if args.evidence_out:
        out = Path(args.evidence_out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
    else:
        team_health = Path(__file__).resolve().parent.parent
        day = datetime.now(timezone.utc).strftime("%Y%m%d")
        out = team_health / "evidence" / f"branch-hygiene-run-{day}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(evidence, indent=2) + "\n")
    print(f"[evidence] wrote {out}", file=sys.stderr)

    canonical = {k: v for k, v in evidence.items() if k != "_evidence"}
    print(json.dumps(canonical, indent=2))

    # Async evidence-delivery (spec: async-health-evidence-propagation.md).
    # Best-effort: a board failure never changes this check's output/exit code.
    try:
        import evidence_delivery
        evidence_delivery.report(evidence, evidence_file=str(out),
                                 kanban_db=args.kanban_db,
                                 no_board=args.no_board, dry_run=args.dry_run)
    except Exception as exc:
        if not args.no_board:
            print(f"[delivery] {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
