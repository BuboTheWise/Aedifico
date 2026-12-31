# QA Probe Authoring Checklist

Pre-dispatch checklist for every QA probe spec — a `RUN` card whose purpose is to verify system state and report a PASS/FAIL finding. **A probe must fail on findings, never on environment:** every environment assumption in the probe must be an executable verification command stated in the body, plus a clone/fetch policy wherever git history is referenced. The author runs this checklist before dispatch; QA re-runs it as a gate.

## 1. Environment assumptions — executable, not implied

- [ ] Every environment assumption (scheduler, service, tool, file, path) is stated in the body as a command the worker runs **before** the first finding step.
- [ ] No step relies on "the box should have X" — if it does, add an explicit check (`which X`, version, path test) as its own step, or that step is a latent block.
- [ ] Worker behavior on absence is stated: `kanban_block` (kind=capability) naming the missing piece — never a silent assumption, never guess-and-move-on.

## 2. Scheduler probes (Hermes cron, never system cron)

- [ ] Verified via `hermes cron list` (target profile name or `--all`) — not `crontab -l`, not a `/etc/cron.d` grep. Headless workers have no system cron; its absence is **expected, not a finding**.
- [ ] Evidence to record is named in the body: job name, schedule (cron expression), resolved human time, timezone, owning profile.
- [ ] Job cross-checked against the `team-cron-registry` skill — the registry is the mandate for which jobs exist, where, and under what responsibility.

Anchor: t_12f77fa9 — 3× blocked on `crontab`/`/etc/cron.d` "not found"; the real job `skill-drift-watchdog` (`15 3 * * *`, America/Los_Angeles) lives on the orchestrator profile's Hermes cron.

## 3. Clone-depth probes (git history)

- [ ] Clone/fetch policy stated in the body **before** any `git show <sha>` / `git log` / `git diff` against a referenced commit.
- [ ] Policy is one of: full clone (no depth limit), or `git fetch --unshallow origin` (or `git fetch origin <sha>`) before referencing the commit.
- [ ] A verification step exists: `git show <sha>` must succeed before the probe proceeds — "commit does not exist" on a shallow clone is an **environment defect, not a finding**.
- [ ] `git remote get-url origin` is the GitHub URL, never a local path.

Anchor: t_297f1ce4 — blocked on "commit 1d1af3b does not exist"; the commit is on origin/main, truncated by the worker's shallow clone (HEAD 1145c9d was correct all along).

## 4. Generic card discipline (Card Discipline — still applies)

- [ ] Line 1: lint verdict line; body < 4096 bytes.
- [ ] `exit_check` field present; the probe ends in exactly one terminal board call (`kanban_complete` / `kanban_block` / `kanban_request_review`).
- [ ] Type stated (`RUN`); no edits during the probe.
- [ ] PASS/FAIL evidence is real command output pasted on the card — a probe with no pasted output is a block, not a pass.

## Done means

- [ ] Every step's preconditions are verified by a stated command in the body **or** named as an explicit block path.
- [ ] The probe can only return one of two shapes: a finding (PASS/FAIL with pasted evidence), or a block (named missing environment piece). An unstated assumption is neither.
