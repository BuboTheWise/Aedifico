---
name: team-health
description: 'Team health monitoring system — separates measurement from routing, uses shared evidence schema.'
version: 0.3.1+DWR
author: orchestrator-host
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [health, monitoring, automation, evidence]
    related_skills:
      - development-process
      - memchorus-pr-collab
---

# Team Health System

Lightweight health monitoring that separates measurement (health) from routing/coordination (a_edificio). One shared evidence record feeds both readers.

## Architecture Rules

1. **Separation of concerns:** Health emits evidence only. a_edificio reads evidence and routes work. No private scores.
2. **Phase gates:** A phase is not done until documented false-positive AND false-negative cases exist for every pillar.
3. **Auto-correction limits:** Health opens comments/cards only. Never modifies another profile's model, skills, or MemChorus config directly.
4. **Shared evidence schema:** All checks output `{profile, scope, check, result, time}` — no second scoreboard.
5. **Board-native delivery:** health evidence propagates through async kanban task-queue consumption (board cards + parent/child dependency edges), never via `message_agent` DM broadcast — see Evidence Delivery Pattern below.
6. **Sink lifecycle is terminal-state-driven:** a sink completes when a disposition is recorded (routed action child or logged no-action — T1), when the board-consumption migration is superseded (30 consecutive days board-green — T2), or by explicit user decision (T3). No indefinite `needs_input` parking without a named exit condition; a sink may only be closed by its owning profile, the user, or the coordinator's QA gate — health auto-correction may open cards but never close another profile's. Full rules: `specs/async-health-evidence-propagation.md` §Sink Terminal State.

## Evidence Delivery Pattern (architecture shift, 2026-12)

**Status:** documented here (Phase 2 of the migration); check-script implementation in progress (kanban t_0a3a7e21); consumer migration pending. Full design: `specs/async-health-evidence-propagation.md` @ Aedifico (commit `8eea5a0`).

Health evidence delivery is shifting from **synchronous `message_agent` DM broadcast** (push) to **async kanban task-queue consumption** (pull) — board-native propagation with dependency gating. The shared evidence schema `{profile, scope, check, result, time}` is unchanged; only the delivery mechanism changes.

### Why the shift — three failure modes of DM broadcast

1. **Dropped DMs have no consumption signal.** Pillar 4's documented false positive: `status:queued` in the sender's `state.db`, yet the body never reached the recipient's transcript. Synchronous DMs fail silently — "accepted" is not "received".
2. **No dependency gating.** DM broadcast doesn't serialize work; recipients get noise without work items. Loop-prevention guardrails cover card duplication but not DM flooding.
3. **Side-channel routing.** `team-dev-process` already mandates kanban-first routing ("task-completion notes and unblock events MUST propagate only through the kanban board, never via message_agent"); health evidence was the remaining DM-broadcast channel — an inconsistent architecture.

### The shift: push → pull

| | Before — synchronous DM broadcast | After — async task-queue consumption |
|---|---|---|
| Delivery | Sender DMs each affected profile | Evidence becomes board content (card body/comment/attachment) |
| Consumption | Recipient passively receives DMs (may drop silently) | Consumer pulls at dispatch time via `kanban_show` — parent handoffs inject automatically |
| Gating | None; DMs arrive unordered | Parent/child dependency edges: action cards stay `todo` until the evidence card completes ("fix follows detection") |
| Overflow | DM flooding — invisible to the board | Circuit breaker collapses/breaks repeated findings (below) |
| Observability | Sender-side `state.db` only | Board event history (`task_runs`) — visible to every profile |

```
health check runs → emits evidence JSON (evidence file, unchanged)
      → writes delivery metadata to kanban.task_runs
      → creates/updates evidence card (body = evidence JSON + summary)
      → red verdict spawns action card with parents=[evidence_card]
      → consumer dispatches → kanban_show injects parent handoffs (pull; no synchronous send)
```

The dispatcher is the consumer loop — no synchronous send needed.

### Board-native evidence pattern

