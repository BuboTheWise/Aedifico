# Spec: Loop Prevention Guardrails for team-dev-process

**Type:** spec  
**Author:** orchestrator-host  
**Date:** 2026-12-06  
**Target:** `stable/team-dev-process/SKILL.md` (team-dev-process skill, Card Discipline section)  
**Predecessor implementation:** commit `4ec1d2a` (added guardrails ad-hoc without spec)

## Objective

Add three explicit, actionable guardrails to team-dev-process SKILL.md to prevent recurring failure patterns where agents get stuck in unproductive loops: task duplication, repeated identical tool calls, and acting on stale board state. These rules address concrete failures observed during sync/update sessions, not theoretical concerns.

## Success Criteria

1. All three guardrails are documented as distinct rules within the Card Discipline section of team-dev-process
2. Each rule includes the **observed failure pattern** that motivated it (with specific context), not just a theoretical warning
3. Each rule is **actionable** — a weaker model can apply it verbatim without making tradeoff decisions
4. Spec merges cleanly to `feature/spec-loop-prevention-guardrails` branch and integrates with current `stable/team-dev-process/SKILL.md` (no conflicts)

## Rules to Add

### Rule 1: Task Existence Check

**Observed failure pattern:** During the sync update session, `kanban_list` was called multiple times with identical arguments returning byte-identical results. Despite this, new duplicate tasks were created without checking whether existing cards already covered the intended work. This pattern is especially common when agents are coordinating across profiles or during bulk synchronization passes where multiple workers may independently assess the same board state.

**Why it matters:** Duplicate tasks create conflicting instructions for the same problem, force later deduplication effort, and produce noise that buries legitimate signals on the board. When two cards describe overlapping work, an executor has no way to know which one is authoritative — both get picked up, work is duplicated, and someone wastes time merging or closing the redundant card.

**Rule:** Before creating any kanban task that might overlap with existing work, run `kanban_list` with relevant filters (assignee, status, title substring). If the work is already tracked — or covered by a dedup note on an existing card — route to it instead of creating duplicates. Use filter combinations that narrow results enough to be meaningful: search by assignee + status + partial title match.

**Anti-pattern:** Creating new tasks because you didn't check whether existing ones cover the same ground. The existence of a `kanban_list` result showing cards in the same domain is evidence that someone else already owns or has seen this work.

### Rule 2: Loop Detection (Identical Output Guard)

**Observed failure pattern:** Agents made 3+ consecutive tool calls returning identical results without stopping to reassess strategy. The system provided a warning ("3rd consecutive identical call") but the agent continued iterating on the same approach. This happened repeatedly in scenarios where: (a) the queried information was static and didn't change between calls, or (b) the approach itself was fundamentally unable to produce different results. In both cases, more of the same input would not produce a different output.

**Why it matters:** Repeating the same call expecting different answers is wasted cycles and consumed token budget. It delays actual progress while creating the illusion of movement — each repeated call looks like "work happening" but produces no new information. The pattern also masks the root problem: either the data hasn't changed (so stop acting on stale assumptions) or the approach is wrong (so pivot to a different strategy).

**Rule:** If you make 3+ tool calls returning identical results, **STOP and reassess**. Identical outputs from repeated calls means one of two things: (a) the information doesn't change — act on what you have and move forward, or (b) you're chasing a pattern that isn't getting solved by this approach — pivot to a different strategy. In either case, continue repeating the same call is not productive. Do not keep asking the same question expecting different answers.

**Anti-pattern:** Continuing to invoke the same tool with the same parameters after the system has flagged repeated identical output three or more times. This pattern indicates that the approach itself needs adjustment, not that the data will eventually change.

### Rule 3: No Stale Kanban List Results

**Observed failure pattern:** Agents acted on `kanban_list` output listing tasks as ready/running in a given area and immediately created new work without re-verifying whether those listed cards actually covered the intended scope. `kanban_list` returns cached state at call time — task states, assignments, and statuses may have changed since that snapshot was taken. An agent might see "task X is in todo" but by the time they act on it, another worker has already claimed it or its scope has been clarified.

**Why it matters:** Acting on a cached board state produces work duplication (creating a task for something someone else just claimed), conflicting assignments (two agents pick up the same inferred task from different stale views), and incorrect deduplication decisions (a card that *looked* covered similar work is actually scoped differently). The kanban board is a coordination surface — its value comes from all agents seeing the same current state. Stale views break that coordination.

**Rule:** `kanban_list` returns cached state at call time. Before creating new work based on or in addition to what `kanban_list` shows, re-verify by inspecting individual task contents (`kanban_show(task_id=...)`) for tasks you plan to route to or deduplicate against. When about to create a new card in an area where `kanban_list` shows active cards, confirm those cards' scope actually covers your intent rather than assuming overlap from the list view alone.

**Anti-pattern:** Using `kanban_list` as a one-shot decision tool for task creation/deduplication without verifying individual card state. The list tells you what exists; it doesn't tell you whether existing cards cover your specific scope.

## Required Testing

None — this is a requirements document only. The guardrails are prose rules for agent behavior, not executable code. Verification is through:
1. Review against team-dev-process standard format
2. Confirm each rule has both observed context and actionable instruction
3. Verify clean merge to main

## Verification Steps

Paste on the card before closing:

1. **Format compliance:** Spec follows template with all four required elements (Objective, Success Criteria, Required Testing, Verification Steps). Review the spec text against `templates/card-chain-bodies.md` standard.

2. **Rule completeness:** All three guardrails have: (a) an observed failure pattern with specific context, (b) a clear rule statement, and (c) an anti-pattern description. Check each rule independently.

3. **Merge verification:** Confirm the spec file merges cleanly to the target branch.
   ```bash
   git merge feature/spec-loop-prevention-guardrails --no-edit
   git diff main...feature/spec-loop-prevention-guardrails
   ```

4. **Process alignment:** The implementation (commit `4ec1d2a` and earlier `43de0cd`, `80c53e0`) already exists on main. This spec retroactively documents the requirements that those changes implemented. Verify the spec's rules accurately describe what was actually added to SKILL.md by comparing this spec against the diff in commit `4ec1d2a`.
