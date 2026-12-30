# Spec: Team-Agnostic Optimizations

**Status:** approved 2026-12-29 (user directive)
**Scope:** all Aedifico optimization code — balancing, complexity routing, identity filtering, reporting.

## Principle

Roster, identity, and hardware mapping are **discovered from config/env — never hardcoded in code**.
Code operates on *roles* (lanes, pool aliases); a deployment maps roles to real profiles/models via config.
Any number of disparate systems — 1 profile, 3, 20, different names, different hardware — must work
with zero code edits.

## Audit findings (2026-12-29)

Team-specific assumptions found in functional code paths:

| Location | Assumption | Fix |
|----------|-----------|-----|
| `capability_router.py:select_model_for_complexity_class` | `"bc-250-class"`/`"ollama"` (small), `"glaux_larger_model"`/`"glaux"` (heavy) hardcoded as code constants | config-driven lanes (§1) |
| `test_complexity_routing.py` | asserts glaux/bc-250 as expected behavior | test generic behavior (§4) |
| `github_sweeper.py:726` | `'@bubothewise'` hardcoded mention detection | identity discovery (§2) |
| `pr_monitor.py:43` | fallback `['bubothewise']` | identity discovery (§2) |
| `check_pr_comment_status.py:61` | `OUR_LOGINS_DEFAULT = {"bubothewise"}` | identity discovery (§2) |
| `dev_work_report.py:1027-1051` | hardcoded From/To email | identity discovery (§2) |

Already-generic patterns to preserve and extend:
- `DEFAULT_POOL` uses generic aliases (`node-1`, `gpu-host`, `node-2`) via `_profile()` mapper.
- `load_pool_members` reads `routing_pool_rules` from team config with fallback.
- `rank_pool` / `run_rebalance` operate on arbitrary pool lists; threshold is a CLI arg.
- `capability-router/config/defaults.json` uses generic node aliases — correct pattern.

## Requirements

### §1 Complexity → lane mapping (capability_router.py)

- `select_model_for_complexity_class` reads lanes from config key `complexity_lanes`:
  `{"small": {"model": ..., "provider": ...}, "medium": {...}, "heavy": {...}}`.
- Lane names (`small`/`medium`/`heavy`) are **roles**. Which profile/model/provider fills a role is
  deployment config, never code.
- Fallback with no config: route to the deployment default lane (`default_model`/`default_provider`
  from config; absent → neutral values, caller falls through to normal dispatch). No code path may
  reference a provider/profile name that only exists in one deployment.
- This deployment's current mapping (glaux heavy lane, BC-250 small lane) moves to untracked local
  config — behavior here is preserved via config, not code.

### §2 Identity discovery (sweeper, PR monitor, comment status, work report)

Discovery chain, first match wins:
1. Explicit env: `AEDIFICO_OWN_LOGINS`, `AEDIFICO_OWN_EMAIL`, `AEDIFICO_PROFILE`
2. Team config keys (`own_logins`, `own_email`)
3. `git config user.email` / `user.name` (host-native discovery)
4. Neutral degradation: feature degrades gracefully (e.g., no own-comment filtering) rather than
  filtering for a wrong hardcoded identity.

Env var roles (clarified): `AEDIFICO_OWN_LOGINS` feeds GitHub-login filtering
(check_pr_comment_status, github_sweeper, pr_monitor); `AEDIFICO_OWN_EMAIL` feeds delivery
From/To addresses only (dev_work_report) — an intentional exception, not a naming inconsistency.

Hardcoded `bubothewise` / `bubo.the.wise@gmail.com` removed from all tracked functional code paths
(`*.py`, `*.sh`, shipped config defaults). Deployment-specific values live in untracked local config.

### §3 Scale-agnostic balancing (run_rebalance)

- Verify no assumption of a fixed pool size: N=1 (no-op, structural note), N=2, N≥5 all work.
- `--threshold` stays absolute (structural imbalance in absolute card count) — document that large
  deployments may tune it per deployment. No code change required beyond verification + doc note.

### §4 Tests

- `test_complexity_routing.py`: no team-name assertions. Test (a) config-driven lanes honored,
  (b) generic fallback with no config, (c) `rank_pool`/rebalance logic on synthetic pools of size
  1, 2, 5.
- Identity discovery chain tested with env/config overridden.

### §5 Gate (QA card)

- `git grep -nE "bubothewise|glaux_larger|bc-250|BC-250|bubo\.the\.wise" -- '*.py' '*.sh'` →
  0 hits in functional code paths (evidence/, historical docs, and untracked local config exempt).
- Full test suite green.
- Synthetic pool check: rebalance logic behaves correctly on N=1, 2, 5 pools.
- Verify against ORIGIN (git grep <sha>), not dirty tree.

## Out of scope (legitimately team-specific)

- Evidence files, historical docs, board notes — records of what happened here.
- Untracked local deployment config.
- Installed per-profile skills (deployment knowledge).