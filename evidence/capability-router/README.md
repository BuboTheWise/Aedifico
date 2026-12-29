# Capability Router Evidence Directory

## Purpose
This directory stores routing decisions and routing-related metrics for the capability router, including:

- **routing-decisions.jsonl**: Line-delimited JSON file recording all task-to-worker assignments with complexity class dimension
- **capability-{profile}-*.json**: Profile capability evidence (completed, delivery status from team-health)

## Evidence Schema (for routing-decisions.jsonl entries)
```json
{
  "timestamp": "2026-12-29T00:09:00Z",
  "task_id": "t_abc123",
  "complexity_class": "small|medium|heavy",
  "power_class": "...",
  "selected_model": "...",
  "selected_provider": "...",
  "class_routed": true,
  "route_reason": "...",
  "member": "bubo",
  "applied": true,
  "tag": "ASSIGN|POOL_RANKED|..."
}
```

## Analysis Queries
- Heavy-card re-cut prevention: filter for `complexity_class:heavy` and verify routing to glaux provider
- Model utilization by class: group by complexity_class → count/model/provider combinations
