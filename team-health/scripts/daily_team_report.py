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
import sys
from datetime import datetime, timezone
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


def load_config(explicit_path: str | None) -> dict[str, Any]:
    """Load open_prs config from JSON or use defaults."""
    candidates = []
    if explicit_path:
        candidates.append(Path(explicit_path).expanduser())
    # Look in profile install location for repos.json
    repo_config_path = AEDIFICO_ROOT / "team-health" / "config" / "open-prs.json"
    candidates.append(repo_config_path)
    # Fallback: default profile skill directory
    candidates.append(Path.home() / ".hermes" / "skills" / "open-pr-fetcher" / "config" / "repos.json")

    for path in candidates:
        try:
            if path.exists():
                with open(path) as f:
                    cfg = json.load(f)
                return cfg or {}
        except (json.JSONDecodeError, OSError):
            continue
    
    # Return defaults when no config exists
    return {
        "our_logins": ["BuboTheWise"],
        "monitored_repos": ["NousResearch/hermes-agent", "MemPalace/mempalace"],
        "own_repos": [
            "BuboTheWise/Aedifico",
            "BuboTheWise/Polygraph",
            "BuboTheWise/Pithos",
            "BuboTheWise/MemChorus",
            "BuboTheWise/VoidScanner",
        ],
        "sla": {
            "review_request_sla_hours": 24,
            "response_sla_hours": 48,
            "stale_days": 14,
        },
        "bot_logins": ["dependabot[bot]", "renovate[bot]", "github-actions[bot]"],
        "include_archived_repos": True,
        "fail_soft_on_api_error": True,
    }


# ---------------------------------------------------------------------------
# Multi-horizon disposition columns (multi_horizon module, A1)
# ---------------------------------------------------------------------------

DEFAULT_KANBAN_DB_ENV = "HERMES_KANBAN_DB"
DISPOSITION_STYLES = {
    "upgrade": ("disp-upgrade", "UPGRADE"),
    "hold": ("disp-hold", "HOLD"),
    "downgrade": ("disp-downgrade", "DOWNGRADE"),
    "fence": ("disp-fence", "FENCE"),
}


def _badge(disposition: str) -> str:
    cls, label = DISPOSITION_STYLES.get(disposition, ("disp-hold", disposition.upper()))
    return f'<span class="status-badge {cls}">{label}</span>'


def resolve_kanban_db(cfg: dict[str, Any] | None = None) -> Path:
    """Locate the kanban store: cfg override > $HERMES_KANBAN_DB > ~/.hermes/kanban.db."""
    if cfg and cfg.get("kanban_db"):
        return Path(str(cfg["kanban_db"])).expanduser()
    env = os.environ.get(DEFAULT_KANBAN_DB_ENV)
    if env:
        return Path(env).expanduser()
    return Path.home() / ".hermes" / "kanban.db"


def collect_horizon_report(kanban_db: str | Path | None = None, now=None):
    """Build a READ-ONLY multi-horizon snapshot for the report.

    Uses multi_horizon.build_report() (pure: windows, asymmetric gate,
    in-memory cadence) instead of run_cycle(), which persists cadence state —
    the nightly report must never mutate shared state. Returns
    (report, error); on any failure report is None and error explains why so
    the rest of the report degrades gracefully instead of crashing.
    """
    db = Path(kanban_db) if kanban_db else resolve_kanban_db()
    try:
        con = multi_horizon.connect(db)
    except Exception as exc:  # fail soft: bad path, missing file, unreadable DB
        return None, f"{type(exc).__name__}: cannot open kanban DB at {db}"
    try:
        report = multi_horizon.build_report(
            con, now or datetime.now(timezone.utc),
            {"version": 1, "profiles": {}},  # in-memory only; never saved
            multi_horizon.DEFAULT_CHAOS_BUDGET,
        )
        return report, ""
    except Exception as exc:
        return None, f"{type(exc).__name__}: horizon evaluation failed ({exc})"
    finally:
        con.close()


