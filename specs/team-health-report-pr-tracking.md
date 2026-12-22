# Team Health Report — Requirements & Architecture Spec

> **Related spec:** the *status* of each open PR (closed taxonomy, SLA
> delinquency, "needs action today" layout) is now specified in
> `specs/open-pr-status-section.md` (kanban t_6c8f2e7b). This document remains
> authoritative for PR *counts* and comment→kanban triage routing; the two
> specs are complementary and both feed the `team-health-report-daily` output.

## 1. Problem Statement

The current team health report (`team-health-report.html`) shows kanban board state (open/ready/blocked counts) but lacks two critical dimensions:

- **3rd party PR visibility**: No tracking of open/closed external contributions from non-NousResearch repos (Crosstalk-Solutions/project-nomad, MemPalace/mempalace, etc.)
- **Community comment tracking**: No mechanism to detect actionable comments on issues/PRs and route them to kanban triage

## 2. Requirements

### 2.1 PR Tracking

| # | Requirement | Notes |
|---|------------|-------|
| PR-1 | Report must display **open** and **closed** 3rd party PR counts separately | "3rd party" = any repo where BuboTheWise has open/merged PRs but the repo does not belong to our organization |
| PR-2 | Count **our own** (BuboTheWise) repos' open PRs independently | Same formula: open vs closed, separate counters |
| PR-3 | Provide drill-down links for every PR in each category | Clickable `<a>` pointing to the PR URL on GitHub |
| PR-4 | Categorize by repository owner/organization | e.g. "Our Repos (X)", "External Orgs: Crosstalk-Solutions (Y), MemPalace (Z)" |
| PR-5 | Count merged PRs separately from closed-but-not-merged | Use `gh search prs --state merged` not just `--state closed` |

### 2.2 Comment Tracking

| # | Requirement | Notes |
|---|-----------|-------|
| CM-1 | Scan issue/PR comments for actionable patterns | @-mentions, bug reports, design concerns, reproduction confirmations |
| CM-2 | Flag items needing a reply or investigation | Not every comment — only those with action value |
| CM-3 | Route actionable items to kanban triage tasks | One kanban task per actionable item; no duplicates across runs |
| CM-4 | Decompose "bad PR" feedback into subtasks | If a comment on a PR suggests a structural fix, create follow-up kanban children |

### 2.3 Report Layout

| # | Requirement | Notes |
|---|------------|-------|
| RL-1 | Internal vs external contributions clearly separated | Visual boundary (section headers, distinct card styling) |
| RL-2 | Open and closed PR counts displayed as summary stats | Dashboard-level numbers like the existing kanban stat boxes |
| RL-3 | Drill-down links listed under each category | Collapsible or paginated if >10 items per category |

### 2.4 State & Dedup

| # | Requirement | Notes |
|---|------------|-------|
| SD-1 | Persist processed PRs/comments across sweeper runs | `_state_file` in Aedifico workspace (`sweep_state.json`) |
| SD-2 | Check for upstream `hermes-agent` bugs before creating duplicate tasks | Verify kanban routing isn't the cause before creating new tasks |

## 3. Architecture (Suggested)

```
Aedifico/github_sweeper.py
├── scan_3rd_party_prs()        ← gh search prs for BuboTheWise, filter by repo owner
│   ├── open external PRs list + counts by org
│   └── open our-repos PRs list + counts
├── scan_closed_merged_prs()    ← gh search prs --state merged
│   ├── merged external PRs (rare)
│   └── merged our-repos PRs
├── sweep_comments_for_triage()  ← existing scan_issues_for_comments + new pattern matcher
│   ├── detect actionable patterns in comments
│   ├── check _needs_kanban_task() / dedup state
│   └── return list of triage items
├── create_triage_tasks(items)   ← via kanban CLI or API (bare names, no @)
└── build_pr_report_section(data)→ generates HTML fragment for report
```

### 3.1 Output Format

The team-health report (`team-health-report.html`) should append:

- **Section header**: "📊 3rd Party PRs" or similar
- **Stat boxes**: Open (external), Closed (external), Open (ours), Merged (ours)
- **Drill-down lists**: Grouped by org/repo with clickable links

### 3.2 Sweeper Integration

The `github_sweeper.py` module should:

1. Add `_STATE_FILE = str(Path(__file__).resolve().parent / 'sweep_state.json')` — portable, no hardcoded home path (team-dev-process *Path Hygiene (OPSEC)*)
2. Extend existing `_load_state()` / `_save_state()` to track PR numbers scanned
3. Implement `scan_3rd_party_prs()` using `gh search prs --author BuboTheWise --state open --json ...`
4. Add dedup check before creating kanban tasks for actionable comments

## 4. Open Questions / Decisions Needed

1. **Granularity**: Should "bad PR" decomposition trigger on every negative/constructive comment, or only when >N comments suggest the same structural issue?
2. **Frequency**: How often should the sweeper run? (Current cron: daily?)
3. **Auto-reply vs triage-only**: Should actionable items auto-reply to commenters, or just create kanban tasks for investigation?
4. **Report generation**: Should the HTML report be generated on-demand by a command, or auto-updated on each sweeper run?

## 5. Non-Goals (for v1)

- Real-time notification/push alerts
- Comment sentiment analysis beyond pattern matching
- Multi-org/community expansion beyond currently monitored repos
- Kanban task status sync back to PR comments
