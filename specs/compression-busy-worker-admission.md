# Compression-busy Worker Admission — Spec

**Status:** DRAFT v2 2026-12-31 (tenant revision) · **Spec owner:** cthugha · **Fix owner:** bubo / nyarlathotep · **QA gate:** cthugha
**Scope:** hermes-agent (two upstream PRs) + Aedifico docs + optional per-box tuning (local)
**Live base (evidence only, not a rubric):** hermes-agent v1.1.2 (detached `d8778557d32`)

## Tenants (govern every fix in this spec)

1. **One hard number: the floor.** The only assumption Aedifico makes about the environment is the
   core tool's *minimum* context floor (Hermes' own ~64K minimum, `agent/compaction/policy.py:15`).
   Below it the tool cannot run; above it anything is legitimate. That is the entire rubric.
2. **The environment is unpredictable.** Hardware, model, context window, and team disposition are
   never assumed — the team is disparate and third-party use is unknown. No per-box numbers in code,
   spec, or process (team-dev-process §Agnosticism: no hardware classes in tracked artifacts).
3. **Introspect and adapt.** Aedifico reads the window a box actually reports and the behaviour it
   actually exhibits, and adapts — the same pattern as MemChorus detection ("heavily leveraged when
   present, a clean floor when absent"). Per-box tuning (config, systemd drop-ins) stays local:
   documented, never mandated.
4. **Fixes must be window-independent.** A correct fix holds at 65K, at 81920, and at anything in
   between — on any hardware, any team — with zero retuning. A fix that only holds at one window
   is a hack, not a fix.

## Problem
A managed kanban worker whose turn collides with an in-flight context compression books
`owner admission settled failed` → charges the unblock breaker → the task re-blocks at
`consecutive_failures=2` (or `gave_up` at cf≥3). Below the 512K window, `policy.py` floors the
trigger ratio, so smaller windows compress **more often**; a one-shot managed worker on any such
window hits the collision routinely, not as an edge case.

**Evidence (board `~/.hermes/kanban.db`, 2026-12-30):**
- `task_events`: **crashed=582**, worker_lost=279, blocked=272, gave_up=257, timed_out=52.
- Daily `crashed` (recent): Dec 30 = **45** (peak), Dec 29 = 31, Dec 28 = 17, Dec 27 = 29. Steady since ~Dec 17.
- Live victims: t_bc380424 (running, cf=1 — the #253 MemChorus impl), t_5f061e03 / t_8165afc4 /
  t_89e126db (blocked, cf=2), t_92b2538f (done, cf=3 → gave_up).
- Gateway log 12/30 15:05–19:29: dispatcher "stuck" warnings, ready queue non-empty for up to
  **41 consecutive ticks** with 0 workers spawned — correlates with zombie reaps + compression rejections.

## Root cause (two confirmed sites)
1. **`agent/conversation_loop.py:1186-1196`** — when a turn arrives mid-compression the loop returns a
   SOFT deferral — *"Context compression is already running for this session. Please retry in a
   moment — your next message will be processed once the concurrent compression finishes."* — via
   `_partial_turn_result(..., failed=False, compression_deferred=True)`. That contract assumes an
   **interactive** resend (a human, or the gateway, retries "in a moment").
2. **`hermes_cli/kanban_owner_recovery.py:215-217`** (`owner_attempt_note`) and the adjacent booking path
   treat a non-committed turn as `terminal`/`failed`. A `compression_deferred` turn (never committed a
   final result) is booked `owner admission settled failed` and **charged to the breaker**, even though it
   is a transient "retry in a moment", not a real fault. `apply_attempt_note` (line 227+) is explicit: the
   turn "never finished, so it books as a crash and charges the breaker." A transient admission class
   already exists ("…settled interrupted" — `tests/hermes_cli/test_kanban_managed_worker_loss.py:210`,
   `test_kanban_owner_receipt_reclaim.py:222`); compression-busy is simply not mapped into it. `hermes_cli/`
   contains **zero** `compression_deferred` handling today.

## Why this is an Aedifico mission
Upstream writes the "retry in a moment" contract for interactive sessions on high-context, fast models,
where a one-shot worker almost never catches the compression window. On *any* window below the floor-
regime threshold, compression is frequent, and one-shot managed workers hit it constantly and read the
soft deferral as a hard failure. The mismatch is not "self-hosted hardware" as a category — it is *an
environment we cannot predict* (Tenant 2). The fix must therefore be window-independent (Tenant 4),
not a retune for one box.

## Fix
- **F1 [PR-1] Worker transient admission (window-independent).** Map a `compression_deferred` turn into
  the managed-worker path's existing **transient** admission class: breaker-exempt, requeue with short
  backoff (or wait for the compression lock to clear), and do **not** book `owner admission settled failed`.
  - Sites: `hermes_cli/kanban_owner_recovery.py` + `hermes_cli/kanban_worker_client.py`.
  - `conversation_loop.py:1186-1196` keeps deferring (interactive behaviour unchanged). The change is in
    how the managed-worker admission path reads `compression_deferred`.
  - Do **not** hand-edit `~/.hermes/hermes-agent` (remember-thee). Work in `~/Projects/hermes-agent`,
    branch, test, and **open a PR upstream** (BuboTheWise, OPSEC-clean diff).
- **F2 [PR-2] Honest surfacing (window-independent).** `agent/error_surface.py`: give the compression
  deferral its own class (`compression_busy`, `retryable: true`) instead of the `stream_drop` fragment
  fallback that reports `retryable: false`. Today `_STREAM_DROP_FRAGMENTS` (`error_surface.py:74`)
  contains no compression text at all, so deferred turns are misclassified through the fallback.
- **F3 [optional, LOCAL] Per-box tuning — not Aedifico core.** On a specific box you *may* raise
  `compression.threshold` above the policy floor and/or raise `protect_last_n` to cut collision frequency
  on that box. Note the knob range is window-dependent: below a 512K window the ratio is floored at 0.75
  and capped at 0.85 by `policy.py`, so any setting must be introspected against the window actually in
  play (Tenant 3). F3 is documentation, not a fix; it does not gate F1/F2.

## Acceptance criteria (gate for IMPL)
- **F1:** A managed kanban worker whose turn collides with an in-flight compression is **not** booked
  `owner admission settled failed`; it is requeued (breaker-exempt) and **succeeds on retry**.
- **F1:** `consecutive_failures` does **not** increment for a `compression_deferred` turn.
- **F1:** `conversation_loop.py:1186-1196` still defers (interactive sessions unchanged).
- **F1:** `kanban_owner_recovery.py:215-217` and the booking path route `compression_deferred` → transient,
  not terminal.
- **F2:** a compression-deferred turn surfaces as `compression_busy` / `retryable: true`, not
  `stream_drop` / `retryable: false`.
- **Test (F1)**, modeled on `test_kanban_managed_worker_loss.py:210` + `test_kanban_owner_receipt_reclaim.py:222`:
  seed an in-flight compression, drive one managed-worker turn, assert (a) transient admission (not
  terminal), (b) no breaker charge, (c) requeue succeeds. Run on the project venv (Python 3.14.9 / pytest 9.2.0).
- **F3 (optional):** if applied on a box, compression-event frequency drops (measure via
  `~/.hermes/logs/gateway.log` over a comparable window).
- **OPSEC:** no agent names, private paths, or email domains in either PR diff or commit trailer;
  identity `BuboTheWise` only.
- **CI:** green (CI failure = QA failure).

## Out of scope (this cycle)
- Choosing or raising the context window (hardware / model choice) — introspected, never set by Aedifico.
- Rewriting the compression engine — the deferral→terminal booking is the bug, not the engine.
- Touching `~/.hermes/hermes-agent` directly (remember-thee rule).

## Cards (decomposition)
- **S** — this spec (cthugha).
- **F1 [FIX/hermes]** upstream PR: `compression_deferred` → transient admission (hermes_cli) — bubo / nyarlathotep.
- **F2 [FIX/hermes]** upstream PR: compression-defer as own retryable error class (error_surface) — bubo / nyarlathotep.
- **F3 [CONFIG, optional]** per-box tuning documentation — local, not an Aedifico mandate.
- **QA** — cthugha gate on F1 + F2 (tests above); F3 effect optional observation.
- **SYNC** — propagate the updated Aedifico spec to all profiles, byte-identical (hash parity check).