- **Evidence card** — title `[HEALTH] <scope> — <check> <verdict>` (e.g., `[HEALTH] memory-context — memchorus-recall green`); body = evidence JSON `{profile, scope, check, result, time}` + human-readable summary; attachment = full record when large (`kanban_attach`); status `done` (evidence-only) or `ready` (action card for a red verdict).
- **Action card (red/yellow verdict)** — child of the evidence card (`parents=[evidence_card_id]`), assigned to the profile owning the failing check; body = remediation instructions + link to the evidence card. Dependency gating expresses "fix follows detection": the action card stays `todo` until its parent completes.
- **Sink card (observation point)** — durable card per `(profile, scope, check)` key: one open sink per key (dedup). A sink accumulates emission records (shared schema), breaker state, and disposition — it is not a work item. A sink tracks one *episode* (first emission → recorded disposition); a new episode (later re-failure of the same key) gets a new sink, with breaker state carried across episodes.
- **Sink terminal state (mechanical)** — a sink completes when a disposition is recorded (routed action child or logged no-action — T1), when the migration is verified green for 30 consecutive days (T2), or by explicit user decision (T3). No indefinite `needs_input` parking: a blocked sink must name T1/T2/T3 in its block reason. Closure is mechanical — verifiable by execution, not by discussion. Full rules: `specs/async-health-evidence-propagation.md` §Sink Terminal State.
- **Routing chain** — sink (owner = the profile named in the key) → action card (`parents=[sink_id]`, assignee = owning profile; "fix follows detection") → QA-gate card (`parents=[action_id]`, assignee = QA reviewer) → epic/root gated on the QA gate (the epic lists the QA gate as a parent). No epic/root closes while a QA gate is pending.
- **Authority** — a sink is unblocked/closed only by its owning profile (T1/T2, evidence cited), an explicit user decision (T3), or the coordinator's QA gate on a gated chain. Health auto-correction may open cards but never close another profile's; a human breaker re-arm re-arms the key, it does not close the sink.
- **Dedup rule** — repeated findings for the same `(profile, scope, check)` collapse to a single tracking card + comments; create a new card only when the scope changes or >7 days have elapsed since the last evidence. Prevents board flooding. Sink obligations: while **collapsed** (3 consecutive identical findings in 24h) the sink is the single tracking card for the key — no new action card, new emissions are comment-only; while **broken** (5 consecutive) the sink is marked broken, new findings log only to `breaker.log`, and no comments or action cards until human re-arm (re-arm logged with actor + timestamp).

### Circuit breaker (queue-overflow protection)

Three tiers, mirroring loop-prevention-guardrails rule 2:

1. **Collapse (auto)** — after 3 consecutive identical findings for the same `(profile, scope, check)` within 24h: collapse to a single tracking card + comment; stop creating action cards.
2. **Break (auto)** — after 5 consecutive identical findings: breaker opens; subsequent evidence for that key is logged to `<team-health>/evidence/breaker.log` (no board cards). Requires human clear before re-arm.
3. **Re-arm (manual)** — human reviews `breaker.log`, fixes the root cause, promotes the collapsed tracking card to resume normal flow.

Per-check state file: `<team-health>/evidence/<check>-breaker.json`:

```json
{
  "key": "gpu-host:memory-context:memchorus-recall",
  "consecutive_identical": 3,
  "last_finding": "2026-12-12T18:00:00Z",
  "breaker_state": "collapsed",
  "rearm_required": true
}
```

### Delivery metadata in kanban.task_runs

Check scripts also record delivery metadata in the shared board (`~/.hermes/kanban.db`) after emitting evidence, so delivery is observable as board event history rather than only in the sender's `state.db`. Pillar 4 measurement evolves accordingly (see the Pillar 4 note): health-evidence delivery is measured by board event rate; DM delivery rate remains the valid signal for non-health `message_agent` use.

### Migration path

| Phase | What | Acceptance criteria | Status |
|---|---|---|---|
| 1 — Foundation | Check scripts write delivery metadata + circuit breaker (t_0a3a7e21) | Each script writes delivery metadata after emitting evidence; collapse after 3 consecutive identical findings; no regression in evidence-file output | In progress (dev profile) |
| 2 — Documentation | This section + Pillar 4 note + Architecture Rule 5 | Shift explained; migration path documented; examples per pattern | Done (this commit) |
| 3 — Consumer migration | Edification/routing/sentinel pull from board instead of DM (future cards) | No DM broadcast for health evidence; consumers pull at dispatch time; Pillar-4 board check green 30 consecutive days | Pending |

