---
name: daily-project-sweep
description: "Nightly drift sweep: clone freshness, branch hygiene, open-PR audit, MemChorus/skill version drift, cron registry audit, queue health, idle-member balance, OPSEC leak gates."
version: 0.3.4
author: BuboTheWise, Hermes Agent
metadata:
  hermes:
    tags: [sweep, verification, version-check, memchorus, polygraph, aedifico, pithos, branch-hygiene, cron-registry, idle-balance, opsec]
    related_skills:
      - team-dev-process
      - team-cron-registry
      - team-health
---

# Daily Project Sweep

Generic skill for verifying that critical project installations match their latest GitHub versions and pass minimal viability tests. Designed to run as a cron job or manual trigger from any profile.

## Purpose

Every Hermes profile needs to ensure it is running the latest version of foundational projects. Without automated verification, profiles silently drift behind the main branch, causing bugs that are hard to trace. This skill provides a reusable pattern for checking all four own repos:

| Project | GitHub Repo | Install Method |
|---------|-------------|---------------|
| MemChorus | `BuboTheWise/MemChorus` | `pip install git+https://github.com/BuboTheWise/MemChorus` |
| Polygraph | `BuboTheWise/Polygraph` | `pip install git+https://github.com/BuboTheWise/Polygraph` |
| Aedifico | `BuboTheWise/Aedifico` | Import from source or pip if packaged |
| Pithos | `BuboTheWise/Pithos` | Source clone at `~/Projects/Pithos`; no pip install |

## Sweep Procedure

When executing, perform ALL checks in order. Do not skip any step. If one project fails, continue checking the others so the user gets a complete report.

### Step 1: Check and Update MemChorus

```bash
# Install/update latest from GitHub
pip install git+https://github.com/BuboTheWise/MemChorus

# Ensure memchorus is healthy in the ADOPTED pm env — the one the gateway's
# in-process plugin loader resolves entry points from (NOT the tools-venv).
# This is the reliable healer that survives `hermes update` / re-provisioning:
# it detects the adopted env (via a bootstrap probe) and reinstalls memchorus
# there if a wipe removed it. Exit 0 = healthy, 1 = unhealthy (after heal attempt).
python3 ~/Projects/Aedifico/stable/daily-project-sweep/scripts/memchorus_deps_health.py --auto-heal

# Verify import (targets the same env the session host uses)
python -c "import memchorus; print('MemChorus import OK')"
```

**Verification:** If a `docs/NATURAL_TESTING_PROMPT.md` exists in the repo, send that prompt to the agent and check for:
- MemPalace drawer count increased after the run
- New diary entry recorded (check via `mempalace_diary_read`)
- Search finds content from the test

If no natural-language harness exists, verify at minimum: import succeeds + MCP hook chain is loadable.

### Step 2: Check and Update Polygraph

```bash
# Install latest from GitHub
pip install git+https://github.com/BuboTheWise/Polygraph

# Run minimal viability test
python -c "import polygraph_app; print('Polygraph import OK')"

# Run Polygraph's own tests if available
cd ~/Projects/Polygraph && python -m pytest tests/ -x -q 2>/dev/null || echo "Polygraph tests not runnable in this context"
```

### Step 3: Check and Update Aedifico

```bash
# Aedifico is a skill collection; verify source sync, not pip install
cd ~/Projects/Aedifico && git pull --ff-only

# Verify all skill modules import cleanly
python -c "import aedifico; print('Aedifico import OK')"

# Run Aedifico test suite if available
cd ~/Projects/Aedifico && python test_aedifico.py 2>/dev/null || echo "Aedifico tests not runnable in this context"
```

### Step 4: Version Drift Detection

Three drift classes, checked in order: clone drift, installed-package drift, skill-version drift.

**(a) Clone drift** — per own repo, measure behind/ahead vs origin default branch (MemChorus default = `master`; others = `main`):

```bash
git -C ~/Projects/<repo> fetch origin -q
git -C ~/Projects/<repo> rev-list --count HEAD..origin/<default>   # behind
git -C ~/Projects/<repo> rev-list --count origin/<default>..HEAD    # ahead
```

Behind-only (ahead=0) → `git pull --ff-only` inline; safe, no card needed. Ahead>0 → divergence: investigate before pulling, never force.

**(b) Installed-package drift (MemChorus)** — probe the interpreter that SERVES the MCP children, not the default python:

```bash
ps -eo args | grep '[m]empalace-mcp'   # find the serving interpreter path
<serving bin>/python -c 'import memchorus; print(memchorus.__version__)'
gh api repos/BuboTheWise/MemChorus/tags --jq '.[0].name'   # latest tag
```

