#!/usr/bin/env python3
"""Dynamic GitHub account sweep — discovers what to monitor, no hardcoded repos.

Designed for Hermes Agent Aedifico. Discovers monitored repos dynamically from:
1. Open PRs authored by BuboTheWise
2. Open issues authored by BuboTheWise  
3. Repos we own (NousResearch org)

Catches what gh notifications misses: issue comments where we weren't @mentioned.
"""

import subprocess, json, sys, argparse, datetime, os, re, hashlib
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



def gh_cli(*args):
    """Run a gh CLI command and return stdout as string."""
    cmd = ['gh'] + list(args)
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        stderr = result.stderr.strip()
        # Only print errors for unexpected failures (not rate limits, etc.)
        if 'rate limit' not in stderr.lower():
            pass  # Silent on rate limits to avoid noise
        return None
    return result.stdout


def gh_api(url, method='GET', **kwargs):
    """Make a gh API call and return parsed JSON."""
    cmd = ['gh', 'api', url, '-H', 'Accept: application/vnd.github+json']
    if method != 'GET':
        cmd.extend(['--method', method])
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        return None
    try:
        return json.loads(result.stdout) if result.stdout.strip() else []
    except json.JSONDecodeError:
        return result.stdout


def get_open_prs_by_author(author):
    """Find all open PRs authored by this user across any repo."""
    output = gh_cli('search', 'prs', '--author', author, '--state', 'open',
                   '--limit', '50', '--json', 'number,title,url,repository,state')
    if not output:
        return []
    return json.loads(output)[:20]


def get_open_issues_by_author(author):
    """Find all open issues authored by this user across any repo."""
    output = gh_cli('search', 'issues', '--author', author, '--state', 'open',
                   '--limit', '50',
                   '--json', 'number,title,url,repository,state')
    if not output:
        return []
    return json.loads(output)[:20]


def get_notifications():
    """Get notifications via gh API (since our gh version doesn't have the command)."""
    data = gh_api('/notifications')
    if not data or not isinstance(data, list):
        return []
    
    # Filter by comment reason and age
    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=24)
    recent = []
    
    for n in data:
        if not isinstance(n, dict):
            continue
        updated = n.get('updated_at', '')
        if updated:
            try:
                updated_dt = datetime.datetime.fromisoformat(updated.replace('Z', '+00:00'))
                if updated_dt > cutoff:
                    repo_info = n.get('repository')
                    if isinstance(repo_info, dict):
                        repo_name = repo_info.get('full_name', '?')
                    elif isinstance(repo_info, str):
                        repo_name = repo_info
                    else:
                        repo_name = '?'
                    
                    subject = n.get('subject') or {}
                    title = subject.get('title', '?') if isinstance(subject, dict) else '?'
                    
                    recent.append({
                        'id': n.get('id', ''),
                        'repo': repo_name,
                        'title': str(title)[:60],
                        'url': n.get('url', '?'),
                        'updated': updated,
                        'reason': n.get('reason', ''),
                        'unread': bool(n.get('unread', False))
                    })
            except (ValueError, TypeError):
                pass
    
    return recent[:30]


def discover_monitored_repos():
    """Discover repos we care about from our open PRs and issues.
    
    Dynamic discovery — no hardcoded orgs. We monitor whatever repo 
    has an open PR by us or where someone opened an issue referencing us.
    """
    repos = set()
    
    # 1. All repos with our open PRs
    prs = get_open_prs_by_author('BuboTheWise')
    for p in (prs or []):
        repo = p.get('repository', {})
        if isinstance(repo, dict) and 'full_name' in repo:
            repos.add(repo['full_name'])
        elif isinstance(repo, str):
            repos.add(repo)
    
    # 2. Repos from our open issues (for context awareness)
    issues = get_open_issues_by_author('BuboTheWise')
    for i in (issues or []):
        repo = i.get('repository', {})
        if isinstance(repo, dict) and 'full_name' in repo:
            repos.add(repo['full_name'])
        elif isinstance(repo, str):
            repos.add(repo)
    
    # 3. Add NousResearch repos (we own these, always need to watch for feedback)
    try:
        nr_repos = gh_api('/orgs/NousResearch/repos?per_page=100', 'GET')
        if nr_repos and isinstance(nr_repos, list):
            for r in nr_repos:
                name = r.get('full_name', '')
                if name and not r.get('archived', False):
                    repos.add(name)
    except:
        pass
    
    return sorted(repos)


# ── PR categorization helpers ───────────────────────────────────────────

def _discover_our_repos():
    """Fetch BuboTheWise-owned repos from GitHub API (authoritative source).

    Returns (repo_set, org_names) — full repo names set and top-level orgs.
    """
    our_repos = set()
    our_orgs = {'BuboTheWise'}
    try:
        data = gh_api('/users/BuboTheWise/repos?per_page=100&type=owner')
        if data and isinstance(data, list):
            for r in (data or []):
                name = r.get('full_name', '')
                if name:
                    our_repos.add(name)
    except Exception:
        pass
    return our_repos, our_orgs


def _classify_repo(full_name, our_repos):
    """Classify a repo as 'our' or external.

    Returns one of: 'own', 'external_org', 'unknown'.
    Also returns the owner/organization string for display grouping.
    """
    if full_name in our_repos:
        return 'own', full_name.split('/')[0]

    parts = full_name.split('/')
    if len(parts) >= 2:
        org = parts[0]
        # Check against NousResearch and other known monitored orgs
        return 'external_org', org

    return 'unknown', full_name


