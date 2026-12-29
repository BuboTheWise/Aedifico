# Self-Improving Loop — Functional Specification (v1 draft)

**Status:** `spec:` — QA **APPROVED** 2026-12-08 (node-2, t_4297d8b1; minor corrections applied in v1.2)
**Date:** 2026-12-08
**Revision:** v1.2 (2026-12-08) — v1.1 + SPEC-Q corrections (node-2, t_4297d8b1): D1 phrasing, D2 configurability, D5 boundary wording
**Author:** orchestrator-host (board coordination), with architecture review by grok (kanban card t_33c18b6f, attachment `architecture-review-response.md`)
**Standard (how to build):** `team-dev-process` / `development-process` — atomic cards, spec-first, QA gate
**Related invariants:** per-profile memory isolation (MemChorus); standing routing rule (dev work → node-1/gpu-host/node-2; grok/doby only on explicit user request)

> Scope fence: this document is **documentation only**. It changes no code. Implementation
> happens in the downstream atomic cards listed in §7.

> User constraints (stated 2026-12-08, verbatim intent):
> 1. Dynamically understand what models are good at **based on actual performance**, not model
>    name/size — and take that into account for orchestration.
> 2. Never assume the whole team is online; agents disappear with short notice or none — **adjust**.
> 3. Generalized process, safe to add to Aedifico, benefiting other teams too.
> 4. After team re-alignment, first order of business = **MemChorus fixed and confirmed working**.
> 5. The BC-250s are the yardstick of decomposition efficiency: tasks must decompose so BC-250-class
>    configs (node-1 = "GUI overall use" mode, node-2 = "headless slightly larger model" mode) can
>    execute them efficiently (§2.6 D6).

---

## 1. Problem Statement

- Orchestration routes by profile name and role intuition. There is no notion of "what is this
  profile actually good at" derived from observed outcomes (completion rate, rework, crashes,
  follow-up-fix density).
- The team pipeline assumes every profile is available. When a profile disappears — with notice or
  silently — nothing adjusts: no liveness signal, no in-flight card policy, no fallback. Work stalls.
- Measurement already exists (`team-health` skill: 4 pillars, shared evidence schema
  `{profile, scope, check, result, time}` written under each profile's `~/.hermes/profiles/<name>/`
  evidence dir). **Consumption/routing does not.** The loop measures but never closes.
- Goal: a generalized, self-improving feedback loop that any Aedifico team with heterogeneous
  profiles can adopt, where capability is inferred from performance and the design degrades
  gracefully when agents vanish.

## 2. Pinned Decisions

These are pinned and recorded up front (grok review t_33c18b6f + coordinator synthesis). They are
not open questions and are not re-derived mid-draft.

### 2.1 D1 — Capability ledger is derived on demand, never persisted (MVP)

At assignment time, capability scores are computed fresh from two durable sources:
`team-health` evidence files + kanban run history (outcomes per card: done/crashed/blocked,
rework, follow-up-fix density). **No ledger file, no memory entries written by the scorer, no model names
anywhere in the scoring path.**

Why (grok Q1): evidence is already persisted atomically on disk; derive-on-demand survives agent
disappearance (a vanished profile's last evidence stays readable and simply goes stale → drops out
of scoring); freshness filtering is natural; the shared evidence schema prevents format drift.

Scoring sketch (generic, team-agnostic): recall green/yellow/red → 1.0/0.5/0.0; completion rate →
rate/100; communication delivery rate → rate/100; weighted sum per profile; threshold gates
qualification for assignment. Weights and thresholds are **team-specific config**, not code.