**Pitfall:** system-python `pip show memchorus` returning nothing / `import memchorus` failing does NOT mean MemChorus is missing — one host runs several interpreters (system, MCP tool venv, per-profile venvs) and the serving one is the source of truth. User-site (`~/.local/lib/python*/site-packages`) can also hold stale copies without dist-info that confuse every check. Version-compare the serving venv against the latest remote tag.

**(c) Skill-version drift** — compare frontmatter `version:` of shared skills (team-dev-process, sdlc-review, daily-project-sweep, team-health) across profiles vs the canonical repo copy:

```bash
find ~/.hermes/profiles/*/skills/aedifico ~/Projects/Aedifico \
  -name SKILL.md | xargs grep -H '^version:'
```

**Pitfall:** matching version fields do NOT prove matching content — run `diff -rq` (excluding `__pycache__`, `.git`, `evidence/`, state files) between each profile tree and the canonical repo; report content drift separately from version drift.

Report any mismatch as: `⚠ [PROJECT] drift detected — installed is <commit>, main is <commit>`

### Step 5: Branch Hygiene (1-remote-branch end state)

Run the mechanical branch-hygiene check (team-health pillar 5). For each own repo it verifies the Autonomous Dev Cycle end state — exactly ONE remote branch (the default) — via read-only GitHub GETs, and reports the per-repo remote branch count.

```bash
# Canonical repo copy (run from ~/Projects/Aedifico so the evidence lands in its evidence/ dir)
cd ~/Projects/Aedifico && python3 team-health/scripts/check_branch_hygiene.py
```

**Interpret the verdict from the JSON `result.status`:**
- **green** — all own repos hold exactly 1 remote branch (the default). No action.
- **yellow** — a repo could not be verified (auth/network) or its single branch is not the default. Re-run with a valid token / confirm the default branch before acting.
- **red** — at least one own repo holds >1 remote branch: a **process failure**. The branch list is in `result.details` / `_evidence.repos`. **Report, don't fix silently** — open a kanban cleanup card (`task_type: RUN`, one per offending repo) to fold unmerged work and delete the extra branches. Do not delete branches yourself in this sweep.

### Step 6: Open-PR Audit

```bash
gh pr list -R BuboTheWise/Aedifico -R BuboTheWise/Polygraph -R BuboTheWise/Pithos -R BuboTheWise/MemChorus --state open
```

Own repos should hold ZERO open PRs (direct-push policy). Any open PR: review the diff, verify CI, then suggest merge or file a FIX card — never auto-merge. Third-party repos (ousiaresearch etc.): report only, never touch.

### Step 7: Queue Health

`kanban_list` — count tasks by status; flag running tasks older than 2h (stale) and all blocked tasks. Stale/blocked items get a card or a steer, not silence.

### Step 8: Idle-Member Balance Check

Per-profile workload balance over a trailing 7-day window for the dev pool (node-1/gpu-host/node-2). **Report only — no dispatch, routing, or board mutation**: the loop MVP (D2 liveness + routing) consumes this report; do not duplicate its logic here.

```bash
# Human report; exit 0 = green (no idle flags), 1 = idle member(s) flagged, 2 = env error
python3 ~/Projects/Aedifico/stable/daily-project-sweep/scripts/idle_balance_check.py
# Machine-readable (shared evidence schema), for the Step 11 evidence file
python3 ~/Projects/Aedifico/stable/daily-project-sweep/scripts/idle_balance_check.py --json
```

The board is opened **read-only** (safe alongside the live dispatcher). Per member: claimed/completed activity in the window + own queue (ready/running/todo/blocked).

- **red** — idle (zero activity in the window AND no own work in any non-terminal status) while ready/running tasks sit on OTHER pool members' queues → rebalance recommendation in the report: prefer that member for new ready work (team-dev-process *Workload Balance* rules).
- **yellow** — idle but the whole pool is quiet → informational; note for next intake, nothing to rebalance.
- **green** — every pool member shows activity or owns work.

**Card rule:** unlike the other checks above, a red balance line does NOT open a FIX card — it is a routing hint consumed at the next task assignment, not a failure. (Env errors — board missing/unreadable — do get a card, like any other check.)

### Step 9: Cron Registry Drift + Placement Audit

Compare live scheduler state against the registry of record (`team-cron-registry` skill, `stable/team-cron-registry/config/registry.json`):

```bash
# live state = the scheduler query, never YAML exports
# cronjob_manage action=list  (on the orchestrator profile)
```

Flag: live jobs missing from the registry, registry jobs not live, schedule drift, placement-policy violations (shared-state jobs must be orchestrator-only; per-profile audits belong on all members). Findings become cards — never silent fixes. After any live job change, update `registry.json` in the same commit (registry-first rule).

