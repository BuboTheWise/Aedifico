# Aedifico

> All buildings must be executed in such a way as to take account of durability, utility, and beauty.
>
> — Vitruvius, *De Architectura*, Book I (c. 25 BC)

**Aedifico isn't a knowledge base — it's an immune system for development process.**

It exists to detect and correct patterns before they become systemic debt. Every artifact it produces is designed to *enforce* or *encourage* a positive feedback loop, or to *prevent* a negative one. If an artifact doesn't do either of those things, it's noise — not improvement.

Multi-timescale reflection for Hermes agents — independent introspection **and** collaborative cross-agent learning, both ending in durable artifacts.

## Why

Agents that only act never compound without a mechanism to catch the patterns that matter. Aedifico provides that mechanism: a bounded loop across **four horizons** — turn → session → weekly → cross-agent — that converts what it learns into something that persists and loads at the right moment. Two modes, deliberately separable:

- **Independent** — one agent reviews its own history. Works for any single Hermes agent with zero prerequisites beyond Hermes core. This is the base, not an afterthought.
- **Collaborative** — the same loop, layered with inter-agent exchange. Agents learn *from each other's different perspectives on the same interactions*: one agent's handoff-loss is another's delivery win; one agent's repeated failure is another's one-liner. Different vantage points, same events — that delta is the highest-signal collaborative finding.

## Philosophy

- **Self-first.** An agent must be able to improve alone before it improves a team. Never outsource introspection.
- **Perspective is the payload.** Collaboration is not "share your findings" — it is "here is the same event from my side; reconcile." Ground truth (repo, issue, logs) resolves conflicts, not seniority.
- **Artifacts over prose.** Every finding lands in a bucket: procedure → skill, stable fact → memory, episodic → MemChorus, recurring trigger → cron, team → shared space.
- **Portable.** No machine-local paths, no hard dependency on any one setup. It works for any Hermes agent, anywhere.

## How a run works

One bounded pass — fired on demand or by a single scheduled tick — never a per-turn tax:

1. **Scope.** Declare mode, horizons, time window, and which memory layers are detected (MemChorus present or absent).
2. **Gather.** Pull evidence per horizon: session history (`session_search`), `memory`, installed skills, cron jobs, and — when present — the MemChorus diary / knowledge graph / drawers. Every finding carries an anchor (session id + quote, commit sha, issue number, drawer id) or is explicitly labeled a hunch.
3. **Classify.** One bucket per finding: procedure → skill; stable fact → memory; episodic → MemChorus; recurring trigger → cron; team → shared space.
4. **Draft & apply artifacts.** `skill_manage` patches, `memory` ops, MemChorus writes, `cronjob_manage` updates, or a shared-space issue / decision doc for team findings. Match artifact scope to horizon scope.
5. **Verify.** Every applied artifact is read back (`skill_view`, memory state, cron list, MemChorus get) before the pass ends.
6. **Report.** A structured reflection report — scope → findings → artifacts → net-change — using `templates/reflection-report.md`. No finding leaves the pass without an artifact with a verifiable handle or an explicit no-action + reason. The net-change line (skills ±, memory ±, kg facts superseded) makes the pass's effect auditable.

| Horizon | Window | Question |
|---|---|---|
| Turn (hot) | last few exchanges | What did I get wrong or waste, right now? |
| Session (warm) | this + last 1–3 sessions | What did I repeat? What did the user correct? |
| Weekly (cold) | 7–30 days | What trends across sessions? What is stale or contradicted? |
| Cross-agent (archive) | collaborative only | Where did handoffs, division of labor, or escalations fail? |

Horizons are independent of each other: a turn-level fix does not discharge the weekly level. Thin evidence for a horizon is reported as such — never filled in.

**Scope:** Aedifico owns the **weekly and cross-agent** horizons. The turn and session horizons are owned by the agent runtime's background review (`agent/background_review.py` in hermes-agent) — a scheduled (cron) run therefore covers weekly + cross-agent only, and does not tax every turn.

## MemChorus

**Heavily leveraged when present, a clean floor when absent.** MemChorus (MemPalace) is the durable deep-copy memory layer: diary for episodic reflections, knowledge graph for cross-session facts, drawers for verbatim records, checkpoint for session capture.

