---
name: team-cron-registry
description: Canonical registry of team-health cron jobs — placement policy (orchestrator vs all-members) and drift prevention.
version: 0.1.16
author: BuboTheWise, Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [cron, team-health, registry, ops, drift]
    category: devops
    requires_toolsets: []
environments:
  - kanban
---

# Team Cron Registry

Canonical registry of the scheduled jobs that form the dev team's **health loop**. Prevents drift between documented process (this repo) and live scheduler state (per-profile cron registries).

## Purpose

Cron jobs are part of the team's process infrastructure, not ambient host configuration. Without a canonical registry:

- Jobs get created ad hoc on one profile and never documented → process docs and reality drift.
- Placement is implicit → a job that writes shared state runs on every member, producing duplicate reports, conflicting pushes, and spammy replies.
- Legacy exports (stale YAML files in profile cron dirs) get mistaken for live state.

This skill defines the registry schema, the placement policy, and the drift-prevention rules. `config/registry.json` is the machine-readable current registry; the nightly `daily-project-sweep` job diffs live scheduler state against it.

## Placement policy: orchestrator vs all-members

The decision rule: **who owns the state the job writes?**

| Placement | Runs on | Jobs that write… | Failure mode if misplaced |
|-----------|---------|------------------|--------------------------|
| `orchestrator` | The coordinating profile only | Shared global state: kanban board, GitHub remotes (PR replies, branch ops), shared evidence dirs, team-wide reports | Duplicated/conflicting writes: N identical reports, N pushes, duplicate public replies, evidence file races |
| `all-members` | Every team profile's own scheduler | Per-profile **local** state: own clone freshness, own installed skill versions, own memory palace health, own session history | Silent gaps: if only the orchestrator runs it, member drift goes unseen until it breaks something |

Rules:

1. **Shared state → orchestrator.** One identity speaks with one voice (single `gh` auth for external repos; single board writer).
2. **Per-profile state → all-members.** Each member audits itself and reports its own row; the orchestrator aggregates. These jobs must be idempotent and read-mostly.
3. **Writes from all-members jobs go through the normal dev process** (card → QA gate → merge), never direct-to-main from the job itself. A job may file cards and write evidence; it may not silently mutate process artifacts.
4. **A job may change placement** — record the change here first (registry bump + CHANGELOG), then apply to live schedulers.

## Current registry

See `config/registry.json` (canonical). Summary as of registry 0.1.12:

| Job | Schedule (PST) | Placement | Purpose |
|-----|----------------|-----------|---------|
| `daily-project-sweep` | 22:30 daily | orchestrator | Repo drift (clone vs origin), branch-hygiene end state (1 remote branch), open-PR audit, MemChorus version parity, skill-version drift across profiles, kanban queue staleness, idle-member balance report (report-only); writes evidence JSON |
| `team-health-report-daily` | 08:00 daily | orchestrator | Kanban metrics dashboard / team health report |
| `memchorus-pr-intake` | 21:00 daily | orchestrator | MemChorus workflow Phase 1 — work intake (bugs/gaps → issues + kanban tasks, dedup first); `run_workflow.py --phase memchorus_qa` |
| `memchorus-pr-response` | 22:00 daily | orchestrator | MemChorus workflow Phase 2 — PR professional responsibility (monitor, draft replies, suggest merges); `run_workflow.py --phase pr_monitor` |
| `memchorus-pr-triage` | 23:00 daily | orchestrator | MemChorus workflow Phase 3 — impact triage (highest-impact issue → atomic tasks); `run_workflow.py --phase mempalace_triage` |
| `memchorus-pr-split-verify` | one-shot, 2026-12-19 09:00 (`0 9 19 12 *`) | orchestrator | One-shot verification of the phase-scoped split (no context-overflow over elapsed nights; phase-state advancement; evidence to card t_2c573727). Retire from registry after its run |
| `memchorus-pr-collab-daily` | 22:00 daily | orchestrator | **PAUSED (v0.1.8)** — all-phase single session; superseded by the three phase-scoped jobs above; kept as fallback |
| `PR Comment Monitor` | 04:00 daily | orchestrator | Third-party PR review comments needing replies (single gh identity) |
| `dwr-daily-digest` | 07:30 daily | orchestrator | Dev-work-report daily digest (24h window) → dev team email via himalaya |
| `dwr-weekly-rollup` | 09:00 Mondays | orchestrator | Dev-work-report weekly rollup (7d window) → dev team email via himalaya |
| `edification-independent-pass` | 04:30 daily | **all-members (by design)** — live on all four team profiles | Independent reflection per profile over own history; orchestrator consolidates (two-tick protocol) |
| `aedifico-context-crash-recut` | 05:00 daily | orchestrator | Automatic context-wall re-cut loop (user rule 2026-12-27, no user gate): cards with 2+ consecutive context-window-full deaths (no blocker, no bug) are re-cut into atomic chained cards — one defect group per card, verdict line-1, <4KB (card_lint.py), parent-chained on file overlap, tail linked to QA, monolith completed as superseded with chain manifest. Enforces the PR review-remediation class rule (3-card chain). Doctrine: team-dev-process v0.1.41 |
| `card-lint-guard` | every 30 min | orchestrator | No-agent guard: todo/ready development cards that fail `card_lint.py` are blocked with `hermes kanban block --kind needs_input` plus a reason comment so they never dispatch |

