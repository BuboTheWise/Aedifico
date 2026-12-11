# Evidence Schema

**Status:** `active` — schema used by all team-health pillars and the Loop MVP.
**Date:** 2026-12-11

---

## Overview

Every team-health check writes evidence files under `team-health/evidence/` in a shared JSON
schema. The schema is `{profile, scope, check, result, time}` — minimal, deterministic, and
traversable by any consumer (scorer, router, auditor).

No model names appear anywhere in evidence content. Scoring is outcome-based only.

---

## Schema

```json
{
  "profile": "<profile-name>",
  "scope": "<scope-slug>",
  "check": "<check-name>",
  "result": {
    "status": "green|yellow|red",
    "details": "<human-readable summary>",
    "metrics": {
      "<key>": "<value>"
    }
  },
  "time": "2026-12-08T00:00:00Z",
  "_evidence": {
    "score_source": "<derivation-method>",
    "scores": { "<component>": <0.0-1.0>, ... },
    "composite": <0.0-1.0>,
    "threshold": <null|float>,
    "tasks": ["<task-id>", ...]
  }
}
```

---

## Scoring dimensions

| Dimension      | Scope                      | Check                        | Verdict → Score |
|----------------|----------------------------|------------------------------|-----------------|
| Completion     | `workflow-efficiency`      | `task-completion-rate`       | green=1.0, yellow=0.5, red=0.0 |
| Communication  | `communication`            | `delivery-rate`              | green=1.0, yellow=0.5, red=0.0 |
| Recall         | `memory`                   | `recall-consistency`         | green=1.0, yellow=0.5, red=0.0 |
| Liveness       | `liveness`                 | `profile-heartbeat`          | green=1.0, yellow=0.5, red=0.0 |
| Infra-isolation (D1 only) | derived from kanban run history | — | 1 - content_issue_rate |

Composite = weighted sum of all component scores × freshness decay.

Weights are team-specific config (D3), not code. Default: `completion=0.35`, `communication=0.25`, `recall=0.20`, `liveness=0.10`, `infra_isolation=0.10`.

---

## Scoring sources

1. **Evidence files** — `{profile, scope, check, result, time}` JSON files in `team-health/evidence/`.
   Parsed in `load_evidence()` / `load_profile_evidence()`.
2. **Kanban run history** — SQLite read of `task_runs` (outcomes, profiles) and `task_events`
   (blocked/needs_input) for infra-isolation scoring.

---

## Freshness decay

| Condition            | Decay |
|----------------------|-------|
| Evidence ≤ 168h old  | 1.0   |
| Evidence > 168h, ≤ 336h | Linear decay 0.5 → 0.0 |
| Evidence > 336h old  | 0.0   |

Stale evidence is excluded from scoring entirely.

---

## Qualification

A profile is `qualified` when its composite score meets or exceeds the team threshold
(default 0.45, configurable via `--threshold`). Unqualified profiles receive a yellow
verdict in routing decisions.

---

## Consumers

- **Capability scorer** (`check_capability.py`): reads evidence + kanban runs, emits per-profile scores.
- **Routing procedure** (`docs/two-tier-routing-procedure.md`): uses D1 scores + D2 liveness for Tier 1 reassign / Tier 2 park.
- **Auditors**: `--dry-run` mode prints all per-profile scores for review.
