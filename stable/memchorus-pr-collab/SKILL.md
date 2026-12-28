---
name: memchorus-pr-collab
description: 'General-purpose work intake and PR responsiveness workflow — detect bugs, file issues, track via kanban, handle PRs professionally.'
version: 1.2.0
author: BuboTheWise
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [work-intake, pr-management, issue-tracking, responsiveness, workflow-orchestration]
---

# Work Intake & PR Responsiveness — Workflow Orchestrator

Scan deployed systems for bugs/gaps, file issues + kanban tasks to track them, and handle open PRs with professional responsibility. **General-purpose skill** — not tied to any specific project.

## Problem Statement

Bugs and gaps in deployed systems accumulate without tracking. Review comments on our open PRs go unanswered for days, risking churn or stale conversations. The daily cron that was supposed to handle this (`orchestrator-host-memchorus-pr-collab`) was missing critical safeguards: blind merges of unreviewed code, duplicate task creation, no issue dedup, and broken external PR search filters. This skill fixes all of those patterns.

## Scope

| In scope | Out of scope |
|----------|-------------|
| Detect bugs/gaps in deployed systems (code-level) | Data quality / audit-only findings that need migration tools |
| File GitHub issues + create kanban tasks to track code bugs | Auto-merging or force-pushing anyone else's PRs |
| Monitor open PRs we care about; respond professionally | Real-time / push notifications |
| Verify before taking any action (QA, review, test) | Auto-posting comments without LLM drafting and verification |
| Collision detection — only one instance runs at a time | Running this as a background daemon |

## Architecture

### File layout

```
memchorus-pr-collab/
├── SKILL.md               # This file — spec + usage docs
├── config/
│   ├── monitored_repos.json  # PRs to monitor (user-editable)
│   └── internal_repos.json   # Internal repos for work intake scanning
└── scripts/
    └── run_workflow.py     # Core workflow orchestrator (Python 3.9+, --phase <name>)
```

### Config: `config/monitored_repos.json`

List of external/internal repos whose open PRs we monitor and need to respond to.

```json
{
  "internal": [
    "BuboTheWise/MemChorus",
    "BuboTheWise/MemPalace",
    "BuboTheWise/Aedifico"
  ],
  "external": [
    "MemPalace/mempalace"
  ]
}
```

### Config: `config/internal_repos.json`

Repos to scan for bugs/gaps during work intake. Each repo must be cloneable locally or accessible via `gh`.

```json
{
  "repos": [
    {
      "name": "MemChorus",
      "url": "github.com/BuboTheWise/MemChorus",
      "local_path": "~/Projects/MemChorus/",
      "deploy_check": "pip show memchorus"
    }
  ]
}
```

### Core Workflow: `scripts/run_workflow.py`

The workflow orchestrates three phases in sequence. Each phase has a gate that must pass before the next proceeds. If any gate fails, report and stop — do not proceed blindly. Each phase can also be invoked standalone via `run_workflow.py --phase <name>` — that is how the three nightly cron sessions run it (see **Cron Jobs** below).

**Phase 1 — Work Intake (detect bugs → file issues + kanban tasks)**
```
1. Check kanban: Are there active dev tasks for this repo?
   - If running/ready: STOP. Report status. Do not proceed.
2. Scan deployed system for bugs/gaps:
   - Version comparison (deployed vs HEAD)
   - Config validation
   - Data quality checks (if applicable)
   - Runtime behavior tests
3. For EACH distinct finding:
   a) Check existing open issues: `gh issue list --repo <repo> --state open`
      → SKIP if already filed (dedup).
   b) Classify: Is this a CODE BUG or AUDIT FINDING?
      - CODE BUG (crash, leak, corruption, broken behavior):
        FILE GITHUB ISSUE + CREATE kanban task
        `gh issue create -R <repo> --title "..." --body "..."`
        `kanban_create(title="[bug] <short-title>", assignee="<dev-profile>", body="<issue-URL + evidence>")`
      - AUDIT FINDING (data quality report, stale entries — no code fix yet):
        FILE GITHUB ISSUE ONLY (no kanban task). Wait for migration tool.
```