Success criteria (spec): no synchronous DM broadcast for health evidence; delivery observable on the board; breaker prevents queue overflow; consumers pull at dispatch time; Pillar-4 board check green for 30 consecutive days.

## Pillars (Phase 1)

| Pillar | Check Name | Verifies | Status Source |
|--------|-----------|----------|--------------|
| 1 | `memchorus-recall` | Actual recall injection in turns | Turn system prompt (not doctor-probe) |
| 2 | `polygraph-health` | Polygraph CLI usable, no blocked PRs | Polygraph results + repo state |
| 3 | `task-completion-rate` | % of tasks hitting completion gate | Kanban board evidence |
| 4 | `agent-communication` | Cross-agent DM delivery success rate | `message_agent` delivery results in profile `state.db` |
| 5 | `branch-hygiene` | Own repos hold exactly ONE remote branch (the default) — Autonomous Dev Cycle end state | GitHub branches API (read-only GET) |
| 6 | `pr-comment-status` | Our open third-party PRs have no delinquent replies (our reply newer than last third-party comment) | GitHub issues/reviews API (read-only GET) |

> **Roadmap note (2026-12):** this skill (team-health) may be retired and replaced by the dev team's website (see `stable/daily-project-sweep/SKILL.md`) — keep evidence self-contained until the cutover.

## Evidence Schema

See `health-rules.json` for complete schema. Each pillar outputs JSON matching:

```json
{
  "profile": "<agent profile name>",
  "scope": "<check scope tag>",
  "check": "<check identifier>",
  "result": {"status": "green|yellow|red", "details": "..."},
  "time": "ISO-8601 timestamp"
}
```

## Pillar 1 — `memchorus-recall` (implemented)

**Recipe:**

```bash
python3 team-health/scripts/check_recall.py --profile <name>   # single profile
python3 team-health/scripts/check_recall.py --all --pretty --out <file>
```

