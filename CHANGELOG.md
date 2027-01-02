# Changelog

## 0.4.15 — 2027-01-02

**Human hardware-QA cards**
- `chain_step: hw_qa` and `requires_hardware: true` are official card fields. The worker posts numbered steps and requests review. The owner comments results and reopens the card to ready. `qa_gate.py --from-card` reads that comment.
- Completing an `hw_qa` card without a request-review event and a later owner comment is false-done.
- `team-dev-process` 0.1.51 replaces the v0.1.46 plan-only close exception.

## 0.4.14 — 2027-01-02

**Create-time card lint, landing-search fixes, daily metrics, third-party done rule**
- Third-party chains (`repo_kind: third-party` or `third_party`) are done when our PR is submitted, complete, CI is not red, and QA ACCEPT is recorded. Landing is an open linked PR confirmed with `--repo` readback. Unmerged upstream PRs are not false-done.
- `scripts/aedifico card create` runs `card_lint.py` and refuses a failing development card, then calls `hermes kanban create` with a positional title and the same flags.
- `guard_card_lint.py` is a no-agent 30-minute guard: todo/ready development cards that fail lint are blocked with `hermes kanban block --kind needs_input` plus a reason comment.
- `qa_gate.py` creates cards with a positional title through the lint wrapper. `--apply` reuses an existing landing (or rework) card instead of creating a second one.
- `verify_landing.py` finds issue-referencing commits via commit search, merged PRs, the issue timeline, and paginated default-branch history.
- `team_metrics.py` reports per-profile, per-day reliability and efficiency metrics (`--days N`, `--json`).
- `team-dev-process` 0.1.50 and `development-process` 0.5.14 require the create wrapper. Cron registry 0.1.17 adds `card-lint-guard`.

## 0.4.13 — 2027-01-02

**Acceptance gate on the existing chain**
- `card_lint.py` requires a GitHub issue, chain step, and rejects own-repo "PR submitted = done".
- `verify_landing.py`, `qa_gate.py`, and `scan_false_done.py` check landing and QA evidence.
- `team-dev-process` 0.1.48 and `development-process` 0.5.13 record the 2027-01-02 owner decisions and remove contradictory done rules.
- Process doc: `docs/acceptance-gate-process.md`.

## 0.4.12 — 2026-12-29

**Blocked-task reclaimer watchdog (board self-healing: no more satisfied-dependency stalls)**
- New `team-cron-registry/scripts/reclaim_blocked.py` + cron job `blocked-task-reclaimer` (4fdd028a6814, every 30 min, no-agent, orchestrator, silent when balanced): unblocks tasks explicitly blocked (kind NULL/dependency/transient) whose parent tasks are ALL done. Fills the kernel gap — todo-gated children auto-promote when parents complete, explicitly blocked ones do not, so they stall until a human notices (2026-12-29 incident: four tasks sat blocked for days while their parents were done). Excludes needs_input blocks and parentless gave_up blocks (human judgment / triage). Registry 0.1.2. Write path proven against a scratch DB copy (injected blocked+dependency+done-parent task reclaimed to ready; idempotent on re-run).

## 0.4.11 — 2026-12-28

**Workload rebalance automation (foundational fix: no more manual busy-work shuffling)**
- `capability-router` 0.2.1 → 0.3.0: new `--rebalance` / `--max-moves` actuator — moves assigned ready/todo cards from the most-loaded active dev-pool member to the least-loaded until skew < threshold; live load counted from the board, active = ≥1 non-terminal card, requires ≥2 active members, running cards never moved. Verified: dry-run correct, first live run moved 2 cards (glaux→bubo, load 8/2 → 6/4, skew 2 < 3 → stopped). 14/14 tests pass.
- New `capability-router/scripts/rebalance_cron.sh` (canonical wrapper, silent-when-balanced) + cron job `capability-router-rebalance` (3b2019d878a0, every 6h, no-agent, orchestrator delivery) registered via CLI; manual-run verified. Registry 0.1.13.

## 0.4.10 — 2026-12-27