### Placement history — edification-independent-pass (resolved v0.1.6)

`edification-independent-pass` is an all-members job by design (each profile reflects on its own history). History: gpu-host's instance was a Friday-only drift, aligned to the registry schedule on 2026-12-13; the member rollout (node-1, node-2) landed 2026-12-16 (card t_3b881315, registry v0.1.6). As of v0.1.6 the job is live on all four team profiles — orchestrator-host (orchestrator), gpu-host, node-1, node-2 — all at `30 4 * * *` America/Los_Angeles. The nightly sweep's placement audit should now report zero drift for this job; if it ever reports a gap again, treat it as a new drift finding, not this resolved one.

## Drift-prevention rules

1. **Registry-first changes.** To add or modify a team-health job: update `config/registry.json` (+ version bump + CHANGELOG entry) in the same commit that creates/edits the live job. Registry is canonical *intent*; the live scheduler is canonical *state*.
2. **Nightly mechanical diff.** `daily-project-sweep` compares the live cron list against `registry.json`: flags live jobs missing from the registry, registry jobs not live, and schedule/placement drift. Findings become cards, not silent fixes.
3. **Live state = the scheduler query.** The authoritative live state is `cronjob_manage list` on each profile's gateway. YAML files sitting in profile cron dirs may be legacy exports — never treat them as authoritative; if found, reconcile or delete via a card.
4. **OPSEC rules for this registry and repo:** no secrets/tokens/passwords; no absolute home paths (use `$HOME`-relative); no palace or database paths; roles not hostnames in the placement column; nothing about member infrastructure that isn't already public. Public repo = public process documentation.

## Installing

```bash
# Copy into a profile's skill tree (per stable/README.md conventions)
cp -r stable/team-cron-registry ~/.hermes/skills/team-cron-registry
```

The registry JSON is read by the `daily-project-sweep` cron job (step: cron registry drift check). Any profile may run the check manually: list live jobs, diff against `config/registry.json`, report deltas.

## Pitfalls
- Cron first-call prompt = system + tool schemas + memory + FULL bodies of every skill in the job's skill list. Profile context is pinned (65K for orchestrator-host); a skill rewrite can push the assembled prompt over and kill every run with "Prompt used X of 65536 ... no room". Keep cron job skill lists minimal (one skill); trim with `hermes cron edit <id> --remove-skill <name>` when a job starts failing on context overflow.

## Changelog

### v0.1.16 (2027-01-02)
- Registered `card-lint-guard` (`*/30 * * * *`, orchestrator, no-agent, deliver local). Canonical script `team-health/scripts/guard_card_lint.py`; profile scripts dir holds the stager. Registry 0.1.17.

