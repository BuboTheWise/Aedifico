---
name: capability-router
description: 'Generic self-improving loop components: evidence schema, scoring rules, liveness windows, two-tier in-flight policy.'
version: 0.1.0
author: BuboTheWise
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [loop, routing, self-improving, monitoring, capability]
---

# Capability Router — Generic Loop Components

This skill packages the **generic** pieces of Aedifico's self-improving feedback loop (D3 generalization boundary). Each team adopts it and supplies their own configuration.

## Problem Statement

Orchestration should route by *demonstrated capability* inferred from performance, not by model name or static roster. When agents disappear, the system degrades gracefully — no stale ledger entries, no assumed availability.

**Scope**: measure → score → threshold → qualify → route (or park). The loop closes without persistent state.

## Generic vs Team-Specific Boundary

| Generic (packaged here) | Team-specific (local config) |
|------------------------|------------------------------|
| Evidence schema `{profile, scope, check, result, time}` | Profile roster (`profiles.json`) |
| Scoring/aggregation rules (completion rate, delivery rate, rework-split) | Weights + thresholds per team |
| Liveness window defaults (168h = 7 days) | Probe cadence + reconciliation interval |
| Two-tier in-flight policy (Tier 1 reassign, Tier 2 park) | Routing-pool rules |

## Architecture

### File layout

```
capability-router/
├── SKILL.md              # This file — spec + usage docs
├── config/
│   └── defaults.json     # Generic defaults (liveness window, decay rates)
└── scripts/
    └── capability_router.py  # Derive-on-demand scorer + policy logic
```

### Evidence Schema

Shared with `team-health` skill. Each evidence file follows:

```json
{"profile": "string", "scope": "string", "check": "string", "result": "green|yellow|red", "time": 1733685600}
```

- **profile**: agent identifier (no model names)
- **scope**: card shape or task domain
- **check**: evidence type (kanban completion, health pillar, etc.)
- **result**: outcome (green/yellow/red)
- **time**: Unix timestamp

### Scoring Rules (D1 derive-on-demand, MVP)

No persistent ledger. Scores computed fresh at assignment time from:

1. **Completion signals**: green=1.0, yellow=0.5, red=0.0 → completion rate per profile
2. **Communication delivery rate**: messages sent / expected within scope
3. **Rework-split metrics** (D4 layer 1): infra flakiness (`crashed`, `reclaimed`, `timed_out`) excluded from work-content score

Weighted sum per profile:

```python
score = (completion_rate * W_completion + delivery_rate * W_delivery) / (W_completion + W_delivery)
qualified = score >= THRESHOLD_qualify
```

Weights (`W_*`) and threshold are **team-specific config**, not code.

### Liveness Policy (D2 freshness filtering)

A profile is "maybe gone" when:

- No fresh evidence in **168h** (7 days, default), or
- Health probes persistently red/yellow

Stale evidence ages out of scoring automatically; no manual intervention needed.

### Two-Tier In-Flight Policy

For cards owned by a maybe-gone profile:

- **Tier 1 — reassign**: if another qualified profile exists for the card shape, reassign within routing pool
- **Tier 2 — park**: if no qualified alternate, block with `kind: needs_input`, reason includes offline timestamp

Recovery: when profile returns and probes turn green, cards resume via normal dispatcher path.

## Cron Job — Daily at 04:00 PST

**Schedule**: `0 4 * * *` in `America/Los_Angeles` timezone.

**Skills loaded**: `capability-router`, optional `team-health` if evidence already persisted elsewhere.

**Behavior**:
1. Query kanban task history and team-health evidence directory for current profile outcomes.
2. Compute per-profile capability scores using the generic rules above.
3. Emit report to origin chat: qualified profiles, maybe-gone profiles with stale timestamps.
4. **ACTIVE ASSIGNMENT:** when a card is created with no-assignee (or routed via routing_pool_rules), apply the idle-pick from step 2 and assign it to the qualified idle pool member before dispatch. The dispatcher then enforces caps and routes to that member at dispatch time. This turns the capability-router's `routing_pool_rules` from a report-only suggestion into an active assignment action.

### Cron Configuration (Hermes scheduled job)

**Job ID**: `TBD` | **Schedule**: `0 4 * * *` America/Los_Angeles