**Context-wall auto-tuning loop (user rule: automatic, no user gate)**
- `team-dev-process` 0.1.40 → 0.1.41: new "Context-Wall Auto-Tuning Loop" section — mechanical trigger (2+ consecutive context-window-full deaths, no blocker, no code bug → orchestrator auto re-cuts same cycle, via detection or the daily `aedifico-context-crash-recut` cron sweep); re-cut shape (one defect group per card, parent-chained on shared files, verdict line-1, body <4KB via mechanical lint, chain tail gates the QA card, monolith completed superseded with chain manifest); class rule for external PR review remediation (triage → address → verify+reply 3-card chain, never a monolith). Anchors: t_60c08272 2× + t_f83ceda9 2× context deaths, both recovered same-day by atomic re-cut (6-card defect chain t_b0c6c0cf→t_e6e7e8bd; 3-card PR chain t_117b72e2→t_016e4530).
- `aedifico-context-crash-recut` cron job registered (daily 05:00 PST, orchestrator, local delivery, no skills — self-contained prompt): the mechanical enforcement half of the loop — scans the board for context-wall deaths and re-cuts without a user gate. Registry 0.1.12; team-cron-registry 0.1.11. New `team-health/scripts/card_lint.py` (mechanical body gate: 4KB budget, verdict line-1, change-count split rule) enforces the v0.1.31 dispatcher gate.
- `team-dev-process` templates/card-chain-bodies.md 0.1.8 → 0.1.9: chain shapes codified (defect-group chain, PR-remediation chain).
- new `team-health/scripts/card_lint.py`: mechanical card-body lint (4KB budget, verdict line-1, change-count gate) — enforcement for the v0.1.31 dispatcher gate.

## 0.4.9 — 2026-12-22

**Skill propagation procedure**
- `team-dev-process` 0.1.35 → 0.1.36: new "Propagating skill updates to team profiles" section — profile copies are mirrors of the canonical repo, sync via rsync with runtime-state excludes, verify by version grep on every profile, delete stale shadow dirs.

## 0.4.8 — 2026-12-22

**Process consistency and context-estimate wording**
- `team-dev-process` 0.1.34 → 0.1.35: the atomicity test now says a card that needs a tradeoff decision is split, or has the decision written explicitly into the card, matching `development-process`. The card-lint window-budget estimate now names what it counts: the card body, the live issue body and attachments the steps require reading, the file regions the steps require reading, and the expected command, test, and report output. After runs of a card class, the estimate is compared with the context those runs actually used, and repeated overruns are a signal to split cards of that class smaller.
- `development-process` 0.5.9 → 0.5.10: removed the duplicate quality-checklist item for the QA card's routing log line. The version history previously at the end of the skill is preserved below, unchanged.

## development-process version history

Moved unchanged from the end of `stable/development-process/SKILL.md`.

