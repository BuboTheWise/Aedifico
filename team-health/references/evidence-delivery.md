# Evidence Delivery Pattern

## Overview
Health checks are asynchronous, non-blocking tasks written to the kanban board with proper dependencies. This replaces synchronous message_agent broadcasting for health evidence propagation.

## Workflow Steps

1. **Check execution:** Each health pillar (memchorus-recall, polygraph-health, etc.) runs as a standalone task with its own workspace isolation. Parallel evidence collection enables independent pillars to fire simultaneously; results aggregate with priority weighting.

2. **Evidence delivery:** Check results written to `kanban.task_runs` table keyed by `{check_id, profile, timestamp}`. Schema: `{profile, scope, check, result.status, result.details, result.metrics, time}`. All writes land in a single transaction for atomicity; the kanban board is the durable sink for state trajectory reconstruction.

3. **Evidence chain tracking:** Every task run produces evidence that can be reconstructed over time. The `kanban.task_runs` table preserves complete history of check executions and outcomes, enabling forensic analysis of how team health evolved during incidents or deployments. State transitions (green → yellow → red → green) are visible in the evidence chain for compliance audits.

4. **Routing consumption:** a_edificio reads `kanban.task_runs` via `hermes kanban list --filter=health-check*` to gather current team health snapshot. Reads are bounded (last 24h by default) to avoid backpropagating stale verdicts.

5. **Circuit breaker:** If task queue exceeds `--max-queue-size` (default 10 concurrent health tasks), new checks enter a waiting state with degraded mode activated — fallback to cached last-known-good evidence for non-critical pillars, full verification queued once slot available.

## Why async over message_agent
User feedback during this improvement phase explicitly rejected message_agent for health evidence propagation due to agent overload causing queue buildup and delayed delivery. Kanban task dependencies provide:
- Proper serialization of concurrent health checks
- Workspace isolation (each pillar runs independently)
- Automatic consumption patterns matching existing development workflow
- No second scoreboard — all pillars use shared evidence schema
