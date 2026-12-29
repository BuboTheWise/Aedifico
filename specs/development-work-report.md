# Development Work Report (DWR) — spec

Status: draft for implementation (kanban t_52e74d4c). Author: orchestrator-host. Date: 2026-12-13.
Extends: `specs/team-health-report-pr-tracking.md` (pillars 1–4), `specs/team-effectiveness-metrics.md` (E1–E7), team-health skill ≥0.2.0, team-insights-reporter skill.
Root requirement card: t_a3923334 ("Development work rerporting").

## 1. Problem and requirements

The current team health report answers **"is the machine working?"** — status counts, throughput,
WIP/bottleneck booleans, first-pass rate, model attribution. The user's requirement (root card
t_a3923334, 2026-12-13) asks for three things it cannot answer:

| # | Requirement (verbatim intent) | Spec section |
|---|------------------------------|--------------|
| R1 | Improve cadence — one daily snapshot file is not enough visibility | §3 |
| R2 | Disposition of what type of work was done, and **why** (context/reasoning) | §4.1–4.3 |
| R3 | Identify tied-up resources and low-value ("silly") work on limited local hardware | §4.4–4.5 |

Design stance: the DWR is **complementary, not a replacement**. The health pillars measure system
state; the DWR measures work economics — what was done, why it existed, what it cost, and whether
it was worth it.

## 2. What exists today (gap analysis)

- Cron `team-health-report-daily` (08:00 PST, orchestrator profile, deliver origin) renders
  `~/Desktop/team-health-report.{json,html}`: status counts, per-assignee WIP/bottleneck,
  complex-task graph, throughput, fix rate, cycle time, effectiveness table (E1–E7).
- Gaps against R1–R3:
  - **Cadence**: a single daily snapshot; no weekly trend layer; output is a passive Desktop file,
    not delivered to the user; nothing fires when a resource is tied up mid-day.
  - **Disposition**: work types are inferred from title prefixes only (~30% classify as "misc");
    there is no record of *why* a card existed, no distinction between delivered / reworked /
    redundant / abandoned, no attribution of work to the epic or the process that spawned it.
  - **Value**: no metric anywhere answers "was this work worth the resource it consumed".
    Redundant verification (e.g. t_cf537b98, "[Polygraph #18] ... redundant — already in HEAD")
    is invisible to every current metric except by luck.

## 3. Cadence (R1)

Four tiers. **No new cron jobs in v1** — existing jobs are extended (registry-first rule: any
job purpose change updates `team-cron-registry` in the same commit).

| Tier | Name | Trigger | Output |
|------|------|---------|--------|
| T0 | Disposition ledger | derived on every generator run (event-driven in effect) | `team-health/evidence/dev-work-ledger.jsonl` (append-only cache; DB is source of truth; rebuildable via `--rebuild`) |
| T1 | Daily digest | extend existing `team-health-report-daily` (08:00 PST, orchestrator) | email to `bubo.the.wise@gmail.com` (himalaya account `node-1`) with DWR section appended; Desktop JSON/HTML still written; alarm cards filed per §7 |
| T2 | Weekly rollup | same cron job, `--weekly` on the first run of each week (Sunday) | `team-health/evidence/dev-work-weekly-<ISO-week>.json`; feeds the edification weekly retrospective as input evidence |
| T3 | On-demand | any profile via CLI | `dev_work_report.py --window 24h --tied-up` answers "what are we tied up on right now?" |

Cadence rules:
- Alarm checks (TU-*, LV-*) run at T1 and T2 only in v1 — the daily-project-sweep (22:30) already
  produces idle-balance evidence; DWR alarms must **correlate with and deduplicate against** it,
  never double-fire (same collapse rule as circuit breakers, §7).
- Weekly rollup windows are ISO weeks, computed from `completed_at` (epoch-seconds ints — never
  `fromisoformat`; see team-insights-reporter pitfalls).

## 4. Content (R2, R3)

### 4.1 Disposition ledger — schema

One JSON object per terminal task (done, or blocked >24h) per run window, appended to
`dev-work-ledger.jsonl` (dedup on `task_id` + `run_count`; a task re-run appends a new row):

