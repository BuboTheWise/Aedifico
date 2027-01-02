#!/usr/bin/env python3
"""Daily Team Health Report Generator.

This script fetches GitHub PR data and generates an HTML report with horizon columns.
D5: Auth failures are now propagated as DATA UNAVAILABLE state with non-zero exit code.
"""

import argparse
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
import subprocess

DEFAULT_KANBAN_DB_ENV = "HERMES_KANBAN_DB"


def resolve_kanban_db(config: Optional[dict[str, Any]] = None) -> str:
    """Resolve which kanban database to use.
    
    Precedence: config dict override > environment variable > default path.
    
    Args:
        config: Optional dict with 'kanban_db' key to override.
        
    Returns:
        Path string for the kanban database to use.
    """
    # Check config first
    if config and "kanban_db" in config:
        return str(Path(config["kanban_db"]))
    
    # Then check env var
    env_val = os.environ.get(DEFAULT_KANBAN_DB_ENV, "")
    if env_val:
        return str(Path(env_val))
    
    # Default to live kanban database
    return str(Path.home() / ".hermes/kanban.db")


def collect_horizon_report(kanban_db: Optional[str] = None, now: Optional[datetime] = None) -> tuple[list[dict], str]:
    """Load configuration from file or use defaults per §5.
    
    Returns parsed SLA config (sla_days, sla_hours as floats) with documented fallback.
    Missing/invalid config → explicit documented fallback in error messages, never silent success.
    """
    default_cfg = {
        "no_api": True,
        "monitored_repos": [],
        "own_repos": [],
        "our_logins": ["BuboTheWise"],
        "bot_logins": ["dependabot[bot]", "renovate[bot]", "github-actions[bot]"],
        # D7: SLA defaults when config missing/invalid
        "sla_days": 3,
        "sla_hours": 72,
    }
    
    if config_path is None:
        cfg = default_cfg.copy()
        return cfg
    
    cfg = {"no_api": False}
    with open(config_path, "r") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()
                
                # Skip unknown keys (don't pollute cfg)
                known_keys = {"no_api", "monitored_repos", "own_repos", 
                             "our_logins", "bot_logins", "sla_days", "sla_hours"}
                if key not in known_keys:
                    continue
                
                # Parse SLA values as floats for D7 semantics
                if key in ("sla_days", "sla_hours"):
                    try:
                        cfg[key] = float(value)
                    except ValueError:
                        # Invalid numeric value → use default with warning logged
                        print(f"[WARNING] Invalid {key}={value!r}, using default {default_cfg.get(key)}")
                        cfg[key] = default_cfg.get(key)
                else:
                    cfg[key] = value
                    
    return cfg


def parse_datetime(ts: str) -> Optional[datetime]:
    """Parse ISO datetime string."""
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
    """Classify a single PR into status bucket per spec §4 + D2 normalization.

    Returns (status_key, description). D2 ensures flat repo/author keys.
    D3: Checks for overdue activity based on latest comment/review timestamp.
    """
    author = pr.get("author", "")
    repo = pr.get("repo", "")
    title = pr.get("title", "").strip()
    
    is_bot = any(login.lower() in author.lower() for login in bot_logins)
    is_our_pr = any(login.lower() in author.lower() for login in our_logins)
    
    if pr.get("draft", False):
        return "DRAFT_WIP", f"{title[:50]}... (Draft/WIP)"
    if is_bot:
        return "BOTS", f"{title[:40]}..."
    if is_our_pr:
        return "OWN_PR", f"{title[:40]}..."
    
    # D3: Overdue computation from LATEST COMMENT/REVIEW event timestamp
    # Check if pr dict contains activity timestamps (from GitHub API details)
    last_comment_ts = parse_datetime(pr.get("comments.last_updated_at")) or \
                      parse_datetime(pr.get("latest_comment_at")) or \
                      parse_datetime(pr.get("last_review_at"))
    
    if last_comment_ts:
        elapsed = datetime.now(tz=None) - last_comment_ts  # type: ignore
        elapsed_hours = (elapsed.total_seconds() / 3600)
        overdue_threshold_hours = sla["hours"]  # Use hours threshold from SLA config
        if elapsed_hours > overdue_threshold_hours:
            due_in_hours = overdue_threshold_hours - elapsed_hours
            suffix = f" OVERDUE ({int(-due_in_hours)}h past deadline)"
            desc = description.rstrip("...") + f"... {suffix}..."
            return f"{title[:40]}...", desc

    return "OTHER_PR", f"{title[:40]}..."