**Phase 2 — PR Professional Responsibility**
```
1. For each repo in monitored_repos.json:
   a) List open PRs: `gh pr list --repo <repo> --state open`
   b) For EACH open PR that we own/have opened:
      - Check for new review comments (>24h without response?)
      - If nits/praise/questions → draft professional reply; auto-post once verified (autonomy default)
      - If bugs/flaws found → decompose into atomic kanban tasks, route to dev
      - DO NOT merge unreviewed PRs — verification gate required:
        * Run relevant tests locally or via CI status check
        * Review actual code changes diff
        * Then merge per QA-accept authority (own repos); external repos: request merge from upstream maintainer
```

**Phase 3 — Impact Triage (only if Phases 1-2 are clear)**
```
1. Scan open issues in monitored repos for those affecting our core architecture
2. Pick highest-impact issue → decompose into atomic tasks → standard dev cycle
3. ALWAYS apply Contributing-Guidelines Gate before opening any external PR:
   - Fetch CONTRIBUTING.md first (gh api)
   - Match their conventions exactly
   - Pass ALL local CI checks BEFORE opening
   - Document in PR body how each requirement was satisfied
```

### Collision Detection (Phase-Scoped Locks)

One lock file **per phase**, so independent phase sessions (one per cron job) never block each other, while a second run of the *same* phase still stops:

```python
PHASES = ["memchorus_qa", "pr_monitor", "mempalace_triage"]
# Lock files (one per phase), stored in the script's own directory:
#   workflow_memchorus_qa.lock
#   workflow_pr_monitor.lock
#   workflow_mempalace_triage.lock
# Lock validity: 12 hours (covers deep investigation loops + dev cycles)
```

If the lock for **this phase** exists and is <12h old, **STOP immediately** — another run of this phase is in progress. This is non-negotiable. Locks held for *other* phases do not block this one.

### Output Format

Structured markdown to stdout:

```markdown
=== WORK INTAKE REPORT ===
Deployed: VERSION / HEAD: SHORT_HASH (+N commits)
Bugs found: X | Audit findings: Y
GH filed: #ID,#ID (dedup checked: yes/no)
Kanban tasks created: t_<id>,t_<id>

=== PR STATUS ===
Monitored: N repos, M open PRs
Actionable comments: X
Replies posted: X | Pending: X
Merges executed: Y | merge requests filed upstream: Z

=== TASK BROADCASTS ===
Tasks created for @<assignee>: [titles]
Next run: Check dev progress → resume workflow if blocked tasks completed
```

## Cron Jobs — 3 Phase-Scoped Sessions (21:00 / 22:00 / 23:00 PST)

**Why three jobs, not one:** a single nightly session running all three phases overflowed the 65,536-token context limit (65,274 used → "no room to answer"; recurred 12-12 and 12-16). Each session now runs exactly ONE phase, keeping context small enough that compression is not required. Do NOT collapse these back into one job.

**Schedule:** all `America/Los_Angeles` timezone.

| Job | Schedule (PST) | Phase flag | What it does |
|-----|----------------|------------|--------------|
| `memchorus-pr-intake` | `0 21 * * *` | `--phase memchorus_qa` | Phase 1 — Work Intake: scan for bugs/gaps, file issues + kanban tasks (dedup first) |
| `memchorus-pr-response` | `0 22 * * *` | `--phase pr_monitor` | Phase 2 — PR Professional Responsibility: monitor open PRs, draft replies, suggest merges |
| `memchorus-pr-triage` | `0 23 * * *` | `--phase mempalace_triage` | Phase 3 — Impact Triage: highest-impact issue → atomic tasks (only if Phases 1–2 are clear) |

**Skills loaded per job:** `memchorus-pr-collab` only — keep the list minimal; every extra skill body bloats a pinned-context job. gh-CLI ops come from the workflow body itself (see the `gh` commands in the phase agendas above).