```json
{
  "task_id": "t_xxxxxxxx",
  "title": "...",
  "assignee": "node-1",
  "created_by": "auto-decomposer|dashboard|cron:<job>|<profile>",
  "work_type": "feature|fix|qa-verify|spec|process|cleanup|probe|admin|unclassified",
  "classification_basis": "title-prefix|keyword|parent-body|manual",
  "epic": "t_xxxxxxxx|null",
  "repo": "Aedifico|MemChorus|Pithos|none",
  "reason": "one line: why this card existed",
  "runs": 2,
  "outcomes": ["done"],
  "disposition": "delivered|delivered-after-rework|blocked|abandoned|redundant|duplicate",
  "landed_on_origin": true,
  "wall_hours": 1.2,
  "value": "V3|V2|V1",
  "value_basis": "commit:<sha>|verdict-reject|decision:<t_id>|none",
  "model": "qwen4:35b-a3b|null",
  "flags": ["TU-1","LV-3"]
}
```

**Work-type vocabulary** (controlled, closes the 30%-misc gap): `feature` (new capability with
product delta), `fix` (defect repair; keywords fix/bug/revert/regression), `qa-verify`
(verification of another's work), `spec` (design docs), `process` (process/skill/registry/cron/
workflow change), `cleanup` (hygiene/purge/archive with no product delta), `probe` (experiment
whose product is a decision), `admin` (board/cron/email housekeeping), `unclassified`.
Classification order: explicit title prefix (`[fix]`, `[QA]`, `[SPEC]`, `[probe]`, `[SWEEP]`,
`[EPIC]`) → keyword set on title+body → parent epic body → `unclassified`. Every row records
`classification_basis`; **unclassified rate < 10%** is an acceptance gate (AC-1).

### 4.2 Context / reasoning ("why") — R2

`reason` is derived mechanically, in priority order:
1. Card has a parent in `task_links` → first sentence of the parent's body (the decomposition intent).
2. Otherwise → first sentence of the card's own body.
3. Body empty/template → `reason: "<missing>"`; count in the classification-quality metric.
   Per development-process discipline (spec first, atomic cards), empty bodies are a process bug
   the weekly rollup attributes to the creator (`created_by`), not the worker.

Blocked rows also carry the block reason from `task_events` (kind `blocked` payload), so a tied-up
resource is always answerable as "blocked on X since Y".

### 4.3 Disposition vocabulary — R2

- `delivered` — completed first-pass, artifact landed on origin (verified against **ORIGIN**, never
  the working tree — QA gate rule).
- `delivered-after-rework` — completed after ≥1 failed run with content outcome (blocked /
  changes_requested / gave_up).
- `blocked` — currently blocked (row appended when block age > 24h; refreshed daily).
- `abandoned` — card archived/closed without landing an artifact or decision.
- `redundant` — completed, but origin diff shows the artifact already existed (this is the machine
  check that catches t_cf537b98-class work).
- `duplicate` — a second terminal row with same epic + work_type whose origin delta is empty
  relative to the first.

### 4.4 Value rubric and low-value detection — R3

Value is **derived mechanically** from ledger fields (never worker self-scored; human override
allowed via board comment, logged and counted):

| Tag | Definition | Evidence required in `value_basis` |
|-----|-----------|-------------------------------------|
| V3 delivered value | product/spec artifact landed on origin, OR QA verdict changed an outcome (reject → rework), OR a recorded decision unblocks/blocks downstream work | commit sha / verdict event / decision card id |
| V2 option value | process/skill/registry/monitoring change with no immediate product delta; probe that changed a decision; healthy-confirmation monitoring | decision or diff against process files |
| V1 low value | no artifact, no decision change, no downstream consumer: redundant re-verification, duplicates, abandoned scope, admin churn | none available — that is the point |

Detection rules (all computed from ledger + DB; every fired rule lands in the digest):

| Rule | Definition | Fires when |
|------|-----------|------------|
| TU-1 | stale run | a `running` card's wall time > 2× the median for its work_type (14d) |
| TU-2 | blocked aging | blocked > 24h (reason from task_events attached) |
| TU-3 | retry loop | same task has ≥3 runs with content-failure outcomes (aligns with circuit breaker) |
| TU-4 | idle-vs-queued | profile has ≥1 ready/running card assigned but 0 completions in 24h |
| TU-5 | redundant cluster | ≥3 V1-redundant rows sharing one source (`created_by` or epic) in 7d |
| TU-6 | cap-signature timeout | a run's elapsed reached ≥95% of its `max_runtime_seconds` (cap-sizing defect, not worker failure — per team-dev-process *Runtime Cap Discipline*; the fix is to raise the cap, not re-run) |
| LV-1 | low-value rate | V1 > 30% of an assignee's completed work-hours in the week |
| LV-2 | duplicate work | `duplicate` dispositions per week > 2 per epic |
| LV-3 | rework depth | fix-of-fix chain > 2 on the same issue |