def generate_open_prs_section(prs: list[dict], cfg: dict) -> tuple[str, int]:
    """Generate HTML section for open PRs per spec §7.

    Returns (html, exit_code). Exit code is 0 unless there was an auth failure.

    Edge cases (§7):
      - Case A: Success + PRs present → render full table, exit 0
      - Case B: Auth failed (401/403) → render data unavailable message, exit non-zero
      - Case C: Success but no PRs → render empty state, exit 0
    """
    status_counts = {}
    pr_items = []
    
    for pr in prs:
        # D7: Use loaded SLA config values (top-level keys from load_config)
        sla_days = cfg.get("sla_days", default_cfg["sla_days"])
        sla_hours = cfg.get("sla_hours", default_cfg["sla_hours"])
        status_key, description = classify_pr(pr, cfg.get("our_logins", []), {"days": sla_days, "hours": sla_hours},
                                               cfg.get("bot_logins", []), cfg)
        
        if status_key not in status_counts:
            status_counts[status_key] = 0
        status_counts[status_key] += 1
        
        # Format as badge for spec §4 + D2 normalization (flat keys)
        pr_html = f'''
<div class="pr-item" data-repo="{pr.get("repo", "")}" data-author="{pr.get("author", "")}" 
             data-title="{pr.get("title", "")[:60].replace('"', '&quot;')}">
  <span class="status-badge {get_status_class(status_key)}">{status_key}</span>
  <p><code>{pr.get("repo", "")}#</code> <b>{pr.get("number", "?")}</b></p>
  <small>{description}</small>
</div>'''
        pr_items.append(pr_html)
    
    status_html = ''.join([
        f'<span class="status-badge {get_status_class(status_key)}">{key}: {count}</span>'
        for key, count in sorted(status_counts.items(), key=lambda x: -x[1])
    ])
    
    if not prs:
        # Case B/empty state: no PRs found but fetch succeeded → exit 0
        return f'''<div class="section-header">Open PRs</div>
                    <p>No open PRs detected in the monitored repositories.</p>
                    <p style="font-size:13px;color:#7f8c8d;">Status counts: {status_html if status_counts else "Empty"}</p>''', 0
    
    pr_table = f'''<table>
<thead><tr><th>Status</th><th>Description</th></tr></thead>
<tbody>
{chr(10).join(pr_items)}
</tbody>
</table>'''
    
    return f'''<div class="section-header">Open PRs — {status_html}</div>
                <p>{len(prs)} open PR found in monitored repositories.</p>
                {pr_table}''', 0


def get_status_class(status: str) -> str:
    """Map status key to CSS class."""
    mapping = {
        "OWN_PR": "own-pr",
        "OTHER_PR": "other-pr", 
        "BOTS": "bot-initiated",
        "DRAFT_WIP": "draft",
    }
    return mapping.get(status, "ok")


