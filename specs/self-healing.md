# Spec: Worker Self-Healing — Crash-Loop Detection & Bounded Auto-Reclaim

**Review:** See [self-healing-review.md](self-healing-review.md) for proposed corrections to resolve before enabling automatic writes.

**Type:** spec
**Author:** nyarlathotep (orchestrator)
**Date:** 2026-12-30
**Target:** `team-health/scripts/self_heal.py` + `team-health/scripts/test_self_heal.py` (new), team-health skill update, cron registration
**Incident that motivated this:** 2026-12-30 overnight — glaux worker crash-looped ~20x (00:38–08:24) on a "Context compression is already running" deferral at session start; dispatcher breaker tripped at `consecutive_failures=*** (DEFAULT_FAILURE_LIMIT); 5 glaux tasks sat `gave_up`/`blocked` all night while the profile sat idle. A human had to manually reset failure counts and unblock. This spec makes that recovery automatic and bounded.

## Objective

Detect worker crash-loops per profile, classify the failure signature, and apply **bounded** board-native remediation (reset failure counters, re-queue tasks) without human intervention — escalating to a human when the failure is deterministic rather than transient.

## Design constraints (non-negotiable)

1. **Board-native, read-mostly.** The detector scans `kanban.db` read-only. Remediation writes only to board state (task status, `consecutive_failures`, comments) — never to another profile's model, skills, MemChorus, or config. This respects the separation rule: health emits evidence; routing/remediation is a board operation.
2. **Bounded repair, self-breaking.** Every auto-reclaim counts against a per-profile, per-signature budget (default: 3 reclaims / 24h / signature). When the budget is exhausted, the healer STOPS reclaiming that profile+signature and escalates via a `[HEALTH]` card. A deterministic failure must become a human decision, not an infinite retry loop. This mirrors the existing team-health circuit breaker (collapse after 3, break after 5).
3. **Never reclaim judgment blocks.** Tasks a worker deliberately blocked with a substantive reason (`blocked by worker decision`) are signal, not noise — the healer does not touch them. Only infrastructure signatures are auto-reclaimed.
4. **No reclaim into a dead endpoint.** If the failure signature is endpoint-down (connection refused/timeout), the healer probes the profile's endpoint first. Endpoint red → hold tasks, escalate, retry probe on next run. Endpoint green → reclaim is safe.
5. **Evidence every run.** Each run appends evidence `{profile, scope: "worker-crashloop", check, result, time}` and logs remediations to `team-health/reports/breaker.log` (append-only, same pattern as existing breakers).

## Detection

Per profile (dev pool: bubo, cthugha, glaux), scan the kanban DB:

| Signal | Detection | Class |
|---|---|---|
| Breaker-tripped task | `consecutive_failures >= DEFAULT_FAILURE_LIMIT` and status `blocked` | crash-loop |
| Repeated identical failure | ≥2 runs of same task failed (crashed/timed_out/spawn_failed) with identical error signature in 24h | crash-loop |
| Compression deferral | `last_failure_error` matches `Context compression is already running\|compression.*lock\|turn deferred` | `compression` |
| Endpoint down | `last_failure_error` matches `connection refused\|timeout.*endpoint\|ollama.*error` | `endpoint` |
| Timeout | `last_failure_error` matches `timed_out\|timeout` (non-endpoint) | `timeout` |
| Unknown crash | anything else non-zero | `crash` |
| Worker judgment block | blocked with substantive worker-authored reason | `judgment` — NEVER auto-reclaim |

## Remediation (per run, bounded)

1. For each crash-loop task with an infra signature (`compression`, `endpoint`-green, `timeout`, `crash`):
   - If reclaim budget for (profile, signature) in last 24h < 3: reset `consecutive_failures=*** clear `last_failure_error`, set status `ready` (dispatcher re-queues), append comment `self-heal: reclaimed (signature=<sig>, attempt=<n>/<budget>)`.
   - If budget exhausted: open ONE `[HEALTH]` card per profile+signature with the diagnosis and the last 3 failure signatures; stop reclaiming.
2. `endpoint` signature with endpoint red: do not reclaim; escalate as above; re-probe next run.
3. `judgment`: ignore (human/lead decision).
4. Run summary evidence appended regardless of outcome; exit 0 (green), 1 (yellow: reclaimed or held), 2 (red: escalated).

## Success criteria

1. `self_heal.py` detects the 2026-12-30 glaux crash-loop pattern from a seeded fixture DB and reclaims exactly the infra tasks (not the judgment block), resetting counters.
2. Budget exhaustion opens exactly one `[HEALTH]` escalation card per profile+signature and stops reclaiming.
3. Endpoint-red hold works: no reclaim while probe is red; reclaim proceeds once green.
4. `test_self_heal.py` passes against fixture DBs (no live board mutation in tests).
5. Cron registered via the team-cron-registry skill (canonical registry updated); cadence hourly during dispatch hours is acceptable; interval is config, not hardcoded.
6. team-health SKILL.md updated with the new check; skill reinstall follows the canonical repo + reinstall rule (no hand-editing `~/.hermes`).

## Out of scope (v1)

- Auto-tuning context/num_ctx when the `compression` signature is deterministic (that is an escalation, not a heal — the healer reports, the human decides).
- Cross-host profiles (local-only v1; schema is host-agnostic for later).
- Reclaiming `review`/`triage` states.