**How it verifies (content-first, per #312):**
1. Collects the last N (default 3) captured turns from `request_dump_*.json` under the profile's `~/.hermes/<profiles>/<name>/sessions/` (or `~/.hermes/sessions/` for `default`). Dumps are API-failure captures — the only on-disk copy of a turn's real prompt.
2. Searches turn text for CONTENT markers: `[MemChorus injected context]` / `<!-- memchorus:recalled -->` (recall actually landed). The WRAPPER `[MemChorus Memory Recall]` alone means block-present-but-no-content — the #312 false-positive class, NOT a landing.
3. Runs `memchorus-doctor` (stdout parsed, NOT exit code) as contrast signal only. `inprocess_interpreter` is the #312 root-cause probe.

**Verdicts:**
- **GREEN** — content marker in ≥1 of the last N captured turns, landing within the freshness window (`--max-landing-age-hours`, default 72h).
- **YELLOW** — (a) #312 signature: probe green but no content landed; or (b) content landed but the newest landing is older than the freshness window (stale evidence cannot verify current recall state).
- **RED** — no content in the last N captured turns AND probe red/unknown; or zero captured turns with probe red.

**Documented misses (phase gate, live evidence from 2026-11-22 run, `evidence/recall-run-20261122.json`):**
- **False positive — `default` profile:** check initially went GREEN on a landing from 2026-11-03 (461h / 19 days old) while the profile had zero captured turns since. A green verdict built on 19-day-old evidence asserts a current recall state that is unverified — the check said green, but no work in the last 19 days actually used that recall. **Miss → check change:** freshness window added (`--max-landing-age-hours`, default 72h); `default` now downgrades to YELLOW (stale evidence) instead of GREEN.
- **False negative — `gpu-host` profile:** check says RED (no content in last 3 captured turns; newest captured turn 2026-11-18, probe `inprocess_interpreter` red) while the gpu-host session of 2026-11-22 is actively receiving an injected `[MemChorus injected context]` block in its turn prompt (visible in-session). The work is succeeding with recall; the check misses it because request dumps are only written on API-failure paths, so healthy turns never produce evidence, and the probe red reflects the gateway/tools interpreter (which cannot import memchorus) rather than the interpreter actually serving the session (install-env venv, where `import memchorus` succeeds). **Miss → check change (next):** add a second, live evidence source — an active in-process probe that executes the hook's `on_pre_llm_call` under the profile's actual Python and asserts non-empty `context_items`, so GREEN can be verified without waiting for an API failure. Until then, RED verdicts for profiles with an active session should be read as "no captured evidence of landing" rather than "recall is dead".

## Pillar 2 — `polygraph-health` (implemented)

**Recipe:**

```bash
python3 team-health/scripts/check_polygraph.py
python3 team-health/scripts/check_polygraph.py --polygraph-repo <path> --github-repo <owner/repo>
```

**How it verifies (two probes, combined):**
1. **CLI usability** — runs `python3 scripts/run_polygraph.py --help` inside the Polygraph repo and captures the real exit code. Non-zero (missing dependency, entrypoint crash) → RED.
2. **Blocker scan** — lists OPEN issues on the GitHub repo and classifies each: P0 (CLI cannot start/parse — import/startup failure, entrypoint crash), P1 (CLI runs but result wrong/unusable-in-context — hardcoded model, OPSEC/hardcoded home paths), P2 (non-blocking). `critical_issues` = P0 + P1 count.
3. **Stale-issue cross-reference** — P0 import failures are checked against the live `--help` probe; if the described failure no longer reproduces, the issue is flagged `reproduces: false` in evidence.

**Verdicts:**
- **GREEN** — CLI `--help` exit 0 AND no open P0/P1 issues.
- **YELLOW** — CLI `--help` exit 0 BUT ≥1 open P0/P1 issue (tooling partially blocked).
- **RED** — CLI `--help` exit != 0 (CLI not usable at all).

**Documented misses (phase gate, live evidence from 2026-11-22 run, `evidence/polygraph-run-20261122.json`):**
- **False positive — `gpu-host`:** `--help` returns exit 0 (would be green for the usability probe) but a real run `--tests 1A --base-url http://127.0.0.1:9 --no-tools` fails: `1A ERROR — All connection attempts failed`, Overall Grade FAIL, exit 1. `--help` proves importability + arg-parsing only, NOT that the tool produces a verified result. **Miss → check change:** a green `--help` is treated as necessary but not sufficient — the verdict pairs the usability probe with the blocker scan and records `cli_import_error`, and actual verification still requires exercising the model endpoint.
- **False negative — `gpu-host`:** issue #12 (P0, startup import failure on a missing local package) is OPEN so the blocker scan flags YELLOW, but the current code no longer imports that package and `--help` returns exit 0 from every context (repo root, neutral cwd, orchestrator-host skill dir) — the failure no longer reproduces. A stale open issue over-penalises a tool that works. **Miss → check change (next):** the check records `reproduces: false` on P0 import issues whose described failure the live `--help` probe does not show, so the stale issue is visible in evidence rather than silently over-penalising; such issues should be closed or re-scoped rather than left to keep the tool yellow.

## Pillar 2 — `profile-heartbeat` (implemented)

**Recipe:**

```bash
python3 team-health/scripts/check_heartbeat.py                    # single profile (default)
python3 team-health/scripts/check_heartbeat.py --profile node-2    # named profile
python3 team-health/scripts/check_heartbeat.py --all --pretty    # all profiles
python3 team-health/scripts/check_heartbeat.py --all --window 48 # 48h window
```

**How it verifies (three probes, combined):**

1. **Kanban run-history** — opens the shared kanban SQLite store (`~/.hermes/kanban.db`) **read-only**; selects the newest `started_at` for the profile from `task_runs`. Absence of runs is checked against captured-turns and evidence files before final verdict.
2. **Captured turns** — `request_dump_*.json` under `<HERMES_HOME>/profiles/<name>/sessions/` (or `~/.hermes/sessions/` for `default`); same source mechanism `check_recall.py` uses. Absence = "unverifiable" (never "gone").
3. **Health-probe evidence files** — `<team-health>/evidence/*.json` for the profile. A recent probe emission means the profile was alive at check time even if kanban was quiet.

**Verdicts:**

- **GREEN** — last kanban run within `--window` AND (captured-turns or evidence files) also fresh inside `--window`.
- **YELLOW** — something found (runs/turns/evidence) but all outside `--window` — stale but not definitively gone.
- **RED** — no kanban runs, captured turns, or evidence files at all — possibly never existed for this team.

**Config:**

- Default window: `168h` (7 days). Customizable via `--window <hours>`.
- Exit codes: `0`=green, `1`=yellow, `2`=red, `3`=could not run.
- Output matches shared evidence schema: `{profile, scope, check, result, time}` with `metrics` including `maybe_gone` (boolean, true when red or yellow) for downstream Loop MVP routing.

**Known limitation (phase gate):**

- **False negative — "quiet but alive" profiles:** a profile that has no kanban runs and no captured-turn dumps but is actively receiving tasks will show RED even though it is not gone. The evidence-file probe partially mitigates this (recent polygraph/capability evidence → green/yellow instead of pure red), but a profile with no evidence files AND no runs AND no captured turns is indistinguishable from "never existed" without additional live probes. **Mitigation:** the `maybe_gone` metric on the verdict enables the future Loop MVP router to surface these as "may need reactivation" without permanently deprovisioning.
- **Session-only profiles:** profiles with only in-session `request_dump` files (written on API failure) may miss healthy turns that never failed. This is by design — captured turns are a *supplementary* signal, not the primary. The kanban run-history is the primary liveness signal.

## Pillar 3 — `task-completion-rate` (implemented)

**Recipe:**

```bash
python3 team-health/scripts/check_completion.py
python3 team-health/scripts/check_completion.py --limit 50 --kanban-db <path>
```

**How it verifies (board evidence, not UI):**
1. Opens the shared kanban SQLite store (`~/.hermes/kanban.db` — the same rows the `kanban_list`/`kanban_show` tools read) **read-only** (`mode=ro`); never mutates task data.
2. Takes the last N (default 20) tasks with `status='done'`, most-recent first.
3. A task is **clean** iff (a) zero `blocked` events in `task_events` (the board's record of a `blocked` or `needs_input` status change — covers dependency/needs_input/capability/transient) AND (b) every row in `task_runs` has a successful outcome (`completed`, `review_requested`). Any `blocked`/`crashed`/`timed_out`/`spawn_failed`/`gave_up`/`reclaimed`/`changes_requested` run counts as rework.
4. `completion_rate` = clean / total.

**Verdicts:**
- **GREEN** — completion rate > 80%.
- **YELLOW** — 60–80% rate, OR fewer than 10 tasks in the window (insufficient data).
- **RED** — < 60% rate.
- Window is profile-scoped (assignee filter). 'no-data' means that profile has no recent completions; not a failure.

**Documented misses (phase gate, live evidence from 2026-11-22 run, `evidence/completion-run-20261122.json`):**
- **False positive — gpu-host:** t_caa89f9b ("wing_isolation: accept `{PROFILE}_{CATEGORY}` as NATIVE for owning profile") shows ONE `completed` run and zero blocked events — a clean completion by this measure — yet issue #304 still required two later [FIX] tasks (t_f360c2e8, t_468a6223, "Fix wing_isolation flags owning-profile wings as foreign") because the delivered code was wrong. Same pattern: t_448d9258 (qa+merge #306, clean) was followed by t_b794de90 ("#308 follow-up: platform guards for 2 Windows test artifacts"). **Miss → reading rule:** a clean run history proves the *gate* passed, not that the *work* was right; a green rate must be read alongside the follow-up-fix density on the same issues (the per-task breakdown in `_evidence.tasks` makes the clean set auditable).
- **False negative — gpu-host:** t_c4232521 ("memchorus-recall retrieve: flat-file fallback") ran 3× crashed (2× "owner admission settled failed", 1× worker exited without a lifecycle call) before one successful `completed` run. This check counts it as rework (correct — the cost is real), but the deliverable landed and the work succeeded; the verdict is a delayed-success penalty, not a failed task. t_fd00e142 (blocked on a behavioral guard, then completed) is the same class. **Miss → check change (next):** distinguish transient-infrastructure rework (`crashed`/`reclaimed`/`timed_out`) from work-content rework (`blocked`/`changes_requested`) in metrics so a green rate is not silently eroded by spawn flakiness.

**Live run 2026-11-22 (verification):** 16/20 clean (80.0%) → **YELLOW** (60–80 band). Penalised: t_718c1bc1 (blocked event), t_fd00e142 (blocked + rework run), t_c4232521 (3 crashed runs), t_db91c30e (1 crashed run). Edge cases verified on a scratch copy of the DB: 15% → RED; 5-task window → YELLOW insufficient data; missing DB → exit 1.

## Pillar 4 — `agent-communication` (implemented)

**Recipe:**

```bash
python3 team-health/scripts/check_communication.py
python3 team-health/scripts/check_communication.py --window-days 7 --pretty
```

**How it verifies (transcript evidence, not gateway status):**
1. Opens every local profile's `state.db` (`~/.hermes/profiles/<name>/state.db`, plus the shared `~/.hermes/state.db`) **read-only** (`mode=ro`); never mutates the transcripts.
2. Selects every `message_agent` tool row (one DM attempt) inside the window (default 30d). The unit of measurement is one tool **call**: rows are grouped by `tool_call_id` and the best-classified row wins, because the harness stores two rows per call (a `[message_agent] …` truncated summary plus the real delivery result) — attempts are not double-counted.
3. Classifies each call from the delivery-result JSON: **delivered** = `status` in {queued,settled,delivered,ok,success} and no error/reason (accepted by the gateway); **failed** = `error` present (with or without a delivery_id, e.g. `reason:"unknown"`), or `status`/`reason` in a known-failure set (`runtime_unavailable` "NOT sent", `ambiguous` "admission could not be confirmed"); **unknown** = anything else (kept in the total, lowers the rate conservatively).
4. `delivery_rate` = delivered / total. Cross-checks the `hermes-dm-*` outbox under `~/.hermes/cache/scratch/` for currently-stuck/stale DMs — the outbox is corroborating, real-time "stuck now" evidence (a settled DM is unlinked on settle), **not** the rate source.

**Verdicts:**
- **GREEN** — delivery rate > 95%.
- **YELLOW** — 80–95% rate, OR fewer than 10 DMs in the window (insufficient data).
- **RED** — < 80% rate.

**Documented misses (phase gate, live evidence from 2026-11-22 run, `evidence/communication-run-20261122.json`):**
- **False positive — gpu-host→node-1:** a DM (delivery_id `31725c02…`) shows `status:queued` — accepted by the gateway, so counted as *delivered* — yet the DM body is absent from node-1's transcript, i.e. it was dropped before node-1 ever read it. "Delivered" = *accepted/queued by the gateway*, NOT *consumed by the recipient*. **Miss → reading rule:** accepted/queued is not proof the recipient received it; an accepted DM can still be a true drop that the rate alone cannot see (recipient-side absence, as here).
- **False negative — gpu-host→orchestrator-host:** a DM (delivery_id `ca57dda5…`) is marked `status:ambiguous` ("admission could not be confirmed" — classified as a *failure*), yet the recipient actually processed it: orchestrator-host's transcript shows the DM body plus a disposition decision on its content. An ambiguous admission is not necessarily a drop; the recipient may still be consuming it. **Miss → reading rule:** `ambiguous`/`failed` means "admission not confirmed", not "definitely dropped" — where the recipient transcript shows consumption, the failure verdict is a false negative.
- **Miss → check change (made this run):** the first implementation filtered `content LIKE '%delivery_id%'`, which missed 14 failed DMs (error-only results carrying no delivery_id) and double-counted successes stored across two rows — reporting 93.4% (18 failures) instead of the true 88.3% (28 failures). Fixed by grouping on `tool_call_id` and including error-only rows; both were false negatives of the original query (the check under-counted failures).

**Live run 2026-11-22 (verification):** 212/240 DMs delivered (88.3%) → **YELLOW** (80–95 band). Failure modes: ambiguous x9, runtime_unavailable x5, reason=unknown x14. Outbox stuck=1, stale=0. Edge cases verified: 1d window → 4 DMs < 10 → YELLOW (insufficient data); missing `--scratch-dir` → outbox 0, rate still computed; missing `--profiles-dir` → 0 DMs → YELLOW (no records); `--no-shared` → rate still computed.

**Planned evolution (async evidence delivery, 2026-12):** per `specs/async-health-evidence-propagation.md`, health-evidence delivery migrates from DM broadcast to board-native propagation (see Evidence Delivery Pattern). This pillar splits into two checks: `agent-communication-dm` (this check — remains the valid signal for non-health `message_agent` use) and `agent-communication-board` (new — measures board-event delivery rate from `task_runs`). Both run in parallel for 30 days; this check is deprecated only after the board check is confirmed green. Status: planned — implementation tracked on kanban t_0a3a7e21 (Phase 1) and consumer migration (Phase 3).

## Pillar 5 — `branch-hygiene` (implemented)

**Recipe:**

```bash
python3 team-health/scripts/check_branch_hygiene.py
python3 team-health/scripts/check_branch_hygiene.py --repos Aedifico,MemChorus,Polygraph,Pithos
python3 team-health/scripts/check_branch_hygiene.py --owner BuboTheWise --profile gpu-host
```

**How it verifies (mechanical 1-remote-branch end state, read-only):**
1. For each own repo (Aedifico, MemChorus, Polygraph, Pithos), issues a read-only GET: `gh api repos/BuboTheWise/<repo>/branches?per_page=100 --jq '[.[].name]'` (REST/curl fallback with the resolved token for portability). No branch is created, deleted, or renamed; no PR is opened or merged.
2. Fetches the repo's `default_branch` (`gh api repos/BuboTheWise/<repo> --jq .default_branch`) and checks the end state: **count must equal 1 AND the single branch must be the default branch.**
3. Records `per_repo_branch_counts` (repo → remote branch count) in metrics and the full branch list in `_evidence.repos`, so the daily sweep output includes the per-repo remote branch count verbatim.

**Verdicts:**
- **GREEN** — every listed own repo reports exactly 1 remote branch, and that branch is the repo's default branch.
- **YELLOW** — at least one repo could not be verified (auth/API/network failure), or its single branch is not the default branch (degraded, not failed).
- **RED** — at least one own repo reports a remote branch count != 1 (the Autonomous Dev Cycle end state is broken). The branch list is recorded; route to a same-day cleanup card (fold unmerged work, delete the extras). **Report, don't fix silently.**

**Documented misses (phase gate):**
- **False positive (known limitation):** the sweep is a point-in-time sample, not a continuous guard — a branch an agent is working on mid-task exists only briefly and is folded + deleted before the next sweep; the sweep will not see it. This is acceptable: the pillar catches *left-behind* branches (process failures), not in-flight work.
- **False negative (reading rule):** count == 1 but the single branch is not the default (default renamed/deleted) is flagged **YELLOW**, not red, until confirmed — verify the default branch before deleting anything. A lone non-default branch is a naming/deletion concern, not the usual "extra branch left behind" failure.

**Relationship to the Autonomous Dev Cycle:** this pillar is the mechanical verifier for the `team-dev-process` "Branch hygiene" rule (own repos land direct on the default branch; no remote branch is created; end state = exactly 1 remote branch; count > 1 is a process failure). It complements the `daily-project-sweep` procedure, which runs this check and turns any red verdict into a process-failure line + cleanup card.

### 6. pr-comment-status — third-party PR reply delinquency

**What it verifies:** every open PR we authored against a third-party repo has our reply newer than the last third-party comment (i.e. we are not delinquent in replies).

**Method:** enumerate `repos/{repo}/pulls?state=open`, filter to our logins; per PR fetch issue comments, review comments, and non-empty reviews; classify each event as ours vs third-party; delinquent = last third-party event newer than our last event.

**Verdict:** GREEN = 0 delinquent PRs; YELLOW = 1-2 delinquent OR any API/auth error (degraded); RED = >2 delinquent OR any pending third-party comment older than `--red-age-hours` (default 168h = 7d).

**Repos list:** resolved from the `pr-comment-monitor` skill's `config/repos.json` (single source of truth), falling back to a built-in default list.

**Exit code:** 0=GREEN, 1=YELLOW, 2=RED, 3=could not run.

**Relationship to the Autonomous Dev Cycle:** a delinquent PR means an external reviewer is waiting on us — this pillar surfaces reply-delinquency so the dev cycle does not go silent on third parties.

### 7. self-heal — worker crash-loop detector + bounded auto-reclaim (implemented)

**Recipe:**
```bash
python3 team-health/scripts/self_heal.py                    # scan all profiles, hourly cron
python3 team-health/scripts/self_heal.py --profile <name>   # single profile
python3 team-health/scripts/self_heal.py --pretty           # JSON output
```

**How it verifies (read-only kanban.db scan):**
1. Opens the shared kanban SQLite store (`~/.hermes/kanban.db`) **read-only**; never mutates task data.
2. Selects tasks with `status='blocked'` that have `kind IN ('compression','endpoint','timeout','crash')`. Excludes `kind='judgment'` (human judgment blocks — immutable).
3. Groups blocked tasks by `(profile, error_signature)` and counts consecutive failures in `task_runs`. A crash loop = 2+ runs with identical signature within a bounded window.
4. Classifies signatures:
   - **compression** — context-window overflow during execution (context full / compression timeout)
   - **endpoint** — LLM endpoint unreachable / connection refused
   - **timeout** — request exceeded max duration
   - **crash** — worker exited code != 0, owner admission failed
5. Bounded auto-reclaim rules:
   - Maximum 3 reclaim actions per (profile, signature) per 24h window
   - Reclaim actions: add remediation comment to task, reset status from blocked→ready
   - **Never** reclaim into a dead endpoint (probe /models with 3s timeout first; skip if down)
   - Self-breaking escalation: when budget (3/24h) exhausted for a (profile, signature), stop reclaims and open `[HEALTH]` escalation card instead. The card title = `[HEALTH] <profile> — crash-loop: <signature>` and it gates follow-up work.
6. Exit codes: `0`=green/no candidates, `1`=yellow/reclaimed action taken, `2`=red/held (endpoint-probe failed) or escalated to [HEALTH] card.

**Evidence files:**
- Writes `{profile, scope:"worker-crashloop", check:"self-heal", result, time}` to `team-health/evidence/self-heal.jsonl`
- Appends findings to `team-health/evidence/breaker.log` (circuit breaker state: green/yellow/red)

**Verdicts:**
- **GREEN** — no blocked tasks in crash loop; or all candidates are transient and resolved.
- **YELLOW** — infra failure detected and reclaimed within budget (≤ 3/24h).
- **RED** — endpoint-probe failed (can't safely reclaim) OR escalation card opened (budget exhausted).

### Development Work Report (DWR) — v1.1, 2026-12-13
|--- Bumped version from 0.3.1+DWR to 0.3.1+DWR+self-heal per skill version convention

**Recipe:** `python3 team-health/scripts/dev_work_report.py --window all`

**What it does:** Scans the kanban board for tasks in a time window and emits a JSON report with task dispositions, value tags, flags (TU-LV rules), and weekly summaries.

### Acceptance Criteria (AC1-AC8)
- **AC1:** `--epic <id>` works via task_links join (no SQL column error)
- **AC2:** `--window all` produces correct shape with populated summaries
- **AC3:** All 8 detection rules implemented; seeded tests fire them
- **AC4:** `--weekly` flag wires weekly_rollup instead of daily_digest
- **AC5:** test_dev_work_report.py lives in repo, green on origin
- **AC6:** SKILL.md 0.3.0 with DWR section (bumped from 0.2.1)
- **AC7:** JSONL ledger + evidence file wire per async-evidence schema
- **AC8:** Path hygiene gate passes; clone left clean

### Defects Fixed in v1.1
1. `--epic` crashes → task_links join fix
2. v1_rate_percent always 0.0 → compute from value tags
3. Detection rules stubbed → implemented TU-1..TU-5, LV-1..LV-3
4. Missing --weekly flag → wired to build_weekly_rollup()
5. Weekly rollup shape collision with daily_digest → fixed report_type

### Usage Examples
```bash
# Full weekly rollup (T2 cadence)
python3 team-health/scripts/dev_work_report.py --window all --weekly

# Daily digest  
python3 team-health/scripts/dev_work_report.py --window 24h

# Filter by epic/assignee
python3 team-health/scripts/dev_work_report.py --window all --epic EPIC-123
```

### Evidence Schema
DWR output follows the shared evidence schema: `{profile, scope, check, result, time}`.

## Phase Gate Requirement
- Document at least one false-positive (check said green, work failed)
- Document at least one false-negative (check said red/yellow, work succeeded)
- The miss becomes the next change to the check, not a chat note

## Pitfalls

- Doctor-probe status ≠ actual recall injection (#312 constraint)
- No silent config edits — auto-correction = new card
- Don't stack Phase N+1 without Phase N's documented misses
- Evidence schema must be reusable across all checks