def _parse_search_prs_output(text):
    """Parse the tab-separated gh search prs output.

    Format: repo\\tPR_num\\tstate\\ttitle\\tlabels\\tupdated_at
    Returns list of dicts with keys: repo, number, state, title, updated.
    """
    results = []
    if not text or not text.strip():
        return results

    for line in text.strip().split('\n'):
        parts = line.split('\t')
        if len(parts) < 6:
            continue
        try:
            results.append({
                'repo': parts[0],
                'number': int(parts[1]),
                'state': parts[2],
                'title': parts[3][:80],
                'url': f"https://github.com/{parts[0]}/pull/{parts[1]}",
                'updated': parts[5],
            })
        except (ValueError, IndexError):
            continue

    return results


def _fetch_merged_states_for_prs(repo_name, pr_numbers):
    """For a given repo and list of PR numbers, determine which are merged vs closed-not-merged.

    Uses gh API to get the pull request state since 'state' in search output
    only shows open/closed (closed includes merged).
    Returns dict: pr_number -> 'merged' | 'closed'
    """
    states = {}
    for pr_num in pr_numbers:
        try:
            api_url = f'/repos/{repo_name}/pulls/{pr_num}'
            data = gh_api(api_url)
            if data and isinstance(data, dict):
                merged_at = data.get('merged_at')
                if merged_at:
                    states[pr_num] = 'merged'
                else:
                    states[pr_num] = 'closed'
            else:
                states[pr_num] = 'closed'  # Default conservative assumption
        except Exception:
            states[pr_num] = 'closed'
    return states


# ── PR scanning functions ───────────────────────────────────────────────

def scan_3rd_party_prs():
    """Scan open PRs by BuboTheWise and categorize into our repos vs external orgs.

    PR-1: Separate open and closed counts
    PR-4: Categorize by repository owner/organization
    
    Returns structured dict:
    {
        'open': {
            'total': N,
            'our_repos_count': X,
            'external_orgs': {'org_name': [list of PR dicts]},  # per-org grouping
            'external_total': Y,
        },
        'our_open_by_repo': {BuboTheWise/repo: [PR dict list]},
    }
    """
    our_repos, our_orgs = _discover_our_repos()

    # Get all open PRs
    output = gh_cli('search', 'prs', '--author', 'BuboTheWise', '--state', 'open',
                    '--limit', '50')
    raw_prs = _parse_search_prs_output(output) if output else []

    result = {
        'open': {'total': 0, 'our_repos_count': 0, 'external_orgs': {}, 'external_total': 0},
        'our_open_by_repo': {},
        'external_open_by_repo': {},
    }

    our_items = []
    external_by_org = {}
    external_by_repo = {}

    for pr in raw_prs:
        repo_name = pr['repo']
        classification, org_or_repo = _classify_repo(repo_name, our_repos)

        if classification == 'own':
            our_items.append(pr)
            result['our_open_by_repo'].setdefault(org_or_repo.split('/')[0], {}).setdefault(
                repo_name, []
            ).append({
                'number': pr['number'],
                'title': pr['title'],
                'url': pr['url'],
                'updated': pr['updated'],
            })
        else:
            external_by_org.setdefault(org_or_repo, []).append(pr)
            external_by_repo.setdefault(repo_name, []).append({
                'number': pr['number'],
                'title': pr['title'],
                'url': pr['url'],
                'updated': pr['updated'],
            })

    # Build summary counts
    for org, items in external_by_org.items():
        result['open']['external_orgs'][org] = [
            {'number': i['number'], 'title': i['title'][:80], 'url': i['url']}
            for i in items
        ]

    # Re-organize our repos by repo name for cleaner output
    our_by_repo = {}
    for pr in our_items:
        our_by_repo.setdefault(pr['repo'], []).append({
            'number': pr['number'],
            'title': pr['title'],
            'url': pr['url'],
            'updated': pr['updated'],
        })

    result['our_open_by_repo'] = our_by_repo
    result['external_open_by_repo'] = external_by_repo
    result['open']['total'] = len(raw_prs)
    result['open']['our_repos_count'] = len(our_items)
    result['open']['external_total'] = sum(len(v) for v in external_by_org.values())

    return result


