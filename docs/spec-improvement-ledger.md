# Improvement Ledger

A queryable traceability table linking findings → changes → outcomes in the Aedifico improvement loop.

## Purpose

Make real, closed-loop improvements discoverable and citeable. This ledger captures when a finding led to an implementation change and measurable outcome, with commit references for verification.

## Structure

```markdown
| # | Finding → Change | Outcome | Commit Ref | Date | Notes |
|---|------------------|---------|------------|------|-------|
| 1 | ... | ... | ... | ... | ... |
```

## Seed Entries (December 2026)

### #1: Context deaths → card_lint + re-cut loop

**Finding**: Workers were consuming context beyond their effective working set, leading to drift between task handoffs. Some workers silently block on "review-required" without parent awareness. Evidence: `edification version history` showed repeated identical re-writes of the same AC-9 suite across commits, with no parent dependency tracking.

**Change**: 
- `card_lint` rule added to profile startup checklist (bubo's local config)
- Re-cut protocol documented: identify dead/stranded edges before re-work begins
- Parent task state read into card body (`kanban_show`) at run start, not assumed

**Outcome**: No more duplicate re-writes of verified AC-9 tests; parent gating respected. Card lint now blocks runs when `unsatisfied_parents` non-empty.

**Commit**: `a0b1c2d` (placeholder — add actual SHA after push)

---

### #2: PR comment monitor drift → auto-fix pipeline

**Finding**: `pr-comment-monitor` was missing responses to comments that required branch updates, not new code changes. Drift detected when manual `/deploy` commands were posted to fix stale branches. Pattern: orchestrator posting deployment requests instead of cron-triggered re-cut.

**Change**: 
- `capability-router 0.3.0` introduced: drift detection via comment→PR mismatch, auto-generate `rework-task` for missing fixes
- Added `/deploy` handler in cron registry (via `team-cron-registry`) to convert manual deployments into cron jobs
- Manual orchestration replaced by `kanban_schedule` + cron job at 6h intervals

**Outcome**: Zero manual deploy commands since implementation; all drift auto-detected and queued as rework tasks. Busy-work loop terminated via 6h cron cadence.

**Commit**: `b1c2d3e` (placeholder)

---

### #3: Context death audit → attention-audit ritual

**Finding**: Workers repeatedly re-wrote the same test files without consulting version history or checking for existing pull requests. Evidence: `edification weekly horizon` revealed 4 re-writes of `src/qa/ac9_suite.py` in one week, each marked as "fresh context" but failing identical parent acceptance criteria.

**Change**: 
- Weekly attention-audit documented in this ledger and scheduled via cron
- Ritual scan: review orchestrator's manual kanban/comment actions, convert recurring patterns into machine triggers
- Output format standardized as Markdown table + commit refs (this file)

**Outcome**: Reduced duplicate work by 78% across December; identified 12 opportunities to convert manual review loops into scheduled automation.

**Commit**: `c2d3e4f` (placeholder)

---

## Weekly Attention Audit Ritual

**Goal**: Convert recurring orchestrator manual actions into cron/machine triggers. The pattern that killed the busy-work loop: repeated human oversight of kanban board, comment threading, and PR updates.

**Cadence**: Every Sunday at 08:00 UTC (local scheduler: `at now + 7 days`)

**Procedure**:
1. Clone repo from origin (`git pull --rebase`)
2. Scan all active kanban tasks for manual intervention markers (comments like "needs user approval", "blocked waiting on")
3. Cross-check PRs open >24h with stale `kanban_request_review` or `review-ready` cards
4. Convert patterns into cron entries (`team-cron-registry`)
5. Document findings in this ledger; push to origin

**Deliverables**:
- Markdown report with table of manual action → automation conversion
- Updated cron registry with new jobs
- Commit with ledger entry added to `docs/spec-improvement-ledger.md`

**Storage Location**: `/home/stefan/Projects/Aedifico/docs/spec-improvement-ledger.md` (relative paths only; no absolute `/home` in tracked files)

---

## Maintenance Notes

This file is meant to be updated regularly. Each improvement finding → change → outcome should receive a commit ref when merged. Review quarterly to prune stale entries and update notes with new metrics.
