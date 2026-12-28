# Multi-Horizon Disposition: Fast Tripwire, Slow Rating, Backoff Cadence

## Purpose

Give the team's disposition analysis multiple observation horizons so instability is caught in hours, ratings stay stable over 30 days, and analysis effort itself backs off when the fleet is healthy. This is the mechanical implementation of the "Multi-horizon evidence" and "Reliability first, efficiency second" blocks in `stable/team-dev-process/SKILL.md`.

## Background

The board carries ~1,100 tasks and the dev pool grows with heterogeneous BC-250-class systems. A 30-day window alone is too slow to catch a rogue node (first-pass collapse, REJECT loops, context deaths); a short window alone is too noisy to rate anything. The user's directive: know within a day or hours when something goes crazy, while minimizing chaos in analysis vs work — like exponential backoff.

## Scope

| In scope | Out of scope |
|----------|--------------|
| New `team-health/scripts/multi_horizon.py`: rolling-window slicing of the kanban DB, tripwire flags, asymmetric-authority gate, chaos budget | Rewriting existing `check_*` health scripts |
| Backoff observation-cadence state (per profile) | Changing cron job definitions until evidence demands a tighter tripwire cron |
| Tests for windows, gate, budget | Any change to capability-router (power_class tie-break already landed, 2273a21) |
| Nightly report integration (horizon columns) — gated behind t_fe3d1089 | Hardware acceptance runs (deferred to first real install test) |

## Design

### Evidence store and windows

The kanban DB (tasks + runs + attempts, timestamped) IS the evidence store. No second database. `multi_horizon.py` reads it read-only and slices three rolling windows per profile: fast ≤48h, medium 7d, slow 30d. Windows are query slices, never new storage.

### Metrics per profile × window

- first-pass rate (runs completed first attempt)
- rework rate (runs >1, REJECT/return loops)
- failure mix (timeout, context-death, blocked, transient)
- throughput (completions/day)

### Asymmetric authority (enforced in code)

Fast-window signals may ONLY emit downgrade / fence / hold dispositions. Upgrade dispositions require slow-window evidence. The script refuses to emit a fast-lane upgrade; the gate is unit-tested. Rationale: a fast-lane mistake costs a day, a slow-lane mistake costs a rating.

### Backoff cadence (exponential, per profile)

State file `team-health/evidence/cadence.json` (untracked runtime state, schema in script): each profile has an observation interval. Stable windows double the interval up to a monthly cap; any instability event (fast-window tripwire fires) resets that profile to the fastest horizon. The script emits the recommended cadence per profile; the orchestrator (orchestrator-host) uses it to set analysis frequency. Healthy fleet = rare analysis; rogue node = tight sampling until it steadies.

### Chaos budget

One cycle may emit at most N (default 2) rating-change proposals; the remainder batch to the slow horizon, ordered reliability-first. The loop may not generate more chaos than it removes. Budget value is config, evidence-updatable.

### Heterogeneous fleet scaling

Profiles are discovered from the DB (any profile with runs), not a hardcoded pool. 50 disparate systems produce 50 disposition rows and the same loop runs unchanged. Capability is discovered by attempting atomic cards, never assumed from labels.

## File Changes

- NEW `team-health/scripts/multi_horizon.py` + `team-health/scripts/test_multi_horizon.py`
- EXTEND `team-health/scripts/daily_team_report.py` with horizon columns (gated behind t_fe3d1089 to avoid collision on the nightly report)
- `stable/team-dev-process/SKILL.md` already carries the prose blocks (c6ddae3); this spec is the mechanical contract

## Acceptance Criteria

1. `test_multi_horizon.py` passes offline against a synthetic kanban DB fixture (no live DB writes in tests).
2. Asymmetric gate tested: fast-window-only evidence cannot produce an upgrade; slow evidence can.
3. Backoff cadence tested: stable → doubling to cap; tripwire → reset to fast.
4. Chaos budget tested: >N proposals batch to slow horizon.
5. Profile discovery is data-driven (fixture with 5 profiles yields 5 rows).
6. No `/home/<username>` literals in tracked files; path hygiene gate `git grep -lE '/home/[a-z]'` returns 0 tracked matches.

## Implementation Notes

- Read the kanban DB via env `HERMES_KANBAN_DB` with a `Path.home()`-based default; never hardcode absolute home paths.
- Workers clone from origin (`https://github.com/BuboTheWise/Aedifico.git`), never `git init`.
- QA verifies against ORIGIN (`git grep <sha>`), not a dirty tree.
- Do not wire a sub-daily tripwire cron yet; the daily team-health cron plus cadence state covers the fast horizon until evidence shows otherwise.