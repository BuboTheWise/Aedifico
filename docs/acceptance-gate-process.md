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

1. Author the implement card from `templates/card-chain-bodies.md`. Create it with `scripts/aedifico card create`, which runs `card_lint.py` and refuses a failing development card.
2. The implementer finishes and requests review. The dispatcher promotes the separate QA card.
3. QA runs the tests. `qa_gate.py` reads the handoff.
   - Failures or missing evidence: send-back, create a rework card, link it, QA again.
   - ACCEPT: create or release the landing card.
4. Landing puts the change on the default branch by direct push or merged PR, then runs `verify_landing.py`.
5. The orchestrator or self-heal runs `scan_false_done.py` over recently completed cards.

## Commands

```bash
python3 scripts/aedifico card create "FIX: <title>" --body-file CARD.md --parent PARENT --priority 0 --idempotency-key KEY --json
python3 team-health/scripts/card_lint.py CARD.md
python3 team-health/scripts/guard_card_lint.py --db ~/.hermes/kanban.db
python3 team-health/scripts/qa_gate.py --handoff HANDOFF.txt --repo OWNER/NAME --issue N --parent TASK --apply --db ~/.hermes/kanban.db
python3 team-health/scripts/verify_landing.py --repo OWNER/NAME --issue N
python3 team-health/scripts/scan_false_done.py --db ~/.hermes/kanban.db
python3 team-health/scripts/team_metrics.py --db ~/.hermes/kanban.db --days 7
python3 team-health/scripts/team_metrics.py --db ~/.hermes/kanban.db --days 1 --json
```

## Daily metrics

`team_metrics.py` reads `kanban.db` read-only and, unless `--no-github` is set, asks `verify_landing.py` whether issues landed. Per profile and per day it reports runs attempted, crashed or errored runs, crash rate, QA first-pass acceptance rate, rework cards created, landed issues, and wasted runs (archived, rejected, or false-done).

Wiring into `daily_team_report.py` is not straightforward: that script currently fails on a missing `load_config` and its horizon helpers no longer match `test_report_horizons.py`. Until that report is repaired, run the metrics command above from the daily health job, or append its table / `--json` output to the daily report artifact. Do not rewrite the daily report in this change.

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
  rsync -a --delete --exclude=state.json --exclude='*.lock' --exclude='*.bak*' \
    ~/Projects/Aedifico/stable/team-cron-registry/ \
    ~/.hermes/profiles/$p/skills/aedifico/team-cron-registry/
  sha256sum ~/Projects/Aedifico/stable/team-dev-process/SKILL.md \
    ~/.hermes/profiles/$p/skills/aedifico/team-dev-process/SKILL.md
  sha256sum ~/Projects/Aedifico/stable/development-process/SKILL.md \
    ~/.hermes/profiles/$p/skills/aedifico/development-process/SKILL.md
  sha256sum ~/Projects/Aedifico/stable/team-cron-registry/SKILL.md \
    ~/.hermes/profiles/$p/skills/aedifico/team-cron-registry/SKILL.md
done
```

Hashes for each skill must match the repo copy on every profile.

Also sync `development-process` if that skill changed, and copy the cron stager:

```bash
# Profile scripts dir is required: Hermes cron rejects scripts outside it.
# Use the orchestrator profile.
mkdir -p ~/.hermes/profiles/<PROFILE>/scripts
cp ~/Projects/Aedifico/team-health/scripts/cron/guard_card_lint.py \
  ~/.hermes/profiles/<PROFILE>/scripts/guard_card_lint.py
```

3. Register or confirm the 30-minute lint guard (orchestrator, no-agent):

```bash
HERMES_HOME=~/.hermes/profiles/<PROFILE> hermes cron list
HERMES_HOME=~/.hermes/profiles/<PROFILE> hermes cron create "*/30 * * * *" \
  --no-agent \
  --script guard_card_lint.py \
  --deliver local \
  --name card-lint-guard \
  --timezone America/Los_Angeles
```

If the job already exists, leave it. Confirm with `hermes cron list`. Silent stdout means every todo/ready development card passed lint.

4. Run the verifier over existing completed cards:

```bash
python3 ~/Projects/Aedifico/team-health/scripts/scan_false_done.py \
  --db ~/.hermes/kanban.db --limit 50
```

Add `--apply` only after reviewing the FALSE_DONE list. That path uses `hermes kanban comment` and `hermes kanban block`.

5. Print the daily metrics once:

```bash
python3 ~/Projects/Aedifico/team-health/scripts/team_metrics.py \
  --db ~/.hermes/kanban.db --days 1
```

## Live board actions the repo cannot do

- Create the missing QA, rework, and landing cards for chains that already ended.
- Re-open false-done cards after the scan.
- Sync profile skill copies until the orchestrator runs the rsync above.