def render_horizon_section(report: dict | None, error: str = "") -> str:
    """Render the Multi-Horizon Disposition section (fast/medium/slow columns)."""
    header = '<div class="section-header">Multi-Horizon Disposition</div>'

    if report is None:
        note = error or "horizon data unavailable"
        return (f'{header}<p style="color:#c0392b;">⚠ {html.escape(note)}'
                f' — horizon columns omitted; rest of the report is unaffected.</p>')

    rows = report.get("profiles") or []
    if not rows:
        return f'{header}<p>No profiles with recorded runs in the kanban store yet.</p>'

    hours = report.get("windows_hours") or multi_horizon.WINDOW_HOURS
    head_cols = "".join(
        f"<th>{h.capitalize()} ({hours[h]}h)</th>" for h in multi_horizon.HORIZONS)

    body_rows = []
    for row in rows:
        cells = [f'<td><strong>{html.escape(str(row["profile"]))}</strong></td>']
        for h in multi_horizon.HORIZONS:
            ev = row["evaluations"][h]
            w = row["windows"][h]
            stats = (f"{w['runs']} runs · first-pass {w['first_pass_rate']:.0%} · "
                     f"rework {w['rework_rate']:.0%}")
            reasons = " | ".join(html.escape(r) for r in ev["reasons"])
            cells.append(
                f'<td style="text-align:center;" title="{reasons}">'
                f'{_badge(ev["disposition"])}<br><small>{stats}</small></td>')
        supported = ", ".join(html.escape(s) for s in row["supported_by"]) or "—"
        cells.append(
            f'<td style="text-align:center;">{_badge(row["disposition"])}'
            f'<br><small>by: {supported}</small></td>')
        tripwire = "🔔" if row.get("tripwire") else "—"
        cells.append(f'<td style="text-align:center;">{tripwire}</td>')
        next_h = row.get("cadence", {}).get("interval_hours", "?")
        cells.append(f'<td style="text-align:center;">{next_h}h</td>')
        body_rows.append("<tr>" + "".join(cells) + "</tr>")

    proposals = report.get("proposals") or {}

    def _names(items):
        return ", ".join(
            f'{html.escape(str(p["profile"]))} ({p["disposition"]})' for p in items) or "none"

    foot = (f'<p><small>Chaos budget {proposals.get("budget", "?")}: '
            f'{_names(proposals.get("emit") or [])} emitted; '
            f'{_names(proposals.get("batched_to_slow") or [])} batched to slow horizon. '
            f'Upgrades require slow-window evidence (asymmetric-authority gate).</small></p>')

    return f'''{header}
<table>
  <tr><th>Profile</th>{head_cols}<th>Final</th><th>Tripwire</th><th>Next check</th></tr>
  {''.join(body_rows)}
</table>
{foot}'''


