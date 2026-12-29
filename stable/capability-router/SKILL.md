---
name: capability-router
description: 'Generic self-improving loop components: evidence schema, scoring rules, liveness windows, two-tier in-flight policy.'
version: 0.3.0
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
│   └── defaults.json     # Generic defaults (liveness, decay, QRP power-class map)
└── scripts/
    ├── capability_router.py      # Derive-on-demand scorer + policy logic  
    └── test_capability_router.py # Integration tests for main() end-to-end flow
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

- **Completion signals**: green=1.0, yellow=0.5, red=0.0 → completion rate per profile
- **Communication delivery rate**: messages sent / expected within scope
- **Rework-split metrics** (D4 layer 1): infra flakiness (`crashed`, `reclaimed`, `timed_out`) excluded from work-content score

Weighted sum per profile:

```python
score = weights[0] * completion_rate + weights[1] * delivery_rate
qualified = score >= threshold
```

Weights are read from team config keys `weights.completion` and `weights.delivery` with defaults (0.7, 0.3). CLI flags (`--weights-completion`, `--weights-delivery`) override both config and defaults. Threshold uses config's `threshold` key; argparse has no default (reads `None`). The router falls back to 0.6 only when config provides no threshold value.

Eligibility gate: members with score < threshold are excluded from active assignment consideration but still included in ranking for idle-pick fallback (AC2: busy members defer to idle ones). If ALL pool members are unqualified, the board never stalls due to idle-pick fallback.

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
4. **ACTIVE ASSIGNMENT** (`--assign`, applied mode): for each no-assignee card in a
   dispatchable lane (`ready` or `todo`), resolve the routing pool for the card's scope
   (`routing_pool_rules` in team config; falls back to the default dev pool), read the
   idle-balance data source (`idle_balance_check.pool_states()` — the same single source
   of truth for "idle" that the sweep reports on), rank pool members
   (idle first, then lowest load, then lowest power class — QRP tie-break, then stable
   pool order), and write the decision to the
   board: `UPDATE tasks SET assignee=…` plus an `assigned` task event carrying the full
   ranking (member + idle score + load + power class + scope check + runner-up), source
   `capability-router.idle-pick`. The write is a single `BEGIN IMMEDIATE` transaction
   with a `WHERE assignee IS NULL` guard, so a concurrent assignment wins cleanly
   instead of clobbering it. Every decision is also appended to
   `<evidence-dir>/capability-router/routing-decisions.jsonl`.
   The dispatcher then enforces caps (`max_in_progress_per_profile`) and launches that
   member at dispatch time. This turns `routing_pool_rules` from a report-only
   suggestion into an active assignment action.
5. **Dispatcher fallback** (defense in depth): the gateway config
   `kanban.default_assignee` is set to a pool member (`gpu-host`), not the
   orchestrator — so if the router never runs, a card still lands on a pool member
   instead of the orchestrator.

### Cron Configuration (Hermes scheduled job)

**Registered**: `capability-router-rebalance` (job id `3b2019d878a0`, `0 */6 * * *` PST, no-agent script mode). Canonical wrapper: `scripts/rebalance_cron.sh` (repo); the profile scripts dir holds a 2-line exec stager because cron rejects symlink traversal. Silent when balanced; one-line notice only when cards move.

**Daily decision-support job (unregistered; on-demand via CLI)**: schedule `0 4 * * *` America/Los_Angeles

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
     "profiles": ["node-1", "gpu-host", "node-2"],
     "weights": {"completion": 0.6, "delivery": 0.4},
     "threshold": 0.7,
     "liveness_hours": 168,
     "power_class": {"node-1": 0, "gpu-host": 1, "node-2": 0},
     "routing_pool_rules": {
       "dev_work": ["node-1", "gpu-host", "node-2"],
       "experimental": ["any"]
     }
   }
   ```

3. **Adjust weights/thresholds/power-class** in the config file; no code changes needed. Power class is the QRP tie-break (team-dev-process *Minimum Power*): lowest class wins ties among idle, qualified members; unconfigured members default to 0 (QRP).

4. **Verify dry-run output** before enabling cron integration.

## CLI Interface

```bash
# report-only (default): capability + liveness, no board mutation
python3 stable/capability-router/scripts/capability_router.py \
  --evidence-dir ~/.hermes/evidence

# ACTIVE ASSIGNMENT — card-creation flow: route one unassigned card
python3 stable/capability-router/scripts/capability_router.py \
  --assign --task <task_id> --scope dev_work

# ACTIVE ASSIGNMENT — sweep all unassigned ready/todo cards
python3 stable/capability-router/scripts/capability_router.py --assign

# preview without writing
python3 stable/capability-router/scripts/capability_router.py --assign --dry-run

# machine-readable (assignment progress goes to stderr; stdout is pure JSON)
python3 stable/capability-router/scripts/capability_router.py --assign --json

