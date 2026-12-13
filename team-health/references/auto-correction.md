# Auto-correction Mechanism

## Overview
When a pillar reports `review` or `red`, the system automatically addresses issues via kanban card creation without requiring manual intervention.

## Automatic Addressing Flow

1. **Card creation:** Health check failure triggers issue creation in Polygraph/GitHub with appropriate severity tag based on result:
   - `red` → P0/P1 issue (critical, auto-escalated)
   - `yellow` → P2 issue (warning, requires attention within SLA)
   - `review` → Pending triage card

2. **QA gate progression:** Cards progress through review → completion states automatically as fixes land and QA passes. Each gate transition requires evidence of successful remediation.

3. **Verification:** Once fixes are applied and verified, pillar re-runs via task dependency chain (the `kanban.task_runs` entry points to the follow-up verification task).

4. **Green state restoration:** Pillar returns to green once underlying issue is resolved; cached evidence is discarded after successful fresh verification.

## Manual Escalation Thresholds
Manual intervention is only triggered for:
- Infrastructure blockers (no fix available in repo context)
- Semantic failures that cannot auto-correct (architectural changes required)
- Issues exceeding SLA thresholds without automatic remediation progress

## Self-calibration Note
Adaptive threshold logic comparing metrics against historical distribution is deferred until after core async refactoring stabilizes. Current implementation uses fixed severity mappings to tags.
