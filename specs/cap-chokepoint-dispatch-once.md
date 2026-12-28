# Spec: cap-chokepoint — resolve dispatch caps in `dispatch_once()`

**Type:** spec
**Author:** gpu-host
**Date:** 2026-12-16
**Target:** `hermes_cli/kanban_db_dispatch.py` — `dispatch_once()` (upstream `NousResearch/hermes-agent`; fork `BuboTheWise/hermes-agent`)
**Predecessor recon:** card `t_6fe61a5c`, verdict VALIDATED (artifacts: `README.md`, `repro_cap_leak.py`, `repro_output.txt` in the card attachments)
**Downstream:** FIX card `t_ac2c187a` → QA card → OPS card (PR)
**Spec card:** `t_bcc7b391`

## Objective

Close the per-profile cap leak: two same-profile kanban workers can spawn in one dispatch
pass because `dispatch_once()` defaults `max_in_progress_per_profile=None` (= unlimited) and
two of the four production entry points never pass the cap. Fix by making `dispatch_once()`
itself the single chokepoint that resolves the caps from config when the parameters are
`None`, so every present and future entry point is cap-aware.

## Background (verified, from recon `t_6fe61a5c`)

- `dispatch_once()` (`hermes_cli/kanban_db_dispatch.py`, ~L1810) accepts
  `max_in_progress=None`, `max_in_progress_per_profile=None`, `default_assignee=None` and
  passes them through to `_dispatch_once_locked()` untouched. `None` per-profile cap = unlimited.
- Entry-point table (verified against the live checkout; harness = `repro_cap_leak.py`):

| Entry point | Location | Global cap | Per-profile cap |
|---|---|---|---|
| Dashboard "Nudge dispatcher" `POST /dispatch` | `plugins/kanban/dashboard/plugin_api.py` — `dispatch()` (~L1317–1321) | ❌ omitted | ❌ omitted |
| Standalone daemon `run_daemon()` | `hermes_cli/kanban_db_dispatch.py` (~L2666, call site ~L2703–2709) | ✅ resolved per tick | ❌ omitted |
| Embedded gateway tick | `gateway/kanban_watchers_dispatcher.py:295` | ✅ | ✅ |
| CLI `hermes kanban dispatch` | `hermes_cli/kanban_ops.py:85` | ✅ | ✅ |

- Harness differential (dry-run, scratch DB, two ready cards for one assignee, nothing running):
  nudge-args → `spawned=2, capped=0`; tick-args and CLI-args (cap=1) → `spawned=1, capped=1`.
- Live incident signature (2026-12-15 05:13:24): two same-profile cards claimed+spawned in the
  same second by the gateway process, zero `skipped_per_profile_capped` telemetry — consistent
  with a `cap=None` pass (reclaim followed by an in-process nudge).
- Related upstream issue #140497: same symptom; its counter key-mismatch hypothesis no longer
  fires on HEAD (harness modes B/C prove enforcement works when the cap is passed). This fix
  covers the entry-point omission, which no open upstream issue names.
- Resolver patterns already in the dispatch module: `resolve_max_in_progress()` (~L1707),
  `configured_max_in_progress()` (~L1717, lazy `load_config_readonly` import inside the
  function body, try/except, positive-int validation). CLI equivalent: `kanban_ops.py` reads
  `kanban.default_assignee`, `kanban.max_in_progress_per_profile`, `kanban.max_in_progress`,
  `kanban.max_spawn` (L61–84). No per-profile resolver helper exists in the dispatch module yet.

## Design decision

**Chosen: single chokepoint in `dispatch_once()`.** The FIX card implements this approach.

At the top of `dispatch_once()`, before `_locked_tick()`:

```python
if max_in_progress is None:
    max_in_progress = resolve_max_in_progress(configured_max_in_progress())
if max_in_progress_per_profile is None:
    max_in_progress_per_profile = configured_max_in_progress_per_profile()  # new helper
if default_assignee is None:
    default_assignee = configured_default_assignee()                        # new helper
```

where the two new helpers mirror `configured_max_in_progress()` (~L1717) exactly: lazy
`from hermes_cli.config import load_config_readonly` inside the function body, try/except
fail-open to `None`, and `_positive_int(raw, None)` validation for the cap (same as the CLI at
`kanban_ops.py`). `configured_default_assignee()` mirrors the CLI read at `kanban_ops.py:68`
(`(raw or "").strip() or None`).

**Precedence rule (binding):** an explicitly passed parameter always wins; the chokepoint only
fills `None`. This is what guarantees zero behavior change for entry points that already pass
caps (embedded tick, CLI, daemon-global-cap) — verified by harness modes B/C before the fix and
required to stay green after.

