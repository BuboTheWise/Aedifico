# Acceptance gate process

This keeps Aedifico's existing card chain and adds GitHub checks at QA and landing.

Owner decisions: PRs are optional on own repos. The same profile may QA its own work if QA is a separate task. The chain must work on one node.

## Diagram

```d2
direction: right

implement: Implement card {
  shape: rectangle
}
qa: QA card {
  shape: rectangle
}
landing: Landing card {
  shape: rectangle
}
verify: verify_landing.py {
  shape: rectangle
}
rework: Rework card {
  shape: rectangle
}

implement -> qa: kanban_request_review
qa -> landing: QA ACCEPT
qa -> rework: failing tests or no evidence
rework -> qa: kanban_request_review
landing -> verify: exit_check
verify -> landing: exit 0 then complete
```

## Steps

1. Author the implement card from `templates/card-chain-bodies.md`. Lint it with `card_lint.py`. Create it with `hermes kanban create`.
2. The implementer finishes and requests review. The dispatcher promotes the separate QA card.
3. QA runs the tests. `qa_gate.py` reads the handoff.
   - Failures or missing evidence: send-back, create a rework card, link it, QA again.
   - ACCEPT: create or release the landing card.
4. Landing puts the change on the default branch by direct push or merged PR, then runs `verify_landing.py`.
5. The orchestrator or self-heal runs `scan_false_done.py` over recently completed cards.

## Commands

```bash
python3 team-health/scripts/card_lint.py CARD.md
python3 team-health/scripts/qa_gate.py --handoff HANDOFF.txt --repo OWNER/NAME --issue N --parent TASK
python3 team-health/scripts/verify_landing.py --repo OWNER/NAME --issue N
python3 team-health/scripts/scan_false_done.py --db ~/.hermes/kanban.db
```

## Deploy on the orchestrator

Service binds, if any, default to `0.0.0.0`. Do not edit `~/.hermes/hermes-agent`.

1. Pull the canonical clone:

```bash
cd ~/Projects/Aedifico
git fetch origin main
git checkout main
git pull origin main
```

2. Sync skills to every profile and check hash parity:

```bash
for p in <PROFILE>; do
  rsync -a --delete --exclude=state.json --exclude='*.lock' --exclude='*.bak*' \
    ~/Projects/Aedifico/stable/team-dev-process/ \
    ~/.hermes/profiles/$p/skills/aedifico/team-dev-process/
  rsync -a --delete \
    ~/Projects/Aedifico/stable/development-process/ \
    ~/.hermes/profiles/$p/skills/aedifico/development-process/
  sha256sum ~/Projects/Aedifico/stable/team-dev-process/SKILL.md \
    ~/.hermes/profiles/$p/skills/aedifico/team-dev-process/SKILL.md
  sha256sum ~/Projects/Aedifico/stable/development-process/SKILL.md \
    ~/.hermes/profiles/$p/skills/aedifico/development-process/SKILL.md
done
```

Hashes for each skill must match the repo copy on every profile.

3. Run the verifier over existing completed cards:

```bash
python3 ~/Projects/Aedifico/team-health/scripts/scan_false_done.py \
  --db ~/.hermes/kanban.db --limit 50
```

Add `--apply` only after reviewing the FALSE_DONE list. That path uses `hermes kanban comment` and `hermes kanban block`.

## Live board actions the repo cannot do

- Create the missing QA, rework, and landing cards for chains that already ended.
- Re-open false-done cards after the scan.
- Sync profile skill copies until the orchestrator runs the rsync above.
