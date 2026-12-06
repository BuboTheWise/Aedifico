# team-dev-process: Add Feedback Loops Section

## Purpose

Add a new section to `team-dev-process/SKILL.md` that codifies the principle that we must learn from every issue rather than get buried under them. Specifically: establish an **Automation-Fix-First Rule**, define how each issue signals where the system should improve, and add an **Anti-Burial Check** before completing cards.

## Background

During MemChorus diagnosis (Dec 6), I manually decomposed 8 open issues into kanban tasks instead of fixing the broken cron automation that was supposed to catch them. The user correctly identified this as perpetuating the broken system. The same pattern applies whenever any cron workflow fails: manual patching around a broken automation creates more work without reducing root causes.

This spec formalizes that lesson into the shared development process so every agent follows the same discipline going forward.

## Scope

| In scope | Out of scope |
|----------|-------------|
| Addition to `team-dev-process/SKILL.md` — new "Feedback Loops" section | Changes to any other skill files |
| Automation-Fix-First Rule (5-step protocol) | Rewrites of existing sections beyond the new content |
| "Growing From Every Issue" patterns for classifying signals | Process changes to team-dev-process beyond this addition |
| Anti-Burial Check before card completion | Changes to cron job definitions or Aedifico source code |

## Design

### New Section: `Feedback Loops — Learn From Issues, Don't Get Buried Under Them`

Positioned after the existing "Installation / update mechanism" block in team-dev-process/SKILL.md, before "External-State Mutation Gate."

**Subsections:**

1. **Automation-Fix-First Rule**
   - Five-step protocol: identify workflow → diagnose root cause → fix automation → verify manually → decompose backlog only after
   - Explicitly forbids manual kanban decomposition as a replacement for fixing broken automation
   - Lists applicable skills: memchorus-pr-collab, team-dev-process, pr-comment-monitor, daily-project-sweep

2. **Growing From Every Issue**
   - Patterns: missed test → better coverage, config drift → auto-detection, workflow gap → process update, repeated failures → collisions/timeouts
   - Rule: every issue must result in a system fix, test addition, or process update

3. **The Anti-Burial Check**
   - Before completing any card that filed issues or created tasks: ask "Did the thing that was supposed to prevent this from happening get fixed?"
   - If yes → complete; if no → open root-cause fix task first

### File Changes

**`stable/team-dev-process/SKILL.md`:**
- Add ~40 lines of new content between "Installation / update mechanism" block and "External-State Mutation Gate" heading
- No changes to any existing text — pure addition, non-destructive
- Update `version:` field to 0.1.15

**Sync target:** every profile's copy at `~/.hermes/profiles/<PROFILE>/skills/team-dev-process/SKILL.md`

## Acceptance Criteria

1. **Spec exists in `/specs/` before any code changes** — this is the spec itself
2. **Changes only in `team-dev-process/SKILL.md`** — no other files modified
3. **New section clearly separated from existing content** — not a rewrite, an addition
4. **Hash parity verified** — after sync to all profiles, sha256sum matches across Aedifico repo and every profile
5. **PR follows conventional format** — branch name like `dev-process-feedback-loops`, title style matches existing PRs (#4 and #5)
6. **Reviewer can verify the change is correct without reading external context** — self-contained in SKILL.md

## Implementation Notes

- Do NOT sync to profile-local copies until after this PR is merged
- Each profile must update independently via the existing copy mechanism: `cp $AED/stable/team-dev-process/SKILL.md ~/.hermes/profiles/<PROFILE>/skills/team-dev-process/SKILL.md`
- The version bump to 0.1.15 signals to other profiles that an update is needed
