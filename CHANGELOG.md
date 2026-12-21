# Changelog

## 0.4.7 — 2026-12-21

**Third-party PR reply-delinquency report wired into daily team health report (user request)**
- New check: `team-health/scripts/check_pr_comment_status.py` — scans monitored third-party repos (pr-comment-monitor's repos.json), lists OUR open PRs, classifies reply status per PR (last third-party comment vs our last reply, pending age). Verdicts green/yellow/red (>2 delinquent or any pending >7d = red). Evidence: `team-health/evidence/pr-comment-status-latest.json`.
- Cron `team-health-report-daily` (281c0bc4dc1f) prompt updated: new step 4 runs the check; report JSON gains `pr_comment_status`; HTML gains THIRD-PARTY PR REPLY STATUS table; user-facing line reports open/delinquent counts.
- Registry entry for 281c0bc4dc1f annotated in same commit (registry-first rule).


## 0.4.6 — 2026-12-15

**Idle-pick routing — ACTIVE ASSIGNMENT shipped (capability-router t_d09d4869, AC1/AC2/AC3)**
- `capability-router` 0.1.0 → 0.2.0: `capability_router.py` gains `--assign` (applied mode). For each no-assignee card in a dispatchable lane (`ready`/`todo`): resolve the scope's routing pool (`routing_pool_rules`, dev-pool fallback) → read the idle-balance data source → rank (idle first, lowest load, stable pool order) → `UPDATE tasks SET assignee=…` + `assigned` task event (full ranking in payload, source `capability-router.idle-pick`, `BEGIN IMMEDIATE` + `WHERE assignee IS NULL` guard against concurrent fills). Flags: `--task`, `--scope`, `--window-days` (default 7 per team-dev-process), `--db`, `--dry-run`, `--json` (stdout pure JSON; progress on stderr). Every decision appended to `<evidence-dir>/capability-router/routing-decisions.jsonl`.
- `daily-project-sweep`: `idle_balance_check.py` now exposes `pool_states(db, pool, window_days)` — the single source of truth for the idle definition (zero in-window claimed/completed AND no non-terminal own work), consumed by the router.
- Gateway fallback: `~/.hermes/config.yaml` `kanban.default_assignee` nyarlathotep → **cthugha** (pool member, never orchestrator) — closes the "orchestrator reads report and hand-assigns" model; takes effect on next gateway restart.
- Verified on the live board (probe cards, archived after): AC1 card-creation flow routes to the idle pool member (bubo, load 0) with logged event + runner-up; AC2 idle beats pool-first busy member (glaux idle=1.0 over bubo busy); report-only mode unchanged (exit 0).

## 0.4.5 — 2026-12-14

**Grok excluded from the dev pool (user directive): ad-hoc advisement / breakage rescue only — he costs money**
- `team-dev-process` 0.1.25 → 0.1.26: dev pool = bubo/cthugha/glaux. Removed the grok standing scope fence ("lightweight validator/QA only"); grok sits outside routine routing entirely — engaged ad-hoc for special advisement or to rescue the team when something breaks, at the user's discretion.
- `daily-project-sweep` 0.3.2 → 0.3.3: Step 8 idle-member balance pool text; `idle_balance_check.py` DEFAULT_POOL drops grok (still checkable ad-hoc via `--pool`).
- `development-process` 0.5.6 → 0.5.7: parity-check loop now lists the actual dev pool (glaux added, grok removed).
- Re-synced pool profiles (bubo, cthugha, glaux, grok, nyarlathotep) with hash parity verified after sync.

## 0.4.4 — 2026-12-13

### Added
- `specs/async-health-evidence-propagation.md` — v2 "Sink Terminal State, Routing, and Authority" section (cthugha, user decision 2026-12-13, option B): sink definition + episode semantics; mechanical closure (T1 disposition recorded / T2 migration superseded at 30 days board-green / T3 explicit user decision); no-indefinite-parking rule (blocked sink must name T1/T2/T3); fixed routing chain sink → action → QA-gate → epic/root with "fix follows detection"; dedup + circuit-breaker obligations on the sink (collapse → comment-only, break → `breaker.log`-only until human re-arm); closure authority (owning profile / user / coordinator QA gate — health may open cards but never close another profile's). Closes the t_ee923fbf placeholder loop (superseded under T3). Verification steps 6–8 added (terminal-state, routing-chain, T2 supersede checks).
- `team-health/SKILL.md` 0.3.0 → 0.3.1 — Architecture Rule 6 (sink lifecycle is terminal-state-driven); sink card / terminal state / routing chain / authority bullets in the board-native evidence pattern; dedup rule extended with sink obligations.

### Fixed
- `team-health/SKILL.md` — removed orphaned duplicate "Phase Gate Requirement" heading before the DWR section.

## 0.4.3 — 2026-12-13

**QA-origin gate + guard false-positive lesson (team-dev-process 0.1.23 → 0.1.24)**
- `team-dev-process` 0.1.24: two rules from the t_868c86f2 QA round: (1) **QA verifies against ORIGIN, not the worker tree** — a "done" card whose fix exists only as an unpushed local commit in a worker scratch clone is QA-RED; clone origin clean, reproduce acceptance commands there, push only compliant commits (an unpushed commit is not delivered work); (2) **behavioral guards scan tool-call text** — literal exception class names / forbidden install commands in card bodies can trigger false-positive blocks; paraphrase error classes in board text.
- Re-synced all pool profiles (bubo, glaux, cthugha, grok, nyarlathotep) with hash parity verified after sync.

## 0.4.2 — 2026-12-13

**Physical-atomicity enforcement: authoring card-lint, output discipline, unmasked-green QA gate (team-dev-process 0.1.22 → 0.1.23)**
- `team-dev-process` 0.1.23: three rules in response to the t_6cfcc5cb context-death class (workers dying at 65,512/65,536 tokens on bundled cards): (1) **Card-lint at authoring time** — the author mechanically lints every card body before dispatch (change count >1 → split before dispatch; window-budget estimate; `lint:` verdict line pasted into the body); a card that dies twice on context with no blocker is an authoring-lint failure, never a worker failure; (2) **Standing output-discipline clause** on every small-window-profile card (≤40 lines raw output per evidence block; no full diffs/suites/logs; absence stated as counts); (3) **Unmasked-green QA gate** — a "tests pass" claim is valid only when a bare test command on a clean clone of origin reproduces it with zero `--ignore`/`--deselect`/addopts masking; masking that hides a test file is a finding, not a fix.
- Re-synced all pool profiles (bubo, glaux, cthugha, grok, nyarlathotep) with hash parity verified after sync.

## 0.4.1 — 2026-12-12

**Evidence Delivery Pattern docs (team-health 0.1.0 → 0.2.0)**
- `team-health` SKILL.md: new **Evidence Delivery Pattern** section documenting the architecture shift from synchronous `message_agent` DM broadcast to async kanban task-queue consumption (board-native evidence cards, dependency-gated action cards, dedup rule, three-tier circuit breaker, delivery metadata in `task_runs`), per `specs/async-health-evidence-propagation.md` (8eea5a0). Architecture Rules gains rule 5 (board-native delivery); Pillar 4 gains a planned-evolution note (DM + board check split, 30-day parallel run). Evidence schema `{profile, scope, check, result, time}` unchanged. Docs-only — check-script implementation tracked on t_0a3a7e21.

## 0.4.0 — 2026-12-11

**Idle-Member Balance Check (workload balance)**
- New `stable/daily-project-sweep/scripts/idle_balance_check.py` — read-only balance check over the shared kanban board: per dev-pool member (bubo/cthugha/glaux/grok), claimed/completed activity over a trailing 7-day window plus own queue (ready/running/todo/blocked). **red** = idle while ready/running work sits on other pool members' queues → rebalance recommendation (prefer that member for new ready work); **yellow** = idle but pool quiet → informational; **green** = no idle members. Human report + `--json` (shared evidence schema `{profile, scope, check, result, time}`); exit 0/1/2; `--pool` / `--window-days` overrides. **Report-only** — no dispatch, routing, or board mutation; the loop MVP (D2 liveness + routing) consumes this report, not the other way round.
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
