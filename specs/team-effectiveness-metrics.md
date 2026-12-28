# Team Effectiveness Metrics — spec

Status: Phase 1 (instrumentation). Author: orchestrator-host. Date: 2026-12-10.
Extends: `specs/team-health-report-pr-tracking.md` (pillars 1–4), team-health skill pillars 1–5.

## Problem

The current team-health report measures **throughput and status counts** only. It cannot
distinguish "fast and correct" from "fast and sloppy", and it has no quality dimension at
all. The node-2-vs-node-1 case (identical hardware, different models) demands
quality-adjusted metrics before any capability comparison is meaningful.

## Metrics measured NOW (kanban DB, read-only, 14d rolling window)

| # | Metric | Definition | Source | Bands |
|---|--------|-----------|--------|-------|
| E1 | first-pass rate | % of done tasks with ZERO failed runs (outcome ∈ crashed, timed_out, rate_limited, reclaimed, spawn_failed, blocked, changes_requested, gave_up) | task_runs | ≥80% green, 60–80% yellow, <80%→<60% red |
| E2 | failure mix | failed runs split: **transient infra** (crashed, timed_out, rate_limited, reclaimed, spawn_failed) vs **work content** (blocked, changes_requested, gave_up) | task_runs | report only |
| E3 | atomicity | distribution of runs-per-done-task (1, 2, 3+); % single-run | task_runs | report only |
| E4 | cycle time | per done task: completed_at − first run started_at; median / p90 / max per assignee, reported WITH E3 so slow-but-thorough ≠ slow-and-stuck | tasks + task_runs | report only |
| E5 | follow-up density | fix-ish done tasks / done tasks per assignee; fix-ish = title matches `\bfix(es|ed)?\b` (case-insensitive word boundary; avoids PREFIX contamination) | tasks | report only; stratify by repo/epic later |
| E6 | handoff accuracy | QA verdicts logged per done task: accept / reject, with claim-vs-reality evidence | evidence/handoff-verdicts.jsonl | **not measurable until ≥10 verdicts**; pillar goes live at 10 |
| E7 | model attribution | per done task: model that actually ran it (`task_runs.metadata.worker_session_id` → that profile's `state.db` `session_model_usage`); per profile: distinct models in window + sessions/api_calls/tokens + endpoints; config-default vs actual drift flag | profile `state.db`, `tasks.model_override` | report only; drift flagged, never auto-"fixed" |

## E6 instrumentation (the missing pillar)

- Every QA verification of a worker handoff produces one ledger line:
  `{date, task, assignee, verdict: accept|reject, claim, reality, evidence}`
- Ledger: `team-health/evidence/handoff-verdicts.jsonl` (append-only, one JSON per line).
- Verdict #1 logged 2026-12-10: **reject** — t_d314c90b (node-1, PG-15d). Claim: "no access to
  git history in this workspace"; reality: b059f9f reachable via one PR-ref fetch
  (`git fetch origin '+refs/pull/15/head'`), 26 tests restorable; worker delivered 7/29,
  pushed nothing, silently patched product code against card instruction.

## E7 model attribution (granularity levels — what we can actually record)

Measured 2026-12-10: attribution is available at **three** levels, all read-only:

| Level | What | Source | Granularity |
|-------|------|--------|-------------|
| L1 | configured default model per profile | `config.yaml` | static, can drift from reality |
| L2 | models actually used per profile in window (sessions, api_calls, tokens, endpoints) | profile `state.db` → `session_model_usage` | per session; reliable |
| L3 | model per completed task | `task_runs.metadata.worker_session_id` → `session_model_usage` | per task, where worker_session_id exists |

Facts established 2026-12-10 (14d window):

- `tasks.model_override` / `provider_override` columns exist but were used **0 times** — per-card
  model pinning is an available, unused lever.
- L3 coverage is partial: ~17% of done tasks (72/428 in window) have no attributable run session
  (worker_session_id missing from run metadata). Coverage % is reported per assignee; gaps fall back to L2 (profile-level).
- **Config vs actual usage**: node-2's config carries two conflicting model keys (top-level default
  `hf.co/unsloth/Qwen3.6-35B-A3B-GGUF:UD-IQ2_M`, provider block `qwen3.5:9b`) — both models appear
  in actual window usage. The grok profile's config default is `qwen3.5:9b` yet 3 sessions actually
  ran `grok-4.3` via api.x.ai (per-session override). orchestrator-host's default changed mid-window
  (`qwen3.6:35b` → `qwen4:35b-a3b`; both appear in usage). Trust `session_model_usage`, never
  config.yaml, for "what model ran this".
- Model name ≠ hardware: every profile hits a different endpoint (node-1/gpu-host/node-2 hosts,
  localhost for this box). Any model-vs-model capability claim must key on (model, endpoint) and
  wait for E6 volume — see non-goals.

## Known failure modes (phase gate: document before phase complete)

- **False positives**: E1 counts a task "not first-pass" even when the failure was transient
  infra (host death, rate limit) — E2's split exists to separate these; never read E1 alone.
- **False negatives**: E5's title heuristic misses fix work titled differently (rework,
  revert, restore); undercounts follow-ups. Acceptable in phase 1; stratify in phase 2.
- **E4 confound**: cycle time is meaningless without atomicity (E3) — a task that took 3 runs
  has a longer cycle by construction. Always report together.
- **Window effects**: new profiles (node-2: 100% of done work inside 14d) skew comparisons;
  report shows window bounds per assignee.
- **E7 attribution gap**: ~17% of done tasks have no worker_session_id on their runs; per-task
  model coverage is reported as a number, gaps fall back to profile-level (L2). Never present
  L3 coverage as 100%.
- **E7 config drift**: config.yaml defaults diverge from actual session usage (observed: node-2 dual
  model keys, grok override sessions on grok-4.3, orchestrator-host mid-window default change). E7 flags
  drift; it does not "fix" configs.

## Non-goals (phase 1)

- No cross-model capability ranking (needs E6 volume + stratification first).
- No code-quality scoring (lives in Polygraph CI, not the kanban DB).
- No per-card latency tracking beyond run boundaries.

## Architecture

- `team-health/scripts/check_effectiveness.py` — read-only sqlite; emits evidence JSON
  (check: `effectiveness-model-attribution`) to stdout; evidence copied to
  `evidence/effectiveness-models-latest.json` by the daily cron. Emits E1–E5 per assignee
  (first-pass rate, transient/content failure split, cycle-time median, runs-per-task,
  fix-title density) plus E7 attribution (L2 profile-level + L3 task-level coverage).
- Daily report (cron `team-health-report-daily`, job 281c0bc4dc1f) runs the script and renders
  an effectiveness table + MODEL ATTRIBUTION section in the HTML/JSON report (updated 2026-12-10).

## Open questions (for the dev-process discussion)

1. Should E1 bands differ per profile (node-2 is new; ramp-up expected)?
2. Stratify E5 by repo/epic once epic linkage is reliable on the board.
3. Who logs E6 verdicts — QA verifier only, or self-report + QA audit?