#!/usr/bin/env python3
"""verify_landing.py — GitHub check for a landing card.

Own repo: a commit on the default branch references the issue (direct push
or merged PR), CI is green on that commit, and the issue is closed.
Third-party: our PR is submitted, complete, CI not red, and linked on the
card. The PR may stay open. Merge is not required and is never attempted.

Landing search is not limited to the last 30 commits: commit search, merged
PR lookup, issue timeline, and paginated default-branch history.

Usage:
  verify_landing.py --repo OWNER/NAME --issue N [--repo-kind own|third-party|third_party]
                    [--pr N] [--card-body PATH] [--since-days N] [--fixture PATH] [--json]
Exit: 0 pass, 1 reject, 2 could not run.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ISSUE_REF_RE = re.compile(r"(?:#|GH-|issue\s+)(\d+)\b", re.I)
DEFAULT_SINCE_DAYS = 90
MAX_COMMIT_PAGES = 10
CI_RED = {"failure", "error", "red", "cancelled", "timed_out"}


def normalize_repo_kind(value: str) -> str:
    return (value or "own").strip().lower().replace("_", "-")


def ci_is_red(ci: str) -> bool:
    return (ci or "").lower() in CI_RED


def pr_refs_issue(pr: Dict[str, Any], issue: int) -> bool:
    blob = f"{pr.get('title') or ''}\n{pr.get('body') or ''}"
    return message_refs_issue(blob, issue) or f"#{issue}" in blob


def card_links_pr(card_body: str, pr: Dict[str, Any], repo: str) -> bool:
    if not card_body:
        return True
    number = pr.get("number")
    url = pr.get("url") or ""
    blob = card_body
    if number and (f"#{number}" in blob or f"/pull/{number}" in blob):
        return True
    if url and url in blob:
        return True
    if repo and number and f"{repo}/pull/{number}" in blob:
        return True
    if number and re.search(rf"(?im)^pr:\s+{int(number)}\s*$", blob):
        return True
    return False


def gh_json(args: List[str]) -> Any:
    proc = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=90)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "gh failed")
    return json.loads(proc.stdout) if proc.stdout.strip() else None


def message_refs_issue(message: str, issue: int) -> bool:
    refs = {int(n) for n in ISSUE_REF_RE.findall(message or "")}
    return issue in refs or f"#{issue}" in (message or "")


def commit_payload(commit: Dict[str, Any]) -> Dict[str, str]:
    message = ((commit.get("commit") or {}).get("message") or commit.get("message") or "")
    sha = commit.get("sha") or commit.get("oid") or ""
    return {
        "sha": sha,
        "message": message.splitlines()[0] if message else "",
        "full_message": message,
    }


def sha_on_default_branch(repo: str, default: str, sha: str) -> bool:
    if not sha:
        return False
    try:
        cmp = gh_json(["api", f"repos/{repo}/compare/{sha}...{default}"]) or {}
    except RuntimeError:
        return False
    return (cmp.get("status") or "") in ("identical", "ahead")


def search_commits_for_issue(repo: str, issue: int) -> List[Dict[str, Any]]:
    query = f"repo:{repo} #{issue}"
    try:
        data = gh_json(
            ["api", "-X", "GET", "search/commits", "-f", f"q={query}", "-f", "per_page=20"]
        ) or {}
    except RuntimeError:
        return []
    return list(data.get("items") or [])


def search_prs_for_issue(repo: str, issue: int) -> List[Dict[str, Any]]:
    try:
        return gh_json(
            ["pr", "list", "--repo", repo, "--state", "all", "--search", str(issue),
             "--limit", "50",
             "--json",
             "number,title,body,state,mergedAt,headRefOid,mergeCommit,isDraft,url"]
        ) or []
    except RuntimeError:
        return []


def timeline_shas(repo: str, issue: int) -> List[str]:
    try:
        events = gh_json(["api", f"repos/{repo}/issues/{issue}/timeline?per_page=100"]) or []
    except RuntimeError:
        return []
    shas = []
    for event in events:
        sha = event.get("commit_id") or event.get("sha")
        if sha:
            shas.append(sha)
        source = event.get("source") or {}
        issue_obj = source.get("issue") or {}
        pull = issue_obj.get("pull_request") or {}
        merge_sha = (pull.get("merge_commit_sha")
                     or (event.get("commit") or {}).get("sha"))
        if merge_sha:
            shas.append(merge_sha)
    return shas


def paginate_default_commits(repo: str, default: str, issue: int,
                             since_days: int) -> Optional[Dict[str, str]]:
    since = (datetime.now(timezone.utc) - timedelta(days=max(1, since_days))).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    for page in range(1, MAX_COMMIT_PAGES + 1):
        try:
            commits = gh_json(
                ["api",
                 f"repos/{repo}/commits?sha={default}&per_page=100&page={page}&since={since}"]
            ) or []
        except RuntimeError:
            break
        if not commits:
            break
        for commit in commits:
            payload = commit_payload(commit)
            if message_refs_issue(payload.get("full_message") or "", issue):
                return {"sha": payload["sha"], "message": payload["message"]}
        if len(commits) < 100:
            break
    return None


def find_landing_commit(repo: str, issue: int, default: str,
                        since_days: int = DEFAULT_SINCE_DAYS) -> Optional[Dict[str, str]]:
    """Find a default-branch commit that references the issue."""
    candidates: List[Dict[str, str]] = []

    for commit in search_commits_for_issue(repo, issue):
        payload = commit_payload(commit)
        if payload["sha"] and message_refs_issue(payload.get("full_message") or "", issue):
            candidates.append({"sha": payload["sha"], "message": payload["message"]})

    for pr in search_prs_for_issue(repo, issue):
        blob = f"{pr.get('title') or ''}\n{pr.get('body') or ''}"
        if not message_refs_issue(blob, issue) and f"#{issue}" not in blob:
            continue
        if (pr.get("state") or "").upper() != "MERGED" and not pr.get("mergedAt"):
            continue
        merge = pr.get("mergeCommit") or {}
        sha = merge.get("oid") if isinstance(merge, dict) else merge
        if sha:
            candidates.append({
                "sha": sha,
                "message": (pr.get("title") or f"merged PR #{pr.get('number')}"),
            })

    for sha in timeline_shas(repo, issue):
        candidates.append({"sha": sha, "message": f"timeline #{issue}"})

    seen = set()
    for cand in candidates:
        sha = cand.get("sha") or ""
        if not sha or sha in seen:
            continue
        seen.add(sha)
        if sha_on_default_branch(repo, default, sha):
            return cand

    return paginate_default_commits(repo, default, issue, since_days)


def ci_for_sha(repo: str, sha: str) -> str:
    ci = "missing"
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
            runs = gh_json(["api", f"repos/{repo}/commits/{sha}/check-runs"]) or {}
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
    return ci


def load_live(repo: str, issue: int, since_days: int = DEFAULT_SINCE_DAYS) -> Dict[str, Any]:
    issue_obj = gh_json(
        ["issue", "view", str(issue), "--repo", repo, "--json", "number,state,title"]
    )
    repo_obj = gh_json(["repo", "view", repo, "--json", "defaultBranchRef"])
    default = ((repo_obj or {}).get("defaultBranchRef") or {}).get("name") or "main"
    landing = find_landing_commit(repo, issue, default, since_days=since_days)
    sha = (landing or {}).get("sha")
    ci = ci_for_sha(repo, sha) if sha else "missing"
    workflows = []
    try:
        wf = gh_json(["api", f"repos/{repo}/actions/workflows"]) or {}
        workflows = wf.get("workflows") or []
    except RuntimeError:
        workflows = []
    prs = search_prs_for_issue(repo, issue)
    if not prs:
        try:
            prs = gh_json(
                ["pr", "list", "--repo", repo, "--state", "all", "--limit", "30",
                 "--json",
                 "number,title,body,state,mergedAt,headRefOid,mergeCommit,isDraft,url"]
            ) or []
        except RuntimeError:
            prs = []
    for pr in prs:
        if pr.get("ci"):
            continue
        head = pr.get("headRefOid")
        if head:
            pr["ci"] = ci_for_sha(repo, head)
    return {
        "issue": issue_obj,
        "default_branch": default,
        "landing": landing,
        "ci": ci,
        "has_ci": bool(workflows),
        "prs": prs,
        "repo": repo,
    }


def verify(snapshot: Dict[str, Any], issue: int, repo_kind: str) -> Tuple[int, Dict[str, Any]]:
    issue_obj = snapshot.get("issue") or {}
    repo_kind = normalize_repo_kind(repo_kind)
    if int(issue_obj.get("number") or 0) != int(issue):
        return 1, {"ok": False, "reason": "card_identity", "detail": "issue does not resolve"}

    if repo_kind == "third-party":
        wanted_pr = snapshot.get("pr")
        card_body = snapshot.get("card_body") or ""
        repo = snapshot.get("repo") or ""
        saw_pr = False
        for pr in snapshot.get("prs") or []:
            if wanted_pr and int(pr.get("number") or 0) != int(wanted_pr):
                continue
            if not pr_refs_issue(pr, issue):
                continue
            state = (pr.get("state") or "").upper()
            if state not in ("OPEN", "MERGED"):
                continue
            if pr.get("isDraft") or pr.get("draft"):
                continue
            saw_pr = True
            if card_body and not card_links_pr(card_body, pr, repo):
                return 1, {
                    "ok": False,
                    "reason": "pr_not_linked",
                    "detail": "card does not link the open PR",
                }
            ci = (pr.get("ci") or snapshot.get("ci") or "").lower()
            if snapshot.get("has_ci") is not False and ci_is_red(ci):
                return 1, {
                    "ok": False,
                    "reason": "ci_red",
                    "detail": f"CI is {ci}",
                }
            return 0, {
                "ok": True,
                "reason": "",
                "detail": "third-party PR submitted",
                "pr": pr.get("number"),
                "state": state,
            }
        if saw_pr:
            return 1, {"ok": False, "reason": "pr_missing", "detail": "no complete third-party PR"}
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
    parser.add_argument(
        "--repo-kind", default="own", choices=("own", "third-party", "third_party")
    )
    parser.add_argument("--pr", type=int)
    parser.add_argument("--card-body")
    parser.add_argument("--since-days", type=int, default=DEFAULT_SINCE_DAYS)
    parser.add_argument("--fixture")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    repo_kind = normalize_repo_kind(args.repo_kind)
    try:
        snapshot = (
            json.loads(Path(args.fixture).read_text(encoding="utf-8"))
            if args.fixture
            else load_live(args.repo, args.issue, since_days=args.since_days)
        )
        snapshot["repo"] = args.repo
        if args.pr:
            snapshot["pr"] = args.pr
        if args.card_body:
            snapshot["card_body"] = Path(args.card_body).read_text(encoding="utf-8")
    except (OSError, RuntimeError, json.JSONDecodeError) as exc:
        result = {"ok": False, "reason": "not_verified", "detail": str(exc)}
        if args.json:
            json.dump(result, sys.stdout)
            sys.stdout.write("\n")
        else:
            print(f"REJECT not_verified: {exc}")
        return 2
    code, result = verify(snapshot, args.issue, repo_kind)
    if args.json:
        json.dump(result, sys.stdout, sort_keys=True)
        sys.stdout.write("\n")
    elif code == 0:
        print("PASS submitted" if repo_kind == "third-party" else "PASS landed")
    else:
        print(f"REJECT {result['reason']}: {result['detail']}")
    return code


if __name__ == "__main__":
    sys.exit(main())
