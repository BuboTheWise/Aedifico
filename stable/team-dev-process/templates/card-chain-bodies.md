# Card Chain Bodies Template v0.1.9

This template encodes the atomic card pattern used across all Hermes profile cards on this project. It ensures every card meets the [development-process](../../development-process/SKILL.md) and [team-dev-process](../SKILL.md) standards without reinventing the wheel.

## Pattern

Every atomic card should contain these elements:

1. **Objective** — What work is being done? (single sentence, verifiable from a diff or command output)
2. **Success Criteria** — How do we know it's done? (checkable condition)
3. **Required Testing** — How will the team verify it works? (tests to run, where and when)
4. **Verification Steps** — What must be pasted on the card before closing? (real output from tools)
5. **exit_check** — required: the card must end in exactly one terminal board call — `kanban_complete` (with structured handoff), `kanban_block` (with reason), or `kanban_request_review`. A worker exiting without a terminal call leaves the card in limbo (no state transition, no downstream release) — the #1 churn source on the board (30-day audit FM3: rc=1-no-terminal-call, 58.1h/72 tasks; QA gap §8.3). The auto-block watchdog (idle → block) is dispatcher-side and tracked upstream separately — a safety net, not a substitute for the worker's own terminal call.

**Body budget (QA gap §8.1):** the whole card body must stay **under 4KB (4096 bytes)**. Long specs, full diffs, and extended context go to **attachments or child cards — never inline**. A card whose body exceeds 4KB is a decomposition defect — split it or move the bulk to an attachment before dispatch. The team-health DWR measures per-card `body_bytes` so the 30-day audit can mechanically verify "average card body < 4KB" (see [development-process](../../development-process/SKILL.md), v0.5.9).

## Example Card Body

```markdown
### Objective

<single sentence describing the exact change>

### Success Criteria

<checkable condition: git status clean, test green, or verified behavior>

### Required Testing

- Run `<test-command>` in `<working-directory>`
- Check that output contains `<expected-output-pattern>`
- Verify no regressions in adjacent code paths by running `<adjacent-test-command>`

### Verification Steps

Paste on the card before closing:

```bash
$ git status --porcelain
<empty output>

$ <test-command>
<actual output showing success>
```

### exit_check (required)

Card ends in exactly one terminal board call — `kanban_complete` (with structured handoff) / `kanban_block` (with reason) / `kanban_request_review`. No terminal call = the card is not done and the card is not closed.
```

## Chain shapes (v0.1.9 — team-dev-process v0.1.41)

Two recurring chains, both recovered same-day from 2× context-wall deaths (anchors t_60c08272, t_f83ceda9, 2026-12-27):

**Defect-group chain** (REWORK wave: N defects from one QA report): one card per defect group, parent-chained sequentially when cards touch the same files; chain tail gates the QA card. Card i's body names only its defect group + its verdict line; cross-cutting context lives in the chain manifest on the superseded monolith's completion summary, not in each body.

**PR review remediation chain** (external CHANGES_REQUESTED + open questions): (1) triage — read-only, review items → enumerated checklist (fix / decline+reason / needs-user); (2) address the checklist on a branch; (3) verify + reply — API readback evidence, reply to each reviewer. Never one monolith: fetch+fix+test+push+reply in a single pass is the exact shape that dies 2× on context.

Every body in every chain: line 1 = `lint: N coherent change(s), ~M k tokens ...` verdict, whole body < 4096 bytes, checked with `team-health/scripts/card_lint.py` before `hermes kanban create --body-file`.

## Template Usage

Copy this structure into your new card. Replace each section's content with what applies to your specific task. Keep it minimal — every word should serve verification or clarity — and keep the whole body under 4KB (see body budget above).