def scan_closed_merged_prs():
    """Count merged vs closed-not-merged PRs for our repos.

    PR-5: Count merged PRs separately from closed-but-not-merged.

    Returns structured dict:
    {
        'our': {'total_closed': N, 'merged': M, 'closed_not_merged': N-M},
        'external': {'total_closed': N, 'merged_by_org': {'org': count}},
    }
    """
    our_repos, our_orgs = _discover_our_repos()

    # Query both states — 'closed' excludes merged PRs (they show as state=merged)
    output_closed = gh_cli('search', 'prs', '--author', 'BuboTheWise', '--state', 'closed',
                           '--limit', '50')
    output_merged = gh_cli('search', 'prs', '--author', 'BuboTheWise', '--state', 'merged',
                           '--limit', '50')
    
    raw_prs_closed = _parse_search_prs_output(output_closed) if output_closed else []
    raw_prs_merged = _parse_search_prs_output(output_merged) if output_merged else []
    
    # Merge: closed + merged lists, with state tag from search output
    raw_prs = [dict(pr, state='closed') for pr in raw_prs_closed] + \
              [dict(pr, state='merged') for pr in raw_prs_merged]

    result = {
        'our': {'total_closed': 0, 'merged': 0, 'closed_not_merged': 0},
        'external': {'total_closed': 0, 'merged_by_org': {}, 'closed_not_merged_by_org': {}},
        'closed_external_by_repo': {},
    }

    our_closed = []
    external_by_org = {}

    for pr in raw_prs:
        repo_name = pr['repo']
        classification, org_or_repo = _classify_repo(repo_name, our_repos)

        if classification == 'own':
            our_closed.append(pr)
        else:
            external_by_org.setdefault(org_or_repo, []).append(pr)

    # Determine merged vs closed-not-merged for our PRs by querying API per repo
    repos_to_check = {}
    for pr in our_closed:
        repo_name = pr['repo']
        repos_to_check.setdefault(repo_name, []).append(pr)

    for repo_name, prs_in_repo in repos_to_check.items():
        numbers = [p['number'] for p in prs_in_repo]
        if numbers:
            merged_states = _fetch_merged_states_for_prs(repo_name, numbers)
            for pr in prs_in_repo:
                api_state = merged_states.get(pr['number'], 'closed')
                if api_state == 'merged':
                    result['our']['merged'] += 1
                else:
                    result['our']['closed_not_merged'] += 1
    result['our']['total_closed'] = len(our_closed)

    # External PRs — same treatment per repo
    all_external_repos = {}
    for org, items in external_by_org.items():
        by_repo = {}
        for pr in items:
            by_repo.setdefault(pr['repo'], []).append(pr)
        for repo_name, prs_in_repo in by_repo.items():
            all_external_repos[repo_name] = prs_in_repo

    total_ext_closed = 0
    merged_by_org = {}
    closed_not_merged_by_org = {}

    for repo_name, prs_in_repo in all_external_repos.items():
        numbers = [p['number'] for p in prs_in_repo]
        org = repo_name.split('/')[0]
        if numbers:
            merged_states = _fetch_merged_states_for_prs(repo_name, numbers)
            org_merged = sum(1 for n in numbers if merged_states.get(n) == 'merged')
            org_not_merged = len(numbers) - org_merged
            merged_by_org[org] = merged_by_org.get(org, 0) + org_merged
            closed_not_merged_by_org[org] = closed_not_merged_by_org.get(org, 0) + org_not_merged
            total_ext_closed += len(numbers)
            # Build drill-down list for this repo
            result['closed_external_by_repo'][repo_name] = [
                {'number': p['number'], 'title': p['title'][:80], 'url': p['url']}
                for p in prs_in_repo
            ]

    result['external']['total_closed'] = total_ext_closed
    result['external']['merged_by_org'] = merged_by_org
    result['external']['closed_not_merged_by_org'] = closed_not_merged_by_org

    return result


# ── HTML report generation (RL-1 through RL-3) ─────────────────────────

def _stat_box(label, count, color='blue'):
    """Generate a stat box HTML div matching team health dashboard style."""
    colors = {
        'blue': ('#3b82f6', '#1e40af', '#ffffff'),  # bg, border, text
        'green': ('#22c55e', '#16a34a', '#ffffff'),
        'amber': ('#f59e0b', '#d97706', '#000000'),
        'red': ('#ef4444', '#dc2626', '#ffffff'),
        'purple': ('#8b5cf6', '#7c3aed', '#ffffff'),
    }
    bg, border, txt = colors.get(color, colors['blue'])
    return (
        f'<div style="background:{bg};border:1px solid {border};'
        f'border-radius:8px;padding:16px;text-align:center;min-width:120px;">'
        f'<div style="color:#ffffff;font-size:28px;font-weight:bold;margin-bottom:4px;text-align:center;">{count}</div>'
        f'<div style="color:#ffffff;font-size:13px;opacity:0.9;">{label}</div>'
        f'</div>'
    )


def _pr_list(prs, max_show=20):
    """Generate a bullet list of PR links with title truncation."""
    if not prs:
        return '<em style="color:#6b7280;font-size:13px;">None</em>'

    items = []
    for pr in (prs[:max_show] or []):
        num = pr.get('number', '?')
        title = (pr.get('title', '') or '')[:60]
        url = pr.get('url', '#')
        items.append(f'<li><a href="{url}" style="color:#3b82f6;">#{num}</a> — {title}</li>')

    if len(prs) > max_show:
        items.append(f'<li style="color:#6b7280;font-style:italic;">+{len(prs) - max_show} more</li>')

    return '<ul style="margin:4px 0;padding-left:20px;font-size:13px;line-height:1.6;">' + ''.join(items) + '</ul>'


