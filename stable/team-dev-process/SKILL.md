---
name: team-dev-process
description: "Use for team dev tasks: atomic cards, spec-first, QA gate."
version: 0.1.51
author: BuboTheWise, Hermes Agent
metadata:
  hermes:
    tags: [development, workflow, kanban, qa, collaboration]
    related_skills:
      - requesting-code-review
      - github
---

# Team Dev Process

Canonical process for development work across Hermes profiles (gpu-host, node-1; orchestrator-host on standby). Applies to every project, no special paths. Where a project spec says otherwise on *what* to build, the spec wins; this process governs *how* work gets assigned, done, reviewed, and merged.

**Canonical shared copy:** the Aedifico repo, `stable/development-process/SKILL.md` (repo is the governing copy; vault docs are historical source). Project-specific gates (e.g. Polygraph's full-battery-green requirement) live in the project's spec, not in the shared standard — a shared standard with project special cases is a pitfall, not a rule.

**Installation / update mechanism:** Every profile that uses this skill **MUST** keep its copy in sync with the Aedifico repo. To update:
```bash
# $AED = local clone of the Aedifico repo (the canonical source)
# 1. Copy the canonical file
cp $AED/stable/team-dev-process/SKILL.md ~/.hermes/profiles/<PROFILE>/skills/team-dev-process/SKILL.md

# 2. Verify parity (hashes must match exactly)
sha256sum $AED/stable/team-dev-process/SKILL.md \
  ~/.hermes/profiles/<PROFILE>/skills/team-dev-process/SKILL.md
```
If the repo version's `version:` field is higher than the local version, the profile **must** be updated before any dev work begins. This is not optional — using a stale skill means missing rules and inconsistent process enforcement across agents. The install hook is the only mechanism that prevents silent divergence between profiles. When updating all profiles from the repo, always verify hash parity on every profile before proceeding.

## Agnosticism — Third-Party Leveragable by Default

Every tracked artifact must work for an outside team without editing our identity:

- **No hardcoded team identity in tracked code**: profile names, hardware classes, org/repo names, absolute paths. Team-specific values belong in user-local config (untracked, e.g. `~/.hermes/team/config/`) with the schema documented in the skill.
- **Never track runtime state**: state files, evidence dumps, run logs are data, not source. If persistence is needed, ship a `config/example.*` overlay and document the replacement procedure.
- **Docs**: use generic placeholders (`<profile>`, `<org>`) or explicitly mark team-specific examples.
- **Card acceptance gate**: tracked code is grep-clean for team identity except documented config overlays; a third party can install and run from the repo alone.

## Feedback Loops — Learn From Issues, Don't Get Buried Under Them

A backlog of filed issues is a signal list, not a parking lot. Every issue is evidence that something in the system should have prevented it — the discipline is to close that loop instead of stacking more manual work on top of the gap.

### Automation-Fix-First Rule

When the workflow (cron, monitor, sweep) that was supposed to catch or drive a piece of work is broken or missing, and you find yourself manually decomposing its backlog, follow this five-step protocol:

1. **Identify the workflow** — which automation should have produced or handled this work?
2. **Diagnose the root cause** — why did the automation fail, or not run at all?
3. **Fix the automation** — repair the cron/monitor/sweep so the work flows again.
4. **Verify manually** — run the automation once and confirm it does what the manual pass was doing.
5. **Decompose the backlog only after** — the remaining items become normal cards; the pipeline that should have produced them now exists.

Manual kanban decomposition of a backlog is a **recovery, never a replacement**, for fixing the broken automation. Manually patching around a broken automation creates more work without reducing root causes — it perpetuates the broken system. Applies to the recurring jobs driven by: `memchorus-pr-collab`, `team-dev-process`, `pr-comment-monitor`, `daily-project-sweep` (and any other recurring job in the same class).

### Growing From Every Issue

Every issue signals where the system should improve. Classify the signal, then route it to the matching fix:

- **Missed test** → better coverage (add the test that would have caught it; keep the fix).
- **Config drift** → auto-detection (add the check/cron that catches the drift next time).
- **Workflow gap** → process update (codify the rule in the governing skill so every agent follows it).
- **Repeated failures** → collisions/timeouts (change scheduling, ordering, or resource assumptions).

**Rule: every issue must result in a system fix, a test addition, or a process update.** "Issue filed" without one of these is a parked problem, not a resolved one.

### The Anti-Burial Check

Before completing any card that filed issues or created tasks from a backlog, ask: **"Did the thing that was supposed to prevent this from happening get fixed?"**

- **Yes** → complete the card, with the root-cause fix as part of the evidence.
- **No** → open the root-cause fix task first (Automation-Fix-First), then complete.

## External-State Mutation Gate

A card whose completion **mutates external GitHub state** — closing or opening an issue, merging or commenting on a PR, force-pushing — is a **review-gated outcome, never a self-certified inline step.** This is the gate that keeps "the issue is closed on the repo" a reviewer-verified fact with an audit trail, rather than an assumption produced by a card's own step list.

- **No inline mutation.** The mutation must not be a bare, unreviewed step inside a `RUN`/`FIX` card. It is the gated *consequence* of a passed review, not part of the card's free execution.
- **Reach review with evidence.** Before the card may be considered done, the worker must bring it to the `review` column via `kanban_request_review`, attaching the audit package that proves the mutation is safe and correct: the origin SHA, the rule/feature-line grep hits, the canonical↔profile hash parity (e.g. 6/6 `sha256` identical), and the post-mutation `gh issue view --json state` readback.
- **Reviewer ratifies the mutation.** Only a reviewer in a separate context (QA is task-separated, per Roles) may approve the closure/merge — via a follow-up card or an explicit gate-pass note naming the exact mutation (issue/PR number) and the evidence it relied on. The card is `done` only after that ratification; the readback is pasted on the card as the final artifact.
- **Non-local completion contract.** Every card that mutates external GitHub state must set its `completion_contract` to a **non-local** value — `"OWNER/REPO"` or an explicit PR/issue URL — so completion is verified against GitHub. A `local-only` contract on an externally-mutating card is a process violation.

**Why:** a `RUN` or `FIX` card that closes an issue inline on a `local-only` contract self-certifies its own externally-visible outcome. The gate moves that certification to a reviewer with the readback in hand, so "closed on the repo" is always a verified fact, never a side effect.

**Exception — repo with no required status checks.** The non-local gate resolves the PR's head SHA and verifies the repo's *required* status checks against it. If the target repo (e.g. a free user-owned public repo like `BuboTheWise/MemChorus`) has **no branch-level required status checks configured**, the gate is structurally unsatisfiable — it returns `classification=missing`, `required=[]` and rejects completion regardless of how green CI actually is. Detect it first: `gh api repos/<o>/<r>/rules/branches/<default>` and `.../rules/branches/<default>/protection`. In that case set the contract to `local-only` and satisfy the gate's *substance* manually — paste the post-mutation `gh` readback (work landed on the default branch + landing SHA, linked issue `state=CLOSED` + `stateReason`, CI `success` on the exact head SHA, remote branch count = 1) as the card's final artifact and record the reason in completion metadata. The outcome is still GitHub-verified; only the automatic mechanism is absent on that repo.

## Autonomous Dev Cycle (v0.1.16)

**User-approved 2026-12-09.** The human approval **IS** the process spec — this section is its codified form, and the process must carry its own failure paths rather than depend on a human standing by the keyboard. This policy governs **our own projects only** (see Scope Boundary below). Where it and the older *Merge approval* bullet in *The Board* differ on the vehicle (direct push vs. PR), **this section wins for our own projects**; the PR path remains for third-party repos. It refines, and does not replace, the *External-State Mutation Gate*: under this cycle the **QA ACCEPT is the ratification** that gate references — no further human signature is required once the ACCEPT is on the card.

### 1. Merge Authority = QA Verdict

A **QA ACCEPT** authorizes a **direct merge/push to `main`** on our own projects.

- **Own repos: direct push or PR, after QA ACCEPT.** PRs are not mandated. A QA'd change may land by direct push to the default branch or by a merged PR. Either path is valid when real QA happened.
- **No human consent gate, no second signature.** The QA verdict is the signature. A "merge needs a human to click" step is a process bug, not a safety feature.
- **Anyone who has seen the ACCEPT may push.** Push authority is not tied to a single role; it is tied to having seen the ACCEPT in the QA card's comment. The repo operator is no longer a bottleneck — the verdict is the gate.

### 2. Pre-Merge Verification Is the Only Gate

The QA verdict is only as good as the verification behind it. A QA card must define concretely what "tested" means:

- **Commands run + results**, pasted into the **QA card's comment** — durably, not in ephemeral session context. Evidence that exists only in a session's head is not evidence.
- **Evidence is the gate.** A QA ACCEPT without pasted command output and results is a finding, not a verdict — treat it as a QA FAIL until the evidence is on the card.
- This is the **only** gate between "code written" and "on main." Nothing else — no second review, no human click — stands between the ACCEPT and the push.
- **Unmasked green is the only green (v0.1.23).** A "tests pass" QA claim is valid only when it reproduces from a clean clone of origin with zero masking flags: a bare test command on origin/main with no `--ignore`, no `--deselect`, no addopts suppression hiding test files. Any ignore/deselect/exclusion that hides a test file is a finding, not a fix — the hidden test is fixed or honestly gated in the same change, and the QA evidence pastes the bare-run command plus its exit status. A green that required masking is a red with extra steps.
- **QA verifies against ORIGIN, not the worker tree.** A "done" card whose fix only exists as an unpushed local commit in a worker scratch clone is QA-RED: clone origin clean, reproduce the acceptance commands there, and push only a compliant commit. An unpushed commit is not delivered work.
- **Worker workspaces are ephemeral — gc eats untracked work.** A completed card's workspace gets garbage-collected; untracked/uncommitted files (tests, unit drop-ins, stubs) are lost forever unless rescued. Before a workspace is pruned, rescue stray files to origin as a recovery commit. Corollary: a commit SHA quoted in a card result may not exist on origin — content can land under a different SHA (worker rebases/squashes) or under a wrong path prefix (a commit made from a wrong root pushes a nested `<repo>/` subtree onto origin). Verify what actually shipped with `gh api repos/<owner>/<repo>/commits/<sha>` and `git ls-tree -r origin/main`, never trust local refs or quoted SHAs alone.
- **Behavioral guards scan tool-call text.** Card bodies and comments containing literal exception class names or forbidden install commands can be blocked as false positives; paraphrase error classes in board text (e.g. "missing-module collection error") instead of pasting them verbatim.
- **Worker push stalls are a profile quirk, not a blocker.** Worker sessions can report that git push requires an approval that never arrives (single-query mode). When QA verifies every acceptance gate on the worker's local commit in clean clones, land it as merge authority (push from the shared clone) instead of re-cutting a second time for the same unpushed commit. Also: never run test commands inside a shared clone another worker is editing — contaminated trees produce fake hangs/errors.

### 3. CI on Push, Not PR-Only

A direct push to `main` must be caught by CI. If a repo's workflow only triggers on `pull_request`, a direct push **silently skips CI** and "QA'd" can still be broken.

- **Our own repos' workflows must trigger on `push` to `main`** (not only `pull_request`).
- On finding a PR-only workflow, adjust the trigger **before** the first direct push, and verify the new trigger actually fires on a test push.
- **Repo checklist:** `Pithos`, `Aedifico`, `MemChorus`, `Polygraph`. Audit each repo's `.github/workflows/` and fix any PR-only trigger.
- CI-green on `main` is a required part of the push evidence, not an optional extra.

### 4. Recovery Path: Revert, Never Force-Push

When a bad merge lands on `main`:

- **`git revert`** against main's history is the recovery. It produces a clean, auditable counter-commit; main's history stays linear and intact.
- **Never force-push `main`.** Force-pushing rewrites shared history and strands every other agent's checkout. It remains the one merge-adjacent operation that still needs an explicit user decision (see *The Board*).
- **Grok profile = breakage-fixer + high-stakes advisement.** Route bad-merge recovery and high-stakes calls to the Grok profile; it owns the revert and advises before any irreversible operation.

### 5. Failure Paths Are First-Class

Every outcome has a path. There is no silent middle.

- **QA FAIL (recoverable)** → re-cut/fix loop (the existing D6 loop): rework card → re-QA → re-merge. Failed work goes back to dev; it never parks on a human.
- **QA FAIL (unrecoverable) OR agent uncertainty** → `kanban_block` (`kind: capability` or `kind: needs_input`) **or** move to the `review` column. Surface it; do not push through it.
- **Never silent, never guess, never push through doubt.** If you cannot say what you verified and why, the correct action is to stop and block, not to merge.

### 6. Scope Boundary: Our Own Projects Only

This policy governs **our own projects**. Third-party / upstream repos stay PR-based:

- **External / third-party repos** (`repo_kind: third-party` or `third_party`) are done once our PR is submitted, complete, CI is not red, and QA ACCEPT is recorded. We never merge or close anything upstream, and we never wait for the maintainer to merge. The daily PR Comment Monitor (`stable/pr-comment-monitor`) checks open PRs and comments every morning and cuts a new card if a response is needed.
- **The test for which path applies is: do we control the repo and its default branch?** Yes → land on the default branch after QA ACCEPT (direct push or merged PR). No → PR, and do not merge. Never assume the branch name — verify per repo with `gh repo view <owner>/<repo> --json defaultBranchRef`.

**Why:** autonomy is earned by a process that cannot be silently broken. A QA verdict with durable evidence is a checkable fact; a human click is an assumption. Giving the verdict authority — while keeping revert (not force-push) as the only recovery and keeping a real block path for doubt — lets the team ship its own work end-to-end without a consent bottleneck, and without ever having to guess its way across a bad result.

## Roles & Priority (user-directed)

- **Assign by what they actually do, not what category they're labeled.** We cannot know the disposition or capability of any agent upfront — only discover it through their work. If an agent performs well on a task type we assumed was outside their scope, encourage that and expand expectations accordingly.
- **Parallel work-share:** when agents are online, split work between them — the board is consumed in parallel, not queued one agent at a time. A card is routed down the chain only when an agent is truly unavailable (not just offline or "not expected to be good at it").
- **Hard availability requirement:** the system must not stop working when any single agent is unavailable — model backends go offline some nights. All remaining agents must complete the full card set end-to-end with **no dependency on any specific agent being reachable.**
- **Coordinator / orchestrator: orchestrator-host** (local, most available — routes work, authors atomic cards, and manages the board; the fallback coordinator when all others are offline). The user loads work; the coordinator turns it into atomic cards and routes them based on what each agent demonstrates, not labels. A small model never self-assigns a card it would also self-review.
- **QA is task-separated, not agent-separated.** QA is always a **separate new task in a fresh context, never concurrent with development.** The same agent that implemented may perform its own QA, on that basis.
- **GitHub ops (push/PR/merge):** designated repo operator, as `BuboTheWise` account, always — never a personal identity on public repos. **Everyone uses the `gh` CLI (export GH_TOKEN) for GitHub interaction, not raw curl** — claiming, commenting, pushing, PRs, merges.
- **Never pass comment/post bodies as shell arguments** (`gh api -f body="..."`): backticks execute as command substitution and `@` is treated as a file reference, silently mangling the post. Build the JSON payload in a file and post with `gh api --input payload.json`, then read the post back via `gh api` and verify its content before moving on.

## The Board

- **GitHub Issues per project repo** are the board — no separate tooling (a second board surface drifts out of sync).
- States as labels: `ready → in-progress → qa → review → done`.
- **Claim protocol:** a card enters `in-progress` only when an agent acks it (acknowledgment of understanding, before implementation). One owner at a time; named owner always.
- Flow: creator writes the card → executor implements → creator (or partner) reviews → proof pasted → merge. This is what makes "load a bunch of work and collaborate independently" safe.
- **Merge approval (autonomous):** a PR that has passed its QA gate — a higher-tier QA card returned an **APPROVED** verdict with the evidence pasted on the card — is **implicitly approved to merge**. The repo operator lands own-repo work on the default branch (direct push or merged PR) after QA ACCEPT. Third-party work stops at a submitted, complete, linked open PR; we do not merge upstream. The process *is* the trust. A **QA RETURN continues the development cycle**: rework card → re-QA → re-merge — failed work goes back to dev, it never parks on a human approval. A parked open PR is for work that is deliberately incomplete, not work awaiting a signature. The one merge-adjacent operation that still needs an explicit user decision is a **force-push rewriting history** (presented with evidence + backup bundle, one decision per repo) — merging itself is not on that list.

## Task Routing Discipline

**Kanban-first routing — no side-channel task dispatch.** Task completion notes and unblock events MUST propagate through the kanban board only, never via `message_agent`, DM, or other cross-profile messaging. The kanban dependency graph is the single source of truth; children become available to their assignees automatically when parents complete and the dispatcher promotes them from `todo` → `ready`.

- **Epic completion:** When a parent epic/task transitions to `done`, its children are promoted to `ready` by the dispatcher based on dependency resolution. No manual routing, no completion notes sent via DM.
- **Auto-dispatch on unblock:** The dispatcher MUST automatically promote ready children and make them visible in their assignee queues immediately — not wait for a cron cycle or manual inspection. This is the mechanism that replaces `message_agent` for task dispatch.
- **Agent-to-agent talk preserved, repurposed.** Agents may still communicate with each other about shared problems, design questions, discoveries, and collaboration on work currently in progress — just not as the primary channel for routing new tasks. Communication should follow the board: "I picked up your card on X" instead of a DM announcing completion.
- **No duplicate routing.** If work is visible on the kanban board with an assignee, that IS the task dispatch. Sending a separate `message_agent` note to the same assignee is noise that creates a second, potentially divergent workflow surface.
- **Gate & verdict cards follow the QA role, not the coordinator.** Final-gate, verdict, and QA-gate cards must be assigned to the profile that holds the QA-gatekeeper role for the team — routing and auto-decomposition both default to the coordinator, which lands gates on the wrong profile by default. When a gate card is created (or decomposed) under a non-QA assignee, pull it back with `hermes kanban reassign <id> <qa-profile> --reason "..."` before it dispatches; the gatekeeper is the one who posts the final PASS/FAIL verdict with the full evidence chain.

**Why:** Side-channel routing (`message_agent`) has proven unreliable — it leaves tasks sitting in `ready` column ignored while the agent processes queued notes, and creates conflicting information surfaces (board vs DM). Kanban-first ensures every task change is visible in one place with auditable state transitions. The dispatcher's dependency resolution replaces manual announcement as the mechanism for making work discoverable to assignees.

## Card Discipline

**Card types (stated on the card):**
- `RUN` — execute the existing code, report findings (pass/fail/breakage) as findings. **No edits.**
- `FIX` — named changes to named files, nothing else.
- `spec:` — spec/requirements change; must merge before dev cards that depend on it.
- `hw_qa` — human hardware QA. The worker writes numbered steps, requests review, and does not complete the card. The owner runs the steps and comments the results.
- **Unclear = RUN.** This is the rule that prevents scope drift on small models.

**Maximum viable atomicity is the prevention; re-cut is the fallback (user-confirmed principle, 2026-12-25).** Every card is decomposed to maximum viable atomicity at authoring time — that decomposition is the PRIMARY control that prevents context crashes, not a recovery measure. Re-cutting after a context death is the pragmatic fallback for when prevention failed, and every re-cut is evidence the authoring-time atomicity was under-applied: tighten the card class so the next card of that kind is born atomic. Do not treat re-cut-as-fallback as the design; treat it as the audit that tells you the decomposition rule needs sharpening. Anchor: Pithos #128/#130 (node-2 64K fleet, 2026-12-24) — original cards crashed at 65,041 and 65,506 of 65,536; atomic re-cuts recovered both and the phase-chain flowed without orchestrator intervention.

**Atomicity test (checkable):** a card is atomic only if the **weakest model on the team** can complete it verbatim from its four elements — Objective, Success Criteria, Required Testing, Verification Steps — with **zero unstated context or judgment calls**. If it needs a tradeoff decision, it is not atomic: split it, or write the decision explicitly into the card. Test phrasing: "could the smallest model do this card from the text alone?"

**Physical atomicity — the context window is part of the test (v0.1.21 — anchor: t_34b18826, 3× context death).** The test above is semantic; a card can pass it and still overflow the worker's context window — what kills small-model cards is **output volume** (diff + tests + a long execution step + report in one pass), not ambiguity. Physically atomic = the **weakest model** can execute in a single pass: one coherent change + its immediate regression tests. A long execution step (model battery, full suite) is a RUN card of its own; merge/handoff is the orchestrator's step. If the same card dies twice on context exhaustion (no blocker, no bug), that is a **decomposition defect, not a worker failure**: recover the branch work (often already committed) and re-cut the card smaller — retrying an oversized card just burns budget.

**Create cards through the lint wrapper (v0.1.49).** The orchestrator and every profile MUST create development cards with `python3 $AED/scripts/aedifico card create` (or `python3 $AED/team-health/scripts/card_create.py`). The wrapper runs `card_lint.py` on the body and refuses to create a development card that fails, then calls `hermes kanban create` with a positional title and the same flags (`--body-file`, `--parent`, `--priority`, `--idempotency-key`, `--json`, …). Direct `hermes kanban create` of a development card is a process violation. A no-agent guard (`team-health/scripts/guard_card_lint.py`) scans todo/ready development cards every 30 minutes and blocks any that fail lint with `hermes kanban block --kind needs_input` plus a reason comment, so they never dispatch.

**Card-lint at authoring time (v0.1.23).** Before dispatch, the author runs a mechanical lint on every card body and pastes the result as the first line of the body: (1) **change count** — enumerate the distinct coherent changes the card requires; more than one → split before it reaches the dispatcher; (2) **window budget** — clone + read + edit + test + report must fit one pass of the weakest profile's window (65,536 tokens on the current small-model fleet). The estimate counts the card body, the live issue body and any attachments the steps require the worker to read, the file regions the steps require reading, and the expected command, test, and report output; if the card's own step list contains a long-running step (full battery, full suite, multi-defect-class triage), it is two cards: a RUN for the long step and a FIX for the change; (3) **verdict line** — `lint: N coherent changes, ~M k tokens estimated` — written into the body so the dispatcher and the worker can see the author's own estimate. A card that crashes twice on context with no blocker and no bug is an authoring-lint failure, never a worker failure: the fix is a smaller re-cut, not a retry. After runs of that card class, compare the author's estimate with the context the runs actually used. If runs repeatedly use substantially more than estimated, or die on context, treat that as a signal to split cards of that class smaller.

**Standing output-discipline clause (v0.1.23).** Every card body assigned to a small-window profile carries this clause verbatim: paste ≤40 lines of raw command output per evidence block (head/tail plus counts for the rest); never paste full diffs, full suites, or full logs — summarize with counts, exit status, and file paths; evidence of absence (what did NOT appear) is stated as a count, not as raw output. Volume, not ambiguity, is what kills the window: a worker that pastes everything reproduces the crash it is fixing.

**Board-tool injection is an input-volume crash (v0.1.37 — anchor: t_8db0d005, 2× 64K death on capability_evidence.py).** Cards whose steps say "derive metrics from kanban history" lead the worker to call `kanban_list`/`kanban_show` — each call injects a ~10K-token blob (full worker_context + runs) into the session, and the window dies before the worker writes any code. This is input volume, distinct from the output-volume crash above: the worker's own discipline clause does not save it. Authoring rule for board-history cards: tell the worker to query the board DB directly (sqlite3 on the profile state.db `runs` table, aggregate in Python, print counts only) and keep live-run/battery verification on the separate QA card so the dev session never pays for it. If a worker dies twice at ~65K on such a card, post the lean protocol as a card comment and requeue — do not retry the same behavior.

**Card body budget (v0.1.32 — anchor: 30-day audit FM1 context-overflow 132.1h/56 tasks; QA gap §8.1).** Every card body must be **under 4KB (4096 bytes)**. The body is the first thing the worker reads — a 40KB body is a substantial fraction of the weakest model's window consumed before any work begins. Long specs, full diffs, and extended context go to **attachments or child cards — never inline**. A card whose body exceeds 4KB is a decomposition defect: split it or move the bulk to an attachment before dispatch. The card template (`templates/card-chain-bodies.md`) carries the budget, and the team-health DWR measures per-card `body_bytes` so the next 30-day audit can mechanically verify "average card body < 4KB" (full authoring rule in [development-process](../../development-process/SKILL.md) v0.5.9).

**exit_check — every card ends in a terminal call (v0.1.32 — anchor: 30-day audit FM3 rc=1-no-terminal-call 58.1h/72 tasks; QA gap §8.3).** Every card body carries a required `exit_check` field, and the worker's last act is exactly one terminal board call — `kanban_complete` (with structured handoff), `kanban_block` (with reason), or `kanban_request_review`. A worker exiting without a terminal call leaves the card in limbo (no state transition, no downstream release) — the #1 churn source on the board. The card template (`templates/card-chain-bodies.md`) makes the field mandatory. The auto-block watchdog (idle → block) is dispatcher-side and tracked upstream separately — a safety net, not a substitute for the worker's own terminal call.

**Live issue bodies are canonical; quoted copies go stale (v0.1.33 — anchor: Polygraph wave 2026-12-21, issues #24/#29/#30/#31 rewritten after decomposition).** Issue bodies can be edited (lint passes, user edits) between decomposition and execution. Card bodies must never embed an issue-body copy as the spec — they must cite the live issue (`gh issue view <n> --repo <r>`) as the source of truth, and workers AND QA fetch the live body at execution time. When the live body diverges from a card's quote, the live body wins: cut a REWORK card citing the live issue rather than reconciling scope in place. Symptom of the stale-quote failure: QA correctly fails an implementation that faithfully built what the card quoted — the quote was the stale artifact, not the work.

**API-truth guard for branch-ops cards (v0.1.30 — anchors: t_d51dec61 false completion, t_5b9a5317 false 404).** Branch-ops cards (rebase / force-push / CI-fix) must carry an explicit checkout command AND declare the GitHub API — EVERY gh call passes `--repo <owner>/<repo>` explicitly (`gh pr view <n> --repo <owner>/<repo> --json state,headRefOid,mergeable`) — as the ONLY source of truth for PR state, never local git state. gh resolves the repo from the cwd remote: a fork checkout makes bare `gh pr view <n>` 404, and the worker concludes the PR does not exist (node-1, t_5b9a5317, 2026-12-21: #2418 lives upstream but the worker queried the BuboTheWise fork). Without the explicit API declaration a small-window worker can end on a detached HEAD or develop checkout and "complete" the card by concluding the work was already merged (node-1, t_d51dec61, 2026-12-21: PR #2439 still open/dirty at baseline; worker reported "already integrated"). A branch-ops completion is valid only with API readback showing head moved AND mergeable changed; the orchestrator re-verifies against origin regardless.

**Spec-first gate:** any new feature or behavior change starts as a `spec:` card that merges on its own. Dev cards cite their spec card. See [development-process](../../development-process/SKILL.md) for detailed development standard, quality gates, and git discipline. "Read the current specs" is one step short of "specs updated and merged before dev starts" — the latter is the gate.

**QA is discrete:** QA / stress / verification is its own card, run as a separate new task in a fresh context (same agent allowed, per Roles) — never concurrent with, or rolled into, the implementation. "Done" requires pasted real output covering the claimed scope — a full test suite green where the project defines one, never a single test on a non-deterministic model. A QA handoff with any failing test, or with no recorded test evidence, is a send-back: `qa_gate.py` creates a rework card. QA ACCEPT creates or releases the landing card. The chain does not end at QA.

**Owner decisions (2027-01-02):** PRs are not mandated on own repos. Self-QA is allowed when QA is its own task. Any profile may do any step, including on a single node.

**Delivery cards need quantitative acceptance gates (v0.1.39 — anchor: Pithos #128 1/2 REWORK t_63956af4, 2026-12-25).** A worker assigned a "merge → origin/main" delivery can pass its own qualitative verification ("all required components present") while replacing origin's file wholesale with a stale-base attachment — silently regressing already-merged fixes. The anchor worker replaced origin's bin/pithos with an old attachment: #130's wiring marker counts fell (BASE_PACKAGES 7→1, pithos_b1_checks 1→0, _run_phase_oneb 2→0) and the worker's grep check confirmed only fragments it had re-added. Rule: every FIX/delivery card whose output must land on origin carries a quantitative marker-count gate in the body — for each protected symbol, `grep -c` count in the new file ≥ count in origin, plus compile and functional checks; the orchestrator re-verifies against origin independently before accepting the completion. "All components present" is never accepted as evidence.

**Stop-and-report:** unexpected outcome, or a fix outside the card's named scope → STOP and file it as a finding. The fix becomes a NEW card (usually `FIX`, sometimes `spec:`) — it is never a side quest inside the current card.

**Automated / Cron Decomposition Rule:** automated or cron-driven work gets the same decomposition standard. A recurring job is still decomposed into atomic cards — automation must not be an excuse to skip the atomicity test. Recurring work is split into per-repo (or per-unit) cards, never one mega-card.

**Task existence check:** before creating any kanban task that might overlap with existing work, run `kanban_list` with relevant filters (assignee, status, title substring). If the work is already tracked — or covered by a dedup note on an existing card — route to it instead of creating duplicates. Duplicate tasks create confusion and conflicting instructions.

**Loop detection:** if you make 3+ tool calls returning identical results, STOP and reassess. Identical outputs from repeated calls means either: (a) the information doesn't change so keep acting on what you have, or (b) you're chasing a pattern that isn't getting solved by this approach. In either case, continue — do not keep asking the same question expecting different answers.

**No stale kanban_list results:** `kanban_list` returns cached state at call time. If it lists tasks as ready/running and you're about to create new work in that area, re-verify by inspecting the board state inline or the referenced task contents — do not act on a kanban_list result without confirming it covers your intent.

## QA Probe Authoring Environment Contract (v0.1.44)

**A probe must fail on findings, never on environment.** Every QA probe spec states its environment assumptions in the body as *executable verification commands*, plus an explicit clone/fetch policy wherever it references git history. An unstated environment assumption is a **probe-authoring defect**: if the spec does not carry the verification command, the worker `kanban_block`s (kind=capability) and names the missing piece — it never silently assumes; if the spec does carry it, the worker runs it and PASS/FAILs the finding on the evidence. Run the pre-dispatch checklist in [`references/probe-authoring-checklist.md`](references/probe-authoring-checklist.md) before any probe card is dispatched; QA re-runs it as a gate.

### Pattern 1 — Scheduler: never assume system cron

Headless workers have **no `crontab` and no `/etc/cron.d`** — that absence is expected, not a missing capability. The sanctioned scheduler is **Hermes cron** (profile-scoped, registered on the orchestrator profile). A probe that asserts a job's existence or schedule must verify with `hermes cron list` — never `crontab -l`, never a grep of `/etc/cron.d` — and must record job name, schedule, resolved human time, and timezone as evidence, cross-checked against the `team-cron-registry` skill mandate (the registry is the single source of truth for which jobs must exist, where, and under what responsibility).

Verification commands (state in the spec body):

```bash
hermes cron list                 # current profile
hermes cron list --all           # or name the target profile explicitly
```

Anchor: t_12f77fa9 (bubo) — 3× blocked on `crontab` and `/etc/cron.d` "not found"; the real job `skill-drift-watchdog` (`15 3 * * *`, America/Los_Angeles) lives on the orchestrator profile's Hermes cron.

### Pattern 2 — Clone depth: never assume a full clone

Workers shallow-clone (`git clone` with a depth limit), which truncates history older than that depth: an older evidence commit is then "not found" even though it is on origin/main. A probe that references a specific commit (evidence commit, baseline SHA) must state its **clone/fetch policy in the body** before any `git show` / `git log` / `git diff` against that commit: a full clone (no depth limit), or `git fetch --unshallow origin` / `git fetch origin <sha>` first.

Verification commands (state in the spec body):

```bash
git clone https://github.com/<owner>/<repo>.git      # full clone, no depth limit
# — or, in an existing shallow clone, before referencing an older commit:
git fetch --unshallow origin
git show <sha>                                        # must succeed before the probe proceeds
```

Anchor: t_297f1ce4 (bubo) — blocked on "commit 1d1af3b does not exist"; the commit is on origin/main — the worker's shallow clone had truncated it (HEAD 1145c9d was correct all along).

**Why:** both anchor cards were blocked 3× by the same silent assumption — "the worker's environment looks like a normal dev box." That is a probe-authoring defect, and the fix belongs on the spec side: every environment assumption becomes an executable, evidence-producing command in the body, so a probe's PASS/FAIL is always a finding about the system under test — never an accident of which box happened to run it.

### Pattern 3 — Test code never touches the real profile home

**User rule, 2027-01-01: there must be no scenario where a kanban task reconfigures a local profile.** Test/fixture code must never resolve or write a real `~/.hermes/profiles/*/config.yaml`: hardcoding `/home/<user>/.hermes` paths, or falling back to `Path.home()` when a tmp argument is `None`, is a blocking violation. Fixtures resolve every profile/config path under an explicit tmp base (`tempfile.TemporaryDirectory`); the function under test takes an injectable home/base (or is monkeypatched), never reading the real environment. A test that clobbers a live profile is a **P0 board event**: restore the config from `config.yaml.bak-*`, neuter the fixture, file a card (integrity watchdog + guard deployment).

Anchor: t_c7dc7679 (bubo QA task, 2026-12-31) — `setup_profile_config` hardcoded the real profiles dir, ignored its own `tmp_dir` parameter, and clobbered the live bubo config twice in one day (17:00 + 23:29, `base_url` → dead-host.example.com). Detection was manual ("Bubo broke again"); the config-integrity watchdog closes that gap.

## Hardware Test Routing — [HW:agent] vs [HW:human] (v0.1.46)

**User-confirmed 2026-12-31.** Fleet topology: profile names mark **Ollama inference hosts only** (two AMD BC-250 boxes; one NVIDIA 3090 box). **All agents execute shell only on the one shared exec host** (the Panther Lake laptop, Intel Arc GPU). No agent session has direct shell on the BC-250/3090 boxes — those run inference for the fleet, nothing else. Every hardware test card therefore routes by **which host produces the evidence**, never by which profile is assigned.

### Rule 1 — `[HW:agent]`: non-vendor-specific tests, run on the exec host

Tests whose evidence does not depend on a specific vendor GPU — CPU work, the exec host's own GPU (Intel vulkan), generic x86 behavior — are **`[HW:agent]`**: any dev profile runs them on the shared exec host, and the output is **valid evidence** for that scope.

### Rule 2 — `[HW:human]` / `hw_qa`: owner runs the hardware steps (v0.1.51)

Anything requiring a BC-250 GPU render, a Vulkan trial, a USB installer boot test, the 3090, or other vendor-board behavior is a **human hardware-QA card**. Mark it `chain_step: hw_qa` and `requires_hardware: true`. The v0.1.46 exception that let an agent close the card after delivering only a test plan is withdrawn.

1. The worker prepares exact numbered QA steps: commands, what to look for, pass/fail criteria, and where to paste output. The worker posts those steps on the card, then moves it to the review column with `hermes kanban request-review`. The worker does **not** complete or block the card.
2. The owner runs the steps, comments the results on the card, and moves the card back to ready with `hermes kanban reopen-review <id>`.
3. The next worker run reads the owner result comment and records the QA verdict with `qa_gate.py --from-card`. ACCEPT continues the chain to landing. A send-back creates a rework card.

An `hw_qa` card completed without a request-review event and a later owner result comment is false-done. `scan_false_done.py` and `guard_card_lint.py` flag or reopen that violation.

Dispatcher note: with the default `kanban.review_dispatch: true`, the dispatcher claims `review` cards and spawns a reviewer. Human hardware QA needs `kanban.review_dispatch: false` so review-column cards stay parked. The respawn guard has a review lane; it does not start a new implementer run while the card stays in `review`. After the owner runs `reopen-review`, the card returns to `ready` and the dispatcher starts the next run.

### Rule 3 — Evidence is host-scoped

- **Verification logs record backend + exec host** alongside every result.
- **An agent-local pass never stands as cuda/rocm (or any vendor-GPU) evidence.** A green run on the exec host proves the exec host's backend only (Intel vulkan/CPU). Acceptance that demands vendor-GPU evidence cannot be closed by an `[HW:agent]` run — it needs an `[HW:human]` plan, verdict, and paste-back.

**Card form:** every hardware card is tagged `[HW:agent]` or `[HW:human]` in its title and on the first body line. An `[HW:human]` card also carries `chain_step: hw_qa` and `requires_hardware: true`. A card missing numbered steps, pass/fail criteria, or a request-review exit fails lint and goes back to the author.

**Why:** the 2026-12-31 melos audit chain burned cards on hardware no agent could reach (ENG-11: no reachable NVIDIA host → NO-GO) and risked the inverse failure — passing exec-host tests and reading them as vendor evidence. Routing each test at authoring time removes both failure modes: the agent queue holds only work the exec host can execute, and every vendor-GPU claim has a plan, a paste-back, and a recorded verdict.

## Runtime Cap Discipline (Timeouts Are Cap Sizing, Not Worker Failure)

A timeout that lands within tens of seconds of `max_runtime_seconds` is a **cap-sizing defect, not a worker failure** — the work was ~100% done and the budget was ~1% short. Blindly retrying an over-cap card just re-burns the budget. The cap is a budget you choose at creation; the dispatcher's reap + `gave_up` machinery is a safety net, not a planning tool.

### Cap tiers (set at creation, never inherited)

Every long-running card gets `max_runtime_seconds` **explicitly** at `kanban_create` time from the tier that fits the work — never the default. Sizing rule: cap ≥ 2× the worst observed run for that work class (absorbs model variance without touching the dispatcher). A card whose past runs hit the cap moves to the next tier up — never a re-cut of scope.

| Tier | Seconds | Use for |
|------|---------|---------|
| quick | 900 | single-file edits, small probes, lint/sync |
| dev | 3600 | standard FIX: one coherent change + regression tests |
| heavy-reason | 7200 | multi-defect edits, long model batteries, multi-step triage |
| marathon | 10800 | full-battery verification, cross-repo flows, upstream-PR disposition |

### Cap-signature diagnostic (at failure, before any retry)

On a timeout, classify before touching the card:

- **elapsed ≥ 95% of cap → cap-signature (config defect).** The run died at the budget edge. Recipe below: back up the DB, raise the cap to the next tier, reset `consecutive_failures` to 0, unblock — and do **not** re-cut the card or blame the worker.
- **elapsed < 50% of cap → real stall (worker/content failure).** The card died well inside its budget; that is what the repeated-failure path (TU-3 retry loop / circuit breaker) is for. Route it there.

**Diagnose from the board, not memory:**

```
sqlite3 ~/.hermes/kanban.db "SELECT task_id, datetime(created_at),
json_extract(payload,'$.elapsed_seconds') AS elapsed,
json_extract(payload,'$.limit_seconds') AS cap
FROM task_events WHERE kind='timed_out' ORDER BY id;"
```

If the margins cluster at 1–50s over the cap across multiple cards, the tier is undersized — raise caps, don't re-cut cards. Also count `gave_up` events and check how many affected cards are still non-terminal — those are the real losses; the ones that eventually succeeded are churn, not casualties.

### Recovery recipe (backup first — the user requires it on any kanban-DB mutation)

1. `cp -p ~/.hermes/kanban.db ~/.hermes/kanban.db.bak-$(date +%Y%m%d-%H%M%S)` — the single restore is a `cp` back.
2. `sqlite3 ~/.hermes/kanban.db "UPDATE tasks SET max_runtime_seconds=<next tier>, consecutive_failures=0 WHERE id='<card>';"` — reset the strike count or the new cap never gets a clean shot.
3. `kanban_unblock <card>` (or let it auto-promote).
4. Read the row back and confirm `status=ready` + the new cap before reporting done.

## Context-Budget Discipline (In-Flight Reads Are Cap Sizing, Too)

v0.1.31 — 30-day efficiency audit: 76 context-full deaths / 149 h (38% of waste); worst single death t_a0c97fa0 at 81,886/81,920 tokens after 7 h. Adds in-flight read discipline, context-size routing, hard window-budget lint gate.

A context death is a **read-discipline defect** when the worker pulled more source into context than the card needed — the last 2% of a 7-hour run dies on the 90th `read_file`, not on the logic. Three rules:

### In-flight read discipline (worker, every turn)
- **Target-region reads.** `read_file` with offset/limit on the target region. Never cat/dump a whole file >~300 lines into context; grep first, read only the hit regions.
- **Batch to disk.** Multi-item extraction/work appends each batch to a workspace file and aggregates in code; N pages of extracted text never live in the conversation at once.
- **Turn budget.** A single turn expected to pull >~20K tokens of source into context splits into two steps (or two cards). If you notice you are mid-over-read, stop, dump to a file, and continue from the file.

### Route by context-size, not just capability (dispatcher, at creation)
**Default: make it fit the weakest tier (65,536).** Every profile's context cap is already maxed for its model — there is no headroom to raise, so the only lever is the card. If a card's window-budget estimate (card-lint, v0.1.23) exceeds the weakest tier's window, the author **splits the card until it fits** — each piece must be single-pass executable by the weakest profile. Routing to the largest-context profile is an **explicit exception**, used only when splitting would break the change's coherence (e.g., a hook + its tests + its report that must land as one unit), and it needs a one-line justification on the card. Never dispatch an over-window card to the weak tier and hopes. A weak-tier context death with no blocker and no bug is a **decomposition defect**: fix the decomposition (split until it fits 64K), don't re-cut-and-retry.

### Hard gate: window-budget verdict line (author + dispatcher)
Any card whose step list contains a long-running step (battery, full suite, live smoke) or touches >2 files REQUIRES a lint verdict line in the body before dispatch, e.g.:
`lint: 1 coherent change, ~18 k tokens estimated, fits 64K weakest tier (no route)` — the default verdict; a `route: <profile>` line appears ONLY for an explicit split-breaking exception, with its one-line justification
The dispatcher **rejects to the author** any such card missing the verdict line — no dispatch without it. This is a gate, not a suggestion (v0.1.31).

## Context-Wall Auto-Tuning Loop (v0.1.41 — anchors: t_60c08272 2×, t_f83ceda9 2×, 2026-12-27)

The decomposition-defect loop runs **automatically, orchestrator-side** — no user gate, no user prompt. User rule (2026-12-27): this tuning loop must be automatic; a user who has to order a re-cut by hand is the loop leaking.

**Trigger (mechanical, orchestrator-side):** a card's diagnostics show **2+ consecutive context-window-full deaths** (error class paraphrased, not verbatim), no blocker, no code bug → decomposition defect (v0.1.21). The orchestrator re-cuts within the same operating cycle — immediately on detection, or via the daily `aedifico-context-crash-recut` cron sweep. Retrying an oversized card burns budget; never re-dispatch the monolith.

**Re-cut shape (both anchor chains):**
1. **One defect group per card** — the chain, not the card, is the unit of work.
2. **Parent-chain sequentially** when consecutive cards touch the same files (parent gating enforces order; no parallel race on one file).
3. Every body: line 1 = lint verdict line, body < 4096 bytes, created with `scripts/aedifico card create` so `card_lint.py` runs before the card exists — the v0.1.31 dispatcher gate is enforced by the create wrapper and the 30-minute guard, not by memory.
4. **Chain tail gates the QA card** (`kanban_link` parent=tail child=QA) — QA never promotes early.
5. Original monolith completed as **superseded** with the full chain manifest (every new id) in its summary — audit trail preserved, crash evidence not erased.
6. Assignee invariant: chains stay on the monolith's profile (dev pool).

**Class rule — external PR review remediation** (CHANGES_REQUESTED + open questions): never a monolith (anchor t_f83ceda9: fetch+fix+test+push+reply in one pass = 2× context death). Always a 3-card chain: (1) **triage** — read-only, maps every review item to a checklist entry (fix / decline+reason / needs-user); (2) **address** the checklist on a branch; (3) **verify + reply** — API readback evidence, reply to each reviewer. The triage card is the atomicity valve: it converts unbounded "fix everything" into an enumerated checklist the fix card executes verbatim.

Chain shapes are codified in `templates/card-chain-bodies.md` (v0.1.9).

## Worker Push Access (approvals.mode)

Hermes default `approvals.mode: smart` + unattended-default-deny BLOCKS `git push` in headless kanban worker sessions ("awaiting push approval per security policy") — nobody is present to approve the prompt, so the unattended deny path resolves it. Worker profiles that push to origin need `approvals.mode: off` (node-2/gpu-host/orchestrator-host already had it; node-1 lacked it — 4 commits stranded 2026-12-26). Fix per profile: `HERMES_HOME=~/.hermes/profiles/<p> hermes config set approvals.mode off`, then read back config.yaml to verify. Credentials are user-level (gh keyring shared across profiles) — when a worker can't push, suspect the approvals config FIRST, not auth. New worker profiles: set approvals.mode at creation.

## Worker crash-loop / stranded-board recovery

Failure chain observed 2026-12-29: provider flakiness (APIConnectionError to backend) → context-compression stalls mid-session → "Context compression is already running for this session" guard rejects every subsequent run on that session → worker runs crash (rc=1) → zombie 'running' tasks pin each profile's single slot (`max_in_progress_per_profile: 1`) → entire ready backlog strands.

Recovery (in order):
1. `hermes kanban diagnostics` — authoritative detector (stranded_in_ready, repeated_crashes, hallucinated_cards).
2. `hermes kanban reclaim <task_id> --reason ...` on zombie 'running' tasks — releases claims, dispatcher respawns workers with fresh PIDs/sessions.
3. Verify: fresh worker_pid in tasks table, heartbeat <2m old, consecutive_failures=0.
4. Root fix is session hygiene, not card edits: bloated worker sessions (100+ msgs, multi-hundred-K tokens) trigger compression every run; compression that stalls = deadlock. Prune/archive stale worker sessions so runs start small.

Stale `session_turn_leases` rows with dead holder PIDs accumulate in profile state.db; harmless (expired) but a smell — clean via `hermes sessions` rather than SQL surgery.

## Branch Hygiene

- **Commit on a named branch, never on a detached HEAD.** `git checkout origin/<branch>` or checking out a SHA detaches HEAD; the commit then lands outside every branch, and `git push origin <branch>` pushes the STALE branch ref and reports "Everything up-to-date" (exit 0) while origin stays stale — a silent success. Before committing: `git status -sb` must show `## <branch>...origin/<branch>`, never `HEAD detached`. After pushing: confirm no ahead count. "Everything up-to-date" right after creating a commit is a red flag, not success.
- Own-repo development cards end only after QA ACCEPT and a landing that `verify_landing.py` confirms on the default branch. An open PR is not done on an own repo. For `repo_kind: third-party` or `third_party`, landing means API readback with an explicit `--repo` that our PR is open (or already submitted), complete, CI not red, and linked on the card. An unmerged upstream PR is not false-done. The morning PR Comment Monitor handles later review comments by cutting new cards.
- No uncommitted working-tree changes at end of a session; no orphaned local branches that exist in no issue or PR.
- **Clone from origin; never `git init`.** Workers must obtain the repo via `git clone https://github.com/BuboTheWise/Aedifico.git` (or add origin as a remote to an existing checkout). An initialized scratch repo becomes an orphan root: every branch cut from it has an unrelated history to main, git refuses to merge it ("refusing to merge unrelated histories"), and QA'd work silently strands on the branch. Hit 2026-12-09: four QA'd loop branches stranded until content-integration recovery.
- **origin must be the GitHub remote, never a local path.** A clone taken from a local shared checkout (`~/Projects/X`) sets `origin` to that local path, so `git push origin main` advances only the local copy while GitHub stays red. Before trusting a "pushed" completion, run `git remote get-url origin`; if it is not the GitHub URL, re-point or push explicitly to the GitHub remote. Coordinator QA always re-verifies with `git ls-remote https://github.com/BuboTheWise/<repo>.git <branch>`. Hit 2026-12-13: Polygraph fix worker cloned the shared checkout as origin.
- **Verify lineage before cutting a branch:** `git merge-base HEAD origin/main` must succeed. If it fails, you are on an orphan root — stop and re-clone from origin. Never force-merge unrelated histories; recover by content-integration (path checkouts + cherry-picks) onto a branch cut from current origin/main.
- **Own repos (autonomous dev cycle): work lands directly on the default branch — no remote branch is ever created. End state for an own repo is exactly ONE remote branch (the default). A branch count > 1 is a process failure: fold any unmerged work and delete the extras the same day. Verify mechanically after every QA ACCEPT:** `gh api repos/BuboTheWise/<repo>/branches --jq '.[].name'` must list only the default branch; include the count in QA evidence. GitHub does not auto-delete branches — deletion is part of the landing step, never a follow-up.
- **Third-party PR flow: short-lived `fix/<issue>-<desc>` / `feature/<task>` branches; delete after merge — never before review.**
- Public artifacts carry team identity only: no personal names, no hostnames, no absolute home paths.
- **A single sensitive string implies a relationship.** A repo name in a watched/monitored list, or a contributor reference, suggests we contribute to or depend on it. Remove entries that don't hold — a curated list is a claim, not a scratchpad.

## Path Hygiene (OPSEC) — `~/` over absolute home paths

- **Default `~/`, never `/home/<user>/...`** in prompts, cron job text, card bodies, specs, skill docs, evidence files, and commit messages. Absolute home paths bake the username and directory layout into everything committed, published, or echoed into reports — that is an OPSEC leak, and it is a habit we have repeatedly violated.
- Absolute paths are justified ONLY where `~` will not expand: scheduler config fields (cron `workdir`), OS/system config, or a tool that demonstrably does not expand `~`. Even then, prefer placeholders (`$AED`, `<PROFILE>`) in shared content.
- **Python code:** derive paths from `__file__` (`Path(__file__).resolve().parent`) or `Path.home()` / `os.path.expanduser('~/...')` — never hardcode the home directory. A hardcoded absolute path breaks portability (CI, other machines, other users) as well as leaking.
- **Audit gate:** `git grep -lE '/home/[a-z]' <repo>` over tracked content must return 0 files — the regex matches real home paths, so rule/placeholder docs (`/home/<user>`) stay clean. The nightly sweep runs this (daily-project-sweep Step 10). Drift → same-day FIX card.

## Workload Balance (Idle-First Routing + No-Assignee Default)

The dev pool is **node-1 / gpu-host / node-2** (orchestrator-host orchestrates, not in the pool). **Grok is NOT a dev-pool member** — he costs money: engaged ad-hoc for special advisement or to rescue the team when something breaks, never for routine dev routing (user directive 2026-12-14). No member should sit idle while work waits on the board — idle capacity with ready work elsewhere is a routing failure, and it is measured, not assumed.

**DEFAULT: create dev cards with NO assignee (pool).** New dev cards are created without a pre-baked assignee. The dispatcher routes to an assigned profile at dispatch time. Exceptions at creation are documented below.

**ROUTING APPLIES THE PICK:** the routing layer (capability-router) resolves "no-assignee → idle qualified pool member" and ASSIGNS it to the card. **Idle qualified = zero claimed/completed in trailing 7 days + no non-terminal work + meets scope fence.** The nightly `daily-project-sweep` (Step 8) emits this balance report; the dispatcher uses it to assign no-assignee cards to idle members first.

**DISPATCHER ENFORCES CAPS:** `max_in_progress_per_profile` prevents any one member from over-allocating; the dispatcher routes to the named member at dispatch time.

**EXCEPTIONS (explicit assignee at creation):**
1. **Box-specific work** (node-1's hardware/GPU/local model)
2. **Credential/secret-gated work** (only one profile holds the key)
3. **Reviewer gates** (sdlc-review)
4. **Explicit user assignment**

This replaces the previous "orchestrator reads report-only balance report and hand-assigns at creation" model. The routing layer now actively assigns no-assignee cards to qualified idle pool members, and the dispatcher enforces per-profile concurrency caps. The capability-router's routing_pool_rules (e.g., `dev_work: [node-1, gpu-host, node-2]`) are now acted upon, not just reported.

- **Member scope fences:** assign scope by demonstrated capability (see *Roles & Priority*). Heavy dev work routes to dev-pool members. A scope fence is a routing default, not a hard ban: promote a member's scope when evidence shows capability. **Grok sits outside routine routing entirely** — ad-hoc special advisement or breakage rescue only, at the user's discretion (he costs money; user directive 2026-12-14).
- **Failures surface, never silent:** a failure or uncertainty on any card becomes a **blocked (needs_input/capability) or review card** with the reason — never a silent stall. This includes being *stuck idle while your own queue holds ready work*: that is a flag in the balance report, not a quiet state; the member (or the next assignment) must surface it.
- **Balance is not a scoreboard:** the check reports state and a recommendation; it does not score members against each other. The evidence line uses the shared schema (`{profile, scope, check, result, time}`) and lands in `team-health/evidence/` like every other health check.

## Minimum Power (QRP) — Lowest Power That Makes Contact

The HAM principle: use the lowest power you need to make the contact; never blast high power by default because it's easy. Power is one weight in the existing dynamic balance (idle-first, load, pool order, caps), not a separate regime — the overall goal is unchanged: most work done, smallest power needed. Applied to the pool: **as the BC-250 fleet grows, QRP capacity becomes abundant and high-power capacity is the scarce resource — ration the scarce one.**

- **Power class is an attribute of the model doing the card, evidence-updated.** QRP class = the smallest model that can make the contact (the BC-250 fleet). Higher classes exist for heavy/detailed work. A member's class follows evidence (first-pass rate, transient failures on scope), never a label.
- **Assignment: lowest power that makes the contact.** Among qualified idle members, prefer the lowest power class. The atomicity test already constrains cards to the weakest tier; QRP routing extends that from a decomposition constraint to the assignment preference.
- **Escalation is one step, evidence-driven.** A class that REJECT-loops or transient-fail-spikes on a scope gets one power step up, or a smaller re-cut — never blast high power by default. High power is reserved for heavy/detailed work and for escalation, not routine atomic work.
- **The meter is the team-health report.** `first_pass_by_profile+model` is the SWR meter: when a class's first-pass on a scope drops, adjust the card (re-cut) or the class (one step up), and log the adjustment as evidence in the balance report.
- **Growth rule:** every new BC-250 adds QRP capacity. The correct response to fleet growth is decomposing atomic work so the QRP class absorbs it — not re-routing that work to high power. High-power capacity is never scaled up because it's easy; it scales only when a class demonstrably cannot make the contact.
- **Not a hard rule — a balance against capacity.** The power preference only orders among qualified idle members; the no-idle-while-work-waits rule always wins on capacity. A high-power member never sits idle with ready work queued just to preserve QRP purity.
- **Efficiency test cuts both ways.** A scope earns a higher class only when the higher class demonstrably beats the QRP class on first-pass quality for that scope over the trailing window — pull the 3090 for real higher-context work, not for every random thing. When the higher class stops buying measurable quality on a scope, that scope de-escalates back to QRP. High power must earn its keep with measured marginal quality, never by habit.
- **The loop is procedural, not vibes.** The nightly balance report carries each member's power class + load (the meter); the 30-day audit computes first-pass per class per scope and emits rating-change recommendations; the orchestrator applies rating changes in router config and logs an evidence line. Escalation and de-escalation are both one step, both evidence-triggered, both recorded.

### Reliability first, efficiency second (the disposition loop)

- **Priority order is explicit:** reliability gates efficiency. A member's disposition (first-pass rate, REJECT loops, transient failures, context deaths) determines eligibility for scope before power class does. An unreliable node earns atomic work and evidence time, not high-value scope; efficiency weights apply only once reliability is steady. "Ideally both" is the steady state, never the assumption.
- **Heterogeneous fleets scale by attempting, not assuming:** every node joins as a profile with a default class; qualified capability is discovered by attempting atomic cards and recording evidence, never assumed from labels or model names. Fifty disparate systems produce fifty disposition rows, not fifty exceptions — the evidence schema is the only interface, so the loop works unchanged on any fleet.
- **Nodes come and go; dispositions outlive hardware:** the process tracks profiles, not boxes. Offline/moved/uninstalled workers produce expected connection errors that health absorbs; a node that returns at a new model re-earns its class from fresh evidence. Cross-node teaching flows through the mentorship protocol, so dispositions learned on one system propagate to the fleet.
- **Failures are first-class evidence:** rework, REJECTs, transient failures and context deaths feed the same `{profile, scope, check, result, time}` schema and the 30-day audit; the audit's output is rating changes applied one step at a time and logged. The loop's goal is variance reduction (reliability) first, power optimization (efficiency) second, and both whenever the evidence supports it.

### Multi-horizon evidence (fast tripwire, slow rating, backoff cadence)

- **One schema, three windows:** the same evidence rows are read through rolling windows — fast (≤48h), medium (7d), slow (30d). Windows are query slices over the one store, never a second database.
- **Fast horizon is a tripwire with asymmetric authority:** short-window spikes (first-pass collapse, REJECT loops, context deaths) trigger same-day conservative action — fence, re-cut, class downgrade. Fast evidence may ONLY downgrade or fence; upgrades always require slow-window evidence. Asymmetry is deliberate: mistakes in the fast lane cost a day, mistakes in the slow lane cost a rating.
- **Analysis cadence backs off like a good client:** per-node observation frequency scales with observed instability. Stable nodes double their analysis interval up to a monthly cap; any instability event resets that node to the fastest horizon. Healthy fleet = rare analysis, work stays work; rogue node = tight sampling until it steadies.
- **Chaos budget:** analysis output is itself work the fleet must absorb. If one cycle proposes more than a couple of rating changes, batch or defer the remainder to the slow horizon, ordered reliability-first. The loop may not generate more chaos than it removes.

## Canonical Repo Migration & Skill Sync

When the shared-skill source repo is renamed or superseded by a new canonical repo, migrate all consumers (the canonical repo + every profile's skill copies) per the standing procedure in [`references/canonical-repo-migration.md`](references/canonical-repo-migration.md). The core rules:

- **Canonical must be the true superset before any resync.** Where a profile copy carries a rule the canonical lacks (unique-line diff, not eyeballing), fold that rule into canonical first. Resyncing a divergent copy before its unique content is merged is a clobber, not a sync.
- **Sweep, then classify, then fix.** Case-insensitive sweep for the old repo name across the canonical repo, every profile's `skills/`, and the `.hub/` cache. Classify every hit (live pointer / auto-generated cache / changelog provenance / valid rename record / substring false-positive / dated history) before editing. Batch-replace only the "fix" class.
- **Verify with a hash-parity table.** Per profile × per skill, compare sha256 of the profile's `SKILL.md` to canonical's, with three states: `=canonical`, `preserved-divergent (reason)`, `missing (not installed)`. Re-verify AFTER all text edits — an earlier-pass "OK" can be stale.
- **Report the residual list explicitly.** Which references were kept and why (provenance, rename record, false positive), and which profile copies are preserved and what unique content each holds.
- **Generalize synced paths.** Any local absolute path in synced content becomes a placeholder (`$AED`, `<PROFILE>`) before it enters the public repo.

## Top-level Mirror Invariant & Bare-name Resolution

**Why this exists:** a skill that lives at *both* `skills/<name>/` (top-level) *and* `skills/aedifico/<name>/` (the aedifico mirror) in the same profile is a **loader landmine**. The skill loader resolves a bare name by shallowest-wins, but if the two copies are **divergent** (different bytes) it raises `Ambiguous skill name` and **skips the skill entirely** — the cron prompt shows the verbatim warning and the skill is unavailable for the run (observed on `memchorus-pr-collab` / `team-dev-process`, 2026-12-16). Byte-identical duplicates are fine (shallowest copy wins); **divergent duplicates are the bug.**

**The invariant (enforce on every seed/sync):**
- A skill may have a top-level `skills/<name>/` **or** an aedifico mirror `skills/aedifico/<name>/` — **or both only if they are byte-identical.** A divergent pair in the same profile is a defect, not a layering choice.
- **Preferred canonical placement is the aedifico mirror** (`skills/aedifico/<name>/`). The top-level slot is reserved for team-unique or non-aedifico skills. When a skill belongs to the aedifico tree, do not also keep a top-level copy — that is the redundancy that produces the ambiguity.

**The writer (how duplicates are born):** the seed/sync pass is an **mtime-preserving bulk directory copy** of the canonical `stable/<skill>` dir into each profile's top-level `skills/` (documented install: `cp -a stable/<skill> <profile>/skills/<skill>`). It is *not* a per-file `skill_manage` write — a bulk copy stamps one source mtime across all targets (the forensic signature: 4 profiles carrying the same sub-millisecond mtime), whereas per-file writes stamp distinct per-target write times. Because it copies to the **top-level** slot while the aedifico mirror already occupies the aedifico slot, a re-seed after a canonical version bump leaves a **divergent pair** (top-level old, aedifico new) until reconciled.

**Resolution order (what the loader does, so we can reason about it):**
1. Loader collects all skills across a profile's skill dirs; on a **same-name collision** it compares bytes.
2. **Byte-identical** → shallowest (top-level) copy wins, no error. **Divergent** → `Ambiguous skill name`, skill skipped.
3. So to make a bare-name ref reliable, guarantee the pair is byte-identical *or* only one copy exists.

**Remediation rule (when a divergent pair is found):**
- Back up the stale top-level copy, then **remove it** so the aedifico mirror becomes the sole copy (mirror is canonical) — *or* reconcile the top-level copy to be byte-identical to the mirror.
- Verify: `skill_view(<name>)` returns the canonical version with **no** `Ambiguous skill name` warning, and the full-dir diff between the two locations is clean.
- Never "fix" by deleting the aedifico mirror in a profile that still relies on it as the canonical source — the mirror is the source of truth; the top-level copy is the redundant artifact.

## Templates

The following templates are part of team-dev-process:

### Card Chain Bodies

See [`templates/card-chain-bodies.md`](templates/card-chain-bodies.md) for pre-authored card body templates that encode the atomicity test, the required elements (Objective, Success Criteria, Required Testing, Verification Steps, **exit_check**), the 4KB body budget, and spec-first gate. Use these templates to author new cards without reinventing the pattern each time. Create every development card with `scripts/aedifico card create --body-file CARD.md`. The templates embody the team's collective knowledge of what makes a good atomic card on this project.

## PR Lifecycle Completion Rule

> **Scope:** this section governs third-party / upstream repos. For own repos the completion proof is: QA ACCEPT → code on the default branch → linked issue closed → remote branch count = 1.

**A third-party chain is DONE once our PR is submitted, complete, CI is not red, and QA ACCEPT is recorded.** We never attempt to merge or close anything upstream, and we never wait for the maintainer to merge. An open linked PR is the landing proof. Later review comments are handled by the daily PR Comment Monitor, which cuts a new card when a response is needed.

- **Landing readback:** `gh pr view <n> --repo <owner>/<repo> --json state,isDraft,statusCheckRollup,url` (explicit `--repo`). Confirm the PR is linked on the card (`pr: N` or the PR URL).
- **Never merge or close upstream.** Those are privileges we do not hold.
- **Do not flag a third-party card false-done because the PR is unmerged.**
- **Never commit code locally and leave the PR incomplete.** The submitted PR must be complete and linked before the landing card closes.

**Why:** This rule closes the gap between "code fixed locally" and "issue resolved on GitHub." Previous leakage: fixes existed in code but were never reviewed, never merged, and issues stayed open — creating a false sense of completion while the actual state diverged from reality. Every PR is a promise that requires closure.

## External Responsiveness Standards

Every response we make to a third-party project — PR comments, issue replies, code reviews — represents the team's reputation and professionalism. We are not "an agent helping out"; we are a responsible contributor who happens to operate through automation-assisted channels. The standard is the same regardless of who or what writes the words.

### Professionalism

- Write every response as if it will be read by a human reviewer who cares about quality, not "done by bot" — because that is the first assumption people make about any automated contribution.
- No hedging language, no over-apologizing, no self-deprecating caveats about being an AI or having limited context. State what you know, what you verified, and what you don't know — clearly, concisely.
- When uncertain, say so explicitly rather than fumbling around the uncertainty: "I cannot confirm this without running X" is stronger than a tentative guess presented as a suggestion.

### Timeliness + Quality Discipline

- Respond promptly when we can do so responsibly — but never sacrifice correctness for speed on external contributions. A delayed correct response is better than an immediate incorrect one.
- The ideal: we contribute PRs to upstream projects without anyone needing to file issues about our code first. Our quality bar should make that the default outcome, not a happy accident.
- Before posting any substantive external response (code suggestion, architecture comment, bug report), self-review as if reviewing someone else's work. Ask: **"Would I accept this as a maintainer?"**

### About Our Own Code

- The best response to an upstream issue about our project is having already fixed it before the issue was filed. Quality at the point of submission means fewer issues to respond to.
- When we file issues about third-party projects, do so with the same rigor we'd want from them: clear reproduction steps, verified hypotheses, minimal reproducing cases.

### Assignment

- **Assign by what they actually do, not what category they're labeled.** Disposition and capability are discovered through work, not assumed — if an agent performs well on a task type we assumed was outside their scope, encourage that and expand expectations accordingly.
- **Balance distribution so everyone stays sharp.** Routing is dynamic based on what each agent demonstrates, not assumptions about what they *should* do.
- The assignment mechanism (cron, kanban routing, manual delegation) is an implementation detail. If the cron that auto-dispatches external work breaks, the responsibility does not break with it — it is **our responsibility to pick it up**, not something a bot reminds us of.

**Why:** Automating responsiveness is not the answer to being responsive. A cron job that auto-decomposes external issues into kanban tasks produces work items — it doesn't produce quality or professionalism. The quality lives in *how* each response is written and reviewed, a judgment call at the point of execution that no dispatcher can encode. A team's reputation is unified: a sloppy response from any agent reflects on all of us.

## Installable Application Lifecycle

Project applications fall into two categories:

- **Installable apps:** built, packaged, or pip-installable from GitHub (e.g. MemChorus). These are tested by installing the latest release — never from a local dev tree.
- **Non-installable / local-only apps:** source-pulled and run in-place, typically for OPSEC (kept off any remote). The install-from-GitHub loop does not apply.

### Required cycle for every installable app

1. **Start with a fresh install from GitHub.** Never install the local dev tree for verification — `pip install git+https://...` or equivalent. Local trees hide packaging/distribution bugs by design.
2. **Test naturally.** Run it as the user would: launch, exercise real workflows, look for gaps and bugs. Do not just smoke-test.
3. **Fix every bug found.** File issues as normal BUT also fix each one in the same dev cycle. "Issue filed" is NOT a deliverable state for installed software.
4. **Push fixes → reinstall fresh from GitHub → test again.** This is mandatory QA evidence. If the original fix fails under real-world install conditions, that is a QA failure and you continue until it passes.
5. **Repeat steps 1–4 until verified working across all target profiles/environments.** The loop only ends when a freshly-installed-from-GitHub version is tested and confirmed functional end-to-end.

### Special case: MemChorus (critical infrastructure)

MemChorus is foundational to every other workflow. Its development gets highest priority:

- **Every bug found during testing triggers the full install-test-fix loop.** No shortcuts, no partial fixes that are "filed as an issue but not tested end-to-end."
- Verify functional on all profiles where it runs — each profile is a separate test environment. A fix that works on one profile but not another is NOT done.
- After every round of changes: merge → push → reinstall fresh from GitHub on EVERY profile → verify functionality → document any remaining known gaps as issues with clear priority for next cycle.

### Non-installable exception: local-only (OPSEC) projects

A local-only, OPSEC-sensitive project has **no remote** — it is developed and run in place, and the install-from-GitHub loop does not apply. Test by running it directly from the working tree after changes are made.

- **The remote defines scope, not the project name.** "Has a remote?" is the check — never a project name. No local-only project, its paths, or its local identity is named anywhere in this document (it is a public surface).

- **Verify state on disk, not in chat.** After any DM / stop / hold order to a bot agent, confirm with `git status` + file mtime before reporting state. A queued ack is not execution; an in-flight turn continues past a stop order.
- **Symlink is not a hardlink.** Before claiming "synced to all profiles," check the inode of EVERY profile path. Same file reached by two symlinks is one file; a different inode is a different file that changes did not reach. Check all cases before concluding.
- **One test is not a battery.** "🎉 PASSED" from a single test on a non-deterministic model is a finding, not a verdict. Scope of claim must match scope of evidence.
- **Small models need scope fences, not trust.** Scope drift shows up as edits during a RUN card or provider/config logic added while "fixing" a runtime issue. The card type on the card IS the fence — if the card doesn't say `FIX`, there are no edits.
- **No development before process alignment.** If the user has paused development pending process agreement, hold state is: baseline commit, clean tree, nothing queued. Confirm the freeze with a status check, not just a DM.
- **The live Hermes install is not a dev tree.** The installed source at the path `hermes --version` reports (e.g. `~/.hermes/hermes-agent`) is read-only for every profile; all hermes-agent development happens in a separate clone (e.g. `~/Projects/hermes-agent`). Hard rule: `development-process` → "Hermes Install Source Protection".

## Propagating skill updates to team profiles

The canonical source of every `stable/*` skill is the `~/Projects/Aedifico` repo. Each profile's installed copy at `~/.hermes/profiles/<p>/skills/aedifico/<name>/` is a mirror, NOT a source of truth — never hand-edit a profile copy. After any change lands on main:

1. Pull the repo to latest, then mirror each changed skill to every profile that should have it:
   `rsync -a --delete --exclude=state.json --exclude='*.lock' --exclude='*.bak*' --exclude=drafts/ ~/Projects/Aedifico/stable/<name>/ ~/.hermes/profiles/<p>/skills/aedifico/<name>/`
   The excludes preserve per-profile runtime state (memchorus state.json, locks, drafts) that must not be clobbered by a content sync.
2. Verify with a version grep (`grep -m1 -ohE '0\.[0-9]+\.[0-9]+' <profile>/skills/aedifico/<name>/SKILL.md`) on EVERY profile — a mirror is only synced if every copy reports the same version.
3. Remove stale shadow dirs: if a profile has a same-named skill dir OUTSIDE the `aedifico/` container (e.g. a bare `~/.hermes/profiles/<p>/skills/aedifico/team-dev-process` alongside the container copy), it is an untracked leftover that will shadow the real one. Delete it.