# WORKLOAD REBALANCE — even out assigned ready/todo load across the dev pool
python3 stable/capability-router/scripts/capability_router.py --rebalance
```

### Flags

| Flag | Purpose | Default |
|------|---------|---------|
| `--evidence-dir` | Path to team-health evidence directory | `~/.hermes/evidence` |
| `--profile-dir` | Path to profile directories | `~/.hermes/profiles` |
| `--team-config` | Explicit team config path (overrides search) | auto-search |
| `--threshold` | Minimum capability score for eligibility, CLI overrides config value which uses default 0.6 | `0.6` |
| `--weights-completion` | Weight for completion in score computation, overrides config/completion default 0.7 | None (use config or default) |
| `--weights-delivery` | Weight for delivery in score computation, overrides config/delivery default 0.3 | None (use config or default) |
| `--assign` | Apply ACTIVE ASSIGNMENT (board mutation) | `False` (report-only) |
| `--task <id>` | Restrict `--assign` to one card | all unassigned ready/todo |
| `--scope <name>` | Routing-pool scope key | `dev_work` |
| `--window-days N` | Idle-qualification window | `7` (team-dev-process) |
| `--db <path>` | Kanban board to route on | `~/.hermes/kanban.db` |
| `--dry-run` | With `--assign`: show decisions, no writes | `False` |
| `--rebalance` | Move assigned ready/todo cards from the most-loaded active dev-pool member to the least-loaded until skew < threshold | `False` |
| `--max-moves N` | Cap cards moved per rebalance run | `5` |
| `--json` | Machine-readable report | human-readable |

### Decision Log

Every routing decision (applied, preview, or unresolved) is appended to
`<evidence-dir>/capability-router/routing-decisions.jsonl` — one JSON line per
decision with task id, member, idle score, load, power class, scope, scope
source, window, runner-up, and the full pool ranking. This is the audit trail
for AC3.

### Output Format

```markdown
## Capability Report (YYYY-MM-DD HH:MM PST)

### Qualified Profiles

- node-1: score=0.85, completion_rate=72%, delivery_rate=89% [last check 4h ago]
- gpu-host: score=0.68, completion_rate=58%, delivery_rate=71% [last check 8h ago]

### Maybe-Gone (no evidence > 168h)

- orchestrator-host: last seen 201 days ago [status: STALE]

### Dry-Run Routing Suggestions

Card #abc123 (dev-work scope):
  - Qualified alternates: node-1, gpu-host
  - Suggested reassignment from: orchestrator-host → node-1

### Infra vs Content Rework Breakdown

node-1: infra_flakiness=0%, content_issues=8%
gpu-host: infra_flakiness=2%, content_issues=12%
```

## Success Criteria

| Criterion | Target |
|-----------|--------|
| Configurable weights/thresholds | Yes, via config/profiling.json |
| Dry-run mode produces auditable output | Always |
| Liveness window configurable | Yes, defaults to 168h in `config/defaults.json` |
| Two-tier policy documented | Yes, see routing section above |
| QRP power-class tie-break | Yes, config-driven (`power_class`); lowest class wins ties; equal classes preserve pool order |
| No model names in scoring path | Verified |

## Testing Checklist

- [ ] Derive scores from synthetic evidence files → verify weighted sum matches expected
- [ ] Stale evidence (>168h) excluded from scoring pool
- [ ] Infra flakiness events (`crashed`, `reclaimed`) don't penalize score
- [ ] Output respects routing-pool boundaries (no cross-pool reassignment in dry-run)
- [ ] QRP power-class tie-break: tied idle members of different classes resolve to the lowest class; equal or absent classes preserve pool order
- [ ] Cron YAML valid: `hermes cron list` shows job

## Acceptance Criteria

- **Spec text updated:** the normative rule is "no-assignee default + routing applies idle-pick + dispatcher enforces caps + documented exceptions."
- **Config weights and threshold effective defaults:** CLI flag overrides config value, which uses config keys as defaults (0.7/0.3 for weights, 0.6 for threshold).
- **Eligibility gate applied:** unqualified members never receive assignments in active mode; zero evidence → idle-pick fallback still assigns; gate_applied recorded in decision log.
- **CLI flags `--weights-completion` and `--weights-delivery`** override config values when specified together; single flag uses config default for the other.
- Dry-run mode produces auditable output | Always
- Liveness window configurable | Yes, defaults to 168h in `config/defaults.json`
- Two-tier policy documented | Yes, see routing section above
- No model names in scoring path | Verified

## Unit Tests

Run tests from the capability-router/scripts directory:

```bash
python3 test_capability_router.py
```

Test coverage:
- compute_capability_score with various weight configurations
- eligibility gate filtering for qualified/unqualified members
- idle-pick fallback when all pool members are unqualified
- ranking order (idle first, then by load, then lowest power class — HAM minimum-power principle, team-dev-process *Minimum Power (QRP)*: QRP capacity is abundant as the BC-250 fleet grows; high power is the scarce resource, escalated one evidence-driven step at a time, never by default — pool roster order is the final stability fallback)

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
