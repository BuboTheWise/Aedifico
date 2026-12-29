# Complexity-Class → Model/Context Routing Specification

## Overview
Route tasks by complexity class (small/medium/heavy) alongside power_class to avoid 64K context binding constraint failures. Heavy cards that die in compression get fed back to the re-cut loop, but routing by class prevents them from entering in the first place.

## Complexity Classes

### Classification Criteria
- **small**: ≤ 1536 tokens input, simple logic (< 3 function calls), low uncertainty
- **medium**: 1537–4096 tokens input, moderate complexity (3–8 calls), standard uncertainty
- **heavy**: > 4096 tokens input OR complex multi-step OR high uncertainty

### Model/Provider Pinning per Class
- **small** → BC-250-class lane (smaller models for cost efficiency)
- **medium** → Default lane based on profile config
- **heavy** → glaux headless larger-model lane (full context available, no compression needed)

## Implementation Pattern

### Router Contract
The capability router reads task complexity metadata alongside power_class from task payload. If `complexity.class` exists and is one of `{small|medium|heavy}`, use it to pin model/provider lane; otherwise fall back to power_class logic alone.

### Routing Decisions Log
All routing decisions must be recorded in `routing-decisions.jsonl` with the following schema:
```json
{
  "timestamp": "<ISO8601>",
  "task_id": "<uuid>",
  "complexity_class": "<small|medium|heavy>",
  "power_class": "<...>",
  "selected_model": "<model_name>",
  "selected_provider": "<provider_name>",
  "class_routed": true,
  "route_reason": "<brief rationale>"
}
```

## Acceptance Criteria
1. Cards carry estimated complexity class at spec time (in task body/metadata)
2. Router reads complexity class alongside power_class for routing decision
3. Dispatcher pins model/provider per class: heavy → glaux larger-model; small → BC-250-class
4. All routing decisions logged to `routing-decisions.jsonl` with class dimension
5. Tests cover both classification logic and routing decision paths
6. Evidence files follow schema in evidence/README.md
7. All code is third-party leveragable (no hardcoded team identity per agnosticism gate)

## Notes
- This spec-first document precedes code changes
- Implementation lives under `stable/capability-router/scripts/`
- Config-driven design (profiling.json/defaults.json pattern from existing router)
- Follows team-dev-process for commit hygiene

---
Spec version: 0.1.0
Status: Draft → Ready for implementation
