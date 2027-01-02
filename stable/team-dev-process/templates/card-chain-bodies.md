# Card Chain Bodies Template v0.1.11

This template matches `team-health/scripts/card_lint.py` exactly. A body that follows the example below passes the linter. A body that omits a required line fails.

## Required lines (linter)

Every development card body must contain all of the following:

1. Line 1: `lint: PASS — 1 coherent change ...` (or `lint: 1 coherent change ...`)
2. A repository path reference: `~/Projects/Aedifico`
3. `repo: owner/name`
4. `issue: N`
5. `repo_kind: own` or `repo_kind: third-party`
6. `chain_step: implement` or `qa` or `landing` or `rework`
7. A `## Acceptance` section
8. An `exit_check` whose next step matches `chain_step`:
   - `implement` or `rework` → names the QA card or `kanban_request_review`
   - `qa` → names landing or rework / send-back
   - `landing` → names `verify_landing.py`
9. Body under 4096 bytes
10. Own-repo cards must not say `PR submitted = done`, `no merge gate`, or treat an open PR as done

## Standard chain

```
implement → qa → landing → verify_landing.py
                 ↘ rework → qa
```

QA is a separate kanban task. The same profile may run QA. Direct push to the default branch or a merged PR are both valid landings on an own repo, after QA ACCEPT. Third-party cards set `repo_kind: third-party`; an open PR with green CI remains their done state.

## Example Card Body

```markdown
lint: PASS — 1 coherent change, body <4KB, ~/Projects/Aedifico

repo: BuboTheWise/Aedifico
issue: 25
repo_kind: own
chain_step: implement
type: FIX

### Objective

<single sentence describing the exact change>

## Acceptance

- <one checkable condition>

### Required Testing

- Run `<test-command>` in `<working-directory>`

### Verification Steps

Paste the test command and its exit status on the card before closing.

### exit_check (required)

End with `kanban_request_review` so the separate QA card can run. Do not close the chain here.
```

## QA card exit_check

```markdown
chain_step: qa
### exit_check (required)
If any test failed or no test evidence was recorded, send-back and create a rework card.
If QA ACCEPT, create or release the landing card.
```

## Landing card exit_check

```markdown
chain_step: landing
### exit_check (required)
Run `python3 team-health/scripts/verify_landing.py --repo <owner>/<name> --issue <n>`.
Complete only on exit 0.
```

## Chain shapes

**Defect-group chain:** one card per defect group, parent-chained when cards touch the same files; chain tail gates the QA card.

**PR review remediation chain:** triage → address → verify + reply.

Every body: line 1 lint verdict, whole body < 4096 bytes. Create the card with `python3 scripts/aedifico card create "<title>" --body-file CARD.md` (same flags as `hermes kanban create`). The wrapper refuses a development card that fails `card_lint.py`. Do not call `hermes kanban create` directly for development cards.