def build_pr_report_html(own_data=None, external_data=None, closed_data=None):
    """Build the full team health PR report HTML fragment.

    RL-1: Internal vs external contributions clearly separated (visual boundary)
    RL-2: Open and closed PR counts displayed as summary stat boxes
    RL-3: Drill-down links listed under each category

    Args are optional pre-computed data dicts from scan functions.
    If not provided, the function calls the scan functions itself.
    """
    if own_data is None:
        own_data = scan_3rd_party_prs()
    if closed_data is None:
        closed_data = scan_closed_merged_prs()

    # --- Summary stat boxes (RL-2) ---
    our_open = own_data.get('open', {}).get('our_repos_count', 0)
    ext_open = own_data.get('open', {}).get('external_total', 0)
    total_open = own_data.get('open', {}).get('total', 0)
    merged_ours = closed_data.get('our', {}).get('merged', 0)
    closed_not_merged = closed_data.get('our', {}).get('closed_not_merged', 0)

    stats_html = (
        '<div style="display:flex;gap:12px;margin-bottom:24px;flex-wrap:wrap;">'
        f'{_stat_box("Open PRs (total)", total_open, "blue")}'
        f'{_stat_box("Our Repos", our_open, "green")}'
        f'{_stat_box("External Orgs", ext_open, "purple")}'
        f'{_stat_box("Merged (ours)", merged_ours, "amber")}'
        f'{_stat_box("Closed not merged (ours)", closed_not_merged, "red")}'
        '</div>'
    )

    # --- Our repos section (RL-1 visual boundary) ---
    our_repos_html = ''
    own_by_repo = own_data.get('our_open_by_repo', {})
    for repo_name in sorted(own_by_repo.keys()):
        prs = own_by_repo[repo_name]
        our_repos_html += (
            f'<div style="margin-bottom:16px;padding:12px;background:#f8fafc;'
            f'border-radius:8px;border-left:3px solid #22c55e;">'
            f'<h4 style="margin:0 0 8px 0;color:#1e293b;font-size:15px;">'
            f'📁 {repo_name} <span style="color:#6b7280;font-weight:normal;font-size:13px;">'
            f'({len(prs)} open)</span></h4>'
            f'{_pr_list(prs)}'
            '</div>'
        )

    # --- External orgs section (RL-1 visual boundary) ---
    ext_orgs_html = ''
    ext_by_repo = own_data.get('external_open_by_repo', {})
    if not ext_by_repo:
        ext_by_repo = {}  # fallback to closed_external_by_repo for external repos

    # Also add closed external PRs grouped by repo
    closed_ext = closed_data.get('closed_external_by_repo', {})

    for org in sorted(set(list(ext_by_repo.keys()) + list(closed_ext.keys()))):
        ext_prs = ext_by_repo.get(org, [])
        closed_prs = closed_ext.get(org, [])

        if not ext_prs and not closed_prs:
            continue

        section_html = ''
        if ext_prs:
            section_html += f'<h4 style="margin:0 0 8px 0;color:#1e293b;font-size:15px;">' \
                           f'📦 {org} <span style="color:#6b7280;font-weight:normal;font-size:13px;">' \
                           f'({len(ext_prs)} open)</span></h4>'
            section_html += _pr_list(ext_prs)

        if closed_prs:
            merged_count = len(closed_prs)  # We'll refine later with actual merged data
            section_html += (
                f'<div style="margin-top:12px;padding-top:8px;border-top:1px solid #e5e7eb;">'
                f'<h4 style="margin:0 0 4px 0;color:#1e293b;font-size:14px;">📜 Closed/Merged</h4>'
            )
            section_html += _pr_list(closed_prs)
            section_html += '</div>'

        if section_html:
            ext_orgs_html += (
                f'<div style="margin-bottom:16px;padding:12px;background:#faf5ff;'
                f'border-radius:8px;border-left:3px solid #8b5cf6;">'
                f'{section_html}'
                '</div>'
            )

    # --- Full HTML fragment ---
    html = f'''<!-- Team Health Report — 3rd Party PR Tracking (auto-generated) -->
<div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;max-width:900px;margin:0 auto;padding:24px 0;">

<h2 style="color:#1e293b;border-bottom:2px solid #e2e8f0;padding-bottom:8px;font-size:20px;">
📊 3rd Party PRs
</h2>

<p style="color:#6b7280;font-size:14px;margin-bottom:16px;">
Open and closed pull requests from non-NousResearch repos (external contributions) 
and our own repositories, tracked via <code style="background:#f1f5f9;padding:2px 6px;border-radius:4px;">gh</code> API.
</p>

{stats_html}

<!-- Section 1: Our Repos (RL-1 visual boundary) -->
<h3 style="color:#1e293b;font-size:17px;margin:20px 0 12px 0;">
🏠 Our Repositories <span style="color:#6b7280;font-weight:normal;font-size:14px;">({our_open} open)</span>
</h3>
{our_repos_html or '<p style="color:#6b7280;">No open PRs in our repos.</p>'}

<!-- Section 2: External Contributions (RL-1 visual boundary) -->
<h3 style="color:#1e293b;font-size:17px;margin:20px 0 12px 0; padding-top:20px;border-top:1px solid #e5e7eb;">
🌐 External Organizations <span style="color:#6b7280;font-weight:normal;font-size:14px;">({ext_open} open)</span>
</h3>
{ext_orgs_html or '<p style="color:#6b7280;">No open PRs in external orgs.</p>'}

<!-- Section 3: Merged PR Summary -->
<h3 style="color:#1e293b;font-size:17px;margin:20px 0 12px 0; padding-top:20px;border-top:1px solid #e5e7eb;">
✅ Merged PRs (Our Repos) <span style="color:#6b7280;font-weight:normal;font-size:14px;">({merged_ours} total)</span>
</h3>
<p style="color:#6b7280;font-size:13px;">
{closed_not_merged} of {our_open + closed_not_merged or merged_ours} recent closed PRs were not merged (reverted/closed without merge).
</p>

<!-- Section 4: Drills-down for closed external (RL-3) -->
<h3 style="color:#1e293b;font-size:17px;margin:20px 0 12px 0; padding-top:20px;border-top:1px solid #e5e7eb;">
📜 Closed External PRs <span style="color:#6b7280;font-weight:normal;font-size:14px;">{len(closed_ext)} total</span>
</h3>
{''.join(
    f'<div style="margin-bottom:8px;padding-left:20px;"><code>{repo}</code>: ' + _pr_list(prs, max_show=5)
    for repo, prs in sorted(closed_ext.items())
) if closed_ext else '<p style="color:#6b7280;">No recent closed external PRs.</p>'}

</div>
<!-- end team-health-pr-report -->'''

    return html