```yaml
name: capability-router-daily
schedule: "0 4 * * *"
timezone: America/Los_Angeles
skills: [capability-router]
prompt: |
  Run the capability router skill. Derive on-demand scores from kanban history and team-health evidence.

  Report: qualified profiles for each scope, maybe-gone profiles with stale evidence (>168h), and active assignment of no-assignee cards to idle qualified members.

  No persistent state changes; this is a decision-support output only.
```

## Team Adoption Guide

To adopt the capability-router in your team:

1. **Copy the skill** to your profile's skills directory (or install via CLI):
   ```bash
   cp -r ~/Projects/Aedifico/stable/capability-router ~/.hermes/skills/capability-router
   ```

2. **Supply team config** in `config/profiling.json` (template provided on install):
   ```json
   {
     "profiles": ["bubo", "cthugha", "glaux"],
     "weights": {"completion": 0.6, "delivery": 0.4},
     "threshold": 0.7,
     "liveness_hours": 168,
     "routing_pool_rules": {
       "dev_work": ["bubo", "cthugha", "glaux"],
       "experimental": ["any"]
     }
   }
   ```

3. **Adjust weights/thresholds** in the config file; no code changes needed.

4. **Verify dry-run output** before enabling cron integration.

## CLI Interface

```bash
python3 stable/capability-router/scripts/capability_router.py \
  --profiles-dir ~/.hermes/profiles \
  --evidence-dir ~/.hermes/evidence \
  --dry-run \
  --since-days N    # Optional: scan only last N days (default: all available)
```

### Flags

| Flag | Purpose | Default |
|------|---------|---------|
| `--profiles-dir` | Path to profile directories | `~/.hermes/profiles` |
| `--evidence-dir` | Path to team-health evidence directory | `~/.hermes/evidence` |
| `--dry-run` | Output only, no state changes | `False` (cron uses this) |
| `--since-days N` | Scan window for evidence age | All available history |

### Output Format

```markdown
## Capability Report (YYYY-MM-DD HH:MM PST)

### Qualified Profiles

- bubo: score=0.85, completion_rate=72%, delivery_rate=89% [last check 4h ago]
- cthugha: score=0.68, completion_rate=58%, delivery_rate=71% [last check 8h ago]

### Maybe-Gone (no evidence > 168h)

- nyarlathotep: last seen 201 days ago [status: STALE]

### Dry-Run Routing Suggestions

Card #abc123 (dev-work scope):
  - Qualified alternates: bubo, cthugha
  - Suggested reassignment from: nyarlathotep → bubo

### Infra vs Content Rework Breakdown

bubo: infra_flakiness=0%, content_issues=8%
cthugha: infra_flakiness=2%, content_issues=12%
```

## Success Criteria

| Criterion | Target |
|-----------|--------|
| Configurable weights/thresholds | Yes, via config/profiling.json |
| Dry-run mode produces auditable output | Always |
| Liveness window configurable | Yes, defaults to 168h in `config/defaults.json` |
| Two-tier policy documented | Yes, see routing section above |
| No model names in scoring path | Verified |

## Testing Checklist

- [ ] Derive scores from synthetic evidence files → verify weighted sum matches expected
- [ ] Stale evidence (>168h) excluded from scoring pool
- [ ] Infra flakiness events (`crashed`, `reclaimed`) don't penalize score
- [ ] Output respects routing-pool boundaries (no cross-pool reassignment in dry-run)
- [ ] Cron YAML valid: `hermes cron list` shows job

## Acceptance Criteria

- **Spec text updated:** the normative rule is "no-assignee default + routing applies idle-pick + dispatcher enforces caps + documented exceptions."
- **"Orchestrator reads report and hand-assigns" model replaced:** active assignment replaces report-only dry-run.
- Committed to main branch (see commit message).

## Design Decisions

1. **Pattern-based scoring over pure LLM classification.** Heuristic rules handle the bulk; human review decides borderline cases.
2. **No persistent state between runs.** Each tick is independent — avoids stale cursor issues, accepts bounded scan time for daily cadence.
3. **100-card cap per profile scan.** Bounding time even with large kanban boards.
4. **Team-specific config in JSON.** Weights and thresholds edited without code changes; generic logic untouched.

## References

- D1: derive-on-demand scoring (no ledger, no model names)
- D2: two-tier in-flight policy (reassign → park)
- D3: generalization boundary (generic vs team-specific split)
- `team-health` skill: shared evidence schema `{profile, scope, check, result, time}`