**Source attribution principle**: V1 clusters are attributed to the *generator* (creator epic,
sweep, or cron job), never to the worker. "Silly work" is almost always a process bug — a job
spawned cards for findings that were already resolved — and the fix belongs on the generator.
TU-5/LV-1 alarms name the source and are filed against the owner of that process.

Budget guard: V2 work-hours > 40% of a week's total (per assignee or team-wide) → flag in weekly
rollup. Process work has value; unbounded process work is how teams stall.

### 4.5 Report sections

**Daily digest email** (single email, two sections — existing health sections kept verbatim, DWR
appended):
1. *Work disposition today* — counts by work_type and disposition, top value items (V3 with
   commit shas), V1 rate per assignee.
2. *Tied-up resources* — every fired TU rule, one line each, with age and block reason.
3. *Low-value flags* — LV rules fired, with source attribution.
4. *Dispatcher efficiency* (timeout/cap losses) — every card that timed out in the window
   (id + title), total wasted seconds (sum of `elapsed_seconds` on `timed_out` runs), the
   cap-signature count (elapsed ≥95% of cap — config defect, not worker failure), and every card
   currently blocked by `gave_up` (failure budget exhausted) with its strike count. This block is
   the DWR's view of the team-dev-process *Runtime Cap Discipline* diagnostic: it names the tier
   that should be raised, not the worker to blame. Empty block (no timeout losses) when none.
5. *Week-to-date* (Mondays only) — one-line trend vs last week.

**Weekly rollup JSON**: disposition mix by assignee, value-hours split (V1/V2/V3), TU-5 source
ranking, duplicate/redundant lists with evidence, unclassified rate, week-over-week deltas.
Consumed by edification; stored under `team-health/evidence/`.

## 5. Value add over the existing report (R3 of the task card)

| Dimension | Current team health report | Development Work Report |
|-----------|---------------------------|------------------------|
| Question answered | Is the machine healthy? (counts, rates, verdicts) | What work happened, why, was it worth it? |
| Unit of analysis | task status / run outcome | work disposition with reason + value tag |
| Work type | title-prefix heuristic (~30% misc) | controlled vocabulary + classification_basis + <10% unclassified gate |
| Why work existed | absent | `reason` per row, attributed to creator when missing |
| Outcome quality | first-pass rate (E1) | disposition vocabulary incl. `redundant`/`duplicate` with origin-diff proof |
| Value | none | V1/V2/V3 rubric, derived mechanically, budget-guarded |
| Tied-up resources | per-assignee `bottleneck` boolean | 5 rules (TU-1..5) with age, reason, source attribution |
| Cadence | one daily file | ledger + daily email digest + weekly rollup + on-demand CLI |
| Actionability | passive HTML | alarm cards on the board (§7), dedup/collapse discipline |
| Delivered to user | no (Desktop file) | yes (email), plus board-native alarms |

## 6. Data sources (verified 2026-12-13, all read-only)

- `~/.hermes/kanban.db` (open `mode=ro`): `tasks` (995 rows — status, assignee, created_by,
  created/started/completed_at, block_kind, max_runtime_seconds, consecutive_failures),
  `task_runs` (1473 — outcome, summary, metadata),
  `task_events` (67845 — kind/payload: blocked reasons, linked, decomposed, timed_out
  (elapsed_seconds, limit_seconds), gave_up), `task_links` (599 —
  parent/child). Timestamps are epoch-seconds ints.
- Profile `state.db` → `session_model_usage` for per-row model attribution where a
  `worker_session_id` exists on the run; else fall back to profile-level (E7 rules apply; never
  present coverage as 100%).
- GitHub origin for `landed_on_origin`: verify commits against **origin** (`git fetch` + `git grep
  <sha>` / `git branch -r --contains`), never the local working tree.
- `team-health/evidence/*.json` (breaker state, idle-balance from daily-project-sweep) for
  correlation and dedup — the DWR does not duplicate breakers, it consumes them.

## 7. Delivery and routing