### v0.1.15 (2026-12-31)
- Added missing post-v0.1.14 CHANGELOG entries: `blocked-task-reclaimer` registration (v0.1.14 24b75ac), `fleet-probe-overnight` canonical sync (d227805), and `blocked-task-reclaimer` entry (24b75ac).
- Registered `blocked-task-reclaimer` watchdog (24b75ac): `*/30 * * * *` America/Los_Angeles, orchestrator, deliver local, no skills — every 30 min, unblocks dependency-blocked tasks (kind NULL/dependency/transient) whose parent tasks are all done; excludes `needs_input` blocks and parentless `gave_up` blocks. Canonical script `stable/team-cron-registry/scripts/reclaim_blocked.py` (2-line exec stager on profiles). **This bump also corrects a version-regression bug:** the skill-drift-watchdog feature (7cfb263) had reset `registry_version` from the 0.1.13 pre-feature baseline down to 0.1.1, and 24b75ac's bump on top only reached 0.1.2 (later 0.1.2+self-heal, f7f1447) — all below the pre-feature baseline. This restores monotonic versioning above the baseline (0.1.14) per drift-prevention rule #1 (version bump + CHANGELOG first), superseding the 0.1.2+self-heal interim marker (that entry's changelog line below is preserved).
### v0.1.13 (2026-12-30)
- Synced `fleet-probe-overnight` to the canonical registry (d227805): the job was installed-only drift — live on the scheduler but missing from `config/registry.json`. Now registered as `30 21-23,0-7 * * *` America/Los_Angeles, orchestrator, deliver local, no skills (overnight fleet-probe scan/verification, `fleet-probe.sh` in no-agent mode, created 2026-12-28). Registry-only change — no live job was modified.
### v0.1.12 (2026-12-30)
- Registered `skill-drift-watchdog` (7cfb263): `15 3 * * *` America/Los_Angeles, orchestrator, deliver local, no skills — nightly `team-health/scripts/skill_drift_watchdog.py` scan of installed skill trees across all profiles vs the canonical `stable/` tree (spec `docs/spec-skill-drift-watchdog.md`), writes evidence JSON + Markdown to `team-health/evidence/`. Placement per registry policy rule #1 (shared evidence dir → orchestrator); skills left empty so the assembled cron prompt stays well under the 65K pin.

### v0.1.11 (2026-12-27)
- Registered `aedifico-context-crash-recut` (daily 05:00 PST, orchestrator, local delivery, no skills — self-contained prompt; registry 0.1.12). Automatic context-wall re-cut loop per user rule 2026-12-27: 2+ consecutive context-window-full deaths on a card (no blocker, no bug) → orchestrator auto re-cuts into atomic chained cards (card_lint.py gate, QA tail-link, superseded manifest); NO user gate. Also enforces the PR review-remediation class rule (3-card chain: triage/address/verify+reply). Doctrine: team-dev-process v0.1.41.
- Reconciles the previously undocumented registry 0.1.11 bump (hermes-install-purity-watchdog entry in registry.json).

### v0.1.10 (2026-12-17)
- Registered `memchorus-pr-split-verify` retroactively after nightly-sweep drift finding 2026-12-17 (card t_f6d35a03): live scheduler had 12 jobs vs 11 registry entries; the missing one is a one-shot post-split verification job (`0 9 19 12 *`, America/Los_Angeles, orchestrator, skills `[memchorus-pr-collab]`, deliver local) created 2026-12-16 (job d05283678c78), after registry v0.1.9 was written. Entry follows the existing schema; notes record its one-shot nature and that it should be retired from the registry after its 2026-12-19 run (same pattern as `pending-discussion-health-sink-pattern`, retired in v0.1.5). No live jobs were modified — registry-only change per drift-prevention rule #1.

