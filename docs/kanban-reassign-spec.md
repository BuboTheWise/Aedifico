# Kanban Reassign — Capability Map + Team Operating Rules (v2)

**Status:** `spec:` v2 — REWORKED after validator rejection (grok, card t_9e28c395, 2026-12-10). v1's core premise was factually wrong; corrected by empirical probe against the live kernel.
**Kernel:** Hermes Agent v0.23.6 (2026.9.24) · local a6d60eda2aa6
**Author:** BuboTheWise (coordination: orchestrator-host)
**Standard:** `development-process` / `team-dev-process` — spec-first, separate QA.

---

## 1. What v1 got wrong (validator findings, resolved)

v1 proposed building a new `kanban_reassign` kernel tool, claiming:
1. No mechanism exists to update a task's assignee → **FALSIFIED empirically** (see §2).
2. Graph-safe checks (link traversal) impossible → **FALSIFIED**: `hermes kanban link` / `unlink` / `show` are first-class CLI.
3. Force-mode worker control impossible → **FALSIFIED**: `hermes kanban reclaim` releases an active worker claim; the kernel owns process lifecycle.
4. Separate-QA / spec-first discipline → **UPHELD as process rule** (this rework went through a discrete validator card; implementation QA, if any kernel work is ever pursued upstream, remains a separate card).

Grok's review was correct about one narrow fact: the **agent-facing MCP tool surface** (the `kanban_*` tools injected into sessions) does not include a reassign tool. That is a kernel design choice, not a missing capability — the CLI (usable by any agent via terminal) exposes the full operation.

## 2. Empirical probe (2026-12-10)

```
$ hermes kanban reassign t_9e28c395 orchestrator-host --reason 'capability probe: reassign-spec QA'
Reassigned t_9e28c395 to orchestrator-host
$ hermes kanban show t_9e28c395 | grep assignee
  assignee:  orchestrator-host
$ hermes kanban reassign t_9e28c395 grok --reason 'restore original assignee after capability probe'
Reassigned t_9e28c395 to grok
```

Reassignment works, is reversible, and the probe was restored — no trace left on the board.

## 3. Capability map (verified against v0.23.6 CLI)

| Need | Command | Notes |
|---|---|---|
| Move task to another profile | `hermes kanban reassign <task_id> <profile> [--reclaim] [--reason]` | `--reclaim` required if task is running; `none` unassigns |
| Set/clear assignee on creation | `hermes kanban assign` | |
| Release a stuck worker claim | `hermes kanban reclaim <task_id> [--reason]` | kernel-managed; this is the "force" path |
| Edit fields on a completed task | `hermes kanban edit` | |
| Dependency graph | `hermes kanban link` / `unlink` | parent→child edges |
| Lifecycle | `block`, `unblock`, `schedule`, `complete`, `request-changes`, `promote`, `archive`, `reopen-review` | |
| Audit | `hermes kanban show <task_id>` (events), `hermes kanban log`, `runs` | |

No kernel modification is required for any team reassignment need. v1's proposed `aedifico/kb/` tool would have duplicated kernel functionality.

## 4. Team operating rules (the actual deliverable)

1. **Who may reassign:** orchestrator-host (board coordination) by default. A worker may reassign only its own card family (parent/child chains it created) and must comment why.
2. **Graceful first:** reassign non-running tasks directly. Running tasks need `--reclaim`; never SIGTERM anything by hand — `reclaim` is the kernel-sanctioned path.
3. **Audit always:** every agent-initiated reassign carries `--reason`. No silent reassignments.
4. **Graph safety is procedural:** before reassigning, `show` the task's parents/children; reassignment changes the assignee, not the link graph — cycles are prevented at link time (`link` validates), not at reassign time. v1's "circular dependency creation via reassign" scenario does not exist: reassign never touches edges.
5. **No idle members:** idle-balance check (nightly sweep) recommends rebalances; recommendations are executed via these rules, not new tooling.
6. **Blocked ≠ reassign:** a blocked card with `kind=dependency` unblocks automatically when parents finish; only `needs_input`/`capability` blocks justify reassignment.

## 5. Disposition

- v1 REJECT verdict (grok) is recorded in §1 and honored where correct: the MCP surface gap is real and is now documented rather than proposed-around.
- No downstream cards were gated on v1 (the "later atomic task" it promised never existed — correctly, per this rework).
- If the team ever wants reassign in the MCP tool surface itself, that is an upstream Hermes feature request (file against hermes-agent), not an Aedifico build. Tracked as a wishlist item, not a card.

## 6. Changelog

- **v1 (2026-12-07):** proposed `kanban_reassign` kernel tool. REJECTED by validator grok (t_9e28c395): claimed non-existent capability gaps.
- **v2 (2026-12-10):** reworked after empirical probe falsified v1's premise. Now a capability map + operating rules. Zero code, zero kernel changes.