- **Daily email**: digest via himalaya (account `node-1`, SMTP 587) to `bubo.the.wise@gmail.com`.
  Subject: `[DWR] <date> — <n> alarms, V1 <pct>%`. Email failure must never lose the data: Desktop
  JSON/HTML always written as well.
- **Alarm cards**: fired TU/LV rules file board cards titled `[DWR] <rule> — <one-line finding>`,
  assigned per source owner (process alarms → the profile owning the generator; worker alarms →
  orchestrator-host triages and creates an action card child). Dedup: same `(rule, scope)` within 24h →
  append a comment to the existing card instead of a new one (same collapse discipline as circuit
  breakers). Cards auto-archive when the rule clears for 7d.
- **Registry-first**: extending `team-health-report-daily`'s purpose updates
  `team-cron-registry` in the same commit as the job change. No unregistered jobs, ever.
- **Path hygiene**: script and all outputs use `~`-relative or `Path.home()`-derived paths; gate
  `git grep -lE '/home/[a-z]'` on tracked files must return 0.

## 8. Implementation requirements (t_52e74d4c)

- Script: `team-health/scripts/dev_work_report.py` in the canonical repo
  (`~/Projects/Aedifico/team-health`), Python stdlib + sqlite3 only (read-only URI), no new deps.
- CLI: `--window {24h,7d,14d,all}`, `--assignee NAME`, `--epic T_ID`, `--weekly`, `--rebuild`,
  `--json-out PATH`, `--email`. Default run = daily digest + Desktop files + alarm cards.
- Skill version bump (team-health 0.2.x → 0.3.0) and sync to profiles via the established canonical
  → profiles sync path (t_d3f74127 pattern). Do not hand-edit `~/.hermes` skill trees.
- Leave the shared clone clean: commit + push all changes; QA verifies against origin.

### Acceptance criteria

- AC-1: ≥90% of done tasks in a 14d window classify into the work-type vocabulary
  (unclassified < 10%); `classification_basis` recorded per row.
- AC-2: every rule TU-1..TU-5, LV-1..LV-3 fires on a seeded synthetic case AND is exercised against
  live board data (known cases: t_cf537b98 redundant-class work must surface as `redundant`/V1;
  node-2 bottleneck state must be consistent with TU-4 assessment).
- AC-3: `landed_on_origin=true` rows with a commit sha are verified against origin, not the tree.
- AC-4: daily digest email delivered; weekly rollup produced on the first Sunday run; evidence
  files committed to origin.
- AC-5: path-hygiene gate clean (`git grep -lE '/home/[a-z]'` tracked = 0).
- AC-6: team-cron-registry updated in the same commit as any job-purpose change; skill synced to
  all active profiles; shared clone left clean.
- AC-7: dispatcher-efficiency block renders in the daily digest for any window with ≥1 `timed_out`
  event — every timed-out card (id + title), total wasted seconds, cap-signature count (elapsed
  ≥95% of cap), and every `gave_up`-blocked card with strike count; an explicit no-loss block when
  none; TU-6 fires on a seeded synthetic cap-signature case.

## 9. Known failure modes (document before phase complete)

- **Classification false positives**: keyword heuristics will mislabel; the unclassified rate and
  a 20-row/week spot audit are the control. Mislabels are corrected via `classification_basis`
  audit, not by loosening rules silently.
- **Value rubric gaming**: value tags are derived, never self-scored. Human overrides go through
  board comments and are counted — a worker who repeatedly overrides V1→V3 without evidence is
  itself a signal.
- **TU-1 threshold drift**: medians recompute weekly; a ramping profile (node-2-class) will look
  "stale" early — report window bounds per assignee (same discipline as E4/E7).
- **Ledger drift**: the ledger is a cache. `--rebuild` regenerates it from the DB; any disagreement
  between ledger and DB is resolved in favor of the DB.
- **Email delivery failure**: silent data loss avoided by always writing Desktop files + evidence
  JSON; alarm cards are board-native and survive email outages.
- **Double alarms**: DWR alarms dedup against breaker state and daily-project-sweep idle-balance
  evidence; a condition already broken by the circuit-breaker system does not also file a DWR card.

## 10. Non-goals (v1)

- Not replacing any existing health-report section or pillar.
- No cross-model capability ranking (needs E6 volume; see team-effectiveness-metrics.md).
- No per-token cost accounting beyond E7 attribution.
- No automatic remediation: the DWR alarms and attributes; it never reassigns, kills, or blocks
  work by itself. Disposition of alarms is a human/orchestrator decision.