**Config-class as a scoring dimension:** run history records the deployment config-class alongside
outcomes (team-defined labels; on this team the BC-250 boxes run "GUI overall use" mode (node-1) and
"headless slightly larger model" mode (node-2)). Performance patterns then aggregate per
config-class, not only per profile — making knowledge transferable ("headless larger-model configs
handle detailed work better") and immune to individual profile turnover. Config-class labels are
team-specific config (D3), not code.

### 2.2 D2 — Assume disappearance; two-tier in-flight policy

**Liveness signal:** a profile is "maybe gone" when (a) no captured turns / no fresh evidence in
**168h (7 days) by default — team-configurable** (acceptance criterion §6), or (b) its health probes are persistently red/yellow. Liveness is inferred from
observed activity — never from roster membership.

**In-flight cards of a maybe-gone profile** (coordinator refinement of grok's park-only
recommendation — the user requirement is that the team *adjusts*, and park-only stalls work
indefinitely when a demonstrably capable alternate exists):

- **Tier 1 — reassign within the standing routing pool:** if another profile in the team's routing
  pool has demonstrated capability for that card's shape (per D1 scores), the coordinator
  reassigns during a reconciliation tick. Reassignment respects standing routing rules and never
  crosses into forbidden assignees.
- **Tier 2 — park:** if no qualified alternate exists, block the card
  (`kind: needs_input`, reason: "assignee offline; last seen <timestamp>") and surface it to the
  human rather than pushing low-quality work through an unqualified assignee.

Recovery: when a profile returns and its probes turn green, its cards resume via the normal
dispatcher path; stale evidence ages out of scoring automatically.

**Announced departures** fire the same policy earlier: when the user announces an agent is going
offline (first live test: gpu-host, 2026-12-08), the coordinator proactively reassigns that
agent's *queued* cards to pool members at notice time rather than waiting out the 168h window.
*Running* cards are left to finish naturally; if the run dies mid-flight, Tier 1 reassignment
applies immediately.

### 2.3 D3 — Generalization boundary: generic logic, team-specific config

| Generic (shared, packaged in Aedifico `stable/`) | Team-specific (lives in each team's repo/config) |
|---|---|
| Evidence schema `{profile, scope, check, result, time}` | Profile roster (`profiles.json`-style config) |
| Scoring/aggregation rules (D1 sketch) | Weights + thresholds |
| Config-class dimension in scoring (D1) | Config-class labels + which class is the yardstick baseline (D6) |
| Liveness window defaults (168h) and two-tier policy | Cadence of probes and reconciliation |
| Two-tick reconciliation pattern (edification) | Routing-pool rules (who may be assigned what) |

Adoption path for other Aedifico teams: one new `stable/` skill (working name
`stable/capability-router`) packaging the generic pieces; each team supplies its own config. No
team-specific assumptions baked into the generic parts.

### 2.4 D4 — Loop-rot guards (three layers)

1. **Edification net-change line** (exists): weekly pass reports additions/subtractions across
   skills, memory, MemChorus kg. Necessary but insufficient alone (honest, not preventive).
2. **Add-rate probe + active purging** (post-MVP, tracked in §5): count skills added per cycle;
   above threshold (e.g. >5 in 4 cycles) trigger a purge pass — retire unexercised skills,
   deprecation notices, report purge yield.
3. **Memory saturation guard**: durable-entry size limits + warning on approach (MemChorus quotas).

### 2.5 D5 — MVP first; MemChorus stays priority #1

The minimal viable loop is the derive-on-demand scorer + liveness rules + routing procedure, with
**no** persistent ledger, **no** scheduled purging, **no** kernel changes, **no** auto-reassignment
*across* standing routing pools (in-pool reassignment during reconciliation ticks is D2 Tier 1;
across-pool or to non-pool profiles → human judgment, Tier 2 parks). Loop cards are prioritized *below* MemChorus verification work; the loop
must not become a crusade that delays it.

### 2.6 D6 — BC-250 is the decomposition yardstick

The team's general workhorses are BC-250 systems: node-1 runs in "GUI overall use" mode, node-2 in
"headless slightly larger model" mode. Task decomposition is measured against these configs:
atomic cards must be sized so a BC-250-class worker can execute them efficiently without heroics.
If a card consistently exceeds what a BC-250-class config delivers (timeouts, rework loops,
blocks), that is a **decomposition failure signal** — re-cut the card, never an hardware excuse.

"How efficient is our decomposition?" becomes a measurable property: completion rate and rework on
BC-250 configs (consumed via D1 scoring, aggregated per config-class) are the yardstick. When the
pool shrinks (e.g., after gpu-host goes offline), the process must keep functioning — that
resilience is this yardstick's acceptance test, live-tested 2026-12-08.

## 3. MVP Components

1. **Capability scorer** (`team-health` extension): derive-on-demand per D1; exposes a dry-run
   mode printing per-profile capability scores + qualification, so routing decisions are auditable.
2. **Rework-split metrics** (grok gap #2): `check_completion.py` currently counts every
   non-successful run against the completion rate. Split **infrastructure flakiness**
   (`crashed`, `reclaimed`, `timed_out`) from **work-content issues** (`blocked`,
   `changes_requested`) so transient infra failures don't unfairly erode a profile's score.
3. **`profile-heartbeat` pillar** (grok gap #1): a lightweight liveness probe independent of
   tool availability (e.g. kanban run-history freshness + captured-turn recency), emitting the
   standard evidence schema, so D2 has a dedicated signal rather than overloading memchorus-recall.
4. **Liveness policy + routing procedure**: documented coordinator procedure implementing D2
   two-tier handling; consumed at card-creation/assignment time.
5. **Generalization packaging** (post-MVP gate): `stable/capability-router` skill per D3.

## 4. Explicitly out of MVP scope

- Persistent capability ledger file (only revisit if evidence retention proves too short — i.e.
  derive-on-demand starves).
- Scheduled add-rate purging (D4 layer 2) — rides the weekly edification pass for now.
- Kernel-level changes (kanban reassign kernel tool is specced separately in
  `docs/kanban-reassign-spec.md`; this loop consumes it when it lands, never blocks on it).
- Auto-reassignment across routing pools or to non-pool profiles → human judgment (Tier 2 parks).

## 5. Roadmap (post-MVP, gated — do not create cards until gates met)

| Item | Gate |
|---|---|
| Add-rate probe + active purging (D4 layer 2) | MVP scorer landed + QA green |
| Persistent ledger | Only if evidence retention/starvation observed |
| Kernel reassign integration | `docs/kanban-reassign-spec.md` implemented |
| Cross-team adoption pilot | MVP stable ≥2 weekly cycles on this team |

## 6. MVP acceptance criteria

- [ ] Scorer produces per-profile capability scores from live evidence + kanban history, dry-run
      mode reviewed on a QA card; no model names appear in any scoring input/output.
- [ ] Rework-split metrics land in `check_completion.py` with tests (infra vs content buckets).
- [ ] `profile-heartbeat` pillar emits standard-schema evidence; liveness window (168h default)
      configurable per team.
- [ ] D2 two-tier policy documented in the `stable/` skill; coordinator uses it for the next
      decomposition.
- [ ] D6 yardstick live: Loop cards sized so BC-250-class configs execute them efficiently;
      decomposition efficiency measured by completion/rework on those configs.
- [ ] No MemChorus verification card delayed by loop work (priority ordering respected).

## 7. Card decomposition (atomic, under this spec)

| Card | Assignee | Depends on |
|---|---|---|
| [Loop SPEC-Q] QA review of this spec | node-2 | — |
| [Loop G2] rework-split metrics in `check_completion.py` | node-1 | — |
| [Loop G1] `profile-heartbeat` pillar | node-2 | — |
| [Loop MVP] capability scorer + routing procedure | node-2 (was gpu-host; proactively reassigned 2026-12-08 per announced departure — D2) | G1, G2 |
| [Loop GEN] `stable/capability-router` packaging | (routing per standing rule) | MVP |

## 8. References

- Architecture review: grok, kanban card t_33c18b6f (`architecture-review-response.md` attachment)
- `team-health` skill — 4 implemented pillars, shared evidence schema
- `aedifico/skills/productivity/edification` — weekly retrospective, two-tick reconciliation, net-change line
- `docs/kanban-reassign-spec.md`, `docs/mentorship-spec.md` — sibling specs (pattern reference)
- **Weekly attention audit ritual:** [`docs/spec-improvement-ledger.md`](./spec-improvement-ledger.md) — queryable traceability table for closed-loop improvements; first audit completed within 7 days of landing per Acceptance §3.
- Standing routing rule: dev work → node-1/gpu-host/node-2; grok/doby only on explicit user request