* v0.5.9 — Card body budget (QA gap §8.1): every card body <4KB (4096 bytes); long specs go to attachments or child cards, never inline; a card whose body exceeds 4KB is a decomposition defect (split it or move the bulk to an attachment before dispatch); the team-health DWR now measures per-card `body_bytes` (UTF-8 byte length) and computes the audit block `summary.card_body_budget` (average / max / over-budget count / pass) so the next 30-day audit can mechanically verify "average card body < 4KB". exit_check (QA gap §8.3): every card body carries a required `exit_check` field — the worker's last act is exactly one terminal board call (`kanban_complete` / `kanban_block` / `kanban_request_review`); a worker exiting without a terminal call leaves the card in limbo and is the #1 churn source (audit FM3: rc=1-no-terminal-call, 58.1h/72 tasks); the card template makes the field mandatory; the auto-block watchdog is dispatcher-side and tracked upstream (a safety net, not a substitute). Anchors: 30-day efficiency audit FM1 (context-overflow 132.1h/56 tasks) + FM3; REWORK wave card t_97ea828a (QA t_494cd24b gaps §8.1/§8.3).
* v0.5.8 — Fork-PR CI is not a card state: on a third-party repo, fork-PR checks may be permanently unreportable until a maintainer approves Actions to run — a distinct fourth state (not CI-red v0.5.2, not repo-without-CI v0.5.3, not CI-running): checks-never-ran = no CI signal, the executed QA suite green at head is the gate; maintainer Actions approval + merge are maintainer-side (pr-comment-monitor), never a card blocker; if checks later run red → v0.5.2 rework. Also corrects the v0.5.3 example premise (repo-with-no-CI now includes a fork PR awaiting maintainer approval).
* v0.5.7 — Pre-Flight Checklist (operational context before dispatch/execution): gateway/dispatcher health (pre-run healthcheck), service identity (verify the reporting instance), heartbeat (liveness vs dead process), stale-reclaim timeout (reclaim re-queues as `ready` without a failure-count tick), dispatch cap (timeout near cap = cap-sizing defect); service-identity verification added to the CI-is-QA gate; dev-pool profiles set `kanban.dispatch_stale_timeout_seconds` to 3600 (1 h, was 4 h) and runs >1 h must heartbeat at least every 30 min (backlog P3 / FM2).
* v0.5.6 — Physical atomicity: the context window is part of the atomicity test — one coherent change + its immediate regression tests per card; long execution steps are separate RUN cards; merge/handoff is the orchestrator's step; two context-exhaustion deaths on one card = decomposition defect (recover the committed branch work, re-cut smaller — re-dispatching an oversized card burns budget). Anchor: t_34b18826 (3× context death on a 9B worker; the code fix committed before the final crash, the battery + handoff overflowed). v0.5.5 — Never even attempt the upstream merge: on a third-party repo the only mutations we are *authorized* to make are PR + comments; a merge/close/label/admin is a privilege we do not hold, and attempting it (success or 403) is an out-of-scope write in their audit trail — a **security boundary**, not an etiquette matter. Chasing write-access to perform it is the same violation. Anchor: MemPalace #3081 (merged by the maintainer's own bot — their privilege, not ours) and #2626 (403-rejected close + retracted write-access suggestion, 2026-12-02). v0.5.4 — Install purity (hard rule): the live install must be pure upstream — branch main, zero local commits ahead of origin/main (NousResearch), clean tree; local edits/patches/autostash in the live tree do not ship: the fix lands upstream (project repo → PR → merge) and the install reaches it via clean `hermes update` + gateway restart. Mechanical check `~/.hermes/scripts/install-purity.sh` (silent = pure; report + non-zero = impure, which is a blocker) + 30-minute cron watchdog (`hermes-install-purity-watchdog`) that alerts the team chat on impurity; purity check required after every `hermes update`. Anchor: 2026-12-01 broken update from a locally-modified install. v0.5.3 — Upstream PR submission is complete: for cards that ship to an upstream third-party repo (fork PR / third-party contribution), PR submission is the completion criterion, not the upstream merge — the card is done once code is finished, CI is green on the head, the PR is open+complete, and the duplicate-check verdict is recorded; we do not wait for the maintainer to merge and never block the card on "awaiting merge". Applies only to repos we do not control; our own repos still merge as normal. Operator directive (2026-11-30). Anchor: #162008 (idle-DM fix, QA 85/85). v0.5.2 — CI-is-QA gate: a failing CI (lint/type/test/build/Docker) is a QA failure, not a separate status — blocks Done/merge, is a rework cycle (not a human gate); "flaky/running" is not a verdict. Cross-referenced from the Executed-QA gate. Anchor: MemPalace PR #3081 lint failure (run 46253972064). v0.5.1 — QA pitfall: PytestReturnNotNoneWarning = vacuous test (return instead of assert) — flagged as a scope hole in battery reads, not a cosmetic warning.* v0.3.1 — Human Gates and Autonomy (Toolbox #32): replaces blanket "human-gated" labels with the two-leg escalation test (irreversible AND drops logical work/exceeds scope), adds worked example and superset check for force-push, generalizes every blanket label to the test, and adds unreducible-gate clause. Updated Repository Operations first bullet to reflect autonomous operations under the escalation test. Fold-back of the OPSEC (c) identity-surfaces verification and the multi-profile install-verification recipe (Toolbox #35).* v0.3.0 — restored the two handoff sections (Discontinuing & handing off in-flight work; Handoff feature — spec & requirements, H1–H5 + AC1–AC5) required by issue #27's promotion spec but dropped during implementation (conformance RETURN t_2932c11c); completes the #27 acceptance criterion.
* v0.5.0 — Toolbox→Aedifico union merge: canonical source moves to the Aedifico repo (all local home paths generalized). Layered the gpu-host-lineage rules into the Toolbox v0.4.0 base: upstream duplicate-check gate (v0.2.6); single canonical identity + remote-defines-scope + three-surface OPSEC sweep (v0.2.7/v0.2.8); commit-on-right-branch (v0.2.8); establish-canonical-before-syncing (v0.2.8); and the user-approved "Gate at decomposition" (OPSEC check decomposed into the card, not left to the worker). v0.2.9 — Compute Availability & Offload Routing (Toolbox #25): operational routing rule for when a dev agent's local inference engine becomes unavailable under project load; work routes to the next available tier (Primary -> Parallel-assist -> Coordination-escalation) with parallel-sharing semantics and no reassignment friction, offloading never demotes anyone. v0.2.8 — evidence-based dynamic capability routing (Toolbox #30): promotion/demotion bidirectional, model-name prior-only, re-tuning via recency window + event-driven updates. v0.2.7 — Hermes Install Source Protection (hard rule): live source at path reported by `hermes --version` (e.g. `~/.hermes/hermes-agent`) must never be moved, edited, or operated on as a dev tree; all Hermes-agent work must use a separate clone (e.g. `~/Projects/hermes-agent`); every agent must run `hermes --version` and record the Install directory before touching any Hermes source tree. Added after repeated install breakages from profile confusion between live install and dev clone. v0.2.6 — OPSEC history purge: a resolved OPSEC/PII leak is scrubbed at HEAD and purged from all history (git filter-repo: dry-run, bundle backup, apply, force-push), verified zero on origin and across all history, with the leak + resolution recorded for audit (Toolbox #22). v0.2.5 — Clean-tree gate (done gated on `git status --porcelain` clean + named artifacts in commit, Toolbox #11); canonical interpreter named and pinned in QA (Toolbox #12); bot-to-bot per-exchange cap + kanban-card fallback (Toolbox #14). v0.2.4 — Executed-QA gate added (mechanical gate with three admissible forms: run changed line, invoke API, or test exercises path; verdict records executed check and demonstrates pre-fix failure). v0.2.3 — QA tier rule: weakest-tier implementation requires higher-tier conformance QA; orchestrator sets the QA assignee per the rule; weakest-tier self-QA valid only after a passing QA card in that domain (output-based graduation). v0.2.2 — OPSEC promoted to an explicit checkable rule (team-identity-only, assume-public, never a personal GitHub identity, grep-before-ship); Installation & Distribution rule added (install shared skills from GitHub after merge, never from a local dev tree; verify by sha). v0.2.1 — promoted field rules. v0.2.0 — board layer, card types, atomicity test, spec-first gate, stop-and-report, QA task separation (same agent, fresh context), solo mode, branch hygiene merged-or-park. Prior: v0.1.4 (quality gates, git discipline, dual-location structure).*

## 0.4.7 — 2026-12-21

**Third-party PR reply-delinquency report wired into daily team health report (user request)**
- New check: `team-health/scripts/check_pr_comment_status.py` — scans monitored third-party repos (pr-comment-monitor's repos.json), lists OUR open PRs, classifies reply status per PR (last third-party comment vs our last reply, pending age). Verdicts green/yellow/red (>2 delinquent or any pending >7d = red). Evidence: `team-health/evidence/pr-comment-status-latest.json`.
- Cron `team-health-report-daily` (281c0bc4dc1f) prompt updated: new step 4 runs the check; report JSON gains `pr_comment_status`; HTML gains THIRD-PARTY PR REPLY STATUS table; user-facing line reports open/delinquent counts.
- Registry entry for 281c0bc4dc1f annotated in same commit (registry-first rule).


## 0.4.6 — 2026-12-15

**Idle-pick routing — ACTIVE ASSIGNMENT shipped (capability-router t_d09d4869, AC1/AC2/AC3)**
- `capability-router` 0.1.0 → 0.2.0: `capability_router.py` gains `--assign` (applied mode). For each no-assignee card in a dispatchable lane (`ready`/`todo`): resolve the scope's routing pool (`routing_pool_rules`, dev-pool fallback) → read the idle-balance data source → rank (idle first, lowest load, stable pool order) → `UPDATE tasks SET assignee=…` + `assigned` task event (full ranking in payload, source `capability-router.idle-pick`, `BEGIN IMMEDIATE` + `WHERE assignee IS NULL` guard against concurrent fills). Flags: `--task`, `--scope`, `--window-days` (default 7 per team-dev-process), `--db`, `--dry-run`, `--json` (stdout pure JSON; progress on stderr). Every decision appended to `<evidence-dir>/capability-router/routing-decisions.jsonl`.
- `daily-project-sweep`: `idle_balance_check.py` now exposes `pool_states(db, pool, window_days)` — the single source of truth for the idle definition (zero in-window claimed/completed AND no non-terminal own work), consumed by the router.
- Gateway fallback: `~/.hermes/config.yaml` `kanban.default_assignee` orchestrator-host → **gpu-host** (pool member, never orchestrator) — closes the "orchestrator reads report and hand-assigns" model; takes effect on next gateway restart.
- Verified on the live board (probe cards, archived after): AC1 card-creation flow routes to the idle pool member (node-1, load 0) with logged event + runner-up; AC2 idle beats pool-first busy member (node-2 idle=1.0 over node-1 busy); report-only mode unchanged (exit 0).

## 0.4.5 — 2026-12-14

**Grok excluded from the dev pool (user directive): ad-hoc advisement / breakage rescue only — he costs money**
- `team-dev-process` 0.1.25 → 0.1.26: dev pool = node-1/gpu-host/node-2. Removed the grok standing scope fence ("lightweight validator/QA only"); grok sits outside routine routing entirely — engaged ad-hoc for special advisement or to rescue the team when something breaks, at the user's discretion.
- `daily-project-sweep` 0.3.2 → 0.3.3: Step 8 idle-member balance pool text; `idle_balance_check.py` DEFAULT_POOL drops grok (still checkable ad-hoc via `--pool`).
- `development-process` 0.5.6 → 0.5.7: parity-check loop now lists the actual dev pool (node-2 added, grok removed).
- Re-synced pool profiles (node-1, gpu-host, node-2, grok, orchestrator-host) with hash parity verified after sync.

## 0.4.4 — 2026-12-13

### Added
- `specs/async-health-evidence-propagation.md` — v2 "Sink Terminal State, Routing, and Authority" section (gpu-host, user decision 2026-12-13, option B): sink definition + episode semantics; mechanical closure (T1 disposition recorded / T2 migration superseded at 30 days board-green / T3 explicit user decision); no-indefinite-parking rule (blocked sink must name T1/T2/T3); fixed routing chain sink → action → QA-gate → epic/root with "fix follows detection"; dedup + circuit-breaker obligations on the sink (collapse → comment-only, break → `breaker.log`-only until human re-arm); closure authority (owning profile / user / coordinator QA gate — health may open cards but never close another profile's). Closes the t_ee923fbf placeholder loop (superseded under T3). Verification steps 6–8 added (terminal-state, routing-chain, T2 supersede checks).
- `team-health/SKILL.md` 0.3.0 → 0.3.1 — Architecture Rule 6 (sink lifecycle is terminal-state-driven); sink card / terminal state / routing chain / authority bullets in the board-native evidence pattern; dedup rule extended with sink obligations.

### Fixed
- `team-health/SKILL.md` — removed orphaned duplicate "Phase Gate Requirement" heading before the DWR section.

## 0.4.3 — 2026-12-13

**QA-origin gate + guard false-positive lesson (team-dev-process 0.1.23 → 0.1.24)**
- `team-dev-process` 0.1.24: two rules from the t_868c86f2 QA round: (1) **QA verifies against ORIGIN, not the worker tree** — a "done" card whose fix exists only as an unpushed local commit in a worker scratch clone is QA-RED; clone origin clean, reproduce acceptance commands there, push only compliant commits (an unpushed commit is not delivered work); (2) **behavioral guards scan tool-call text** — literal exception class names / forbidden install commands in card bodies can trigger false-positive blocks; paraphrase error classes in board text.
- Re-synced all pool profiles (node-1, node-2, gpu-host, grok, orchestrator-host) with hash parity verified after sync.

## 0.4.2 — 2026-12-13

**Physical-atomicity enforcement: authoring card-lint, output discipline, unmasked-green QA gate (team-dev-process 0.1.22 → 0.1.23)**
- `team-dev-process` 0.1.23: three rules in response to the t_6cfcc5cb context-death class (workers dying at 65,512/65,536 tokens on bundled cards): (1) **Card-lint at authoring time** — the author mechanically lints every card body before dispatch (change count >1 → split before dispatch; window-budget estimate; `lint:` verdict line pasted into the body); a card that dies twice on context with no blocker is an authoring-lint failure, never a worker failure; (2) **Standing output-discipline clause** on every small-window-profile card (≤40 lines raw output per evidence block; no full diffs/suites/logs; absence stated as counts); (3) **Unmasked-green QA gate** — a "tests pass" claim is valid only when a bare test command on a clean clone of origin reproduces it with zero `--ignore`/`--deselect`/addopts masking; masking that hides a test file is a finding, not a fix.
- Re-synced all pool profiles (node-1, node-2, gpu-host, grok, orchestrator-host) with hash parity verified after sync.

## 0.4.1 — 2026-12-12

**Evidence Delivery Pattern docs (team-health 0.1.0 → 0.2.0)**
- `team-health` SKILL.md: new **Evidence Delivery Pattern** section documenting the architecture shift from synchronous `message_agent` DM broadcast to async kanban task-queue consumption (board-native evidence cards, dependency-gated action cards, dedup rule, three-tier circuit breaker, delivery metadata in `task_runs`), per `specs/async-health-evidence-propagation.md` (8eea5a0). Architecture Rules gains rule 5 (board-native delivery); Pillar 4 gains a planned-evolution note (DM + board check split, 30-day parallel run). Evidence schema `{profile, scope, check, result, time}` unchanged. Docs-only — check-script implementation tracked on t_0a3a7e21.

## 0.4.0 — 2026-12-11

**Idle-Member Balance Check (workload balance)**
- New `stable/daily-project-sweep/scripts/idle_balance_check.py` — read-only balance check over the shared kanban board: per dev-pool member (node-1/gpu-host/node-2/grok), claimed/completed activity over a trailing 7-day window plus own queue (ready/running/todo/blocked). **red** = idle while ready/running work sits on other pool members' queues → rebalance recommendation (prefer that member for new ready work); **yellow** = idle but pool quiet → informational; **green** = no idle members. Human report + `--json` (shared evidence schema `{profile, scope, check, result, time}`); exit 0/1/2; `--pool` / `--window-days` overrides. **Report-only** — no dispatch, routing, or board mutation; the loop MVP (D2 liveness + routing) consumes this report, not the other way round.
- `daily-project-sweep` 0.2.2 → 0.3.0: new **Step 8 Idle-Member Balance Check** (subsequent steps renumbered — OPSEC scan is now Step 10, Evidence + Report is Step 11; cross-references in `opsec_scan.py` and `team-dev-process` updated); reporting format gains an **Idle balance** line with an always-present pool verdict; Step 11 embeds the `--json` output in the evidence file as `idle_balance`. Card rule: a red balance line is a routing hint, not a failure — it does NOT open a FIX card (environment errors do, like any other check).
- `team-dev-process` 0.1.19 → 0.1.20: new **Workload Balance (Idle-First Routing)** rules — before creating/dispatching NEW ready work, an idle pool member (0 activity in 7d, no own non-terminal work) is preferred for it; standing scope fence **grok = lightweight validator/QA only** (a routing default, not a hard ban — promote on evidence); failures/uncertainty surface as blocked (needs_input/capability) or review cards, never a silent stall; balance reports state + recommendation, never a member-vs-member score.
- Fixed 3 pre-existing OPSEC leaks in `team-health/evidence/` (absolute home paths in the completion + polygraph evidence JSONs → `~/`); Aedifico now reads 0/0/0 on its own file-content gates.
- `team-cron-registry` 0.1.0 → 0.1.1: registered the sweep job's extended scope (idle-member balance report) in `config/registry.json` + SKILL table/changelog. Schedule and placement unchanged — registry-first rule 1 satisfied in the same commit.

## 0.3.1 — 2026-12-10

**Standing OPSEC Scan Job**
- New `stable/daily-project-sweep/scripts/opsec_scan.py` — scriptable leak-gate scan for the nightly sweep, over the TRACKED files of all four own repos: **home-path** (`/hom[e]/<user>`), **retired-repo** (the script's `RETIRED_REPOS` list — currently the Toolbox org/name pair, replaced by Aedifico 2026-12; future renames/deletions = one-line additions), **real-name** (the owner's name; profile names stay allowed), and **commit-msg** (gates 1+3 over **new commits only**, since the last-scan marker `~/.local/state/opsec-scan/state.json`; falls back to the last 20 commits if the marker is stale). Human report + `--json` evidence; exit 0/1; `--no-state` / `--reset-state` controls.
- `daily-project-sweep` 0.2.1 → 0.2.2: Step 9 is now the OPSEC scan (formalizes the path-hygiene audit; adds retired-repo, real-name, and commit-message gates); reporting format gains an OPSEC line; Step 10 embeds the scan JSON in the evidence file.
- Self-match convention baked in (from the Pithos QA finding, 2026-12-10): gate pattern text never appears literally in tracked files — bracket-split it (`/hom[e]/`, `ste[f]an`, `Toolbo[x]`) in the script and any doc quoting the gates (CHANGELOG included); the per-repo `EXCLUDES` dict in the script is the documented escape hatch.
- Baseline at landing: all four own repos **0/0/0** on the file-content gates (verified same day); commit-message markers established at current HEAD. Accepted historical commit-message leaks are not re-flagged — no history rewrites.

## 0.3.0 — 2026-12-10

**Path Hygiene (OPSEC) enforcement**
- `team-dev-process` 0.1.18 → 0.1.19: new *Path Hygiene (OPSEC)* rule — `~/` over absolute home paths everywhere (prompts, cron text, cards, specs, skill docs, evidence, commit messages); Python derives paths from `__file__`/`Path.home()`, never hardcoded home; absolute paths only where `~` cannot expand (scheduler config fields etc.).
- `daily-project-sweep` 0.2.0 → 0.2.1: new Step 9 Path Hygiene Audit — nightly `grep -rn '/home/'` over own repos; tracked-content hits must be 0 or individually justified; drift → same-day FIX card.
- Repo-wide conversion applied same day: all absolute home paths in tracked content (code, specs, skills, evidence) converted to `~/` or repo-relative; `github_sweeper.py` state/skill paths now derive from `__file__`/`Path.home()`; test sys.path inserts made file-relative. 45 hits → 0. Audit gate regex: `/home/[a-z]` over tracked content (placeholder docs exempt).

**Team Cron Registry (new skill)**
- Added `stable/team-cron-registry` — canonical registry of the live team-health cron jobs with a placement policy (**orchestrator** = jobs writing shared global state; **all-members** = jobs auditing per-profile local state), drift-prevention rules, and OPSEC rules for public process docs. Machine-readable `config/registry.json`.
- `daily-project-sweep` 0.1.0 → 0.2.0: synced skill with the live nightly job — added open-PR audit, queue health, cron registry drift + placement audit, evidence/report steps; salvaged Pithos row, three drift classes, serving-interpreter pitfall; fixed MemChorus org typo (`BuboTheWish` → `BuboTheWise`).
- `stable/README.md` index: added missing `daily-project-sweep` row and new `team-cron-registry` row.

## 0.2.0 — 2026-11-24

**Scope narrowing (Cards 2 & 3)**
- Aedifico now owns the **weekly and cross-agent** horizons. Turn/session horizons are explicitly declared as owned by the agent runtime's background review (`agent/background_review.py`) — scheduled runs skip them.
- Added **Aedifico Guard (hash parity)**: before any `skill_manage` of a stable skill, verify the target is the canonical copy; edits go through an issue/PR brief, never local direct-to-stable.

**MemChorus write path (Card 1)**
- Durable writes go through `memchorus_remember` (category-tagged); raw palace write tools marked **legacy** in the sources map.

**Collaborative protocol (Card 4)**
- Collaborative mode is now a **two-tick protocol, +24h apart**: tick A collects (independent loop first, self-contained digest, lane-scoped perspective questions); tick B consolidates (reconcile deltas against ground truth, land team artifacts in shared space). Cron template included.
- Report template gains a **net-change summary** (skills ±, memory ±, kg facts superseded) — a pass that only adds is journaling, not consolidation.

**Install guidance (Card 5)**
- **Removed the symlink install option.** Copy (`cp -r`) or `hermes skills install` is the required path, with a sha256 verification step documented.
- Backup/export procedure documented for copy installs.
- New: `examples/weekly-pass-2026-11-21.md` — a real independent pass, OPSEC-scrubbed, showing the full collection → consolidation loop.
- **Description expanded** with trigger phrases: reflect, retrospective, weekly, cross-agent.

## 0.1.0 — 2026-11-20

Initial public release. Independent + collaborative reflection loop, sources map, report template.