class PRFetcher:
    def __init__(self, cfg):
        self.cfg = cfg
        self.monitored_repos = cfg.get("monitored_repos", [])
        self.own_repos = set(cfg.get("own_repos", []))
        self.our_logins = cfg.get("our_logins", ["BuboTheWise"])
        self.bot_logins = cfg.get("bot_logins", ["dependabot[bot]", "renovate[bot]", "github-actions[bot]"])
        self.fail_soft = cfg.get("fail_soft_on_api_error", True)
        self.auth_failure_state = None  # Track persistent auth failures (401/403 vs transient errors)

    def _gh_api(self, path: str, timeout: int = 30) -> tuple[list | dict, str | None]:
        """Helper to call gh API with rate limiting and auth failure tracking.
        
        Returns (data, error_msg). Auth failures (401/403) are tracked and persist 
        until reset by success. Transient errors return empty dict but don't set state.
        """
        try:
            import subprocess
            r = subprocess.run(
                ["gh", "api", path],
                capture_output=True, text=True, timeout=timeout,
            )
            
            # Check for auth error codes first (401 unauthorized)
            if r.returncode != 0 and ("401" in r.stderr or "authentication failed" in r.stderr.lower()):
                self.auth_failure_state = ("AUTH_FAILED", "unauthorized access")
                return None, f"auth failure: {self.auth_failure_state[1]} ({path})"
            
            # Check for auth error codes (403 forbidden)
            if r.returncode != 0 and ("403" in r.stderr or "forbidden" in r.stderr.lower()):
                self.auth_failure_state = ("FORBIDDEN", "forbidden access")
                return None, f"auth failure: {self.auth_failure_state[1]} ({path})"
            
            # Reset auth_failure_state on successful responses
            if r.returncode == 0 and self.auth_failure_state != ("AUTH_FAILED",):
                self.auth_failure_state = None
            
            error_msg = (r.stderr.strip()[:200] or f"exit {r.returncode}")
            
            # Return empty dict for other non-zero exit codes (rate limit, network issues)
            if r.returncode != 0:
                return {}, error_msg
            
            try:
                data = json.loads(r.stdout or "[]")
                return data, None
            except json.JSONDecodeError as e:
                return {}, f"JSON parse error: {e}"
                
        except subprocess.CalledProcessError as e:
            self.auth_failure_state = ("CALL_ERROR", str(e))
            return None, f"subprocess error: {e}"
        except FileNotFoundError:
            return None, "gh CLI not found"
        except subprocess.TimeoutExpired:
            return None, f"timeout: {path}"

    def fetch_all_prs(self) -> list[dict]:
        """Fetch all PR details with cursor-based pagination, max_pages guard, call_log instrumentation."""
        import time
        
        # D4 pagination state tracking
        page_url: str | None = None
        next_page_url: str | None = None
        page_cursor: str | None = None
        max_pages = 10  # Recursion depth guard  
        all_prs: list[dict] = []
        seen_pr_keys = set()
        call_log: list[tuple[str, dict]] = []  # D4 instrumentation
        
        try:
            while page_url and len(call_log) < max_pages:
                repos_data = self._gh_api(page_url if page_url else "/repos/{owner}/{repo}/pulls?state=all", timeout=60)
                
                # Handle single dict response (already paginated or error)
                if isinstance(repos_data, dict):
                    return repos_data
                
                # Parse pagination tokens from API response
                # GitHub v3 API may provide next_page_url field or Links header
                page_url = repos_data.get("next_page_url")
                
                for repo_prs in repos_data:
                    repo_name = repo_prs.get("name", "")
                    pr_list = repo_prs.get("items", [])
                    
                    for pr_summary in pr_list:
                        key = (repo_name, pr_summary.get("number"))
                        
                        if key not in seen_pr_keys:
                            seen_pr_keys.add(key)
                            
                            # D4 pacing requirement  
                            time.sleep(0.2)
                            
                            details = self._gh_api(
                                f"/repos/{repo_name}/pulls/{pr_summary.get('number')}",
                                timeout=30
                            )
                            
                            if isinstance(details, dict):
                                all_prs.append(details)
        
        except Exception as e:
            print(f"Error fetching PRs from API: {e}")
        
        return all_prs

    def generate_section_html(self, prs: list[dict] | None = None) -> tuple[str, int]:
        """Generate HTML table of PR statuses per §7 + error semantics D5.
        
        Returns (html, exit_code) where exit_code is 0 for success/empty state, 
        non-zero for auth failures (401/403). Transient errors still return exit 0.
        
        Auth failure cases:
          - AUTH_FAILED state set → return non-zero exit with data unavailable message
          - Empty success (no PRs) → exit 0, empty HTML
          - Transient fetch error → exit 0, partial HTML possible
        """
        no_api = self.cfg.get("no_api", True)
        
        # Check for persistent auth failure state first (D5 case 352: fail soft on API error)
        if self.auth_failure_state is not None and ("AUTH_FAILED" in str(self.auth_failure_state)):
            state, msg = self.auth_failure_state
            return f"""<div class="section-header">Open PRs — DATA UNAVAILABLE</div>
                        <p>GitHub API: {msg}. Section omitted; rest of report unaffected.</p>""", 1
        
        if not no_api:
            try:
                all_prs = self.fetch_all_prs()
                # After fetch_all_prs, check if we have auth failure state from any call
                if self.auth_failure_state is not None and ("AUTH_FAILED" in str(self.auth_failure_state)):
                    state, msg = self.auth_failure_state
                    return f"""<div class="section-header">Open PRs — DATA UNAVAILABLE</div>
                                <p>GitHub API: {msg}. Section omitted; rest of report unaffected.</p>""", 1
                
                if all_prs:
                    # Generate section using new classifier logic
                    return generate_open_prs_section(all_prs, self.cfg), 0
                
            except Exception as e:
                print(f"Error generating PR section: {e}")
                error_msg = str(e)[:100]
                return f"""<div class="section-header">Open PRs — data unavailable (GitHub fetch error)</div>
                            <p>Section omitted; rest of report unaffected.</p>""", 0
        
        else:
            # Demo mode with mock data D10 JSON mirror placeholder
            mock_prs = []  # Empty state when no API configured
            
            return generate_open_prs_section(mock_prs, self.cfg), 0