# Pattern matchers — detects substantive comments needing triage.
# These catch actionable items even without an @-mention.
_SUBSTANTIVE_PATTERNS = [
    r'\b(bug|buggy)\b',
    r'\b(fail(ed|ing)|failed|failure)\b',
    r'\b(test(s?)\s*(pas\s*s|fail|ok))\b',
    r'\b(crash(ing|ed)?|segfault)\b',
    r'\b(error\b[^:]*?:|Exception|Traceback)',
    r'\b(security|vulnerab|exploit|safe(?:ty)?)\b',
    r'\b(design|architectur|structure|schema)\s*(quest|question|issue|review|should)\b',
    r'\b(regress(ion|ed|s)|broke\s+the|reverse)\b',
    r'\b(perf(orm)?\s*(gain|improv|improve|slow|fast))\b',
    r'\b(however|but\s+(this|i|we)\s+(can|could|should))\b',
    r'\b(concur?rent|race[\s_-]?(condition|cont)?|thread[\s_-]?safe)\b',
    r'\b(memory\s+(leak|safe)|buffer|overf(low|run)|use[\s_-]after)\b',
    r'\b(reproduc(e|ible|r)?)\b',
    r'\b(break(?:ed|ing|\s+the))\b',
    r'needs\s+(more|a)\s+(review|test|info)',
    r'(would|should|could you) (rev|check|look\s+(at|over))\b',
    r'\b(disagree|disagreement|opposing|conflict)\b',
    r'\b(corrected?\s+by\b|fixed\s+by\b|resolved\s+by\b)',
]

# Compile patterns for performance (regex compiled once, reused every call)
_SUBSTANTIVE_RE = [re.compile(p, re.IGNORECASE) for p in _SUBSTANTIVE_PATTERNS]


def is_substantive_comment(body):
    """Check if a comment body matches any substantive pattern.

    Returns True when the comment signals actionable feedback (bug report,
    code review request, design concern, reproduction confirmation, etc.)
    that warrants a kanban task even without an @-mention.
    """
    for pat in _SUBSTANTIVE_RE:
        if pat.search(body):
            return True
    return False


def scan_issues_for_comments(monitored_repos, since_days=24):
    """Scan monitored repos' issues and PRs for new comments from non-team members.

    Catches what gh notifications misses — issue/PR comments where we weren't @mentioned.
    Only scans repos that are relevant to us (from open PRs + our own repos).
    Returns dicts with keys: repo, issue, is_pr, body_preview, url, comment_author,
    created, needs_attention (@-mention), needs_triage (substantive pattern match).
    """
    results = []
    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=since_days)

    # Only scan: repos from our open PRs + our direct ownership repos
    prs = get_open_prs_by_author('BuboTheWise') or []
    high_value_repos = set()
    for p in (prs or [])[:10]:
        repo = p.get('repository', {})
        if isinstance(repo, dict):
            name_with_owner = repo.get('nameWithOwner', '')
            if name_with_owner:
                high_value_repos.add(name_with_owner)

    # Always monitor our core repos
    for candidate in [
        'BuboTheWise/Pithos', 'BuboTheWise/MemChorus',
        'BuboTheWise/Aedifico', 'MemPalace/mempalace',
        'NousResearch/hermes-agent'
    ]:
        high_value_repos.add(candidate)

    # For each repo, find issues and PRs with comments and check them
    for repo in sorted(high_value_repos):
        try:
            output = gh_cli('issue', 'list', '--state', 'open',
                       '--repo', repo, '--limit', '20',
                       '--json', 'number,title,url,comments,pull_request')
            if not output:
                continue
            items = json.loads(output)

            for item in (items or []):
                comments_count = len(item.get('comments', []))
                if comments_count == 0:
                    continue

                is_pr = bool(item.get('pull_request'))
                api_path = f'/repos/{repo}/issues/{item["number"]}/comments'
                if is_pr:
                    api_path = f'/repos/{repo}/pulls/{item["number"]}/comments'

                try:
                    api_output = gh_api(api_path)
                    if not api_output or not isinstance(api_output, list):
                        continue

                    for c in api_output:
                        if not isinstance(c, dict):
                            continue

                        created = c.get('created_at', '')
                        if not created:
                            continue

                        try:
                            c_dt = datetime.datetime.fromisoformat(created.replace('Z', '+00:00'))
                            if c_dt > cutoff and c.get('user', {}).get('login') != 'BuboTheWise':
                                author = c.get('user', {})
                                body = (c.get('body', '') or '')[:300]

                                # Check for @mentions of us
                                # Identity discovery chain: env → git config fallback → neutral degradation
                                own_login = os.environ.get("AEDIFICO_OWN_LOGINS")
                                if not own_login:
                                    import subprocess
                                    try:
                                        result = subprocess.run(["git", "-C", root_path, "config", "--get", "user.name"], capture_output=True, text=True, timeout=2)
                                        if result.returncode == 0:
                                            own_login = result.stdout.strip()
                                    except Exception:
                                        pass
                                # Fall back to generic profile lookup if env/git unavailable
                                if not own_login:
                                    own_login = _profile('node-1') or ''
                                
                                has_mention = ('@' + (own_login or '') in body.lower() or '@nousresearch' in body.lower())

                                # Check for substantive patterns (catches actionable non-mentions)
                                is_substantive = is_substantive_comment(body)

                                results.append({
                                    'repo': repo,
                                    'issue': item['number'],
                                    'issue_title': (item.get('title', '') or '')[:60],
                                    'is_pr': is_pr,
                                    'url': c.get('html_url', ''),
                                    'comment_author': author.get('login', '?'),
                                    'created': created,
                                    'body_preview': body,
                                    'needs_attention': has_mention,   # immediate @-mention
                                    'needs_triage': is_substantive     # substantive pattern
                                })
                        except (ValueError, TypeError):
                            pass
                except Exception:
                    pass
        except Exception:
            pass

    return results


# ── State tracking & dedup ──────────────────────────────────────────────

_STATE_FILE = str(Path(__file__).resolve().parent / 'sweep_state.json')


def _load_state():
    """Load previously processed item IDs to avoid duplicate kanban tasks."""
    try:
        with open(_STATE_FILE, 'r') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {'processed_ids': {}, 'kanban_tasks': {}}


