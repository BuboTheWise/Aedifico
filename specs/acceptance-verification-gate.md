# Spec: Acceptance verification gate

**Type:** spec
**Date:** 2027-01-02
**Status:** approved for implementation
**Target:** `team-health/scripts/card_lint.py`, `verify_landing.py`, `qa_gate.py`, `scan_false_done.py`, `stable/team-dev-process/SKILL.md`, `stable/development-process/SKILL.md`

## Owner decisions (2027-01-02)

- PRs are not mandated. Direct push to the default branch after QA ACCEPT, or a PR, are both fine when real QA happened.
- Self-QA is fine: the same profile may QA its own work when QA is its own separate kanban task.
- The process must work on a single node. Any profile can do any step.
- Keep Aedifico's existing chain. Do not re-architect it.

## Root cause

On 2026-12-30 a batch of Opsis cards carried the exit rule `PR submitted = done; no merge gate`. That rule applies only to third-party upstream repos. `card_lint.py` passed most of those cards. QA cards reported failing tests and still completed. No landing or rework card followed. Cards with crashed runs were later closed by runs that delivered no commit. The card template did not match the linter.

## Objective

Keep the existing chain: implement, separate QA task, landing, verify. Add mechanical checks so a card cannot treat an open PR as done on an own repo, QA cannot pass with failures, and landing is valid only when GitHub shows the work on the default branch.

## Chain

1. **Implement** (`chain_step: implement`) — one coherent change. Exit requests review for the QA card.
2. **QA** (`chain_step: qa`) — separate kanban task, fresh context. Same profile allowed. Runs tests. Any failing test, or no recorded test evidence, is a send-back that creates a rework card. ACCEPT creates or releases the landing card.
3. **Landing** (`chain_step: landing`) — direct push or merged PR. Exit runs `verify_landing.py`.
4. **Verify** — `verify_landing.py` checks GitHub. `scan_false_done.py` re-checks recently completed cards.

Rework (`chain_step: rework`) returns to QA. The chain does not end at QA.

## Linter

`card_lint.py` requires: lint verdict, 4KB budget, `~/Projects/Aedifico`, `## Acceptance`, `repo:`, `issue:`, `repo_kind:`, `chain_step:`, and a matching `exit_check`. Own-repo cards that say `PR submitted = done` or `no merge gate` fail.

## Landing verifier

```bash
python3 team-health/scripts/verify_landing.py --repo OWNER/NAME --issue N
```

Own repo pass requires: a default-branch commit whose message references the issue, CI green on that commit (or no CI), and the issue closed. Direct push and merged PR both count. The verifier searches commits and PRs by issue reference, reads the issue timeline, and paginates default-branch history over `--since-days` (default 90). It does not stop at the last 30 commits.

Third-party pass requires our PR to be submitted, complete, CI not red, and linked on the card. The PR may stay open. Merge is not required. `scan_false_done.py` must not flag a third-party card because the PR is unmerged.

## QA gate

```bash
python3 team-health/scripts/qa_gate.py --handoff PATH --repo OWNER/NAME --issue N --parent TASK
```

`--apply` creates a missing rework or landing card through `scripts/aedifico card create` (positional title, lint-checked) and `hermes kanban link`. If the chain already has a landing card, `--apply` releases or reports that card and does not create a second one. No hand edits to the board database.

## False-done scan

```bash
python3 team-health/scripts/scan_false_done.py --db ~/.hermes/kanban.db
```

Read-only board scan. `--apply` comments and blocks through `hermes kanban`.

## Out of scope

- Mandating PRs on own repos
- Requiring a different QA profile
- Editing Hermes upstream or `~/.hermes/hermes-agent`

## OPSEC

No personal names, usernames, hostnames, home paths, or personal emails. Use `/home/<user>`.
