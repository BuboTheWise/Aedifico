# Spec: Loop Prevention Guardrails for team-dev-process

**Type:** spec  
**Author:** nyarlathotep  
**Date:** 2026-12-06  
**Target:** `stable/team-dev-process/SKILL.md` (team-dev-process skill)

## Objective

Add three explicit guardrails to team-dev-process SKILL.md to prevent recurring failure patterns where orchestrators or agents get stuck in unproductive loops: task duplication, repeated identical tool calls, and acting on stale board state.

## Success Criteria

1. All three guardrails are documented as rules within the Card Discipline section of team-dev-process
2. Each rule includes the observed failure pattern that motivated it (not theoretical)
3. The rules are actionable — a weaker model can apply them verbatim without interpretation
4. Spec merges to main without conflicts against current `stable/team-dev-process/SKILL.md`

## Rules to Add

### Rule 1: Task Existence Check
**Problem observed:** Creating kanban tasks without verifying existing work, resulting in duplicate cards with conflicting instructions and duplicated effort. This pattern itself creates noise that buries legitimate signals.

**Rule:** Before creating any kanban task that might overlap with existing work, run `kanban_list` with relevant filters (assignee, status, title substring). If the work is already tracked — or covered by a dedup note on an existing card — route to it instead of creating duplicates. Duplicate tasks create confusion and conflicting instructions.

### Rule 2: Loop Detection
**Problem observed:** Making 3+ tool calls returning identical results without stopping to reassess. The system warned about repeated identical output but continued anyway.

**Rule:** If you make 3+ tool calls returning identical results, STOP and reassess. Identical outputs from repeated calls means either (a) the information doesn't change so keep acting on what you have, or (b) you're chasing a pattern that isn't getting solved by this approach. Continue — do not keep asking the same question expecting different answers.

### Rule 3: No Stale Kanban List Results
**Problem observed:** Acting on `kanban_list` output that lists tasks in a given area without verifying whether those tasks actually cover the intended work.

**Rule:** `kanban_list` returns cached state at call time. If it lists tasks as ready/running and you're about to create new work in that area, re-verify by inspecting the board state inline or the referenced task contents — do not act on a kanban_list result without confirming it covers your intent.

## Required Testing

None — this is a requirements document only. Implementation will be a separate FIX card against the team-dev-process repo.

## Verification Steps

1. Review spec against team-dev-process standard format requirements
2. Confirm all three rules are fully described with real-world context and actionable criteria
3. Merge to main (spec-only gate: no implementation in this card)