**Per-job behavior:**
1. Lock check for THIS phase only → if `workflow_<phase>.lock` is <12h old, report and exit (no duplicate runs of this phase)
2. Run `python3 stable/memchorus-pr-collab/scripts/run_workflow.py --phase <phase>` — the script prints that phase's agenda; the agent executes it
3. Deliver structured output to origin chat
4. **Auto-post verified replies; auto-merge only where the team has merge authority** — QA verification is the gate, not a human
5. Handle failures gracefully: report status per repo

**Fallback:** the old single-pass job `memchorus-pr-collab-daily` is PAUSED (not deleted). Re-enable only if a phase-scoped job is missing or broken and a full pass is genuinely needed — and expect the context-overflow failure mode to return.

### Cron Configuration Template (Hermes scheduled job)

```yaml
# One job per phase — never one job that runs all three.
name: memchorus-pr-intake        # or -response / -triage
schedule: "0 21 * * *"           # intake 21:00, response 22:00, triage 23:00
timezone: America/Los_Angeles
skills: [memchorus-pr-collab]
prompt: |
  Run ONE phase of the memchorus-pr-collab workflow (see SKILL.md).
  Execute: python3 stable/memchorus-pr-collab/scripts/run_workflow.py --phase memchorus_qa
  (use --phase pr_monitor for the response job, --phase mempalace_triage for the triage job)

  If this phase's lock is held (<12h), report and stop — do not run the phase.
  Report findings as structured output (see SKILL.md output format).
  If gh auth fails or API rate-limits, report status per repo.
  Auto-merge own repos only after QA ACCEPT; external repos: file merge request with the upstream maintainer.
```

## OPSEC Notes

- All operations via `gh` CLI with existing credentials (no token exposure)
- No personal identifiers in output — "BuboTheWise" is the team identity
- Drafts are posted autonomously once verified; human review only on degraded-team fallback
- Never blind-merge: the QA verification gate always applies; merge only where the team has authority
- If `gh auth` status check fails, halt immediately (no silent failure)
- Collision lock is hard and phase-scoped: another job may be mid-investigation *in the same phase*; other phases proceed independently

### Runtime-Probe Interpreter Pitfall (shell python3 ≠ deployed runtime)