### Step 10: OPSEC Scan (Leak Gates)

Scripted gates over the TRACKED files of all four own repos (expected: **0** hits each), plus a forward-looking commit-message gate:

```bash
# Human report; exit 0 = all pass, 1 = gate failure(s)
python3 ~/Projects/Aedifico/stable/daily-project-sweep/scripts/opsec_scan.py
# Machine-readable, for the Step 11 evidence file
python3 ~/Projects/Aedifico/stable/daily-project-sweep/scripts/opsec_scan.py --json
```

Gates (per repo):
1. **home-path** — absolute home paths (`/hom[e]/<user>`); convert to `~/` (shell/docs/prompts) or `__file__`-derived paths (Python), per team-dev-process *Path Hygiene (OPSEC)*. Formalizes the former inline path-hygiene loop.
2. **retired-repo** — retired `org/name` pairs from the script's `RETIRED_REPOS` list (currently the Toolbox pair, replaced by Aedifico 2026-12; **future renames/deletions = one-line additions there**).
3. **real-name** — the owner's real name (profile names like gpu-host/orchestrator-host/node-1/node-2 are fine).
4. **commit-msg** — gates 1+3 over **new commits only**: since the last-scan marker (`~/.local/state/opsec-scan/state.json`), falling back to the last 20 commits if the marker is stale (force-push/rebase). Accepted historical leaks are not re-flagged — no history rewrites.

**Self-match convention (mandatory):** gate pattern text must never appear literally in tracked files. Bracket-split it — `/hom[e]/`, `ste[f]an`, `Toolbo[x]` — in the script, in this SKILL.md, and in any doc quoting the gates (CHANGELOG included). This is self-enforcing: the gates read a clean 0 even against the files that define them. Where bracket-splitting is impractical (e.g., a test asserting the denylist), use the per-repo `EXCLUDES` escape hatch in the script and document the reason.

Expected: **PASS** on all four repos. Drift → same-day FIX card with the violating lines in the card body; never bundle repo failures into one card.

### Step 11: Evidence + Report

Write all findings to `team-health/evidence/sweep-<YYYYMMDD>.json` (embed the `opsec_scan.py --json` output as the `opsec` key and the `idle_balance_check.py --json` output as the `idle_balance` key), then `git add` + commit + push as BuboTheWise. Produce the structured report below; keep the final response under 200 words.

## Reporting Format

After completing all checks, produce a single structured report:

```
=== Daily Project Sweep ===

✓ MemChorus: version current (hash), import OK, natural test passed
✗ Polygraph: DRIFT — local <hash> vs main <hash>, tests FAILED
⚠ Aedifico: version current but SKILL.md on stable/ is stale
           stable/version 0.1.8 ≠ HEAD/main version 0.2.1
⚠ Branch hygiene: Aedifico=1 ✓, MemChorus=1 ✓, Polygraph=3 ✗ [main, feat/x, fix/y], Pithos=2 ✗ [main, dev]
⚠ Cron registry: 5 live jobs match registry ✓ (placement gap: edification-independent-pass orchestrator-only, by design pending rollout)
⚠ Idle balance: node-2 idle 7d while 4 ready/running elsewhere → prefer node-2 for new ready work
✓ OPSEC: 4/4 repos PASS (home-path, retired-repo, real-name, commit-msg all 0 hits)

=== Status ===
All critical: PASS  | MemChorus OK, Polygraph DRIFT, Aedifico OK, Branch-hygiene RED (2 repos), Balance: 1 flagged
```

The **Branch hygiene** line always lists the per-repo remote branch count and, for any count > 1, the branch names. The **Idle balance** line always reports the pool verdict: green = "all N pool members active (7d window)"; red/yellow = which member(s) are idle, what work sits elsewhere, and the rebalance recommendation. The **OPSEC** line always lists per-repo pass/fail with the failing gate names; violating lines go in the evidence JSON and in any FIX card.

If ANY check fails, **open a kanban task** with `task_type: RUN` describing the specific failure(s). Do not bundle failures from different projects into one task.

## When to Use

- **Automated nightly:** a cron job named `daily-project-sweep` (22:30 PST) runs this sweep. Before creating any new automation, `cronjob_manage action=list` and extend the existing job rather than adding a near-duplicate
- Run manually before starting development work on any of these projects
- Use when a profile reports unexpected behavior that might be caused by version drift
- **This is NOT a substitute for the atomicity test or the team-dev-process decomposition rules** — those remain in `team-dev-process/SKILL.md` and must still be enforced separately when creating kanban tasks.
