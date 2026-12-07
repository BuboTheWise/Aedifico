# Kanban Reassign — Functional Specification (v1)

**Status:** `spec:` — draft, awaiting **separate** QA card (separate-QA rule; this spec is not QA'd in-line)
**Date:** 2026-12-07
**Author:** BuboTheWise
**Standard (how to build):** `development-process` v0.2.2
**Gates (what this spec is the definition for):** the later, **separate** atomic task that implements the reassign feature in Aedifico's kanban kernel, with its **own** separate QA card.
**Related invariants:** per-profile memory isolation (MemChorus) — cross-profile interaction is talk-only; no unauthorised kernel state mutation.

> Scope fence: this document is **documentation only**. It changes no code and makes no
> MemChorus-core edits. It is a `spec:` card deliverable. Implementing the feature it
> defines is a downstream atomic task, not part of this one.

---

## 1. Problem Statement

Agent workers can become stuck on tasks for reasons that are **task-structural** (not environmental):
- A worker profile's context window or tool-routing pattern makes a specific task infeasible.
- A task has accumulated crashes with no actionable fix in the current context.
- Work is blocked behind another agent's review, and the reviewer needs to reassign the work back to a different profile before continuing.

Currently there is **no built-in mechanism** to dynamically move an existing kanban task from one assignee to another mid-lifecycle. The `assignee` field exists in the schema but no kernel tool exposes updating it on a live task. This leaves stuck tasks requiring manual intervention (a human editing the database directly) or complete task recreation — both fragile and lossy.

This feature adds **`kanban_reassign`** to the Hermes Agent kernel, enabling safe dynamic reassignment of tasks from within agent sessions.

---

## 2. Pinned Decisions

These four are **pinned and recorded up front**. They are not open questions and are not
re-derived mid-draft. The rest of the spec is the consequence of these.

### 2.1 Reassignment is a kernel tool, not an Aedifico skill

The feature lives at the **kernel layer** because every worker (bubo, glaux, cthugha, and future profiles) may need it. It is packaged as part of Aedifico's kanban infrastructure (`aedifico/kb/`), but it is invoked by all profiles equally — not restricted to Aedifico workflows.

### 2.2 Two modes: force vs graceful

- **Graceful** (default): moves a task that is **not in-flight**. Checks dependency chains, validates the new assignee exists in config, logs the transition event.
- **Force**: moves a task that **is in-flight** (running or crashed). Kills the stale worker if possible, resets its run state, then reassigns. Requires explicit `force=true` flag. Used for crash recovery loops and context-exhaustion deadlocks.

### 2.3 No circular dependency creation

The tool **rejects** assignments that would create a parent→child cycle in the task-link graph. For example: reassigning task B (a child of A) to the original creator of A, then having them immediately link B back under themselves. The tool checks the link graph before committing.

### 2.4 Human override always wins

A human can set `force=true` or any other field on any task at any time, from any channel (CLI, dashboard, message). The kernel never overrides a human-assigned value automatically. This is a hard invariant.

---

## 3. Objective

Produce a self-contained functional specification for a **`kanban_reassign`** tool in the Hermes Agent kanban kernel that enables agents to dynamically reassign existing tasks to different profiles during mid-lifecycle transitions, with safety checks on dependency chains and worker state, following the Aedifico development standard (spec-first → separate QA). Every transition must be **auditable** (an event is logged) and **reversible** (the previous assignee is recorded).

---

## 4. What it is / is not

**Is:**
- A kernel tool `kanban_reassign` that updates the `tasks.assignee` column on an existing task row.
- Graceful mode: moves non-running tasks after checking link graph integrity and assigning profile validity.
- Force mode: moves in-flight or stuck tasks, clears stale worker state, re-routes through dispatcher.
- Full audit trail: logs a `reassigned` event with old assignee, new assignee, reason, and force flag.

**Is not (v1):**
- Not a bulk-reassign tool (one task at a time). Bulk operations are handled by the CLI or dashboard.
- Not a profile auto-routing system (no automatic "pick the best profile" logic — the caller specifies the target).
- Not a cross-profile memory merger or copy (per-profile isolation is not affected).
- Not a persistent workflow template engine (phase 2 / out of scope).

---

## 5. Hard constraints (invariants)

1. **Auditable.** Every reassignment writes a `reassigned` event to `task_events` with the old assignee, new assignee, reason, and force flag. The event is required; there is no silent path.
2. **Graph-safe.** The tool rejects assignments that would create circular parent→child dependencies or leave orphaned tasks (a child task whose parent no longer has a valid assignee).
3. **Graceful first.** The default mode only touches non-running tasks. Force mode requires explicit opt-in and logs the stale worker details for audit.
4. **Config-driven profile validation.** The new `assignee` value must exist in the kernel's registered profiles config. Unknown profile names are rejected — no typos-through.
5. **Talk-only across profiles.** Reassignment does not alter per-profile MemChorus data. Cross-profile communication remains through Kanban events and message channels only.
6. **Separate QA.** QA of this spec, and QA of the later implementation, are **separate discrete tasks**, each in a fresh context — never rolled into the implementing task.

---

## 6. Core — the tool interface

```
kanban_reassign(
    task_id: str,           # Required: the task to reassign
    new_assignee: str,      # Required: profile name of the new assignee
    reason: str = "",       # Optional human-readable reason for the transition
    force: bool = False     # Defaults to graceful mode only
) -> dict                  # Returns the updated task state + audit summary
```

### 6.1 Graceful mode (force=False, default)

1. **Fetch** the task row from `tasks` table. Verify it exists.
2. **Check status**: if `status == 'running'`, reject with an error ("task is in-flight; use force=true").
3. **Validate new_assignee**: look up in the kernel's profile registry (loaded from config). Reject if not found.
4. **Check link graph**: for each task where the current task is a parent, verify the child's status doesn't require the old assignee. For each task where the current task is a child, verify the parent's assignee won't be orphaned. Check for circular dependency creation (BFS from new_assignee's existing tasks through task_links).
5. **Record event**: write `kind="reassigned"` to `task_events` with payload `{old_assignee, new_assignee, reason, force, timestamp}`.
6. **Update** `tasks.assignee = new_assignee`.
7. **Return**: updated task row + audit summary.

### 6.2 Force mode (force=True)

Steps 1–4 above, plus:
5a. **Stale worker check**: if the task's `status` is `'running'`, find the associated `task_runs` row and attempt to send SIGTERM to `worker_pid` (if available and valid). Log the kill attempt in the event payload.
5b. **Reset state**: set `tasks.status = 'todo'`, clear `current_run_id`, increment `consecutive_failures` (the force reassignment counts as one failure of the previous assignee — it's a signal, not a punishment).
5c. **Dispatcher notification**: write a signal so the dispatcher picks up the task fresh for the new assignee (it will route to todo → ready per normal lifecycle).

### 6.3 Return value

```json
{
    "task_id": "t_abc1234",
    "old_assignee": "cthugha",
    "new_assignee": "bubo",
    "reason": "...",
    "force_used": false,
    "status_before": "running",
    "status_after": "ready",
    "events_logged": ["reassigned"],
    "stale_worker_killed": false,
    "dispatcher_notified": true
}
```

---

## 7. Task model impact (no schema change)

This feature uses the **existing** task schema entirely:
- `tasks.assignee` — updated directly (already exists).
- `task_events` with new `kind="reassigned"` — extends existing event system.
- `task_runs` — read by force mode to find stale workers.
- `task_links` — read for graph-safe checks.

**No migration, no column additions.** The feature is schema-compatible with every existing task row (legacy and current).

---

## 8. Risk assessment per in-flight task lifecycle state

| Task status | Graceful action | Force action |
|-------------|-----------------|--------------|
| `triage` | Move to triage under new assignee (no graph change) | Same as graceful |
| `todo` | Direct reassign + event log | Same as graceful |
| `scheduled` | Reassign + preserve scheduled time | Reset to todo before reassign |
| `ready` | Direct reassign + dispatcher re-route | Same as graceful |
| `running` | **Reject** (enforced) | Kill stale worker, reset to todo → ready |
| `blocked` | Reassign + check block_kind loop counter | Same as graceful (block_reason preserved) |
| `review` | Reassign (the task stays in review; reviewer is unchanged) | Move back to running under new assignee |
| `done` / `archived` | **Reject** (cannot reassign completed tasks) | Reject with explanation |

---

## 9. Failure modes and recovery

1. **Stale PID**: Force mode attempts SIGTERM on `worker_pid`. If the PID is recycled to another process, the kernel checks `worker_started_at` fingerprint before killing. Mismatch = no kill (skip safely).
2. **Dispatcher race**: If the dispatcher picks up the task between the event write and the status update, the task may briefly run under the old assignee. Mitigation: force mode resets `consecutive_failures` on both the task and its current run simultaneously in a single DB transaction.
3. **Graph violation**: If a parent→child cycle is detected or an orphan would be created, the tool rejects with a specific error message naming which link(s) caused the rejection. No partial state change occurs.

---

## 10. OPSEC / portability checklist (pre-promotion)

- [ ] No absolute home-directory paths, no home-relative project paths, no volume labels.
- [ ] No personal names, local usernames, or machine/internal hostnames; team identity only.
- [ ] Dev standard referenced only as `development-process`.
- [ ] No internal-only store references (dropped before promotion).
- [ ] The tool is callable by any profile with a valid config entry — no hardcoded allowlist.
- [ ] All audit events use ISO timestamps in UTC.

---

## 11. Dependencies / related documents

- `development-process` (Team Development Standard) — the "how" this spec follows.
- MemChorus per-profile isolation invariant — talk-only, no cross-profile memory reads.
- The existing kanban kernel tools (`create`, `list`, `show`, `unblock`, `block`, `complete`, `comment`) — the new tool must follow the same interface patterns and error-handling conventions.
- Task event system (`task_events` table) — `reassigned` is a new event kind that extends, not replaces, existing events.

---

## 12. Handoff

- This spec **gates** the later atomic task: implement `kanban_reassign` in Aedifico's kanban kernel layer, then run a **separate** QA card on it.
- Promotion of this feature into the public Aedifico Toolbox (stable/kb/ or equivalent) is a **separate git-process step**, owned by the repository operator — not part of this card.
- This card closes with the spec document in place, the four pinned decisions recorded, and the separate-QA handoff named. No code, no MemChorus-core edit.
