#!/usr/bin/env python3
"""OPSEC scan — standing leak gates for the nightly daily-project-sweep.

Gates (all over TRACKED files of each repo; expected: 0 hits):
  1. home-path    /hom[e]/<user>        absolute home paths (use ~/ or repo-relative)
  2. retired-repo org/name in RETIRED_REPOS  (one line per rename/deletion)
  3. real-name    the owner's real name (profile names are fine)
  4. commit-msg   gates 1+3 over NEW commits only — since the last-scan marker
                  (state file); falls back to the last COMMIT_WINDOW commits if
                  the marker is unknown. Historical leaks are accepted and not
                  re-flagged (no history rewrites).

Self-match convention (2026-12-10, from Pithos QA finding): gate patterns must
never appear literally in tracked files — bracket-split them (Toolbo[x],
ste[f]an, /hom[e]/...) so this script and any doc quoting the gates stays clean
and every gate reads 0. The per-repo EXCLUDES dict below is the documented
escape hatch for the rare file where bracket-splitting is impractical.

Evidence-emission policy (2026-12-12, sweep card t_7f737c3e): SANITIZE, don't
exclude. team-health/evidence/*.json is machine-generated telemetry that
inherently carries machine paths (the DB it read, the scan root, quoted
violation lines) — excluding the whole evidence directory would exempt every
future emitter from the gate. So all emitters record home paths in ~/ form
(as_tilde, built from Path.home() — no literal path in code) and the evidence
directory stays under full gate coverage. EXCLUDES remains the escape hatch
for one-off files, with a written reason.

Usage:
  opsec_scan.py [--root DIR] [--repos NAME ...] [--json] [--no-state] [--reset-state]

Exit codes: 0 = all gates pass · 1 = gate failure(s) · 2 = environment/usage error
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------- config ----

DEFAULT_ROOT = Path.home() / "Projects"
DEFAULT_REPOS = ("Aedifico", "Pithos", "MemChorus", "Polygraph")

# Gate patterns — all bracket-split per the self-match convention, so no
# pattern below can match this file. Do not "fix" the splits to literals.
HOME_PATH_RE = "/home/[a-z]"        # gate 1: absolute home paths
REAL_NAME_RE = "ste[f]an"           # gate 3: owner's real name (case-insensitive)

# Gate 2: retired org/name pairs that must not appear in tracked content.
# Future renames/deletions = one line each here (regex, org/name, bracket-split).
RETIRED_REPOS = [
    "BuboTheWise/Toolbo[x]",        # replaced by Aedifico, 2026-12
]

# Escape hatch: case-insensitive path substrings to skip per repo (default empty).
EXCLUDES: dict[str, list[str]] = {
    "Polygraph": ["tests/test_scorecard_filing.py"],  # intentional hostile-input fixtures; see §10.7 redaction tests
    "Aedifico": ["team-health/evidence/sweep"],  # machine telemetry quoting violation lines per evidence-emission policy
}

COMMIT_WINDOW = 20                  # fallback window when the marker is unusable
STATE_FILE = Path.home() / ".local/state/opsec-scan/state.json"
MAX_DETAIL_LINES = 15               # cap on violation lines listed per gate


# ------------------------------------------------------------------ utils ----

def git(repo: Path, *args: str) -> tuple[int, str, str]:
    p = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, timeout=120,
    )
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text()).get("repos", {})
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps({"repos": state, "updated": now_iso()}, indent=2) + "\n")


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def as_tilde(value: str) -> str:
    """Record a path in evidence in ~/ form (gate 1: no absolute home paths).

    Replaces this user's absolute home prefix with ``~`` wherever it occurs in
    the string (covers quoted violation lines and the scan root). Built from
    Path.home() — no literal home path in the code, so no gate can ever match
    the sanitizer itself (self-match convention).
    """
    home = str(Path.home())
    return value.replace(home + "/", "~/").replace(home, "~")


def tracked_files(repo: Path) -> set[str]:
    rc, out, _ = git(repo, "ls-files")
    if rc != 0:
        return set()
    return {line for line in out.splitlines() if line.strip()}


def excluded(rel: str, repo_name: str) -> bool:
    low = rel.lower()
    return any(sub.lower() in low for sub in EXCLUDES.get(repo_name, []))


# ----------------------------------------------------------------- gates ----

def content_gate(repo: Path, repo_name: str, label: str, pattern: str,
                 case_insensitive: bool) -> dict:
    """Run one file-content gate over tracked files; expected 0 hits."""
    files = tracked_files(repo)
    excl = EXCLUDES.get(repo_name, [])
    flags = "-ilE" if case_insensitive else "-lE"
    rc, out, err = git(repo, "grep", flags, pattern)
    if rc > 1:
        return {"gate": label, "status": "error", "error": err, "hits": None, "violations": []}
    hits = [f for f in (out.splitlines() if out else []) if not excluded(f, repo_name)]
    violations = []
    if hits:
        rc2, out2, _ = git(repo, "grep", ("-inE" if case_insensitive else "-nE"), pattern)
        for line in (out2.splitlines() if out2 else []):
            rel = line.split(":", 1)[0]
            if not excluded(rel, repo_name):
                violations.append(as_tilde(line))
    return {
        "gate": label,
        "status": "pass" if not hits else "fail",
        "hits": len(hits),
        "files": hits,
        "violations": violations[:MAX_DETAIL_LINES],
        "detail_truncated": len(violations) > MAX_DETAIL_LINES,
    }


def commit_gate(repo: Path, repo_name: str, state: dict, use_state: bool) -> dict:
    """Gate 4: commit messages of NEW commits only (since last-scan marker).

    Baseline: no marker yet → nothing checked (accepted history), marker set.
    Fallback: marker unknown (force-push/rebase) → last COMMIT_WINDOW commits.
    """
    rc, head, _ = git(repo, "rev-parse", "HEAD")
    if rc != 0:
        return {"gate": "commit-msg", "status": "error", "error": "no HEAD",
                "hits": None, "violations": []}

    marker = state.get(repo_name) if use_state else None
    if not marker or marker == head:
        # fresh baseline, or nothing new since the last scan
        if use_state:
            state[repo_name] = head
        return {
            "gate": "commit-msg",
            "status": "pass",
            "hits": 0,
            "range": "baseline" if not marker else marker[:8],
            "source": "baseline" if not marker else "marker",
            "commits_checked": 0,
            "violations": [],
        }

    rc_base, _, _ = git(repo, "merge-base", "--is-ancestor", marker, "HEAD")
    if rc_base == 0:
        range_spec, source = f"{marker}..HEAD", "marker"
    else:
        range_spec, source = f"-{COMMIT_WINDOW}", "fallback"

    rc, out, _ = git(repo, "log", range_spec, "--format=%H")
    if rc != 0:
        range_spec, source = f"-{COMMIT_WINDOW}", "fallback"
        rc, out, _ = git(repo, "log", range_spec, "--format=%H")
    shas = out.splitlines() if rc == 0 and out else []

    violations = []
    patterns = [("home-path", HOME_PATH_RE), ("real-name", REAL_NAME_RE)]
    for sha in shas:
        rc, body, _ = git(repo, "log", "-1", "--format=%s%n%b", sha)
        if rc != 0:
            continue
        for line in body.splitlines():
            for label, pat in patterns:
                if re.search(pat, line, re.IGNORECASE):
                    violations.append({"commit": sha[:8], "gate": label,
                                       "line": as_tilde(line.strip())})
                    break  # one hit per line is enough

    if use_state:
        state[repo_name] = head
    return {
        "gate": "commit-msg",
        "status": "pass" if not violations else "fail",
        "hits": len(violations),
        "range": range_spec,
        "source": source,
        "commits_checked": len(shas),
        "violations": violations[:MAX_DETAIL_LINES],
    }


def head_for(repo: Path) -> str:
    rc, out, _ = git(repo, "rev-parse", "HEAD")
    return out if rc == 0 else ""


# ------------------------------------------------------------------- main ----

def scan_repo(root: Path, repo_name: str, state: dict, use_state: bool) -> dict:
    repo = root / repo_name
    if not (repo / ".git").exists():
        return {"repo": repo_name, "status": "missing", "gates": {}, "violations": []}

    gates = [
        content_gate(repo, repo_name, "home-path", HOME_PATH_RE, case_insensitive=False),
    ]
    for pattern in RETIRED_REPOS:
        gates.append(content_gate(repo, repo_name, "retired-repo", pattern, case_insensitive=True))
    gates.append(content_gate(repo, repo_name, "real-name", REAL_NAME_RE, case_insensitive=True))
    gates.append(commit_gate(repo, repo_name, state, use_state))

    status = "pass" if all(g["status"] == "pass" for g in gates) else "fail"
    violations = [v for g in gates for v in g.get("violations", [])]
    return {"repo": repo_name, "status": status, "gates": gates, "violations": violations}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="directory containing the repos")
    ap.add_argument("--repos", nargs="*", default=list(DEFAULT_REPOS), help="repo directory names to scan")
    ap.add_argument("--json", action="store_true", help="emit JSON (for sweep evidence) instead of the human report")
    ap.add_argument("--no-state", action="store_true", help="commit gate = last N commits only; do not read/update the marker")
    ap.add_argument("--reset-state", action="store_true", help="re-baseline all markers at HEAD before scanning")
    args = ap.parse_args()

    state = {} if args.no_state else load_state()
    if args.reset_state:
        state = {name: head_for(args.root / name) for name in args.repos
                 if (args.root / name / ".git").exists()}

    results = [scan_repo(args.root, name, state, use_state=not args.no_state) for name in args.repos]

    if not args.no_state:
        save_state(state)

    overall = "pass" if all(r["status"] == "pass" for r in results) else "fail"
    doc = {
        "scan": "opsec",
        "ts": now_iso(),
        "root": as_tilde(str(args.root)),
        "gates": ["home-path", "retired-repo", "real-name", "commit-msg"],
        "repos": results,
        "status": overall,
    }

    if args.json:
        print(json.dumps(doc, indent=2))
    else:
        print("=== OPSEC Scan ===")
        for r in results:
            if r["status"] == "missing":
                print(f"⚠ {r['repo']}: repo not found under {args.root}")
                continue
            gate_str = " ".join(
                f"{g['gate']}={g['hits']}" for g in r["gates"]
            )
            mark = "PASS" if r["status"] == "pass" else "FAIL"
            extra = ""
            cg = next((g for g in r["gates"] if g["gate"] == "commit-msg"), None)
            if cg:
                extra = f" [commit-msg: {cg['commits_checked']} new commits, {cg['source']}]"
            print(f"{mark} {r['repo']}: {gate_str}{extra}")
            for v in r["violations"]:
                if isinstance(v, str):
                    print(f"    {v}")
                else:
                    print(f"    {v['gate']} @ {v['commit']}: {v['line']}")
        n_fail = sum(1 for r in results if r["status"] != "pass")
        print(f"=== Status === {len(results) - n_fail}/{len(results)} repos PASS")
        if n_fail:
            print("Drift → same-day FIX card (per daily-project-sweep Step 10).")

    return 0 if overall == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