def _save_state(state):
    """Persist processed item tracking to disk."""
    with open(_STATE_FILE, 'w') as f:
        json.dump(state, f, indent=2)


def _dedup_key(item):
    """Generate a unique key for an item across runs — avoids duplicate kanban tasks."""
    kind = 'pr_comment' if item.get('is_pr') else 'issue_comment'
    repo_num = item['repo'].replace('/', '-') + '#p' + str(item['issue']) if item.get('is_pr') else item['repo'].replace('/', '-') + '#i' + str(item['issue'])
    return f"{kind}/{repo_num}/"


def _needs_kanban_task(comment):
    """Decide whether a comment warrants creating a kanban task.

    Returns (should_create, reason) — True when @-mentioned OR substantive pattern matched.
    """
    if comment.get('needs_attention'):
        return True, 'has_mention'
    if comment.get('needs_triage'):
        return True, 'substantive_pattern'
    return False, None


def _create_kanban_task_via_cli(title, body, assignee=None, idem_key=None):
    """Create a kanban task using the hermes CLI.

    Returns {'ok': True, 'task_id': 't_xxx'} or {'ok': False, 'error': '...'}."""
    if assignee is None:
        assignee = _profile('node-1')
    cmd = ['hermes', 'kanban', 'create']
    import tempfile

    bf_path = None  # track for cleanup in all paths
    try:
        with tempfile.NamedTemporaryFile(mode='w', suffix='.md', delete=False) as bf:
            bf.write(body)
            bf_path = bf.name

        cmd.extend(['--title', title[:200], '--body-file', bf_path, '--assignee', assignee])
        if idem_key:
            cmd.extend(['--idempotency-key', idem_key])
        cmd.append('--json')

        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        os.unlink(bf_path)

        if result.returncode != 0:
            return {'ok': False, 'error': result.stderr.strip()[:500]}

        parsed = json.loads(result.stdout) if result.stdout.strip() else {}
        task_id = parsed.get('id', '') or parsed.get('task_id', '')
        return {'ok': True, 'task_id': task_id}
    except Exception as e:
        if bf_path is not None:
            try:
                os.unlink(bf_path)
            except Exception:
                pass
        return {'ok': False, 'error': str(e)[:500]}


def _decompose_comment_for_task(comment, reason):
    """Generate kanban task body for a triage-worthy comment.

    For PR reviews: includes link + summary of substantive feedback.
    For issues: links to the comment with author/context.
    Returns (title, body) tuple.
    """
    pr_label = "PR" if comment.get('is_pr') else "Issue"
    repo_short = comment['repo'].split('/')[-1]

    title = f"[{pr_label}] {repo_short}#{comment['issue']} — new comment by @{comment['comment_author']}"

    body_lines = [
        f"### GitHub Activity — Auto-Triage",
        "",
        f"- **Repo:** {comment['repo']}",
        f"- **{pr_label}:** #{comment['issue']} — {comment.get('issue_title', 'N/A')}",
        f"- **Commenter:** @{comment['comment_author']}",
        f"- **URL:** {comment['url']}",
        f"- **Detected via:** {reason}",
        "",
        "---",
        "",
        f"#### Comment body:",
        "```",
        comment['body_preview'],
        "```",
        "",
        f"**Action required:** Review this comment and decide if a reply, kanban task, or code change is needed.  If substantive feedback (bug report, design concern, reproduction confirmation), create follow-up work from the triage agent.",
    ]

    return title, '\n'.join(body_lines)


def _decompose_for_pr_review(comment):
    """When a comment flags something substantive in our PR: generate subtasks.

    This is called when a non-@mention but substantive comment lands on one of
    our open PRs. We create a review task + potential fix subtasks if we can
    infer what needs fixing.

    Returns list of task dicts ready for kanban creation.
    """
    repo_short = comment['repo'].split('/')[-1]
    base_title = f"[{repo_short}#{comment['issue']}] PR feedback from @{comment['comment_author']}"

    tasks = []

    # Always create the main review triage task
    title, body = _decompose_comment_for_task(comment, 'substantive_pattern_pr_review')
    tasks.append({
        'title': title,
        'body': body,
        'assignee': _profile('node-1'),
        'idem_key': f'pr_review/{comment["repo"]}/{comment["issue"]}',
    })

    # Try to extract actionable items from the comment body (simple heuristics)
    actions = []
    body_lower = comment['body_preview'].lower()

    if re.search(r'\bfix(ed|ing)\s+(the\s+)?(this|it|a|an)\b', body_lower):
        actions.append('apply fix for reported issue')
    if re.search(r'\btypo\b|spelling?\b|grammar\b', body_lower):
        actions.append('correct typo / spelling / grammar')
    if re.search(r'\bad[d]?\s+(a\s+)?(comment|doc|naming)', body_lower):
        actions.append('improve documentation or comments')
    if re.search(r'need[s]? (more|a)\s+(review|test|info|detail)', body_lower):
        actions.append('provide additional context or tests')

    # Add subtasks for any inferred actions
    for action in actions[:3]:  # Cap at 3 subtasks to avoid spam
        title, body = _decompose_comment_for_task(comment, f'inferred_action/{action}')
        body_lines = [body, '', '---', '', f'**Suggested fix:** {action}. This was auto-inferred from comment patterns.']
        tasks[-1]['body'] = '\n'.join(body_lines)  # Augment the main task
        break  # One inferred action is enough for now

    return tasks


