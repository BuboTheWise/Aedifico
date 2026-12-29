# Async Health Evidence Propagation — Architecture Shift

**Type:** spec  
**Author:** orchestrator-host  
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
- Assignee: profile that owns the failing check (e.g., `gpu-host` for recall failure)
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
  "key": "gpu-host:memory-context:memchorus-recall",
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

## Sink Terminal State, Routing, and Authority (v2 — 2026-12-13)

Section author: gpu-host (user decision 2026-12-13, option B). This section closes the open loop that parked the task-completion-rate placeholder (t_ee923fbf) in `needs_input` as "design under discussion": from the commit of this section, a sink card has a defined terminal state, a mechanical closure rule, a fixed routing chain, and explicit authority. Normative — verifiable by execution, not by discussion.

### Sink definition

A **sink card** (evidence sink / observation card) is a durable kanban observation point for one `(profile, scope, check)` key — not a work item, not a fix request. One open sink per key at any moment (dedup); no sink is created for a key that already has an open sink.

A sink accumulates, per emission:

- **Emission records** per the shared schema `{profile, scope, check, result, time}` — one `task_runs` row (`step_key=health-evidence`) + one comment on the sink + one evidence JSON under `team-health/evidence/`.
- **Breaker state** for the key: `team-health/evidence/<check>-breaker.json` (`breaker_state`, `consecutive_identical`, digest).
- **Disposition** as a comment: action card created (id), or no-action with reason.

The sink body must state: the key, the pointer to the breaker-state file, and the terminal conditions (T1/T2/T3 below) that apply to it.

**Episode semantics.** A sink tracks one *episode* of findings for a key: first emission through recorded disposition. When the sink completes, the episode is closed. If the same key fails again later, that is a new episode — a new sink card — while the breaker-state file keeps the cross-episode consecutive count.

### Terminal state (mechanical closure)

A sink card CLOSES when any one of the following holds. Each is verifiable by execution:

- **T1 — disposition recorded (episode complete).** The sink's latest emission is fully logged (task_runs row + evidence JSON + comment) AND a disposition is recorded: an action card exists as a child of the sink (routed), or a no-action reason is logged (green / informational yellow). The sink then completes; its completion summary cites T1 and the disposition.
- **T2 — pattern superseded.** The Phase-3 consumer migration is verified green for 30 consecutive days (success criterion 5: pillar-4 dual check; 30 consecutive daily green board-verdict records with no gap in `team-health/evidence/`). All remaining open sinks complete as superseded, citing T2.
- **T3 — explicit user decision.** Recorded as a comment on the sink and as `user_decision` in the completion metadata.

**No indefinite parking.** From the commit of this section, a sink card may not sit in `blocked`/`needs_input` without its block reason naming exactly one of T1/T2/T3 as the exit condition. A "parked until routing" without a named exit condition is a spec violation and a finding in the next QA pass. (t_ee923fbf closes under T3, user decision 2026-12-13.)

### Routing rule (evidence → action → QA gate → epic/root)

The chain is a fixed board graph; **fix follows detection**:

1. **Sink** — owner = the profile named in the sink's key (the profile the check measured). Observation only.
2. **Action card** — `parents=[sink_id]`, assignee = the owning profile. It is only dispatchable after the sink's emission is logged.
3. **QA-gate card** — `parents=[action_id]`, assignee = a QA reviewer profile (different from the implementer, per team convention).
4. **Epic/root** — gated on the QA gate: the epic/root lists the QA-gate card as a parent (`parents=[qa_gate_id]`), so the board itself enforces "no epic closes while the QA gate is pending."

A green/no-action episode has link 1 only (sink completes with no-action; links 2–4 do not exist). A red/yellow episode requires links 1–4 before its epic/root closes.

### Dedup + circuit breaker on the sink

The sink is the object the breaker acts on:

- **Dedup:** zero open sinks for the key → create exactly one. One open sink → append only (comment + breaker count); never a second card for the same open episode.
- **Collapse (3 consecutive identical findings, 24h window):** the sink is the single tracking card for the key — no new action card while collapsed; new emissions are comment-only.
- **Break (5 consecutive):** the sink is marked broken (comment + `breaker_state=broken`); new findings log only to `team-health/evidence/breaker.log`; no new comments or action cards on the sink until human re-arm; re-arm is logged in `breaker.log` with actor + timestamp.

### Authority

- A sink may be unblocked/closed only by: (a) its owning profile executing T1 or T2 with evidence cited; (b) an explicit user decision (T3); (c) the coordinator's QA gate passing on the sink's closure when the sink sits in a gated chain (e.g., the spec's own placeholder supersession).
- Health auto-correction (any profile's check scripts) may **OPEN** cards (sinks, actions) but may never **CLOSE** a sink or action card owned by another profile.
- A human re-arm of a broken breaker is an authority event logged in `breaker.log`; it re-arms the key, it does not close the sink.

---

## Verification Steps

Paste on the card before closing:

1. **Schema stability:** evidence JSON shape unchanged (`{profile, scope, check, result, time}`); new delivery metadata in separate `task_runs` table
2. **Circuit breaker test:** run broken check 5 times; verify collapse after 3, break after 5; `breaker.log` populated
3. **Board event visibility:** `hermes kanban runs <task_id>` shows delivery metadata
4. **Consumer pull test:** edification skill pulls evidence from board; no DM sent
5. **Pillar-4 dual check:** both `agent-communication-dm` and `agent-communication-board` green
6. **Sink terminal-state check:** query the board for open sinks in `blocked`/`needs_input` whose block reason does not name T1/T2/T3 — must be zero; any violation is a finding
7. **Routing-chain check:** for each red/yellow episode, verify the sink→action→QA-gate edges exist on the board and the epic/root lists the QA gate as a parent (`parents=[qa_gate_id]`)
8. **T2 supersede check (at migration end):** 30 consecutive daily green board-verdict records with no gap in `team-health/evidence/`; then all remaining open sinks complete citing T2

---

## Changelog

- **v1 (2026-12-12):** initial spec. Greenfield architecture shift from synchronous DM broadcast to async kanban task dependencies. Three-tier circuit breaker, delivery metadata in `task_runs`, pillar-4 evolution.
- **v2 (2026-12-13):** Sink Terminal State, Routing, and Authority section (gpu-host, per user decision 2026-12-13, option B). Sink definition + episode semantics, mechanical closure (T1 disposition recorded / T2 migration superseded at 30 days board-green / T3 explicit user decision), no-indefinite-parking rule, fixed routing chain (sink → action → QA gate → epic/root, fix-follows-detection), dedup + breaker obligations on the sink, authority (owning-profile close, health may open but never close another profile's). Closes the t_ee923fbf placeholder loop (superseded, T3).