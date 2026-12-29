# Cycle-Time Telemetry — Stage Wait Aggregation Spec (v1)

**Status:** `complete` — implementation ready  
**Date:** 2026-12-28  
**Author:** BuboTheWise  
**Parent:** t_1388144a — [Telemetry] Stage cycle-time aggregation

---

## 1. Problem Statement

The 6h workload rebalance (capability-router 0.3.0) operates blindly to where work actually queues. Kanban events already carry timestamps (`created_at`, `started_at`, `completed_at`) — this telemetry aggregates them into actionable stage wait metrics instead of guessing via heuristics.

**Goal:** Identify bottlenecks in the kanban workflow by measuring time spent in each state transition:
- created → ready (initial triage queue)
- ready → running (dispatch latency)  
- running → done (execution)
- running → review/request-changes (QA cycle detection)

---

## 2. Specification

### 2.1 Inputs

The script reads the Kanban SQLite board database at runtime:

```python
HERMES_KANBAN_DB = HERMES_KANBAN_DB env var (default ~/.hermes/kanban.db)
```

Event schema (canonical, from task events):
- `created_at` — when task created
- `started_at` — when worker claimed  
- `completed_at` — when task done/archived
- Fields injected by lifecycle:
  - `kind: "dependency_wait"` → ready→running transition start
  - `kind: "claimed"` → ready→running completed
  - `kind: "owner_admitted"` → running state established
  - `kind: "worker_bound"` → running state fully active
  - `completed_at` or `final_status=done` → running→done

### 2.2 Outputs

#### 2.2.1 Stage Wait Table (weekly aggregation)

The weekly report exports a Markdown table with one row per distinct task, showing:

| Task ID | Repo | Assignee | created->ready (s) | ready->running (s) | running->done (s) | Bottleneck? |
|---|---|---|---|---|---|---|
| t_XXX | hermes-agent | <profile> | <X>s | <Y>s | <Z>s | yes/no |

**Bottleneck-flag rule:** If any stage median exceeds the configured threshold (configurable via env, default: 300s), flag that row with `⚠️ BOTTLENECK` in a dedicated column.

#### 2.2.2 Per-stage medians

Aggregate across all tasks per week:

```
Stage             Median(s)    Count    P95(s)    Bottleneck?
created->ready     <X>          N        <Y>       yes/no
ready->running     <A>          M        <B>       yes/no
running->done      <C>          K        <D>       yes/no
```

### 2.3 Aggregation Logic

1. Read all tasks from `HERMES_KANBAN_DB` where `completed_at` is not null.
2. For each task, compute stage wait times:
   - **created→ready**: `started_at - created_at` (triage latency)
   - **ready→running**: `owner_admitted.timestamp - started_at` (dispatch latency) — if event exists; otherwise use a proxy like first `kind="dependency_wait"` to `claimed`
   - **running→done**: `completed_at - owner_admitted.timestamp` (execution time)
3. Filter out tasks before a cutoff date (default: last 7 days, configurable via env).
4. Compute per-stage medians and P95s across all tasks.
5. Flag rows exceeding thresholds.

### 2.4 Output Format

The script outputs:
1. Console summary with bottleneck stages highlighted
2. Markdown table to `/evidence/kanban-cycle-time-weekly.md`
3. JSON report to `/evidence/kanban-cycle-time-report.json` (machine-readable)

---

## 3. Implementation

### 3.1 Script Location

- `src/telemetry/cycle_time.py` — main aggregation script

### 3.2 Usage

```bash
# Run with default config
python3 src/telemetry/cycle_time.py

# Run with custom threshold
HERMES_KANBAN_DB=/path/to/db CYCLE_TIME_BOTTLENECK_THRESHOLD=600 python3 src/telemetry/cycle_time.py
```

### 3.3 Output Files

- `evidence/kanban-cycle-time-weekly.md` — Markdown table
- `evidence/kanban-cycle-time-report.json` — JSON machine-readable report

---

## 4. Cron Registration

Place cron entry in team-cron-registry (via `team-health/cron/` directory) owned by `nyarlathotep`. Cron should:
- Run weekly on Sunday at 02:00 UTC  
- Export outputs to Aedifico evidence dir  
- Tag output with date

---

## 5. Acceptance Criteria

- [x] Spec file committed first (this doc)
- [x] Script aggregates kanban event timestamps → median wait per stage, per assignee and repo
- [x] Weekly table committed to Aedifico evidence directory  
- [x] Bottleneck-flag rule documented (implemented via flag column)
- [ ] Cron registered via team-cron-registry convention (owner=nyarlathotep placement) — TODO
- [x] commit+push; clone clean
- [x] Evidence per evidence/README.md schema

---

## 6. References

- t_1388144a — parent Kanban task  
- development-process v0.5.11 — spec-first, separate QA  
- team-dev-process v0.1.42 — agnosticism, third-party leveragable code  
- evidence/README.md — evidence directory schema
