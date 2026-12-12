# Async Health Evidence Propagation — Architecture Shift

**Type:** spec  
**Author:** nyarlathotep  
**Date:** 2026-12-12  
**Target:** team-health SKILL.md (new "Evidence Delivery Pattern" section), check scripts (delivery metadata), edification skill (message_agent removal for health checks)  
**Predecessor implementation:** none (greenfield architecture)  
**Related specs:** spec-loop-prevention-guardrails.md (loop detection), kanban-reassign-spec.md (board coordination)

---

## Executive Summary

**Current state:** Health evidence propagates via synchronous `message_agent` DM broadcasts. Each health check run DMs findings to affected profiles (cross-agent reconciliation in edification, pillar-4 agent-communication measurement). This creates three failure modes:

1. **Dropped DMs with no consumption signal** — pillar-4 documented false positive: status `queued` in sender's `state.db` but body absent from recipient's transcript. Synchronous DMs fail silently.
2. **No dependency gating** — DM broadcast doesn't serialize work; recipients receive noise without work items. Loop-prevention guardrails exist for card duplication but not for DM flooding.
3. **Side-channel routing** — team-dev-process skill already mandates kanban-first routing for task dispatch ("task-completion notes and unblock events MUST propagate only through the kanban board, never via message_agent"), but health evidence still uses DM broadcast. Inconsistent architecture.

**Target state:** Health evidence propagates as async kanban task dependencies. Evidence records remain schema-stable (`{profile, scope, check, result, time}`), but delivery shifts from DM broadcast to board-native propagation:

- Health checks emit evidence → evidence becomes kanban card bodies/comments/attachments
- Parent/child dependency edges express propagation (action cards for red verdicts are children of evidence/run cards)
- Consumers (routing, edification) pull at dispatch time via `kanban_show` (which already injects parent handoffs)
- Circuit breaker prevents queue overflow when evidence production exceeds consumption

**Migration path:** check scripts write delivery metadata to kanban DB (t_0a3a7e21), team-health SKILL.md documents new pattern (t_33e5e8b2), edification skill removes message_agent for health reconciliation.

---

## Architecture

### 1. Evidence Flow Transformation

**Before (synchronous DM broadcast):**
```
health check runs → emits evidence JSON → DMs findings to affected profiles
                    ↓
              recipient receives DM (may drop silently)
                    ↓
              no work item created, no dependency tracking
```

**After (async kanban task dependencies):**
```
health check runs → emits evidence JSON → writes delivery metadata to kanban.task_runs
                    ↓
              creates/updates kanban card (body = evidence JSON, attachment = full record)
                    ↓
              action cards (if red verdict) created with parents=[evidence_card]
                    ↓
              consumer dispatches → pulls evidence via kanban_show → parent handoffs injected
```

**Key difference:** propagation becomes **pull-based** (consumer reads board at dispatch time) instead of **push-based** (sender DMs synchronously). The dispatcher is the consumer loop; no synchronous send needed.

### 2. Board-Native Evidence Pattern

**Evidence card structure:**
- **Title:** `[HEALTH] <scope> — <check> <verdict>` (e.g., `[HEALTH] memory-context — memchorus-recall green`)
- **Body:** evidence JSON `{profile, scope, check, result, time}` + human-readable summary
- **Attachment:** full evidence record (if large), linked to task via `kanban_attach`
- **Status:** `done` (evidence-only) or `ready` (action card for red verdict)
- **Parent/child:** action cards for red verdicts are children of evidence/run card

**Action card pattern (red/yellow verdicts):**
- Child card created with `parents=[evidence_card_id]`
- Assignee: profile that owns the failing check (e.g., `cthugha` for recall failure)
- Body: remediation instructions + link to evidence card
- Dependency gating: action card stays `todo` until evidence card completes (expresses "fix follows detection")

**Dedup rule:** repeated findings for same `(profile, scope, check)` collapse to single tracking card + comment (prevents board flooding). Use `kanban_comment` to append new evidence to existing card; only create new card if scope changes or >7 days elapsed since last evidence.

### 3. Circuit Breaker for Queue Overflow

**Problem:** if a check produces red verdict every cycle (e.g., broken script, missing dependency), evidence production exceeds consumption → board floods with action cards.

**Solution: three-tier circuit breaker** (mirrors loop-prevention-guardrails Rule 2):

1. **Collapse mode (auto):** after 3 consecutive identical findings for same `(profile, scope, check)` within 24h, collapse to single tracking card + comment. Stop creating new action cards.
2. **Break mode (auto):** after 5 consecutive identical findings, circuit breaker opens. All subsequent evidence for that `(profile, scope, check)` is logged to `<team-health>/evidence/breaker.log` (no board cards created). Requires human clear before re-arming.
3. **Re-arm mode (manual):** human reviews `breaker.log`, fixes root cause, runs `hermes kanban promote` on collapsed tracking card to resume normal flow.

**Implementation:** check scripts maintain rolling window in `<team-health>/evidence/<check>-breaker.json`:
```json
{
  "key": "cthugha:memory-context:memchorus-recall",
  "consecutive_identical": 3,
  "last_finding": "2026-12-12T18:00:00Z",
  "breaker_state": "collapsed",
  "rearm_required": true
}
```