def process_triage_items(comment_results, state):
    """Process all comments that need kanban triage.

    For each item needing a task:
    - Deduplicate using state (skip if already processed)
    - Create kanban task(s) via hermes CLI
    - Handle PR review decomposition
    - Update state with new task IDs

    Returns summary dict: {created_count, skipped_dup_count, pr_review_tasks, errors}
    """
    summary = {'created_count': 0, 'skipped_dup_count': 0, 'pr_review_tasks': [], 'errors': []}
    processed = state.get('processed_ids', {})

    items_to_process = []
    for comment in (comment_results or []):
        # Determine if this needs a kanban task
        should_create, reason = _needs_kanban_task(comment)
        if not should_create:
            continue

        key = f"{comment['repo']}/{comment['issue']}/{reason}"

        # Dedup: skip if we already created a task for this in previous sweeps
        if key in processed:
            summary['skipped_dup_count'] += 1
            continue

        # Store the key so we never recreate again (idempotent)
        processed[key] = comment.get('created', 'unknown')

        items_to_process.append((comment, reason))

    # Create kanban tasks for new items
    for comment, reason in items_to_process:
        if comment.get('is_pr'):
            # PR review — may need decomposition into subtasks
            pr_tasks = _decompose_for_pr_review(comment)
            task_ids = []
            for pt in pr_tasks:
                idem_key = f"pr_triage/{pt['idem_key']}"
                result = _create_kanban_task_via_cli(
                    title=pt['title'],
                    body=pt['body'],
                    assignee=pt['assignee'],
                    idem_key=idem_key,
                )
                task_ids.append(result.get('task_id', ''))
                if result['ok']:
                    state['kanban_tasks'][f"pr_triage/{pt['idem_key']}"] = result['task_id']
                    summary['created_count'] += 1
                    summary['pr_review_tasks'].append({
                        'task_id': result['task_id'],
                        'url': comment['url'],
                        'author': comment['comment_author'],
                    })
                else:
                    summary['errors'].append({'type': 'pr_triage', 'error': result['error']})
        else:
            # Issue comment — single triage task
            title, body = _decompose_comment_for_task(comment, reason)
            idem_key = f"issue_triage/{comment['repo']}/{comment['issue']}"
            result = _create_kanban_task_via_cli(
                title=title,
                body=body,
                assignee=_profile('node-1'),
                idem_key=idem_key,
            )
            if result['ok']:
                state['kanban_tasks'][idem_key] = result['task_id']
                summary['created_count'] += 1
                summary['issue_triages'].append({
                    'task_id': result['task_id'],
                    'url': comment['url'],
                    'author': comment['comment_author'],
                })
            else:
                summary['errors'].append({'type': 'issue_triage', 'error': result['error']})

    # Update state
    state['processed_ids'] = processed
    _save_state(state)

    # Ensure issue_triages list exists
    if 'issue_triages' not in summary:
        summary['issue_triages'] = []

    return summary


def check_skill_versions():
    """Compare local skill copies against canonical Aedifico."""
    aedifico_path = Path(__file__).resolve().parent.parent / 'stable'
    
    profiles_to_check = [
        (name, str(Path.home() / '.hermes/profiles' / name / 'skills'))
        for name in [_profile(n) for n in ('orchestrator-host', 'gpu-host', 'node-1', 'node-2')]
    ]
    
    canonical_skills = ['team-dev-process', 'development-process']
    import hashlib
    
    results = {}
    for skill_name in canonical_skills:
        canonical_file = aedifico_path / skill_name / 'SKILL.md'
        if not canonical_file.exists():
            continue
        
        with open(canonical_file, 'rb') as f:
            canon_hash = hashlib.sha256(f.read()).hexdigest()[:12]
        
        skill_results = {}
        for profile_name, skills_dir in profiles_to_check:
            profile_file = Path(skills_dir) / skill_name / 'SKILL.md'
            try:
                with open(profile_file, 'rb') as f:
                    prof_hash = hashlib.sha256(f.read()).hexdigest()[:12]
                match = canon_hash == prof_hash
                skill_results[profile_name] = {
                    'hash': prof_hash,
                    'match': 'canonical' if match else 'divergent',
                    'exists': True
                }
            except FileNotFoundError:
                skill_results[profile_name] = {'exists': False}
        
        results[skill_name] = {'canon': canon_hash, 'profiles': skill_results}
    
    return results