class PRFetcher:
    """Fetch and classify open PRs using gh CLI."""
    
    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg
        self.our_logins = cfg.get("our_logins", [])
        self.bot_logins = cfg.get("bot_logins", [])
        self.monitored_repos = cfg.get("monitored_repos", []) + cfg.get("own_repos", [])
        self.sla = cfg.get("sla", {
            "review_request_sla_hours": 24,
            "response_sla_hours": 48,
            "stale_days": 14,
        })
    
    def fetch_all_prs(self) -> list[dict]:
        """Fetch open PRs from all monitored repos."""
        all_prs = []
        
        for repo in self.monitored_repos:
            try:
                import subprocess
                # Use gh api search/issues for pagination safety
                query = f'repo:{repo} is:pr is:open&per_page=100'
                r = subprocess.run(
                    ["gh", "api", query],
                    capture_output=True, text=True, timeout=30,
                )
                
                if r.returncode != 0:
                    print(f"Warning: API call failed for {repo}: {r.stderr.strip()[:200]}")
                    continue
                
                data = json.loads(r.stdout)
                items = data.get("items", [])
                
                for item in items:
                    all_prs.append({
                        "repo": repo,
                        "number": item.get("number"),
                        "title": item.get("title"),
                        "author": item.get("user", {}).get("login") or "",
                        "state": "open",
                        "created_at": item.get("created_at"),
                        "updated_at": item.get("updated_at"),
                        "draft": item.get("draft", False),
                    })
                    
            except Exception as e:
                print(f"Error fetching PRs from {repo}: {e}")
                continue
        
        return all_prs
    
    def classify_pr(self, pr: dict) -> str:
        """Classify a single PR into status bucket."""
        # Check for merge conflicts or review decisions first (from detailed API call)
        # For now, use simple heuristics
        
        author = pr.get("author", "")
        repo = pr.get("repo", "")
        
        is_bot = any(login in author for login in self.bot_logins)
        is_our_pr = any(login in author for login in self.our_logins) and "BuboTheWise" not in repo
        
        # Create a simplified classifier (real one would need detailed PR API calls)
        if pr.get("draft", False):
            return "draft"
        
        if is_bot:
            return "bot-initiated"
        
        if is_our_pr:
            return "own-pr"
        
        return "other-pr"
    
    def generate_section_html(self, prs: list[dict] | None = None) -> str:
        """Generate HTML table of PR statuses."""
        if not self.cfg.get("no_api", True):
            try:
                # Try to fetch real data
                import subprocess
                
                def gh_api(path, timeout=30):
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
                        error_msg = (r.stderr.strip()[:200] or f"exit {r.returncode}")
                        return {}, f"API error: {error_msg}"
                    
                    try:
                        return json.loads(r.stdout or "[]"), None
                    except json.JSONDecodeError as e:
                        return {}, f"JSON parse error: {e}"
                
                def search_issues_paginated(repo, author=None):
                    if not author:
                        return []
                    query = f'repo:{repo} is:pr is:open'
                    # Get first page to check total_count
                    data, err = gh_api(f'search/issues?q={query}&per_page=100')
                    
                    if not data or "items" not in data:
                        return []
                    
                    items = data.get("items", [])
                    total_count = data.get("total_count", len(items))
                    pr_details = []
                    
                    for item in items:
                        num = item.get("number")
                        if num is None:
                            continue
                        
                        # Get full PR details
                        detail_url = f"repos/{item['repository']['name']}/pulls/{num}"
                        detail_data, _ = gh_api(detail_url)
                        
                        if not detail_data:
                            pr_details.append({**item, "error": "detail fetch failed"})
                            continue
                        
                        reviews_url = f"{detail_url}/reviews?per_page=100"
                        reviews_data, _ = gh_api(reviews_url)
                        
                        comments_url = f"repos/{item['repository']['name']}/issues/{num}/comments?per_page=100"
                        comments_data, _ = gh_api(comments_url)
                        
                        head_sha = detail_data.get("head", {}).get("sha")
                        checks_data = []
                        if head_sha:
                            checks_url = f"repos/{item['repository']['name']}/commits/{head_sha}/check-runs?per_page=100"
                            checks_data, _ = gh_api(checks_url)
                        
                        pr_details.append({
                            **item,
                            "detail": detail_data,
                            "reviews": reviews_data or [],
                            "comments": comments_data or [],
                            "checks": checks_data or [],
                        })
                    
                    return pr_details
                
                def classify_pr(pr):
                    author = pr.get("author", "")
                    repo = pr.get("repo", "")
                    
                    is_bot = any(login in author for login in self.bot_logins)
                    is_our_pr = any(login in author for login in self.our_logins)
                    
                    if pr.get("draft", False):
                        return "draft"
                    if is_bot:
                        return "bot-initiated"
                    if is_our_pr:
                        # For our PRs, check staleness (would need time since last action)
                        return "own-pr"
                    
                    return "other-pr"
                
                all_prs = []
                for repo in self.monitored_repos:
                    items = search_issues_paginated(repo, author=self.our_logins[0] if self.our_logins else None)
                    all_prs.extend(items)
                
                # Generate HTML table from PR list
                if not all_prs:
                    return f'''<div class="section-header">Open PRs</div>
                        <p>No open PRs found.</p>'''
                
                needs_action = [p for p in all_prs if classify_pr(p) == "own-pr"]
                
                html_lines = ['<div class="section-header">Open PRs</div>']
                html_lines.append(f'<p><strong>{len(all_prs)} open PRs total.</strong></p>')
                
                # Show needs action first
                if needs_action:
                    html_lines.append('<h3>Needs Action Today</h3>')
                    for pr in sorted(needs_action, key=lambda x: x.get("created_at") or "", reverse=True):
                        title = pr.get("title", "Untitled")[:80]
                        created = pr.get("created_at", "")[:10] if pr.get("created_at") else ""
                        html_lines.append(f'''<div class="pr-item" data-status="needs-action">
                            <span class="status-badge needs-action">Needs Action</span>
                            <code><a href="{repo}/pull/{pr.get('number')}">{repo}#{pr.get('number')}</a></code>
                            <p>{title}</p>
                            <small>by {pr.get('author', 'unknown')} | created {created}</small>
                        </div>''')
                
                html_lines.append('<h3>Open PRs by Status</h3>')
                
                # Group remaining PRs by status
                groups = {}
                for pr in all_prs:
                    if pr.get("error"):
                        continue
                    status = classify_pr(pr)
                    if status not in groups:
                        groups[status] = []
                    groups[status].append(pr)
                
                # Sort by priority: own-pr, draft, bot-initiated, other-pr
                for status in ["own-pr", "draft", "bot-initiated", "other-pr"]:
                    if status not in groups:
                        continue
                    
                    html_lines.append(f'<h4>{status.replace("-", " ").title()}</h4>')
                    
                    # Use safe HTML generation for each PR in this group  
                    status_name = status.replace("-", " ")
                    for pr in groups[status]:
                        title = pr.get("title", "Untitled")[:80]
                        created = pr.get("created_at", "")[:10] if pr.get("created_at") else ""
                        
                        # Get repo path from PR or use placeholder  
                        repo_path = (pr.get("repo") or "").replace("/", "/")
                        pr_num = str(pr.get("number") or "unknown")
                        link_href = f"{repo_path}/pull/{pr_num}" if pr_num else "#"
                        
                        status_badge_class = status.replace("-", "-").replace(" ", "-")
                        
                        html_lines.append(f'''<div class="pr-item" data-status="{status}">
                            <span class="status-badge {status_badge_class}">Need to handle this</span>
                            <code><a href="{link_href}">{repo_path or 'unknown-repo'}/#{pr_num}</a></code>
                            <p>{title}</p>
                            <small>by {pr.get('author', 'unknown')} | created {created}</small>
                        </div>''')
                    
                
                html_lines.append('<h3>Summary</h3>')
                
                # Count stats
                status_counts = {}
                for pr in all_prs:
                    if pr.get("error"):
                        continue
                    status = classify_pr(pr)
                    status_counts[status] = status_counts.get(status, 0) + 1
                
                html_lines.append(f'<p>Total open PRs: {len(all_prs)}</p>')
                for status, count in sorted(status_counts.items()):
                    html_lines.append(f'<p>{status}: {count}</p>')
                
                return "\n".join(html_lines)
                
            except Exception as e:
                print(f"Error generating PR section: {e}")
                return f'''<div class="section-header">Open PRs</div>
                        <p>Error fetching PR data: {e}. Section omitted.</p>'''
        
        else:
            # Demo mode with mock data
            mock_prs = [
                {"repo": "BuboTheWise/Aedifico", "number": 42, "title": "Add Open PR status tracking feature", "author": "BuboTheWise", "created_at": "2026-12-15"},
                {"repo": "MemPalace/mempalace", "number": 1337, "title": "Improve memory palace indexing", "author": "Nyarlathotep", "created_at": "2026-12-18"},
            ]
            
            return f'''<div class="section-header">Open PRs</div>
                        <p>Demo mode (no API configured). Showing {len(mock_prs)} mock PRs.</p>'''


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
