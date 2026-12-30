# Review: Worker self-healing spec

**Type:** spec review and proposed corrections
**Date:** 2026-12-30
**Reviews:** [self-healing.md](self-healing.md) at commit `ce87c34b`
**Sources:** Hermes upstream `hermes_cli/kanban_db.py` and `hermes_cli/kanban_db_dispatch.py`, checked on 2026-12-30. The implementation must verify these against the installed Hermes version before enabling writes.

The goal is sound. As written, however, the spec leaves overlapping cases to the implementer, and it would retry failures that Hermes deliberately stopped. Fold the following rules into `self-healing.md` before registering the cron job with writes enabled. Start with a dry run.

## 1. Select only tasks the dispatcher stopped

The repeated-identical-failure signal does not restrict `tasks.status`. A task that failed twice and later completed, or a task that is running again, can still match historical runs. Directly setting its status to `ready` could restart finished work or duplicate a running worker.

- Only consider tasks whose current status is `blocked`. Leave `todo`, `ready`, `running`, `review`, `triage`, `done`, and `archived` tasks unchanged.
- `gave_up` is a run outcome and a `task_events` kind in Hermes; the tripped task itself is `blocked`.
- Require a `gave_up` event newer than the task's latest `unblocked` event, with no later explicit `blocked` event.
- Use that event to detect the breaker instead of comparing only with `DEFAULT_FAILURE_LIMIT`. Hermes resolves the limit from `tasks.max_retries`, then `kanban.failure_limit`, then the default. A forced trip can also block below the normal limit.
- Skip tasks with an active run or claim. Re-read the task and its latest event immediately before writing, and skip it if anything changed.
- Repeated failures before the breaker trips may still be reported as evidence, but leave recovery to the dispatcher.

## 2. Protect deliberate blocks first

The detection table calls a judgment block any block with a substantive worker-authored reason. It does not say which field stores that reason or which classification wins when several rows match.

Evaluate these exclusions before matching any error text:

1. An explicit worker block. Hermes records it as a `blocked` event in `task_events`. `_has_sticky_block` treats the latest `blocked` or `unblocked` event being `blocked` as a hold for an operator.
2. A current block recorded with `needs_input`, `capability`, or `dependency`. Use the latest block event, because `tasks.block_kind` is preserved after an unblock and can describe an earlier block. If the task is blocked and has no current `gave_up` event, leave it unchanged.
3. A `gave_up` event whose payload has `"sticky": true`. Hermes uses this for terminal provider errors (such as revoked credentials or a missing model), protocol violations, and waves of the same error across several tasks.

The five-task incident could itself have been a same-error wave. Whether the live board marked those tasks sticky was not checked for this review. Before implementing, inspect a read-only copy of the board to see how those incidents are recorded. If a systemic compression wave cannot be recovered under this rule, define one narrow, automatic exception for that exact case. Continue to hold every explicit worker block and every `terminal_provider: true` event.

`block_kind` survives an unblock. Do not clear or reset `block_kind` or `block_recurrences`.

## 3. Retry only known transient failures

Remediation step 1 treats unknown `crash` as infrastructure. Every unknown crash can therefore be retried three times. The regexes also overlap: an Ollama error, a connection refusal with a timeout, or a compression deferral can match more than one row.

Apply the first matching class in this order:

1. `compression`: `Context compression is already running`, `compression.*lock`, or `turn deferred`.
2. `endpoint`: `connection refused` or `timeout.*endpoint`. Probe the assigned profile's endpoint. The broad `ollama.*error` match should only be retried if the specific error is a known transient one.
3. `timeout`: `timed_out` or `timeout`. Retry at most once per task, then escalate, because a task that repeatedly exceeds its runtime usually needs to be split. Leave context-window failures to the existing `aedifico-context-crash-recut` job.
4. Everything else, including an empty error: escalate without reclaiming.

Take the error from the current `gave_up` event, which preserves it. Use `tasks.last_failure_error` only as a fallback.

## 4. Unblock through Hermes and preserve dependencies