The skill detects MemChorus on every run (`tool_search`). Present → the loop reads and writes the diary, kg, and drawers, and files the deep copy there while `memory` stays the tight hot copy. Absent → the loop degrades gracefully to `memory` + session recall (or hunches where `session_search` isn't loaded); nothing breaks, nothing is assumed. MemChorus is expected for our agents but is **not a requirement** — Aedifico never re-implements it, and defects found in a pass are filed upstream, not worked around.

## Prerequisites

- **Hermes Agent** — that's it. The skill runs end-to-end on core Hermes tools (`memory`, `skill_manage`, `session_search` when loaded).
- **MemChorus (MemPalace)** — optional enhancement layer; detected at the start of every run.
- **Bot-Mode** (`message_agent` + roster) — optional; enables the collaborative cross-agent mode. Absent, the collaborative output degrades to a handoff document in shared space.

## Layout

```
.
  README.md
  CHANGELOG.md
  LICENSE
  examples/
    weekly-pass-2026-11-21.md      # a real independent pass (OPSEC-scrubbed): collection → consolidation
  skills/productivity/edification/
    SKILL.md                       # the loop — independent + collaborative
    references/sources-map.md      # Hermes + MemChorus tool map, good/bad findings, anchors
    templates/reflection-report.md # the report shape (scope → findings → artifacts → net-change → collab)
```

## Installing

The skill lives under `skills/productivity/edification/` in this repo. Install it into a Hermes profile's skills tree as a **clone-nested** copy inside the profile's `skills/aedifico` clone — one copy per profile. **Copy install is the required path** (a symlink install is not recommended: a repo update silently changes every profile that tracks it, and a moved repo leaves every profile that points at it stale, all at once).

```bash
# Clone Aedifico into the profile's skills dir
mkdir -p ~/.hermes/profiles/$PROFILE/skills
git clone https://github.com/BuboTheWise/Aedifico.git ~/.hermes/profiles/$PROFILE/skills/aedifico
```

This gives you `~/.hermes/profiles/$PROFILE/skills/aedifico/skills/productivity/edification/` — the only indexed source per profile. No standalone copy needed.

### Verifying the install (sha256)

Confirm the clone-nested skill matches canonical `origin/main`:

```bash
cd ~/.hermes/profiles/$PROFILE/skills/aedifico
git fetch origin && git reset --hard origin/main
cd skills/productivity/edification
sha256sum SKILL.md references/sources-map.md templates/reflection-report.md
```

Canonical hashes (origin/main):
- `SKILL.md` — `ebdb0a7178e6f71477722fad69fe9ddd90213b009a482fb3c8f4a50f726e5ab7`
- `references/sources-map.md` — `e8ae84a8cf3af69b3c4479c0ade31db9bbc8a99464d6a3f507f7edf0c9b97b82`
- `templates/reflection-report.md` — `31f672dd5a2995b13db3228bb6af49882ef4dcd10aedff7343f4e0520ec20fa6`

### Backup / export for clone-nested installs

A clone is a git repo — you already have history. To back up or migrate:

```bash
# Back up the clone (includes full git history)
tar czf edification-$(date +%F).tar.gz -C ~/.hermes/profiles/$PROFILE/skills aedifico

# Re-apply after a repo update (pull latest, then the sha256 check above)
cd ~/.hermes/profiles/$PROFILE/skills/aedifico
git fetch origin && git reset --hard origin/main
```

### Standalone install (legacy — not recommended)

Older docs referenced a standalone copy at `~/.hermes/profiles/$PROFILE/skills/productivity/edification/`. This is deprecated and causes `skill_view` AMBIGUOUS errors. Use clone-nested only.

```bash
# Legacy path (DO NOT use — kept for reference only)
mkdir -p ~/.hermes/profiles/$PROFILE/skills/productivity
cp -r ~/.hermes/profiles/$PROFILE/skills/aedifico/skills/productivity/edification \
       ~/.hermes/profiles/$PROFILE/skills/productivity/
```

New skills are seen by a fresh session — the loader caches at session start. In a new session, confirm the skill loads: `edification` should appear in `skills_list` under `productivity`, and `skill_view(name='edification')` should return the loop.

## Triggering

Natural language: *"reflect"*, *"run a retrospective"*, *"self-improvement pass"*, *"team reflection"*, *"weekly review"*, *"cross-agent reconciliation"*. Or schedule a tick with `cronjob_manage` for a recurring independent or collaborative cycle (the two-tick collaborative template is in `SKILL.md` §Collaborative — Two-Tick Protocol).

## Team operations and offline checks

The top-level README covers the reflection skill. The rest of the team tooling is indexed here:

| Need | Where to start |
|---|---|
| Shared skills and how to install them | [stable/README.md](stable/README.md) |
| Development cards and git workflow | [stable/development-process/SKILL.md](stable/development-process/SKILL.md), [stable/team-dev-process/SKILL.md](stable/team-dev-process/SKILL.md) |
| Reassign blocked work when a worker is unavailable | [docs/kanban-reassign-spec.md](docs/kanban-reassign-spec.md) |
| Scheduled team jobs | [stable/team-cron-registry/SKILL.md](stable/team-cron-registry/SKILL.md) |
| Gateway CPU, memory, and task limits | [examples/systemd/README.md](examples/systemd/README.md) |
| Live kanban board | [specs/board-live-server.md](specs/board-live-server.md) |
| Private mapping for generic profile aliases | [docs/local-profiles.md](docs/local-profiles.md) |

Run these from the repository root:

```fish
# Preview the weekly reflection report without writing files.
# Outside Hermes, some sources are labeled as mock data.
python3 aedifico.py weekly --dry-run

# Offline test suite used by CI
python3 -m pytest test_aedicto.py test_aedifico.py test_dryrun.py test_errors.py test_board_server.py -v
```

The board server binds to 127.0.0.1 by default. It requires FastAPI and Uvicorn. It reads `~/.hermes/kanban.db` read-only, or the database named by `HERMES_KANBAN_DB`:

```fish
python3 -m uvicorn aedifico_board.board_server.app:app --host 127.0.0.1 --port 8091
```

Gateway recovery: if `hermes-gateway.service` reports `fork: Resource temporarily unavailable`, inspect its task count and limit:

```fish
systemctl --user show hermes-gateway.service -p TasksCurrent -p TasksMax
journalctl --user -u hermes-gateway.service -n 100 --no-pager
```

Use the guardrails linked above, with `TasksMax` of at least 2048. These are OS-level systemd drop-ins; do not edit `~/.hermes/hermes-agent`. Raising a limit live does not restore watchdog threads that already crashed. Restart the gateway after active workers finish, because a restart interrupts them. A local Ollama server with one inference slot also queues interactive requests behind cron jobs, so check `ollama ps` and the running cron jobs when the gateway appears unresponsive.

## License

MIT.
