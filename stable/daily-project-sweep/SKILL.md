---
name: daily-project-sweep
description: "Nightly drift sweep: clone freshness, branch hygiene, open-PR audit, MemChorus/skill version drift, cron registry audit, queue health."
version: 0.2.1
author: BuboTheWise, Hermes Agent
metadata:
  hermes:
    tags: [sweep, verification, version-check, memchorus, polygraph, aedifico, pithos, branch-hygiene, cron-registry]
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
# Install latest from GitHub
pip install git+https://github.com/BuboTheWise/MemChorus

# Run natural-language test harness (hitting multiple decision points)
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
python -c "import polygraph; print('Polygraph import OK')"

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

### Step 8: Cron Registry Drift + Placement Audit

Compare live scheduler state against the registry of record (`team-cron-registry` skill, `stable/team-cron-registry/config/registry.json`):

```bash
# live state = the scheduler query, never YAML exports
# cronjob_manage action=list  (on the orchestrator profile)
```

Flag: live jobs missing from the registry, registry jobs not live, schedule drift, placement-policy violations (shared-state jobs must be orchestrator-only; per-profile audits belong on all members). Findings become cards — never silent fixes. After any live job change, update `registry.json` in the same commit (registry-first rule).

### Step 9: Path Hygiene Audit

```bash
# Tracked content in own repos must not carry absolute home paths (OPSEC)
for r in ~/Projects/Aedifico ~/Projects/Pithos ~/Projects/MemChorus ~/Projects/Polygraph; do
  [ -d "$r" ] && echo "$r: $(grep -rn '/home/' "$r" --exclude-dir=.git --exclude-dir=__pycache__ 2>/dev/null | grep -v '\.pyc' | wc -l) hits"
done
```

Expected: **0** per repo, or only justified exceptions (scheduler config fields, paths where `~` cannot expand) with a written reason per hit. Drift → same-day FIX card. Convert `/home/<user>/...` to `~/` (shell/docs/prompts) or repo-relative `__file__`-derived paths (Python code). See team-dev-process *Path Hygiene (OPSEC)*.

### Step 10: Evidence + Report

Write all findings to `team-health/evidence/sweep-<YYYYMMDD>.json`, then `git add` + commit + push as BuboTheWise. Produce the structured report below; keep the final response under 200 words.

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

=== Status ===
All critical: PASS  | MemChorus OK, Polygraph DRIFT, Aedifico OK, Branch-hygiene RED (2 repos)
```

The **Branch hygiene** line always lists the per-repo remote branch count and, for any count > 1, the branch names.

If ANY check fails, **open a kanban task** with `task_type: RUN` describing the specific failure(s). Do not bundle failures from different projects into one task.

## When to Use

- **Automated nightly:** a cron job named `daily-project-sweep` (22:30 PST) runs this sweep. Before creating any new automation, `cronjob_manage action=list` and extend the existing job rather than adding a near-duplicate
- Run manually before starting development work on any of these projects
- Use when a profile reports unexpected behavior that might be caused by version drift
- **This is NOT a substitute for the atomicity test or the team-dev-process decomposition rules** — those remain in `team-dev-process/SKILL.md` and must still be enforced separately when creating kanban tasks.