The shell `python3` can resolve `mempalace` from a kanban worker's workspace clone (e.g. `~/.hermes/kanban/workspaces/t_*/work/mempalace`) instead of the deployed runtime — version probes then report the clone's version (observed: shell said 3.13.0 while the deployed mempalace-mcp venv had 3.12.0). Any claim about the DEPLOYED runtime (version, import availability, bug reproduction like #3154's ImportError) must be probed with the actual runtime interpreter: `~/.hermes/tools/mempalace-mcp-venv/bin/python`. Empirical check pattern: verify the exact symbol/import the upstream bug cites (`hasattr(module, 'symbol')`, exec the verbatim import line from the cited file) before classifying an upstream issue as affecting us — Docker-image bugs (e.g. ghcr mismatched builds) often do NOT reproduce in our source-consistent install.

### Shallow clones break local PR diffing

Local clones of team repos (e.g. Aedifico) may be shallow: `git merge-base` / three-dot diff against a fetched PR branch fails with "no merge base" even when GitHub shows a clean ahead/behind. Use `gh api repos/{owner}/{repo}/compare/{base}...{head} --jq '{ahead_by,behind_by}'` for the real relationship; fetch the PR head into a local branch for content review.

## Success Criteria

| Criterion | Target |
|-----------|--------|
| Configurable repo lists | Yes, via config JSON files — no code changes needed |
| Issue dedup check | Every finding checked against existing open issues before filing |
| Bug vs audit classification | Clear decision criteria provided (crash/leak/corruption = bug) |
| Zero blind merges | Every merge verified (tests + diff) before execution; no human gate while the team is healthy |
| Collision detection | Phase-scoped lock files, 12h TTL each — one instance per phase max |
| Cron resilience | Survives `gh auth` refreshes + API rate limits per repo |

## Testing Checklist

- [ ] Verify config JSON files are valid and contain desired repos
- [ ] `python3 scripts/run_workflow.py --phase memchorus_qa` — prints the Phase 1 agenda and respects the `workflow_memchorus_qa.lock` gate
- [ ] Cron YAML valid: `hermes cron list` shows job at scheduled time
- [ ] Rate-limit behavior verified: script reports and skips, does not crash

## Design Decisions

1. **Work intake must distinguish bugs from audit findings.** Code-level bugs get issues + kanban tasks; data quality reports get issues only. This prevents task spam for things that aren't fixable yet.
2. **Issue dedup is mandatory.** Every finding checks existing open issues before filing. Without this, the same bug gets filed daily across cron runs.
3. **No blind merges under any circumstances.** Verification gate (tests + diff review) required before suggesting a merge. The previous cron violated this and would squash-merge unreviewed PRs into main repos.
4. **Collision lock covers investigation depth, not just execution time — and is scoped per phase (v1.1.0).** A 12h window per phase allows deep investigation spanning dev cycles, and the three nightly sessions (21:00/22:00/23:00 PST) stay independent of each other.
5. **This skill is project-agnostic.** The config files define what to monitor and scan — the script logic stays the same regardless of which repos are listed.
6. **Autonomy default (v1.2.0, user directive 2026-12-28):** the team is autonomous — no human-approval gates on routine PR ops (posting verified replies, merging own repos) while assigned dev agents are healthy. Team-health degradation falls back to draft-only + human review. Verification gates (tests + diff review) always apply — they are what make autonomy safe.
7. **Three phase-scoped cron sessions, not one big session (v1.1.0).** One nightly session running all three phases overflowed the 65,536-token context limit (65,274 used). The split into `memchorus-pr-intake` (21:00), `memchorus-pr-response` (22:00), `memchorus-pr-triage` (23:00) PST is the fix — each session runs one phase. Spec: card t_4ae28170.


## Pitfalls

### Automation-Fix-First Rule

When a cron job or automated workflow fails — and issues accumulate because of it — the FIRST action is to diagnose and repair the broken automation, NOT to manually patch around it.

Manual decomposition (manually creating kanban tasks for what cron should have caught) perpetuates the broken system. The root cause remains unfixed, and the same failure repeats on the next run.

**Protocol when automation fails:**
1. Identify which cron/workflow was supposed to handle this
2. Read the full error log — don't guess from symptoms alone
3. Fix the root cause in code or configuration
4. Run it manually to verify the fix works end-to-end
5. Only then decompose any accumulated backlog (if needed)

**Apply to:** memchorus-pr-collab, team-dev-process, pr-comment-monitor, daily-project-sweep, and all other automation skills.

### Kanban Completion Pitfall (stale run context)

When completing a `RUN`/`FIX` card whose run context was started before a deploy, always re-verify the current disk state first. A stale kanban worker can resume a context that predates a deploy, produce a false "still on the old version" claim, and then fail `kanban_complete` because it never actually performed the work. The failure is a stale-context problem, not a wrong-work problem.

**Guard:** `kanban_complete` is a gate, not a side effect. The worker must have actually performed the work and read back the current state (version on disk, tests green) before calling it. If the run context predates a deploy, run the verify-first sequence:

1. `pip show <pkg>` — confirm installed version
2. `pip install --force-reinstall <source>@<commit>` if needed
3. Run the package's doctor / self-check — confirm the runtime works
4. Re-read the source being fixed — confirm the edit is present
5. Only then `kanban_complete`

### Live-Verification Pitfall (stale runtime)

A `kanban_complete` that cites a test result the worker never ran against the current runtime is a false claim. This happens when a worker resumes a context that predates a deploy, runs the battery against the stale runtime (the installed copy, not the working tree), and completes the card as "PASSED" — but the runtime still has the old code. The source may be correct while the runtime is stale.

**Guard:** after any deploy that changes the active environment, the next worker run must force-reinstall before claiming test results. The working tree and the installed copy are different surfaces — a test run is only valid against the runtime that is actually installed. A card whose runtime is stale is a FINDING ("runtime is on a stale commit; force-reinstall required"), not a PASSED.

### Test-Pollution Pitfall (passes alone, fails in suite)

When full-suite runs show failures but every failing file passes 100% individually, the defect is test isolation — earlier tests mutate shared state (os.environ, cwd, live `~/.hermes` profile/palace state, sqlite/chroma files). It is a test-code bug, not a product regression, and must not be conflated with real failures in run-over-run failure counts.

**Guard:** re-run each failing file individually with the same interpreter before attributing. If it passes alone, file a `[bug]` test-isolation card listing the affected files, and cross-reference any existing hygiene issue about leftover test directories (e.g. MemChorus #371/#374 pattern).

### Gateway `-I` Isolation Pitfall (user-site invisible)

The Hermes gateway runs Python with `-I` (isolated mode): `~/.local` user-site is NOT on its path. Packages installed with `--break-system-packages` into user-site fix shell/venv runs but leave gateway in-process checks (doctor `inprocess_interpreter`) red. Install the package into the gateway interpreter's own site-packages, then verify with the gateway's exact invocation (`python -I -c "import <pkg>..."`). **Install WITH dependencies and verify the full import chain, not just the top-level distribution:** a re-provision wipes the whole pip layer, and a repair that restores only the top-level package can leave the runtime broken at the first missing dep. Verify with the chain the runtime actually uses, e.g. `python -I -c "import memchorus; from memchorus.orchestrator import MemoryOrchestrator"` (verified 2026-12-10 after a tools-python re-provision wiped memchorus + pyyaml + pydantic from the gateway interpreter).

**Pip user-site resolution trap (2026-12-20):** when repairing the gateway interpreter's pip layer, plain `tools-python -m pip install <pkg>` resolves dependencies against ~/.local user-site copies and SKIPS them ("already installed"), so the gateway's `-I` runtime still sees them as missing (e.g. chromadb/httpx landed in user-site while memchorus went to site-packages). Run the repair pip itself with `-I` (`tools-python -I -m pip install ...`) so user-site is excluded from resolution, then verify EVERY link of the chain under `python -I -c`. Also: `opentelemetry-api` is a distribution name, not a module path — verify with `opentelemetry.trace/context/baggage`, not `opentelemetry.api`.

### Pre-Existing-Failure Pitfall (attribution without proof)

After a full-suite run post-fix, a remaining failure may be **pre-existing on the base branch**, not caused by your changes. Claiming it is (or is not) yours without evidence mis-scopes the card and can stall a review reply.

**Guard:** isolate it with two runs before attributing:
1. `git stash` → run the failing test on your branch tip (changes stashed) → if it still fails, it is not from your uncommitted work.
2. `git worktree add /tmp/base upstream/develop` (or the PR base) → run the same test there with the same venv → if it fails on the base tip too, it is **pre-existing** and out of scope for this PR; say so in the review reply with the base commit hash as evidence.

Only then exclude it from the fix scope (e.g. `--ignore` for the green run), and keep the target-suite evidence separate so the green run is not silently smaller than it looks.

### Gateway Restart Is a User Action Item (safety hook blocks from inside)

The safety hook blocks ANY terminal command containing a gateway restart intent from within the gateway's process tree — including `hermes gateway restart` in any form (even `--help`) and `systemd-run`-scheduled `systemctl --user restart hermes-gateway.service`. There is no sanctioned in-agent restart path and no hermes auto-restart timer exists (`systemctl --user list-timers` shows none). Do not fight the hook or obfuscate patterns: report the restart as a user action item with the exact command (`hermes gateway restart` from a shell outside the gateway) and grade severity from evidence, not assumption.

### Simulated Strict-Env Import Probes Are Not Production Evidence

`env -i <tools-python> -I -c "import memchorus"` reporting MISSING does NOT mean gateway hooks are broken — the live hook runtime is not that simulated environment. Verify hook health from `~/.hermes/logs/agent.log`: successful `memchorus.mempalace_memory_source: connect` + `hooks: batch-saved content` lines prove the live write path. Conversely, an aging `embeddings_queue` backlog in palace chroma.sqlite3 (check min/max `created_at` in both profile and default palaces) IS a real finding: live recall of recently written content misses until the queue drains — track it run-over-run; if it persists post-restart, dedup-check existing issues, then file.
