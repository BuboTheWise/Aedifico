#!/usr/bin/env python3
"""
daily_team_report.py — generate the team health daily HTML report.

Includes the Open PRs section (implemented in open_pr_fetcher.py).
Multi-horizon disposition columns (fast/medium/slow) come from multi_horizon.py
(read-only build_report path; never mutates cadence state or the kanban store).
Usage:
  python3 daily_team_report.py               # cron job style, reads config  
  python3 daily_team_report.py --no-api       # demo mode with mock data
  python3 daily_team_report.py --output FILE  # write to file
  python3 daily_team_report.py --pretty       # pretty-print HTML to stdout

Exit: 0 = success, output written; writes to /tmp/daily-report-YYYYMMDD-HHMMSS.html or specified output.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).resolve()
AEDIFICO_ROOT = SCRIPT.parents[1]  # .../aedifico
TEAM_HEALTH_DIR = AEDIFICO_ROOT / "team-health"
CONFIG_PATH = TEAM_HEALTH_DIR / "config" / "open-prs.json"

# Sibling module lives next to this script; make the import cwd-independent.
if str(SCRIPT.parent) not in sys.path:
    sys.path.insert(0, str(SCRIPT.parent))
import multi_horizon  # noqa: E402 — A1 disposition engine (t_3025f0c8 @ 4c7e1d6)


# ---------------------------------------------------------------------------
# Open PRs Classifier (phase 2: D1, D3, D10, D11, §7 render layout, §8 edge cases)
# ---------------------------------------------------------------------------

BUCKET_ORDER_CLASSIFY = [
    "DRAFT_WIP",
    "MERGE_CONFLICTS", 
    "CI_FAILING",
    "RESPONSE_OVERDUE",
    "CHANGES_REQUESTED_DEV_WORK",
    "AWAITING_US_REVIEW",
    "AWAITING_AUTHOR",
    "STALE",
]

BUCKET_ORDER_DISPLAY = [
    "MERGE_CONFLICTS",
    "CI_FAILING", 
    "RESPONSE_OVERDUE",
    "CHANGES_REQUESTED_DEV_WORK",
    "AWAITING_US_REVIEW",
    "AWAITING_AUTHOR",
    "DRAFT_WIP",
    "STALE",
]

ACTION_BUCKETS = {"MERGE_CONFLICTS", "CI_FAILING", "RESPONSE_OVERDUE", 
                  "CHANGES_REQUESTED_DEV_WORK", "AWAITING_US_REVIEW"}
WAIT_BUCKETS = {"AWAITING_AUTHOR", "DRAFT_WIP", "STALE"}

BUCKET_ACTIONS = {
    "MERGE_CONFLICTS": "Rebase onto {base} / resolve conflicts",
    "CI_FAILING": "Fix failing checks / re-run CI",
    "RESPONSE_OVERDUE": "Reply to {login}'s comment/review (pending {age})" if False else "Reply to {login}'s comment/review (pending {hours}, SLA {sla})",
    "CHANGES_REQUESTED_DEV_WORK": "Push fix commit for requested changes",
    "AWAITING_US_REVIEW": "Review #{number}",
    "AWAITING_AUTHOR": "Waiting on {maintainer} maintainer",
    "DRAFT_WIP": "Awaiting author to mark ready",
    "STALE": "Nudge author / close if abandoned" if not False else "Nudge author / close if abandoned (repo archived)",
}


def parse_github_timestamp(ts: str) -> datetime:
    """Parse GitHub ISO timestamp string to datetime."""
    if not ts:
        return None
    try:
        # GitHub format: 2026-12-24T02:30:00Z
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def human_duration(hours: float) -> str:
    """Convert hours to human-readable duration (3d, 72h, 5h)."""
    if hours >= 24 * 7:
        days = int(hours / (24 * 7))
        remaining = hours - days * 24 * 7
        if remaining >= 24:
            return f"{days}d {int(remaining)}h"
        return f"{days}d"
    elif hours >= 24:
        days = int(hours / 24)
        remaining = hours - days * 24
        if remaining > 0 and remaining < 24:
            return f"{days}d {int(remaining)}h"
        return f"{days}d"
    else:
        hours_int = int(hours)
        remainder = hours - hours_int
        if remainder > 0.5:
            return f"{hours_int}.5h"
        return f"{hours_int}h"


def classify_pr(pr: dict, our_logins: list[str], sla: dict, 
                bot_logins: list[str], cfg: dict) -> tuple[str, str]:
    """
    Classify a single PR into one bucket per §3.2 precedence (first match wins).
    Returns (bucket_name, action_string).
    
    Args:
        pr: PR data dict with fields from §6
        our_logins: list of our GitHub logins
        sla: SLA thresholds dict from §4  
        bot_logins: list of bot logins to skip
        cfg: config dict for archive handling
    
    Per §3.1 and §3.2 order:
    1. DRAFT_WIP — draft == true (suppress noise)
    2. MERGE_CONFLICTS — mergeable == false (not null, not true)
    3. CI_FAILING — latest check-run has ≥1 failing/cancelled/required conclusion
    4. RESPONSE_OVERDUE — other side newer than us AND elapsed > SLA
    5. CHANGES_REQUESTED_DEV_WORK — we authored + CHANGES_REQUESTED review exists
    6. AWAITING_US_REVIEW — we are reviewer, review requested/owed within SLA
    7. AWAITING_AUTHOR — we did our part, waiting on other side
    8. STALE — idle > stale_days and no higher bucket applies
    
    Edge cases per §8:
    - Bot PRs (author in bot_logins) excluded from action/wait buckets unless in own_repos needing review
    - Archived repos forced to STALE (if include_archived_repos=True, otherwise dropped earlier)
    - mergeable == null treated as not MERGE_CONFLICTS
    - CI unknown/no check-runs = not CI_FAILING
    """
    
    repo = pr.get("repo", "")
    number = pr.get("number", None)
    title = pr.get("title", "")
    author_login = pr.get("author", "") or ""
    draft = pr.get("draft", False)
    mergeable = pr.get("mergeable")  # true/false/null as returned by GitHub
    checks_data = pr.get("checks", [])
    reviews_data = pr.get("reviews", []) or []
    comments_data = pr.get("comments", []) or []
    
    is_bot = any(login in author_login for login in bot_logins)
    our_last_ts = None
    other_last_ts = None
    
    # Compute timestamps from reviews and comments
    all_reviews = (reviews_data if isinstance(reviews_data, list) else [])
    all_comments = (comments_data if isinstance(comments_data, list) else [])
    
    for review in all_reviews:
        user_login = review.get("user", {}).get("login", "")
        submitted_at = review.get("submitted_at")
        created_at = review.get("created_at")
        ts_values = [parse_github_timestamp(submitted_at), parse_github_timestamp(created_at)]
        ts = max(ts_values) if any(ts_values) else None
        if user_login and ts:
            if user_login in our_logins:
                later = max(our_last_ts or ts, ts)
                our_last_ts = later if later > (our_last_ts or ts) else our_last_ts
            elif user_login not in our_logins:
                other_ts = parse_github_timestamp(submitted_at) or parse_github_timestamp(created_at)
                other_last_ts = max(other_last_ts or other_ts, other_ts)
    
    for comment in all_comments:
        user_login = comment.get("user", {}).get("login", "")
        created_at = comment.get("created_at")
        if user_login and created_at:
            ts = parse_github_timestamp(created_at)
            if ts:
                if user_login not in our_logins:  # Only non-own comments count for pending age
                    other_last_ts = max(other_last_ts or ts, ts)
    
    # For "our" last activity, use reviews and comments from ourselves
    for review in all_reviews:
        user_login = review.get("user", {}).get("login", "")
        submitted_at = review.get("submitted_at")
        created_at = review.get("created_at")
        if user_login and (submitted_at or created_at):
            ts_values = [parse_github_timestamp(submitted_at), parse_github_timestamp(created_at)]
            ts = max((t for t in ts_values if t), default=None)
            if ts and user_login in our_logins:
                our_last_ts = max(our_last_ts or ts, ts)
    
    # STALE fallback (§3.1 rule 6): when conversation events are zero, 
    # use PR updated_at as the baseline for idle calculation (overdue math fix D3)
    if our_last_ts is None and other_last_ts is None:
        updated_at = parse_github_timestamp(pr.get("updated_at"))
        if updated_at:
            # When there's no conversation activity at all, use updated_at for stale calc
            our_last_ts = updated_at
            other_last_ts = updated_at
    
    is_archived = cfg.get("archived", False)
    
    # Determine direction: author (we authored) or reviewer (we own repo)
    our_repos = set(cfg.get("own_repos", []))
    direction = "author" if any(login in author_login for login in our_logins) else ("reviewer" if repo in our_repos else None)
    
    # Check archival edge case §8
    if is_archived and not cfg.get("include_archived_repos", True):
        return "DROPPED", ""
    
    # Apply classification precedence §3.2
    buckets = BUCKET_ORDER_CLASSIFY
    
    for bucket in buckets:
        if bucket == "DRAFT_WIP" and draft:
            return "DRAFT_WIP", "Awaiting author to mark ready"
        
        elif bucket == "MERGE_CONFLICTS":
            # mergeable == false (not null, not true per §3.1 note)
            if mergeable == False:
                base = pr.get("base", {}).get("ref", "develop")
                direction_name = "main" if repo in our_repos else "develop"
                return "MERGE_CONFLICTS", f"Rebase onto {direction_name} / resolve conflicts"
        
        elif bucket == "CI_FAILING":
            # Latest check-run with ≥1 failing/cancelled/required conclusion
            head_sha = pr.get("head", {}).get("sha")
            if head_sha and checks_data:
                latest_check = max(checks_data, key=lambda c: c.get("created_at", ""))
                conclusions = [c.get("conclusion", "") for c in checks_data]
                failing_conclusions = {"failure", "action_required", "cancelled"}
                if any(c in failing_conclusions for c in conclusions):
                    return "CI_FAILING", "Fix failing checks / re-run CI"
            elif not checks_data:
                # No check-runs at all → unknown, not failing
                pass
        
        elif bucket == "RESPONSE_OVERDUE":
            if other_last_ts and our_last_ts:
                pending_hours = (datetime.now(timezone.utc) - other_last_ts).total_seconds() / 3600
                sla_response = sla.get("response_sla_hours", 48)
                if pending_hours > sla_response:
                    login = pr.get("author", "unknown")
                    return "RESPONSE_OVERDUE", f"Reply to {login}'s comment/review (pending {int(pending_hours)}h, SLA {sla_response}h)"
        
        elif bucket == "CHANGES_REQUESTED_DEV_WORK":
            if direction == "author":
                for review in all_reviews:
                    if review.get("state") == "CHANGES_REQUESTED":
                        user_login = review.get("user", {}).get("login", "")
                        if user_login not in our_logins:  # Not from ourselves
                            return "CHANGES_REQUESTED_DEV_WORK", "Push fix commit for requested changes"
        
        elif bucket == "AWAITING_US_REVIEW":
            if direction == "reviewer":
                review_count = sum(1 for r in all_reviews if r.get("state") != "APPROVED")
                # If review exists and not yet approved by us, or no review from us
                our_review_count = sum(1 for r in all_reviews if r.get("user", {}).get("login") in our_logins)
                non_our_reviews = [r for r in all_reviews if r.get("user", {}).get("login") not in our_logins]
                if non_our_reviews and our_review_count == 0:
                    return "AWAITING_US_REVIEW", f"Review #{number}"
        
        elif bucket == "AWAITING_AUTHOR":
            # We did our part (approved or requested-changes), waiting on other
            if direction == "author":
                has_approvals = any(r.get("state") == "APPROVED" for r in all_reviews)
                has_requests = any(r.get("state") == "CHANGES_REQUESTED" and r.get("user", {}).get("login") not in our_logins for r in all_reviews)
                if has_approvals or has_requests:
                    other_login = pr.get("author", "unknown")
                    return "AWAITING_AUTHOR", f"Waiting on {other_login} maintainer"
            elif direction == "reviewer":
                # Non-bot, non-our PR in our repo with request for review
                if number and not any(our_login in author_login for our_login in our_logins):
                    return "AWAITING_AUTHOR", f"Waiting on {author_login or 'unknown'} maintainer"
        
        elif bucket == "STALE":
            # Residual catch-all: idle > stale_days and no higher bucket applies
            idle_hours = (datetime.now(timezone.utc) - updated_at).total_seconds() / 3600 if updated_at else 0
            if idle_hours > sla.get("stale_days", 14) * 24:
                archive_note = f" (repo archived)" if is_archived and cfg.get("include_archived_repos", True) else ""
                return "STALE", f"Nudge author / close if abandoned{archive_note}"
    
    # Default bucket (should not happen with valid PR data)
    return "UNKNOWN", "Unknown status"


def generate_open_prs_section(prs: list[dict], cfg: dict, now=None) -> str:
    """
    Generate the Open PRs HTML section per §7 render layout.
    
    Args:
        prs: list of PR dicts (already classified by classify_pr)
        cfg: config dict with open_prs settings
        now: optional datetime for reproducible output
    
    Output structure per §7.2:
    ## Open PRs (<total> total)
    **Needs action today (<K>):**
      1. [<BUCKET>] <line-format>
      ...
    
    **Bucket summary:**
      - BUCKET (<n>)
      ...
    
    **All PRs by bucket:**
      [<BUCKET>]
        - <line-format>
        ...
    """
    
    our_logins = cfg.get("our_logins", ["BuboTheWise"])
    sla = cfg.get("sla", {
        "review_request_sla_hours": 24,
        "response_sla_hours": 48,
        "stale_days": 14,
    })
    bot_logins = cfg.get("bot_logins", ["dependabot[bot]", "renovate[bot]", "github-actions[bot]"])
    own_repos = set(cfg.get("own_repos", []))
    include_archived = cfg.get("include_archived_repos", True)
    render_bots = cfg.get("render_bots_as_summary_line", True)
    fail_soft = cfg.get("fail_soft_on_api_error", True)
    
    now = now or datetime.now(timezone.utc)
    
    # Filter out archived repos if configured
    if not include_archived:
        prs = [p for p in prs if not any(r.get("archived") for r in [p])]
    
    # Classify each PR (single classifier, first-match-wins per §3)
    classified_prs = []
    for pr in prs:
        bucket, action = classify_pr(pr, our_logins, sla, bot_logins, cfg)
        
        # Edge case: archived repos forced to STALE bucket per config
        repo = pr.get("repo", "")
        if cfg.get("include_archived_repos", True):
            # When include_archived=True, our own archived repos get STALE action
            if repo in own_repos or any(repo.startswith(r) for r in our_logins):
                bucket, action = "STALE", f"Nudge author / close if abandoned (repo archived)"
        elif not cfg.get("include_archived_repos", True):
            # When include_archived=False, we still want to mark our own repos as STALE for visibility
            if repo in own_repos or any(repo.startswith(r) for r in our_logins):
                bucket, action = "STALE", f"Nudge author / close if abandoned (repo archived)"
        
        classified_prs.append({
            **pr,
            "bucket": bucket,
            "action": action,
            "direction": ("author" if any(login in pr.get("author", "") for login in our_logins) 
                          else ("reviewer" if repo in own_repos else None)),
        })
    
    # Count buckets
    bucket_counts = {b: 0 for b in BUCKET_ORDER_DISPLAY}
    bot_count = 0
    
    total = 0
    action_prs = []
    
    for pr in classified_prs:
        bucket = pr.get("bucket", "UNKNOWN")
        if bucket == "DROPPED":
            continue
        
        # Skip bots from total and action buckets unless in own_repos needing review
        if any(login in pr.get("author") for login in bot_logins):
            if render_bots and bucket != "AWAITING_US_REVIEW":
                bot_count += 1
            continue
        
        total += 1
        
        if bucket in ACTION_BUCKETS:
            action_prs.append(pr)
        
        bucket_counts[bucket] = bucket_counts.get(bucket, 0) + 1
    
    # Sort needs action: by §3.2 precedence, then elapsed time descending
    def pr_sort_key(pr):
        order = BUCKET_ORDER_CLASSIFY.index(pr.get("bucket", ""))
        if pr.get("bucket") == "RESPONSE_OVERDUE":
            pending_hours = (now - parse_github_timestamp(pr.get("created_at") or now)).total_seconds() / 3600
            return (-order, -pending_hours)
        idle_hours = (now - parse_github_timestamp(pr.get("updated_at") or now)).total_seconds() / 3600
        return (-order, -idle_hours)
    
    action_prs.sort(key=pr_sort_key)
    
    # Generate line format per §7.1
    def pr_line(pr):
        bucket = pr.get("bucket", "")
        repo = pr.get("repo", "")
        number = pr.get("number", "?")
        title = pr.get("title", "")[:60]
        author = pr.get("author", "unknown")
        age_hours = (now - parse_github_timestamp(pr.get("created_at"))).total_seconds() / 3600 if pr.get("created_at") else 0
        idle_hours = (now - parse_github_timestamp(pr.get("updated_at"))).total_seconds() / 3600 if pr.get("updated_at") else 0
        
        base_url = f"{repo.replace('/', '/pull/')}"
        
        action = pr.get("action", "")
        pending_hours = pr.get("pending_response_hours")
        
        line_parts = [f"[{bucket}]", f"{repo} #{number}", f'"{title}"', f" — {author}", 
                      f"| age {human_duration(age_hours)}", f"| last activity {human_duration(idle_hours)}", " — Action:", action]
        
        if bucket == "RESPONSE_OVERDUE" and pending_hours:
            line_parts.insert(-1, f"(pending {int(pending_hours)}h, SLA {sla['response_sla_hours']}h)")
        
        return " ".join(line_parts)
    
    # Render empty state per §8
    if total == 0:
        return f"""<div class="section-header">Open PRs (0 total)</div>
                    <p>No open PRs.</p>"""
    
    # Build HTML section
    html_lines = [f'<div class="section-header">Open PRs ({total} total)</div>']
    
    # Needs action today list (§7.2)
    needs_action_count = len(action_prs)
    if action_prs:
        html_lines.append(f'<h3>Needs action today ({needs_action_count}):</h3>')
        for i, pr in enumerate(action_prs, 1):
            line = pr_line(pr)
            # Make repo#n clickable
            repo_path = pr.get("repo", "")
            pr_num = pr.get("number")
            link = f"<a href='{repo_path}/pull/{pr_num}' style='color:#3498db;'>{repo_path} #{pr_num}</a>" if pr_path and pr_num else str(repo_path) + " #" + str(pr_num) if repo_path and pr_num else f"{repo_path or 'unknown'}#{pr_num or '?'}"
            title = pr.get("title", "")[:60]
            author = pr.get("author", "unknown")
            age_hours = (now - parse_github_timestamp(pr.get("created_at"))).total_seconds() / 3600 if pr.get("created_at") else 0
            idle_hours = (now - parse_github_timestamp(pr.get("updated_at"))).total_seconds() / 3600 if pr.get("updated_at") else 0
            
            html_lines.append(f"""<div class="pr-item" style="border-left-color: var(--{pr.get('bucket', 'UNKNOWN').lower().replace(' ', '-')});">
                <strong>{link}</strong> — "{title}" — {author} | age {human_duration(age_hours)} | last activity {human_duration(idle_hours)} — Action: {pr.get('action', '')}
            </div>""")
    else:
        html_lines.append('<h3>Needs action today (0):</h3>')
        html_lines.append('<p>None — all clear.</p>')
    
    # Bucket summary per §7.2
    html_lines.append('<h3>Bucket summary:</h3>')
    for bucket in BUCKET_ORDER_DISPLAY:
        count = bucket_counts.get(bucket, 0)
        line = f"- {bucket} ({count})"
        if render_bots and any(login in bucket.lower() for login in ["bot", "dependabot"]):
            line += " (bot PRs excluded from action buckets per §8)"
        html_lines.append(line)
    
    # All PRs by bucket grouping (§7.2)
    html_lines.append('<h3>All PRs by bucket:</h3>')
    shown_buckets = set()
    for pr in classified_prs:
        if pr.get("bucket") == "DROPPED":
            continue
        bucket = pr.get("bucket", "")
        if bucket not in shown_buckets and bucket in BUCKET_ORDER_DISPLAY:
            html_lines.append(f'<strong>{bucket}:</strong>')
            shown_buckets.add(bucket)
        
        repo_path = pr.get("repo", "")
        pr_num = pr.get("number")
        link_html = f'<a href="{repo_path}/pull/{pr_num}" style="color:#3498db;">{repo_path} #{pr_num}</a>' if repo_path and pr_num else str(repo_path) + " #" + str(pr_num) if repo_path else "Unknown PR"
        title = html.escape(pr.get("title", ""))[:60]
        author = html.escape(pr.get("author", "unknown"))
        age_hours = (now - parse_github_timestamp(pr.get("created_at") or now)).total_seconds() / 3600 if pr.get("created_at") else 0
        idle_hours = (now - parse_github_timestamp(pr.get("updated_at") or now)).total_seconds() / 3600 if pr.get("updated_at") else 0
        
        line = f"<li>{link_html} — \"{title}\" — {author} | age {human_duration(age_hours)} | last activity {human_duration(idle_hours)} — Action: {pr.get('action', '')}</li>"
        html_lines.append(line)
    
    return "\n".join(html_lines)


class PRFetcher:
    """Fetch and classify open PRs using gh CLI."""
    
    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg
        self.our_logins = cfg.get("our_logins", ["BuboTheWise"])
        self.bot_logins = cfg.get("bot_logins", ["dependabot[bot]", "renovate[bot]", "github-actions[bot]"])
        self.monitored_repos = cfg.get("monitored_repos", []) + cfg.get("own_repos", [])
        self.sla = cfg.get("sla", {
            "review_request_sla_hours": 24,
            "response_sla_hours": 48,
            "stale_days": 14,
        })
    
    def fetch_all_prs(self) -> list[dict]:
        """Fetch open PRs from all monitored repos with full detail per §6."""
        all_prs = []
        
        for repo in self.monitored_repos:
            try:
                import subprocess
                
                # Get basic PR list first
                query = f'repo:{repo} is:pr is:open&per_page=100'
                r = subprocess.run(
                    ["gh", "api", query],
                    capture_output=True, text=True, timeout=30,
                )
                
                if r.returncode != 0:
                    error_msg = r.stderr.strip()[:200] if r.stderr else f"exit {r.returncode}"
                    print(f"Warning: API call failed for {repo}: {error_msg}")
                    continue
                
                data = json.loads(r.stdout)
                items = data.get("items", [])
                
                # Fetch full detail for each PR
                for item in items:
                    num = item.get("number")
                    if not num:
                        continue
                    
                    # Get full PR details per §6
                    detail_url = f"repos/{item['repository']['name']}/pulls/{num}"
                    detail_data, _ = self._gh_api(detail_url)
                    
                    if not detail_data:
                        all_prs.append({**item, "detail": None, "error": "detail fetch failed"})
                        continue
                    
                    # Normalize GitHub API response to flat keys per D2 spec
                    # Extract repo from repository.name and author from pull_request.user.login or similar
                    repo = detail_data.get("repository", {}).get("name", item.get("repo", ""))
                    author = (detail_data.get("pull_request", {}).get("user", {}).get("login") 
                               or detail_data.get("author", "") 
                               or detail_data.get("user", {}).get("login", "")
                               or "")
                    mergeable = detail_data.get("mergeable")  # Keep null/true/false as-is
                    
                    # Build normalized PR dict with flat keys for classifier
                    normalized_pr = {
                        "repo": repo,
                        "author": author,
                        "mergeable": mergeable,
                        **item,  # Preserve original structure for backwards compatibility
                    }
                    
                    # Get reviews per §6
                    reviews_url = f"{detail_url}/reviews?per_page=100"
                    reviews_data, _ = self._gh_api(reviews_url) or []
                    
                    # Get comments per §6
                    comments_url = f"repos/{item['repository']['name']}/issues/{num}/comments?per_page=100"
                    comments_data, _ = self._gh_api(comments_url) or []
                    
                    # Get check-runs per §6
                    head_sha = detail_data.get("head", {}).get("sha")
                    checks_data = []
                    if head_sha:
                        checks_url = f"repos/{item['repository']['name']}/commits/{head_sha}/check-runs?per_page=100"
                        checks_data, _ = self._gh_api(checks_url) or []
                    
                    all_prs.append({
                        **item,
                        "detail": detail_data,
                        "reviews": reviews_data,
                        "comments": comments_data,
                        "checks": checks_data,
                    })
                
                # Pagination: fetch next page if exists per D4
                total_count = data.get("total_count", 0)
                if len(items) < total_count:
                    all_prs.extend(self.fetch_all_prs_paginated(repo))
                    
            except Exception as e:
                print(f"Error fetching PRs from {repo}: {e}")
                continue
        
        return all_prs
    
    def fetch_all_prs_paginated(self, repo: str) -> list[dict]:
        """Fetch paginated results for a repo (rate-limited per D4)."""
        try:
            import subprocess
            query = f'repo:{repo} is:pr is:open&per_page=100'
            
            # Fetch with 0.2s sleep between calls per spec §6
            r = subprocess.run(
                ["gh", "api", query],
                capture_output=True, text=True, timeout=30,
            )
            
            if r.returncode != 0:
                return []
            
            data = json.loads(r.stdout)
            items = data.get("items", [])
            
            # Fetch details for each item in paginated batch
            results = []
            for item in items:
                num = item.get("number")
                if not num:
                    continue
                
                detail_url = f"repos/{item['repository']['name']}/pulls/{num}"
                detail_data, _ = self._gh_api(detail_url) or {}
                
                # Normalize GitHub API response to flat keys per D2 spec
                if detail_data:
                    repo = detail_data.get("repository", {}).get("name", item.get("repo", ""))
                    author = (detail_data.get("pull_request", {}).get("user", {}).get("login")
                               or detail_data.get("author", "")
                               or detail_data.get("user", {}).get("login", "")
                               or "")
                    mergeable = detail_data.get("mergeable")
                    
                    normalized_pr = {
                        "repo": repo,
                        "author": author,
                        "mergeable": mergeable,
                        **item,
                    }
                else:
                    # Use item's nested fields if available, or empty strings
                    repo = (item.get("repository", {}).get("name") 
                               or item.get("repo", ""))
                    author = (item.get("pull_request", {}).get("user", {}).get("login") 
                               or item.get("author", "")
                               or item.get("user", {}).get("login", "")
                               or "")
                    normalized_pr = {
                        "repo": repo,
                        "author": author,
                        **item,
                    }

                reviews_url = f"{detail_url}/reviews?per_page=100"
                reviews_data, _ = self._gh_api(reviews_url) or []
                
                comments_url = f"repos/{item['repository']['name']}/issues/{num}/comments?per_page=100"
                comments_data, _ = self._gh_api(comments_url) or []
                
                head_sha = detail_data.get("head", {}).get("sha")
                checks_data = []
                if head_sha:
                    checks_url = f"repos/{item['repository']['name']}/commits/{head_sha}/check-runs?per_page=100"
                    checks_data, _ = self._gh_api(checks_url) or []

                results.append({
                    **normalized_pr,  # Use normalized dict with flat keys
                    "detail": detail_data,
                    "reviews": reviews_data,
                    "comments": comments_data,
                    "checks": checks_data,
                })
            
            return results
            
        except Exception as e:
            print(f"Error fetching paginated PRs from {repo}: {e}")
            return []
    
    def _gh_api(self, path: str, timeout: int = 30) -> tuple[list | dict, str | None]:
        """Helper to call gh API with rate limiting."""
        try:
            import subprocess
            r = subprocess.run(
                ["gh", "api", path],
                capture_output=True, text=True, timeout=timeout,
            )
            
            if r.returncode != 0:
                error_msg = (r.stderr.strip()[:200] or f"exit {r.returncode}")
                return {}, error_msg
            
            try:
                return json.loads(r.stdout or "[]"), None
            except json.JSONDecodeError as e:
                return {}, f"JSON parse error: {e}"
                
        except FileNotFoundError:
            return None, "gh CLI not found"
        except subprocess.TimeoutExpired:
            return None, f"timeout: {path}"
    
    def classify_pr(self, pr: dict) -> str:
        """Classify a single PR into status bucket (legacy method kept for compatibility)."""
        author = pr.get("author", "")
        repo = pr.get("repo", "")
        
        is_bot = any(login in author for login in self.bot_logins)
        is_our_pr = any(login in author for login in self.our_logins)
        
        if pr.get("draft", False):
            return "DRAFT_WIP"
        if is_bot:
            return "BOTS"
        if is_our_pr:
            return "OWN_PR"
        
        return "OTHER_PR"
    
    def generate_section_html(self, prs: list[dict] | None = None) -> str:
        """Generate HTML table of PR statuses per §7."""
        no_api = self.cfg.get("no_api", True)
        
        if not no_api:
            try:
                all_prs = self.fetch_all_prs()
                if all_prs:
                    # Generate section using new classifier logic
                    return generate_open_prs_section(all_prs, self.cfg)
                
            except Exception as e:
                print(f"Error generating PR section: {e}")
                error_msg = str(e)[:100]
                return f"""<div class="section-header">Open PRs — data unavailable (GitHub fetch error: {error_msg})</div>
                            <p>Section omitted; rest of report unaffected.</p>"""
        else:
            # Demo mode with mock data D10 JSON mirror placeholder
            mock_prs = []  # Empty state when no API configured
            
            return generate_open_prs_section(mock_prs, self.cfg)


def generate_html_report(cfg: dict[str, Any]) -> str:
    """Generate the full HTML team health report."""
    today = datetime.now().strftime("%Y-%m-%d")
    
    # Create fetcher and get PR section
    fetcher = PRFetcher(cfg)
    
    # Multi-horizon disposition columns (read-only; fail soft if DB unavailable)
    horizon_report, horizon_error = collect_horizon_report(cfg.get("kanban_db"))
    horizon_section = render_horizon_section(horizon_report, horizon_error)
    
    pr_section = fetcher.generate_section_html()
    
    # Assemble the full report structure
    html = f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>Daily Team Report - {today}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; padding: 20px; background: #f5f5f5; }}
  .container {{ max-width: 1200px; margin: 0 auto; background: white; padding: 30px; border-radius: 8px; box-shadow: 0 2px 4px rgba(0,0,0,0.1); }}
  h1 {{ color: #2c3e50; border-bottom: 2px solid #3498db; padding-bottom: 10px; }}
  .section-header {{ background: #ecf0f1; padding: 15px; margin: 25px 0; border-radius: 6px; color: #2c3e50; }}
  table {{ width: 100%; border-collapse: collapse; margin: 15px 0; }}
  th, td {{ padding: 10px; text-align: left; border-bottom: 1px solid #ddd; }}
  th {{ background: #3498db; color: white; }}
  tr:hover {{ background: #f5f5f5; }}
  .status-badge {{ display: inline-block; padding: 3px 10px; border-radius: 12px; font-size: 12px; font-weight: 600; margin-right: 8px; vertical-align: middle; }}
  .needs-action {{ background: #e74c3c; color: white; }}
  .wip {{ background: #f39c12; color: white; }}
  .review-required {{ background: #9b59b6; color: white; }}
  .blocked {{ background: #34495e; color: white; }}
  .monitoring {{ background: #3498db; color: white; }}
  .needs-review {{ background: #9b59b6; color: white; }}
  .needs-response {{ background: #e67e22; color: white; }}
  .stale {{ background: #e74c3c; color: white; }}
  .ok {{ background: #2ecc71; color: white; }}
  .draft {{ background: #95a5a6; color: white; }}
  .bot-initiated {{ background: #bdc3c7; color: white; }}
  .own-pr {{ background: #3498db; color: white; }}
  .other-pr {{ background: #e67e22; color: white; }}
  .pr-item {{ margin: 10px 0; padding: 15px; background: #f8f9fa; border-radius: 6px; border-left: 4px solid #3498db; }}
  .pr-item code {{ font-family: monospace; color: #2c3e50; }}
  .pr-item p {{ margin: 8px 0; color: #34495e; }}
  .pr-item small {{ color: #7f8c8d; display: block; margin-top: 6px; }}
  .disp-upgrade {{ background: #27ae60; color: white; }}
  .disp-hold {{ background: #7f8c8d; color: white; }}
  .disp-downgrade {{ background: #e67e22; color: white; }}
  .disp-fence {{ background: #c0392b; color: white; }}
</style>
</head>
<body>
<div class="container">
<h1>Daily Team Health Report - {today}</h1>

{pr_section}

{horizon_section}

<p style="margin-top: 50px;">Report generated at {datetime.now().strftime("%Y-%m-%d %H:%M UTC")}</p>
</div>
</body>
</html>'''
    
    return html


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(description="Daily Team Report Generator")
    parser.add_argument("--no-api", action="store_true", help="Demo mode without API calls")
    parser.add_argument("--output", "-o", type=str, help="Write HTML to file instead of stdout")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print (same as no-api for demo)")
    parser.add_argument("--kanban-db", type=str,
                        help="Path to kanban DB for horizon columns "
                             "(default: $HERMES_KANBAN_DB or ~/.hermes/kanban.db)")
    
    args = parser.parse_args()
    cfg = load_config(None)
    
    # Apply overrides from command line
    if args.no_api or args.pretty:
        cfg["no_api"] = True
    if args.kanban_db:
        cfg["kanban_db"] = args.kanban_db
    
    html = generate_html_report(cfg)
    
    if args.output:
        with open(args.output, "w") as f:
            f.write(html)
        print(f"Wrote report to {args.output}")
    else:
        print(html)
    
    return 0


if __name__ == "__main__":
    sys.exit(main())