The spec says to set status to `ready`. Hermes `_landing_status_after_parents` sends a task to `todo` if any parent is unfinished. `unblock_task` also restores `review` when the task stopped during review, resets `consecutive_failures`, clears `last_failure_error`, and records an `unblocked` event.

- Use `hermes kanban unblock <id> --reason ...`, as `reclaim_blocked.py` does. That command is orchestrator-only, so run this job on the orchestrator.
- Re-read the resulting status for the log. If the command fails, leave the task for the next run and record the failure.
- Restore the corrupted reset instruction. In the reviewed commit, both the incident line and remediation step 1 contain `***` instead of the counter value and the closing backtick. The intended new value is `consecutive_failures` reset to zero.
- Coordinate with the existing `blocked-task-reclaimer`, which runs every 30 minutes. It can also unblock a blocked task with parents all done when `block_kind` is NULL, `dependency`, or `transient`. Decide which job owns dispatcher-tripped tasks, otherwise that job can bypass this budget.

## 5. Define and persist the retry budget

The budget is three reclaims per profile and signature in 24 hours. If each reclaimed task counts separately, five tasks blocked by the same compression failure would produce only three recoveries. One repeatedly failing task could also consume the budget for all the others. The spec does not say where the count is stored.

Proposed accounting:

- Apply the limit per task as well as per profile: at most one automatic reclaim per task for timeouts, and at most three for compression or endpoint failures, until that task completes successfully.
- Raise the per-profile limit for the recognized compression deferral to five task reclaims in 24 hours, enough to cover the recorded incident. Keep three for other recoverable signatures.
- Record each recovery intent in `task_comments` with a fixed author, signature, and triggering event id before unblocking. Use `task_comments.created_at` for the time window. On startup, reconcile intent records against the task's `unblocked` events. Never reclaim twice for the same triggering event.
- If a task fails again after its automatic reclaims, escalate and leave it blocked until a human resolves the escalation.

The implementer can keep the original limit of three instead, but the spec should then state that only three of five affected tasks recover in 24 hours.

## 6. Make escalation durable and prevent loops

- `team-health/SKILL.md` names the existing log `<team-health>/evidence/breaker.log`; this spec names `team-health/reports/breaker.log`. Use the existing location or explicitly migrate both readers.
- Give each escalation card a stable key for profile and signature. Do not create another while that card is unresolved, including when the failing endpoint is probed again on the next run.
- Exclude `[HEALTH]` cards from automatic reclaim. Assign or hold escalations so they do not simply dispatch back to the failing profile.
- Keep an exhausted incident stopped until a human re-arms it or the affected tasks complete. Define what happens when the 24-hour window expires.
- `team-health/SKILL.md` currently says health only emits evidence and opens comments or cards. If this spec adds board writes, update that rule to name this bounded exception.

## 7. Cover the hours when the incident happened

The incident ran from 00:38 to 08:24. The spec allows hourly checks only during "dispatch hours", which it does not define. The existing registry already runs `blocked-task-reclaimer` around the clock and `fleet-probe-overnight` during the night. Run the new job around the clock in no-agent script mode, offset from the existing reclaimer, and check the cron budget rules in `stable/team-cron-registry/SKILL.md`. Hold recovery when the host is under the memory pressure described in [worker-host-resource-guardrails.md](worker-host-resource-guardrails.md).

## Additional tests

1. A completed task and a running task, each with two matching failures in the last 24 hours, remain unchanged.
2. A worker-blocked `needs_input` task with an old compression error remains blocked.
3. A sticky terminal-provider failure and an unknown crash are escalated and remain blocked.
4. A five-task compression incident follows the documented budget, and a second run over unchanged state changes nothing.
5. A task with an unfinished parent becomes `todo`; a task stopped during review returns to `review`.
6. A crash after recording or performing a reclaim does not exceed the budget on the next run. Specify the write order and test both power-loss points.
7. Repeated runs against a dead endpoint create only one escalation card.
8. The original incident fixture recovers within the configured limits.