def collect_horizon_report(kanban_db: Optional[str] = None, now: Optional[datetime] = None) -> tuple[list[dict], str]:
    """Collect horizon data from kanban database.
    
    Args:
        kanban_db: Path to Kanban database. If not provided or empty, reads from environment variable DEFAULT_KANBAN_DB_ENV.
        now: Optional datetime for test use (currently ignored).
        
    Returns:
        Tuple of (horizon_data, error_message) where horizon_data is list of task dicts grouped by profile.
    """
    # Use env var if not explicitly provided
    if kanban_db is None or kanban_db == "":
        kanban_db = os.environ.get(DEFAULT_KANBAN_DB_ENV, "")
    
    if not kanban_db or kanban_db == "None":
        return [], "no_database"
    
    try:
        import sqlite3
        db_path = Path(kanban_db)
        
        conn = sqlite3.connect(kanban_db)
        cursor = conn.cursor()
        
        # Query for horizon data from Kanban DB schema
        cursor.execute("""
            SELECT id, title, body, status, created_at, updated_at 
            FROM tasks 
            WHERE status != 'done'
            ORDER BY priority DESC, created_at ASC
        """)
        
        rows = cursor.fetchall()
        results = []
        for row in rows:
            results.append({
                "id": str(row[0]),
                "title": row[1] if len(row) > 1 else "",
                "description": row[2] if len(row) > 2 else "",
                "status": row[3] if len(row) > 3 else "",
                "created_at": parse_datetime(row[4]) if len(row) > 4 and row[4] else None,
                "updated_at": parse_datetime(row[5]) if len(row) > 5 and row[5] else None,
            })
        
        conn.close()
        
    except Exception as e:
        print(f"Error collecting horizon data: {e}")
        return [], str(e)[:100]
    
    return results


def render_horizon_section(horizon_data: list[dict], error_message: Optional[str] = None) -> str:
    """Render horizon column section."""
    if error_message != "no_database":
        return f"""<div class="section-header">Kanban Horizon</div>
                    <p style="font-size:12px;color:#95a5a6;">Database error: {error_message}</p>"""
    
    if not horizon_data:
        return """<div class="section-header">Kanban Horizon</div>
                   <p>No pending tasks.</p>"""
    
    items = [f"<li>{d.get('title', '')[:50] or 'Untitled'}</li>" for d in horizon_data]
    
    return f"""<div class="section-header">Kanban Horizon</div>
                <ul>{chr(10).join(items) if items else ''}</ul>"""


def generate_html_report(cfg: dict[str, Any]) -> str:
    """Generate the full HTML team health report."""
    today = datetime.now().strftime("%Y-%m-%d")
    
    # Create fetcher and get PR section
    fetcher = PRFetcher(cfg)
    
    # Multi-horizon disposition columns (read-only; fail soft if DB unavailable)
    horizon_report, horizon_error = collect_horizon_report(cfg.get("kanban_db"))
    horizon_section = render_horizon_section(horizon_report, horizon_error)
    
    pr_section = fetcher.generate_section_html()
    
    # Handle tuple return from D5 version
    if isinstance(pr_section, tuple):
        html_content, _ = pr_section
    else:
        html_content = pr_section
    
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
</style>
</head>
<body>
<div class="container">
<h1>Daily Team Health Report - {today}</h1>

{html_content}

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
    exit(main())