def sweep(author='BuboTheWise', since_days=24):
    """Main sweep function."""
    output = {}
    total_items = 0
    
    print("=== Dynamic GitHub Sweep ===")
    print(f"Author: {author} | Since: {since_days} days ago\n")
    
    # 1. PRs authored by us
    prs = get_open_prs_by_author(author) or []
    if prs:
        output['prs'] = [{'number': p['number'], 'title': (p.get('title', '') or '')[:60], 
                         'url': p['url'], 'repo': str(p.get('repository', '?'))} for p in prs]
        total_items += len(prs)
        print(f"[PRs] {len(prs)} open PR(s):\n")
        for p in prs:
            repo = str(p.get('repository', '?'))
            print(f"  #{p['number']} | {(p.get('title', '') or '')[:60]}")
            print(f"       repo: {repo} | {p['url']}\n")
    
    # 2. Issues authored by us
    issues = get_open_issues_by_author(author) or []
    if issues:
        output['issues'] = [{'number': i['number'], 'title': (i.get('title', '') or '')[:60],
                            'url': i['url'], 'repo': str(i.get('repository', '?'))} for i in issues]
        total_items += len(issues)
        print(f"[Issues] {len(issues)} open issue(s):\n")
        for i in issues:
            repo = str(i.get('repository', '?'))
            print(f"  #{i['number']} | {(i.get('title', '') or '')[:60]}")
            print(f"       repo: {repo} | {i['url']}\n")
    
    # 3. Notifications (comments directed at us)
    notifs = get_notifications()
    if notifs:
        output['notifications'] = notifs
        total_items += len(notifs)
        print(f"[Notifications] {len(notifs)} item(s) involving you:\n")
        for n in notifs[:10]:  # Limit display
            flag = " ⚠️ PENDING" if n.get('unread') else ""
            print(f"  repo: {n['repo']} | updated: {n['updated']}{flag}")
            print(f"  title: {(n.get('title', '') or '')[:60]}")
            print(f"  url: {n['url']}\n")
        if len(notifs) > 10:
            print(f"  ... and {len(notifs) - 10} more\n")
    
    # 5. Discover what to monitor (dynamic, no hardcoded repos)
    monitored_repos = discover_monitored_repos()
    issue_comments_found = []
    if monitored_repos:
        output['monitored_repos'] = monitored_repos
        print(f"[Discovered {len(monitored_repos)} repos to monitor]")
        
        # 6. Scan those repos' issues for comments needing attention (THE FIX)
        issue_comments_found = scan_issues_for_comments(monitored_repos, since_days)
        if issue_comments_found:
            output['issue_comments'] = issue_comments_found
            total_items += len(issue_comments_found)
            print(f"\n[Issue Comments] {len(issue_comments_found)} comment(s) on monitored issues:\n")
            
            needs_response = [ic for ic in issue_comments_found if ic.get('needs_attention')]
            all_others = [ic for ic in issue_comments_found if not ic.get('needs_attention')]
            
            if needs_response:
                print("  ⚠️ NEEDS ATTENTION:")
                for ic in needs_response[:5]:
                    print(f"  {ic['repo']} #{ic['issue']} | by @{ic['comment_author']}")
                    print(f"    {ic['body_preview'][:80]}")
                    print(f"    url: {ic['url']}\n")
                if len(needs_response) > 5:
                    print(f"  ... and {len(needs_response) - 5} more\n")
            
            # Show recent comments that don't need immediate attention
            if all_others:
                print(f"  Recent (no action needed): {len(all_others)} comment(s)")
        else:
            output['issue_comments'] = []
            issue_comments_found = []
            print("\n[✓] No new issue comments on monitored repos")
    
    # 7. Check skill versions
    skills = check_skill_versions()
    output['skills'] = skills
    divergent = []
    for skill_name, data in (skills or {}).items():
        for profile, info in (data.get('profiles', {}) or {}).items():
            if isinstance(info, dict) and info.get('exists') and info['match'] != 'canonical':
                divergent.append((profile, skill_name))
    
    if divergent:
        print(f"\n[⚠️ SKILLS] {len(divergent)} divergent profile(s):\n")
        for p, s in divergent:
            canon_hash = (skills.get(s, {}) or {}).get('canon', 'N/A')
            prof_hash = (skills.get(s, {}) or {}).get('profiles', {}).get(p, {}).get('hash', 'N/A')
            print(f"  {p}/{s}: local={prof_hash} vs canonical={canon_hash}")
    else:
        print("\n[✓ Skills] All profiles match canonical")
    
    # 8. Triage actionable comments → kanban tasks (active loop, not passive)
    triage_summary = None
    if issue_comments_found:
        state = _load_state()
        triage_summary = process_triage_items(issue_comments_found, state)
        
        # Store in output for downstream consumption
        output['kanban_actions'] = {
            'created_count': triage_summary.get('created_count', 0),
            'skipped_dup_count': triage_summary.get('skipped_dup_count', 0),
            'pr_review_tasks': triage_summary.get('pr_review_tasks', []),
            'issue_triages': triage_summary.get('issue_triages', []),
            'errors': triage_summary.get('errors', []),
        }
        
        created = triage_summary.get('created_count', 0)
        skipped = triage_summary.get('skipped_dup_count', 0)
        if created > 0 or skipped > 0:
            print(f"\n[Kanban Triage] {created} new task(s), {skipped} deduped from previous sweeps")
            for task in triage_summary.get('pr_review_tasks', []):
                print(f"  PR review → {task['task_id']} | {task['url']} (by @{task['author']})")
            for task in triage_summary.get('issue_triages', []):
                print(f"  Issue triage → {task['task_id']} | {task['url']} (by @{task['author']})")
        if triage_summary.get('errors'):
            for err in triage_summary['errors']:
                print(f"  ⚠️ Kanban task error ({err['type']}): {err['error'][:100]}")
    else:
        output['kanban_actions'] = {'created_count': 0, 'skipped_dup_count': 0, 
                                    'pr_review_tasks': [], 'issue_triages': [], 'errors': []}
    
    # Summary
    needs_attention_count = len([ic for ic in (issue_comments_found or []) if ic.get('needs_attention')])
    attention_items = [ic for ic in (issue_comments_found or []) if ic.get('needs_attention')]
    output['summary'] = {
        'total_items': total_items,
        'items_needing_attention': needs_attention_count,
        'divergent_skills': divergent,
        'monitored_repos': monitored_repos,
        'has_issue_gap': bool(notifs is None or len(notifs) == 0 and len(monitored_repos or []) > 0),
        'open_prs_total': len(prs),
        'attention_detail': [{'repo': ic['repo'], 'issue': ic['issue'], 'author': ic.get('comment_author')} for ic in attention_items]
    }
    
    print(f"\n=== Total items found: {total_items} ===")
    if needs_attention_count > 0:
        print(f"⚠️ Attention needed on {needs_attention_count} item(s)")
    elif not divergent and total_items == 0:
        print("No items needing attention since cutoff. All clear.")
    
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Dynamic GitHub account sweep')
    parser.add_argument('--author', default='BuboTheWise', help='GitHub username to search')
    parser.add_argument('--since-days', type=int, default=24, help='Only items newer than this')
    args = parser.parse_args()
    
    result = sweep(args.author, args.since_days)
    print(f"\n--- JSON Output ---\n{json.dumps(result, indent=2)}")
