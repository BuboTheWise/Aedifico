---
name: pre-flight-check
description: "Git-state + gateway-health pre-flight; probe-fail → block, don't queue."
version: 0.2.0
author: orchestrator-host (from edification pass)
---

# Pre-Flight Check for Dependent Tasks

When a task depends on uncommitted changes in a sibling component or file:

1. **ALWAYS** run `git status --short` in the relevant project directory *before* starting work unit.
2. Identify which files are uncommitted that you depend on (check diff or ask user if unclear).
3. Use one of:
   - If you can safely commit them: commit blockers first, then start your task
   - If they're not ready to merge: create mock data/state files upfront to unblock testing/verification, with a TODO comment marking where the real data will come from once committed
4. Clean up any mock files before committing or on next session startup.
5. Log this as a finding for edification passes — repeated pre-flight dependency is signal for automation.

### Example pattern

```bash
cd ~/Projects/<project> && git status --short | grep 'core/probe'
# If probe_fetch has uncommitted changes affecting probe_status output:
mkdir -p captures/.probe_state  # or wherever expected
# Write minimal mock that mirrors the expected real format
```

### When to skip
- Task is purely code review, doc editing, or design — no execution dependency.
- You can inline a simple conditional check (e.g., `if os.path.exists(...)`).
- The user explicitly says "assume X works" for this unit.

## Gateway/Service Health Probe (v0.2.0)

For any card that dispatches work into a service — the Hermes gateway/dispatcher, an external API, a CI runner — run a health probe before starting work, in addition to the git-state checks above (backlog P4 / FM4: gateway `service_identity_unverified`):

1. **Liveness** — a real probe returns a successful response: `hermes status` for the local gateway (the Gateway line shows `✓ running`), or the service's own health endpoint. Timeout, error, or `✗` = unhealthy.
2. **Identity** — the response comes from the expected instance: the right profile, the right install directory, the right service name. A healthy *wrong* instance is a misattribution (`service_identity_unverified`), not a healthy service — a status or timeout attributed to the wrong instance is a service defect, not a worker defect.
3. **On probe failure or identity mismatch** — `kanban_block` the card immediately, with the probe output as the reason. Never queue work into a dead or mis-identified gateway: work queued into an unhealthy service turns a visible dispatch defect into an unattributable worker failure (worker-loss vs. gateway-refusal).

The probe is a dispatch precondition (author's/orchestrator's duty), not a worker duty — the worker's own liveness is covered by the heartbeat rule in development-process (Pre-Flight Checklist, v0.5.7).
