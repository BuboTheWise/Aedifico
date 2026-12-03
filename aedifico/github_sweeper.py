#!/usr/bin/env python3
"""Dynamic GitHub account sweep — discovers what to monitor, no hardcoded repos.

Designed for Hermes Agent Aedifico. Discovers monitored repos dynamically from:
1. Open PRs authored by BuboTheWise
2. Open issues authored by BuboTheWise  
3. Repos we own (NousResearch org)

Catches what gh notifications misses: issue comments where we weren't @mentioned.
"""

import subprocess, json, sys, argparse, datetime, os
from pathlib import Path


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


def scan_issues_for_comments(monitored_repos, since_days=24):
    """Scan monitored repos' issues for new comments from non-team members.
    
    Catches what gh notifications misses — issue comments where we weren't @mentioned.
    Only scans repos that are relevant to us (from open PRs + our own repos), not all 93 org repos.
    """
    results = []
    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=since_days)
    
    # Only scan: repos from our open PRs + our direct ownership repos
    # This keeps the sweep fast and avoids rate-limiting on 93 repo sweeps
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
    
    # For each repo, find issues with comments and check them
    for repo in sorted(high_value_repos):
        try:
            output = gh_cli('issue', 'list', '--state', 'open', 
                       '--repo', repo, '--limit', '20', 
                       '--json', 'number,title,url,comments')
            if not output:
                continue
            issues = json.loads(output)
            
            for issue in (issues or []):
                comments_count = len(issue.get('comments', []))
                if comments_count == 0:
                    continue
                
                # Get full issue via API to fetch actual comment data
                try:
                    api_output = gh_api(f'/repos/{repo}/issues/{issue["number"]}/comments')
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
                                
                                # Check for @mentions of us or key terms  
                                needs_attention = False
                                if '@bubo' in body.lower() or '@nousresearch' in body.lower():
                                    needs_attention = True
                                
                                results.append({
                                    'repo': repo,
                                    'issue': issue['number'],
                                    'issue_title': (issue.get('title', '') or '')[:60],
                                    'url': c.get('html_url', ''),
                                    'comment_author': author.get('login', '?'),
                                    'created': created,
                                    'body_preview': body,
                                    'needs_attention': needs_attention
                                })
                        except (ValueError, TypeError):
                            pass
                except Exception:
                    pass
        except Exception:
            # Skip repos that fail (rate limit, etc.)
            pass
    
    return results


def check_skill_versions():
    """Compare local skill copies against canonical Aedifico."""
    aedifico_path = Path('/home/stefan/Projects/Aedifico/stable/')
    
    profiles_to_check = [
        ('nyarlathotep', '/home/stefan/.hermes/profiles/nyarlathotep/skills/'),
        ('cthugha', '/home/stefan/.hermes/profiles/cthugha/skills/'),
        ('bubo', '/home/stefan/.hermes/profiles/bubo/skills/'),
        ('glaux', '/home/stefan/.hermes/profiles/glaux/skills/'),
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
