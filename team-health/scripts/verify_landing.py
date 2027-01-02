#!/usr/bin/env python3
"""verify_landing.py — GitHub check for a landing card.

Own repo: a commit on the default branch references the issue (direct push
or merged PR), CI is green on that commit, and the issue is closed.
Third-party: complete open PR referencing the issue, CI green or no CI.

Usage:
  verify_landing.py --repo OWNER/NAME --issue N [--repo-kind own|third-party]
                    [--fixture PATH] [--json]
Exit: 0 pass, 1 reject, 2 could not run.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ISSUE_REF_RE = re.compile(r"(?:#|GH-|issue\s+)(\d+)\b", re.I)


def gh_json(args: List[str]) -> Any:
    proc = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=90)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "gh failed")
    return json.loads(proc.stdout) if proc.stdout.strip() else None


def load_live(repo: str, issue: int) -> Dict[str, Any]:
    issue_obj = gh_json(
        ["issue", "view", str(issue), "--repo", repo, "--json", "number,state,title"]
    )
    repo_obj = gh_json(["repo", "view", repo, "--json", "defaultBranchRef"])
    default = ((repo_obj or {}).get("defaultBranchRef") or {}).get("name") or "main"
    commits = gh_json(
        ["api", f"repos/{repo}/commits?sha={default}&per_page=30"]
    ) or []
    landing = None
    for commit in commits:
        message = ((commit.get("commit") or {}).get("message") or "")
        refs = {int(n) for n in ISSUE_REF_RE.findall(message)}
        if issue in refs or f"#{issue}" in message:
            landing = {
                "sha": commit.get("sha"),
                "message": message.splitlines()[0] if message else "",
            }
            break
    ci = "missing"
    sha = (landing or {}).get("sha")
    if sha:
        try:
            status = gh_json(["api", f"repos/{repo}/commits/{sha}/status"]) or {}
            state = (status.get("state") or "").lower()
            if state == "success":
                ci = "success"
            elif state in ("failure", "error"):
                ci = "failure"
            elif state:
                ci = state
        except RuntimeError:
            ci = "missing"
        if ci == "missing":
            try:
                runs = gh_json(
                    ["api", f"repos/{repo}/commits/{sha}/check-runs"]
                ) or {}
                conclusions = [
                    (r.get("conclusion") or "").lower()
                    for r in (runs.get("check_runs") or [])
                ]
                if conclusions and all(c in ("success", "skipped", "neutral") for c in conclusions):
                    ci = "success"
                elif any(c in ("failure", "cancelled", "timed_out") for c in conclusions):
                    ci = "failure"
            except RuntimeError:
                pass
    workflows = []
    try:
        wf = gh_json(["api", f"repos/{repo}/actions/workflows"]) or {}
        workflows = wf.get("workflows") or []
    except RuntimeError:
        workflows = []
    prs = gh_json(
        ["pr", "list", "--repo", repo, "--state", "all", "--limit", "30",
         "--json", "number,title,body,state,mergedAt,headRefOid"]
    ) or []
    return {
        "issue": issue_obj,
        "default_branch": default,
        "landing": landing,
        "ci": ci,
        "has_ci": bool(workflows),
        "prs": prs,
    }


def verify(snapshot: Dict[str, Any], issue: int, repo_kind: str) -> Tuple[int, Dict[str, Any]]:
    issue_obj = snapshot.get("issue") or {}
    if int(issue_obj.get("number") or 0) != int(issue):
        return 1, {"ok": False, "reason": "card_identity", "detail": "issue does not resolve"}

    if repo_kind == "third-party":
        for pr in snapshot.get("prs") or []:
            blob = f"{pr.get('title') or ''}\n{pr.get('body') or ''}"
            if f"#{issue}" not in blob:
                continue
            if (pr.get("state") or "").upper() not in ("OPEN", "MERGED"):
                continue
            ci = (pr.get("ci") or snapshot.get("ci") or "").lower()
            if snapshot.get("has_ci") is False or ci in ("success", "green", "pass", ""):
                return 0, {"ok": True, "reason": "", "detail": "third-party PR ready"}
        return 1, {"ok": False, "reason": "pr_missing", "detail": "no complete third-party PR"}

    landing = snapshot.get("landing")
    if not landing or not landing.get("sha"):
        return 1, {
            "ok": False,
            "reason": "not_landed",
            "detail": "no default-branch commit references the issue",
        }
    if snapshot.get("has_ci") is not False:
        ci = (snapshot.get("ci") or "").lower()
        if ci not in ("success", "green", "pass"):
            return 1, {"ok": False, "reason": "ci_not_green", "detail": f"CI is {ci or 'missing'}"}
    if str(issue_obj.get("state") or "").upper() != "CLOSED":
        return 1, {"ok": False, "reason": "issue_not_closed", "detail": "issue is not closed"}
    return 0, {
        "ok": True,
        "reason": "",
        "detail": "landed",
        "sha": landing.get("sha"),
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--issue", required=True, type=int)
    parser.add_argument("--repo-kind", default="own", choices=("own", "third-party"))
    parser.add_argument("--fixture")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        snapshot = (
            json.loads(Path(args.fixture).read_text(encoding="utf-8"))
            if args.fixture
            else load_live(args.repo, args.issue)
        )
    except (OSError, RuntimeError, json.JSONDecodeError) as exc:
        result = {"ok": False, "reason": "not_verified", "detail": str(exc)}
        if args.json:
            json.dump(result, sys.stdout)
            sys.stdout.write("\n")
        else:
            print(f"REJECT not_verified: {exc}")
        return 2
    code, result = verify(snapshot, args.issue, args.repo_kind)
    if args.json:
        json.dump(result, sys.stdout, sort_keys=True)
        sys.stdout.write("\n")
    elif code == 0:
        print("PASS landed")
    else:
        print(f"REJECT {result['reason']}: {result['detail']}")
    return code


if __name__ == "__main__":
    sys.exit(main())