**Why the chokepoint, not the call-site fallback:**
1. **No import-cycle wall (verified, not assumed).** `configured_max_in_progress()` already
   lazy-imports `hermes_cli.config` from inside the dispatch module — the pattern is proven
   cycle-safe in-module. The new helpers copy it verbatim, so no new module-level import is
   added to `hermes_cli/kanban_db_dispatch.py` or `plugins/kanban/dashboard/plugin_api.py`.
2. **Covers all entry points, present and future.** Call-site fixes patch only the two known
   offenders and leave every future caller exposed to the same `None = unlimited` default
   (upstream has precedent for new dispatch entry points: #78123 review-dispatch bypass).
3. **Smaller diff.** One file changed (dispatch module) plus test files; `plugin_api.py` is
   untouched — the nudge endpoint is fixed transitively, so it cannot later drift out of sync
   with the resolver.
4. **Matches existing intent.** `run_daemon`'s docstring already states "the standalone daemon
   must not be the one uncapped entry point," and `kanban_ops.py` says it honors the `kanban.*`
   keys "with the same semantics as the gateway dispatch path." The chokepoint generalizes that
   intent to all paths.

**Fallback (recorded, NOT chosen):** if — and only if — the FIX card hits a *demonstrated*
import-cycle wall (an ImportError on the dashboard plugin path, not a prediction), resolve at
the two call sites instead: `plugins/kanban/dashboard/plugin_api.py` `dispatch()` (pass both
caps + `default_assignee`, resolved via the `kbd` helpers) and `run_daemon()` call site
(~L2703–2709, add the per-profile + `default_assignee` resolution). Evidence required to take
the fallback: the failing import, pasted into the FIX card.

## Scope fence

**Allowed files (FIX card may touch only these):**
- `hermes_cli/kanban_db_dispatch.py` — chokepoint + the two new helper functions (≈10–15 lines).
- `tests/hermes_cli/test_kanban_per_profile_cap.py` — primary cap tests (may add chokepoint cases).
- `tests/hermes_cli/test_kanban_default_assignee.py`, `tests/hermes_cli/test_kanban_host_cap.py`,
  `tests/hermes_cli/test_kanban_memory_guard.py`, `tests/hermes_cli/test_kanban_cli_dispatch_passthrough.py`
  — only where a bare suite run breaks a call that now resolves caps from config (fix = pass an
  explicit cap or stub the resolver; no behavior edits).

**At most, fallback only:** `plugins/kanban/dashboard/plugin_api.py` (see fallback above).

**Not in scope (any change = STOP + report):**
- No config schema change: the keys `kanban.max_in_progress_per_profile`,
  `kanban.max_in_progress`, `kanban.default_assignee` are already read by the CLI path — the
  chokepoint reuses them; no new keys, no `config.yaml`/`config.py` edits.
- No behavior change for entry points that already pass caps (embedded tick, CLI, daemon-global).
- No edits to `gateway/kanban_watchers_dispatcher.py`, `hermes_cli/kanban_ops.py`,
  `hermes_cli/config.py`, or `evals/`.
- No gateway restart, no live-board mutation, no daemon process change.
- No live edits in `~/.hermes/hermes-agent` (read-only reference); work happens in a fork clone.

## Test matrix (4 entry points × {cap enforced, cap absent})

Harness: `repro_cap_leak.py` (recon card `t_6fe61a5c`) run against the FIX worktree
(harness `CHECKOUT` constant must point at the worktree; dry-run, scratch DB copy, no live
board mutation). Add a fourth mode **D (daemon args)**: the exact `run_daemon` call-site args —
`dry_run=True, max_spawn=8, max_in_progress=1` (global cap resolved, per-profile omitted).

| Mode | Entry point | Args | Before fix | After fix (required) |
|---|---|---|---|---|
| A | nudge (cap absent) | `dry_run=True, max_spawn=8` | `spawned=2, capped=0` | **`spawned=1, capped=1`** |
| A′ | nudge (cap enforced) | A + `max_in_progress_per_profile=1` | `spawned=1, capped=1` | `spawned=1, capped=1` (unchanged) |
| B | embedded tick (cap enforced) | `dry_run=True, max_spawn=8, max_in_progress_per_profile=1` | `spawned=1, capped=1` | `spawned=1, capped=1` (unchanged) |
| B₀ | embedded tick (cap absent) | `dry_run=True, max_spawn=8` | `spawned=2, capped=0` | **`spawned=1, capped=1`** |
| C | CLI (cap enforced, from config) | C-args with cap=1 | `spawned=1, capped=1` | `spawned=1, capped=1` (unchanged) |
| C₀ | CLI (cap absent) | C-args without caps | `spawned=2, capped=0` | **`spawned=1, capped=1`** |
| D | daemon (per-profile absent) | `dry_run=True, max_spawn=8, max_in_progress=1` | `spawned=2, capped=0` | **`spawned=1, capped=1`** |
| D′ | daemon (cap enforced) | D + `max_in_progress_per_profile=1` | `spawned=1, capped=1` | `spawned=1, capped=1` (unchanged) |

(`capped` = `skipped_per_profile_capped`.) The binding flips are A, B₀, C₀, D: every
`cap=None` path must end at `spawned=1, capped=1`; the four cap-enforced rows must stay green
(regression guard).

**Plus, bare suite run (no `-k` masking):** `test_kanban_per_profile_cap.py`,
`test_kanban_default_assignee.py`, `test_kanban_host_cap.py`, `test_kanban_memory_guard.py`,
`test_kanban_cli_dispatch_passthrough.py` — all pass, exit 0.

## Acceptance criteria (QA card — verbatim-checkable)

Run from the FIX worktree (fork clone of `BuboTheWise/hermes-agent`, branch
`fix/kanban-dispatch-cap-chokepoint`):

1. **Remote:** `git remote get-url origin` → `https://github.com/BuboTheWise/hermes-agent.git`
2. **Author:** `git log -1 --format='%an <%ae>'` → `BuboTheWise <bubo.the.wise@gmail.com>`
3. **Harness flips:** harness output (per matrix) contains all four rows:
   `A … spawned=1 … skipped_per_profile_capped=1`, `D … spawned=1 … skipped_per_profile_capped=1`,
   `B … spawned=1 … skipped_per_profile_capped=1`, `C … spawned=1 … skipped_per_profile_capped=1`
   — and the verdict line is the CONFIRMED-flip form (no "PATTERN NOT REPRODUCED").
4. **Suite green:** the five named test modules run bare → exit 0, zero failures (paste counts).
5. **File fence:** `git diff main...HEAD --name-only` ⊆ {`hermes_cli/kanban_db_dispatch.py`,
   `tests/hermes_cli/test_kanban_per_profile_cap.py`, `tests/hermes_cli/test_kanban_default_assignee.py`,
   `tests/hermes_cli/test_kanban_host_cap.py`, `tests/hermes_cli/test_kanban_memory_guard.py`,
   `tests/hermes_cli/test_kanban_cli_dispatch_passthrough.py`,
   `plugins/kanban/dashboard/plugin_api.py`} — and `plugin_api.py` appears **only** if the
   fallback approach was taken (with the import-cycle evidence pasted on the FIX card).
6. **OPSEC:** `git diff main...HEAD | grep -cE '/home/[a-z]'` → `0`.
7. **PR state (OPS card):** PR open on `NousResearch/hermes-agent` from the fork branch;
   `gh pr view <n> --json state,headRefName,body` shows `OPEN`; body references `#140497` and
   contains the harness before/after table; CI green on the PR (checks passed). Done-state is
   **open PR + green CI** — maintainer merge is NOT required.

## PR requirements (OPS card)

- Identity: `BuboTheWise` (fork `BuboTheWise/hermes-agent` → `NousResearch/hermes-agent`).
- `gh` CLI only; **PR body from a file** (`gh pr create ... --body-file <file>` — never inline
  shell args, no quoting hazards).
- Body must: reference `#140497` (this is the entry-point-omission follow-up; its counter
  sub-bug is fixed on HEAD); include the differential harness evidence (before/after table per
  the test matrix); state the chokepoint approach + precedence rule from this spec.
- OPSEC: no `/home/<user>` paths, no personal names in the PR (branch, body, commits).
- Prior PR conventions: #162008, #161279 (same fork→upstream flow).
- Done-state: open PR + green CI. No merge wait, no gateway restart, no live-board changes.

## Risks / known trade-offs

- **Config now applies to every `dispatch_once()` caller**, including test fixtures that call
  without caps. Where a test intends "uncapped," it must pass an explicit cap or stub the
  resolver — only within the named test files; any breakage outside them = STOP + report
  (FIX card rule), not a side-quest edit.
- **Global-cap semantics:** a `max_in_progress=None` path (nudge) moves from "unlimited" to
  "config, else memory-derived default" (`resolve_max_in_progress(configured_max_in_progress())`)
  — identical to what the daemon and CLI already do per tick. Intended; that is half of the fix.
- The per-profile helper has **no** memory-derived fallback (unset → `None` → unlimited per
  profile), matching the CLI's `_positive_int(..., None)` behavior — only the operator-configured
  cap is enforced.

## Verification (this SPEC card)

1. Spec committed + pushed to `Aedifico` `origin/main`, author `BuboTheWise`, path-scoped commit
   (only this file). Paste: `git log -1 --format='%H %an' origin/main` (Aedifico).
2. OPSEC gate on the file: `git grep -lE '/home/[a-z]' specs/cap-chokepoint-dispatch-once.md` → empty.
3. Coverage check: chokepoint decision + rationale ✓, scope fence ✓, 4×2 test matrix ✓,
   QA acceptance criteria ✓, PR requirements ✓.
