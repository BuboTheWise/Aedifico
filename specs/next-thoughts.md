# Next Thoughts — Systemic Improvements

_Originated: 2026-12-06. Capture ideas that came from real issues, not theory._

## Team Feedback Loop Gaps (from MemChorus breakdown)

These are things the team-dev-process concept should include but aren't in any spec yet.

### 1. Issue Aging Signal
No mechanism to detect when an issue has been open too long. An issue at 30+ days is a broken process, not just "pending."
- **Proposal:** Every skill defines what's considered stale (e.g., MemChorus: 7d on READY, 14d on BLOCKED). Stale issues should be flagged and escalated, not silently sitting.
- **Anti-pattern:** We let cards accumulate because the cron job that should have caught them is broken. The accumulation itself IS the signal.

### 2. Automation Health as Team Metric
Cron success rate should be tracked like test pass rate. If a daily job fails on 5 consecutive runs, that's a team blocker.
- **Proposal:** Track cron run success/failure rates. Multiple failures = open a fix task immediately, don't just let it keep failing silently.
- **Anti-pattern:** Manual task decomposition to replace broken automation → perpetuates the broken system, creates more work.

### 3. Root-Cause Taxonomy
When something breaks (like MemChorus), classify WHY: config drift? race condition? missing guard? wrong assumption?
- **Proposal:** After every bug fix, log root cause type. If one pattern repeats → needs a systemic fix, not card-by-card resolution.
- **Anti-pattern:** Fixing symptoms across 8 separate tasks without addressing the shared root cause (broken cron).

### 4. Notification Discipline
Flooding inboxes with kanban/cron notifications creates avoidance behavior. If agents stop reading the noise, things genuinely get buried.
- **Proposal:** Notifications should only fire on *changes* or *escalations*, not every routine event. Quiet health monitoring for status reports only when thresholds are crossed (e.g., 3+ tasks stuck >7d).
- **Anti-pattern:** Notification storms that make people ignore the board entirely.

### 5. Post-Bug Review
After a system fix, log: what broke → why it wasn't caught → what would catch it next time.
- **Proposal:** Simple template for post-bug review. Without it, "fixing" is just firefighting with no improvement.
- **Anti-pattern:** Fix the code, close the ticket, never ask how to prevent it from happening again.

## Other Open Items

_To be added as they come up._
