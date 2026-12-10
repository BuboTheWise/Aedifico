# Changelog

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
