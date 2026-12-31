# Spec: Skill Drift Watchdog (cross-profile version parity)

**Status:** draft → implemented by card t_b9c2484c ([Reliability] Skill/memory drift watchdog)
**Date:** 2026-12-28
**Card:** t_b9c2484c · **Registry impact:** `stable/team-cron-registry/config/registry.json` (new job entry, registry-first rule)

## 1. Problem

Team skills propagate to Hermes profiles by manual rsync (team-dev-process, "Propagating
skill updates to team profiles"). Nothing verifies that every profile still runs the canonical
versions: a profile can silently run stale doctrine for weeks, and version mismatches are only
caught ad hoc when behavior diverges. The existing `hermes-install-purity-watchdog` covers
installation purity of a single hermes install (venv health, untracked changes) — it does NOT
compare installed skill versions across profiles against the canonical tree.

The manual half-step exists today (`daily-project-sweep` step 4c compares four named shared
skills across profiles), but it is hardcoded to specific skill names, runs only once nightly
inside a larger sweep, and has no machine-readable output or per-card routing.

## 2. Goal

A generic, third-party-leveragable watchdog that:

1. Discovers the canonical skill tree (`stable/` inside this repo) — every directory with a
   `SKILL.md`.
2. Discovers installed skills on every Hermes profile under the profiles root
   (default `~/.hermes/profiles/<profile>/skills/**/<skill>/SKILL.md`, arbitrary category
   nesting).
3. Diffs **versions** (frontmatter `version:`) and **content** (file hashes, same version but
   different bytes = content drift) per profile × skill.
4. Reports drift with version deltas, direction, and a machine-readable JSON document.

Resolution is always: reinstall/refresh the skill from the canonical repo via the documented
propagation procedure — **never hand-edit `~/.hermes` trees**. The report itself must not fix
anything (read-mostly; findings become triage cards).

## 3. Non-goals

- No auto-repair, no writes to any profile tree.
- No new stable skill directory (BC-250-class sizing; cron prompt is self-contained — keeps the
  first-call prompt under the context budget, per team-cron-registry guidance).
- Not a replacement for `daily-project-sweep` (this tool is the generic engine it can call).

## 4. Agnosticism compliance (acceptance gate, nyarlathotep comment 2026-12-28)

- **No team identity in tracked code:** no profile names, hostnames, org/repo names, or
  absolute `/home` paths hardcoded anywhere in the script. Profile discovery is generic
  (every directory under the profiles root that contains a `skills/` tree). Canonical tree is
  auto-detected relative to the script location (`<repo>/stable`).
- **Untracked user-local config with documented schema** for deployment-specific values:
  optional JSON at `$SKILL_DRIFT_WATCHDOG_CONFIG`, else `~/.hermes/config/skill-drift-watchdog.json`:

  ```json
  {
    "canonical_repo": "<path to repo root, or null = auto-detect>",
    "profiles_root": "<path, or null = ~/.hermes/profiles>",
    "exclude_dirs": ["<dir/glob names skipped during content walks>"],
    "alias_map_file": "<path to private alias map (docs/local-profiles.md convention), or null>"
  }
  ```

  Precedence: CLI flag > config file > environment variable > generic default.
- **No tracked runtime state:** the tool itself writes nothing by default; reports go to stdout
  and/or explicitly requested `--json-out` / `--md-out` files. Committed evidence samples are
  sanitized (profile names replaced per docs/local-profiles.md alias convention — this host had
  no private alias map at implementation time, so the committed sample uses positional
  placeholders `profile-01…N` and is marked as an example).

## 5. Interface

```
skill_drift_watchdog.py [--canonical DIR] [--profiles-root DIR] [--config FILE]
                        [--json-out FILE] [--md-out FILE] [--redact] [--quiet]
```

Env fallbacks: `SKILL_DRIFT_CANONICAL`, `SKILL_DRIFT_PROFILES_ROOT`,
`SKILL_DRIFT_WATCHDOG_CONFIG`.

Exit codes: `0` = scan completed (clean **or** drift found — the report carries findings;
findings route to triage cards, never silent fixes), `2` = operational failure (bad config,
missing roots). Drift presence is data, not a tool error.

### Version handling

- Parsed from the `version:` frontmatter key of each `SKILL.md`.
- Normalization: strip quotes/whitespace; split build metadata at `+` (e.g. `0.3.1+DWR` → core
  `0.3.1`, suffix recorded); numeric segments compared as zero-padded integer tuples
  (`1.3` == `1.3.0`); non-numeric versions fall back to normalized-string equality and the
  entry is flagged `version_uncomparable` (content hash still decides drift).
- Version delta reported with direction: `installed_stale` (canonical ahead) or
  `installed_ahead` (profile carries unpropagated changes), when comparable.

### Drift kinds

| kind | meaning |
|---|---|
| `absent_in_profile` | skill in canonical tree, not installed on the profile |
| `version_mismatch` | same skill, different comparable versions |
| `content_drift` | same version string, different file contents (excluded dirs skipped) |
| `version_uncomparable` | non-numeric version strings; equality decided by content hash |

Profile-only skills (installed but not in canonical) are counted as informational
(`profile_only_skills`) and never flagged — personal/external skills are expected.

Default content-walk excludes: `__pycache__`, `.git`, `evidence`, `*.pyc` (runtime state per
.gitignore conventions); extendable via config `exclude_dirs`.

### Report JSON schema (top level)

```json
{
  "generated_at": "<iso8601 utc>",
  "tool": "skill-drift-watchdog",
  "canonical_tree": "<repo-relative path of scanned stable/ tree, e.g. 'stable'>",
  "profiles_scanned": ["<profile dir name — or redacted alias when --redact>"],
  "summary": {"skills_in_canonical": 0, "drift_entries": 0,
              "profiles_with_drift": 0, "profiles_clean": 0,
              "profile_only_skills": 0},
  "drifts": [{"profile": "...", "skill": "...", "kind": "...",
              "canonical_version": "...", "installed_version": "...",
              "direction": "installed_stale|installed_ahead|null",
              "detail": "<human-readable line>"}],
  "errors": []
}
```

No absolute home paths and no secrets are emitted; profile identifiers are directory names
(redacted to positional aliases with `--redact`, or mapped through the alias-map file when one
is configured). Markdown output (`--md-out`) is a per-profile table of the same drifts.

## 6. Cron registration (registry-first rule)

- New registry entry in `stable/team-cron-registry/config/registry.json` (+ version bump +
  CHANGELOG), registered via hermes cron CLI on the orchestrator placement in the **same commit**
  as the live job creation, per team-cron-registry.
- Job name: `skill-drift-watchdog`. Schedule: `15 3 * * *` America/Los_Angeles (daily, off the
  occupied :00/:30 hourly purity tick and other fixed slots). Placement: **orchestrator** — it
  writes shared reports/evidence and routes team-wide findings. Skills: `[]` (self-contained
  prompt; context-budget safety). Deliver: local.
- Job prompt contract: run the script from this repo's clone, read stdout/JSON, and when
  `summary.drift_entries > 0` file a triage card per drift cluster citing the canonical
  propagation procedure (rsync from repo → verify by version grep → never hand-edit).

## 7. Resolution procedure (documented doctrine)

When drift is reported:

1. Identify the canonical source of truth: this repo, default branch (`stable/<skill>/`).
2. Reinstall/refresh on the affected profile via the documented propagation flow
   (copy/rsync from the canonical clone, excluding runtime state), **or** reinstall via the
   skill CLI where applicable. Never hand-edit `~/.hermes` trees; never patch a profile copy in
   place to "fix" a version string.
3. Re-run the watchdog; the profile must report clean for that skill before the finding is
   closed. Bump versions through the dev process if content legitimately changed.

## 8. Tests & verification

- `team-health/scripts/test_skill_drift_watchdog.py` (pytest, stdlib only): version parsing and
  comparison (numeric padding, `+DWR` suffix, non-numeric fallback), canonical/profile scanning
  with nested category dirs, all four drift kinds, profile-only ignore, redaction mode, config
  precedence. Fixtures built in `tmp_path`; no real `~/.hermes` access in tests.
- First production run on this host produces the committed evidence sample (sanitized).
- CI: follows existing convention — team-health script tests run locally/pre-flight; repo-root
  `ci.yml` test list unchanged (no new root-level entry points).

## 9. Acceptance mapping (card t_b9c2484c)

| acceptance item | where |
|---|---|
| diffs installed versions per profile vs canonical stable tree | §5 interface + script |
| reports drift with version deltas | §5 report schema (`direction`, versions) |
| resolution procedure documented | §7 (script `--help` epilogue + spec) |
| cron registered via team-cron-registry convention | §6 (registry.json entry + live job, same commit) |
| first report produced and committed as evidence | `team-health/evidence/skill-drift-scan-20261229.json` (sanitized sample) |
| agnostic acceptance gate | §4 |
| commit+push, clone clean | card workflow; QA verifies against origin |

## References

- `docs/local-profiles.md` — profile alias convention for committed evidence
- `stable/team-cron-registry/` — placement policy + registry-first rule
- `stable/daily-project-sweep/SKILL.md` step 4c — manual predecessor (this tool generalizes it)
- team-dev-process "Propagating skill updates to team profiles" — resolution flow source