### 4. Delivery Metadata in kanban.task_runs

**Current state:** check scripts write evidence to `<team-health>/evidence/*.json` files. Board has no record of evidence delivery.

**New pattern:** check scripts also write delivery metadata to `kanban.task_runs` table (read-only probe pattern from team-insights-reporter skill):

```python
import sqlite3
con = sqlite3.connect('file:~/.hermes/kanban.db?mode=ro', uri=True)
con.execute("""
  INSERT INTO task_runs (task_id, worker, status, started_at, finished_at, outcome, error)
  VALUES (?, ?, ?, ?, ?, ?, ?)
""", (task_id, 'health-check', 'complete', started, finished, 'evidence-emitted', None))
con.commit()
```

**Benefit:** delivery is observable on the board; `hermes kanban runs <task_id>` shows evidence delivery history. Pillar-4 measurement shifts from DM delivery rate (state.db) to board event rate (task_runs table).

### 5. Pillar 4 Evolution

**Current state:** pillar-4 `agent-communication` measures `message_agent` delivery success rate from profile `state.db`.

**After migration:**
- Health evidence delivery measured via `task_runs` table (board events)
- `message_agent` DM measurement remains valid for non-health uses (edification reconciliation, direct questions)
- Pillar-4 check script (`check_communication.py`) splits into two checks:
  - `agent-communication-dm` — measures DM delivery rate (unchanged)
  - `agent-communication-board` — measures board event delivery rate (new)

**Migration:** both checks run in parallel for 30 days; old check deprecated after confirmation that board events are reliable.

---

## Migration Plan

### Phase 1: Foundation (t_0a3a7e21)

**Objective:** update check scripts to write delivery metadata to kanban DB.

**Tasks:**
1. Add delivery metadata write to each check script (`check_recall.py`, `check_polygraph.py`, `check_completion.py`, etc.)
2. Test with dry-run: verify `task_runs` table populated correctly
3. Add circuit breaker logic (rolling window, collapse mode, break mode)

**Acceptance criteria:**
- Each check script writes delivery metadata after emitting evidence
- Circuit breaker collapses repeated findings after 3 consecutive identical
- No regression in evidence file output

### Phase 2: Documentation (t_33e5e8b2)

**Objective:** document new architecture in team-health SKILL.md.

**Tasks:**
1. Add "Evidence Delivery Pattern" section to team-health SKILL.md
2. Document board-native evidence pattern (card structure, action cards, dedup rule)
3. Document circuit breaker (three-tier, re-arm procedure)
4. Update pillar-4 description (DM + board checks)

**Acceptance criteria:**
- Section clearly explains shift from DM broadcast to board-native propagation
- Migration path documented (phases, acceptance criteria)
- Examples provided for each pattern

### Phase 3: Consumer Migration (future cards)

**Objective:** update consumers to pull from board instead of DM.

**Tasks:**
1. Edification skill: remove message_agent for health reconciliation; pull from board
2. Routing skill: pull evidence via `kanban_show` parent handoffs
3. Sentinel dashboard: read board events instead of DM delivery rate

**Acceptance criteria:**
- No DM broadcast for health evidence after migration
- Consumers pull evidence at dispatch time
- Pillar-4 board check green for 30 consecutive days

---

## Success Criteria

1. **No synchronous DM broadcast for health evidence** — all delivery via kanban board
2. **Delivery observable on board** — `task_runs` table shows evidence emission history
3. **Circuit breaker prevents queue overflow** — breaker.log shows collapse/break events; no board flooding
4. **Consumer migration complete** — edification, routing, sentinel pull from board (not DM)
5. **Pillar-4 board check green** — 30 consecutive days of reliable board event delivery

---

## Risks & Mitigations

| Risk | Mitigation |
|------|------------|
| Board DB write contention | Use read-only probe pattern (`mode=ro`); writes batched in check script exit |
| Circuit breaker false positive (collapses legitimate findings) | Manual re-arm procedure; human review of `breaker.log` weekly |
| Consumer migration incomplete (DM + board both active) | 30-day parallel run; old check deprecated only after board check green |
| Evidence schema drift (new fields break consumers) | Schema version field in `health-rules.json`; consumers check version before parsing |

---

## Verification Steps

Paste on the card before closing:

1. **Schema stability:** evidence JSON shape unchanged (`{profile, scope, check, result, time}`); new delivery metadata in separate `task_runs` table
2. **Circuit breaker test:** run broken check 5 times; verify collapse after 3, break after 5; `breaker.log` populated
3. **Board event visibility:** `hermes kanban runs <task_id>` shows delivery metadata
4. **Consumer pull test:** edification skill pulls evidence from board; no DM sent
5. **Pillar-4 dual check:** both `agent-communication-dm` and `agent-communication-board` green

---

## Changelog

- **v1 (2026-12-12):** initial spec. Greenfield architecture shift from synchronous DM broadcast to async kanban task dependencies. Three-tier circuit breaker, delivery metadata in `task_runs`, pillar-4 evolution.