### v0.1.9 (2026-12-16)
- Registry-accuracy correction (operator handoff, card t_2c573727): the three phase-scoped jobs `memchorus-pr-intake` / `memchorus-pr-response` / `memchorus-pr-triage` now record skills = `[memchorus-pr-collab]` only (the v0.1.8 entry's `github` skill was not present on the live jobs) and deliver = `local` (v0.1.8 said orchestrator-chat), matching the canonical live jobs the orchestrator created (2b4412bd69a3 / 1d50c691ffed / fbc617a874c6). Placement (orchestrator), schedules, and timezone are unchanged; `memchorus-pr-collab-daily` remains paused as fallback. No live jobs were modified — this only eliminates live-vs-registry drift per drift-prevention rule #1.

### v0.1.8 (2026-12-16)
- Split `memchorus-pr-collab-daily` into three phase-scoped jobs (card t_4ae28170): `memchorus-pr-intake` (21:00, `--phase memchorus_qa`), `memchorus-pr-response` (22:00, `--phase pr_monitor`), `memchorus-pr-triage` (23:00, `--phase mempalace_triage`). The single all-phase session repeatedly overflowed the 65,536-token context limit (65,274/65,536); each phase now runs in its own context-frugal session via the new `--phase` flag on `run_workflow.py` and its own 12h lock file. `memchorus-pr-collab-daily` is PAUSED (not deleted) and kept as a fallback — re-enable only if a phase-scoped job is missing or broken. All three jobs are orchestrator-placed, `memchorus-pr-collab` + `github` skills, deliver orchestrator-chat.

### v0.1.7 (2026-12-16)
- Wording correction to the `edification-independent-pass` note (registry.json + the v0.1.6 entry below): the edification skill body is installed identically on all four member profiles (node-1, gpu-host, node-2, orchestrator-host — verified same-day), NOT orchestrator-only; member prompts are profile-specific and self-contained. Removed the unverifiable "created via the hermes cron CLI" claim from the note. Wording only — no schedule, placement, or live-job changes. Card t_3b881315.

### v0.1.6 (2026-12-16)
- `edification-independent-pass` placement gap resolved (card t_3b881315): deployed to all member profiles — live on orchestrator-host (orchestrator), gpu-host, node-1, node-2, all at `30 4 * * *` America/Los_Angeles, deliver local. Registry placement was already all-members (by design); no placement-policy change — this bump records the completed rollout. Member-profile instances carry self-contained prompts (wording corrected in v0.1.7). Summary table brought current (added the two DWR jobs registered in v0.1.4).

### v0.1.5 (2026-12-15)
- Retired one-shot `pending-discussion-health-sink-pattern` from `config/registry.json`: its single scheduled run (2026-12-13 09:00 PST) completed and the job dropped off the live scheduler as designed; this card (t_7bb698b5, nightly-sweep drift finding) removes the now-stale registry entry per the v0.1.2 retirement note. Live-vs-registry diff re-verified same day: all 8 live orchestrator jobs match the registry exactly, no other drift. No schedule or placement changes to any live job.

### v0.1.4 (2026-12-14)
- Registered DWR cadence jobs (epic t_a3923334 follow-up, card t_56ee3516), both on orchestrator-host (orchestrator placement): `dwr-daily-digest` (`30 7 * * *` America/Los_Angeles, job 050fbdbfa129) runs `team-health/scripts/dev_work_report.py --window 24h --email`; `dwr-weekly-rollup` (`0 9 * * 1` America/Los_Angeles, job 45365d42c38b) runs the same script with `--window 7d --weekly --email`. Both deliver locally; the report email itself goes to the dev team email via himalaya. Registered via hermes cron CLI; manual-run verified exit 0 + Sent-envelope readback. No schedule or placement changes to existing jobs.

### v0.1.3 (2026-12-13)
- `edification-independent-pass` notes update: live on orchestrator + gpu-host, both at `30 4 * * *` America/Los_Angeles. gpu-host's instance was drifted (Friday-only, 04:15) and was aligned to the registry schedule via the cron CLI on 2026-12-13 (nightly-sweep drift card). Rollout to remaining member profiles is still pending — a candidate card, not a silent change. No schedule or placement changes.

### v0.1.2 (2026-12-12)
- Registered one-shot `pending-discussion-health-sink-pattern` (orchestrator, `once at 2026-12-13 09:00` America/Los_Angeles, deliver inbox, no skills): user-requested discussion opener on the [HEALTH] evidence-sink pattern — state-of-play plus open questions, explicitly no board mutation. One-shot job: retires from the live scheduler after its single run; retire this registry entry when the job drops off the live list at the next sweep. Registered retroactively from the 2026-12-12 nightly sweep drift finding (unregistered live job on orchestrator).

### v0.1.1 (2026-12-11)
|- `daily-project-sweep` purpose extended: now also emits the idle-member balance report (dev pool, trailing 7d window, report-only — no board mutation; the loop MVP routing consumes it). Schedule and placement unchanged (orchestrator, 22:30 America/Los_Angeles).

### v0.1.2+self-heal (2026-12-30)
|- Registered `self-heal` (hourly, orchestrator, skills = `[team-health]`, deliver local): worker crash-loop detector + bounded auto-reclaim for blocked tasks; classifies signatures (compression/endpoint/timeout/crash), remediates infra failures via task comment + status reset, blocks endpoint reclaims when probe is down, opens `[HEALTH]` escalation card after 3 reclaim attempts per (profile, signature). Self-breaks to prevent spin. Exit codes: 0=green/no candidates, 1=yellow/reclaimed, 2=red/held or escalated. Evidence: team-health/evidence/self-heal.jsonl + breaker.log.
|- Bumped version from 0.1.1 to 0.1.2+self-heal; updated author to BuboTheWise.

### v0.1.1 (2026-12-11)
- Initial canonical registry: 5 live team-health jobs, placement policy, drift-prevention rules, OPSEC rules.