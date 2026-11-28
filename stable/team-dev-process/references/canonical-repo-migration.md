# Canonical Repo Migration & Skill Sync

Procedure for migrating all consumers (canonical repo + every profile's skill copies) when the shared-skill source repo is renamed or superseded by a new canonical repo.

## When to use

- Old repo renamed to "Deprecated" (or equivalent) to expose broken dependencies.
- New repo designated canonical; old content must be synced in.
- Standing rule: all profiles install/consume shared skills from the canonical repo only.

## Procedure (in order)

1. **Establish the canonical superset.** For every shared skill, decide per file: keep canonical, sync from old repo, or union-merge. Where local copies carry rules the canonical lacks (unique-line diff, not eyeballing), fold those rules INTO canonical first — canonical must be the true superset before any resync.
2. **Sync missing/divergent content into canonical**, version-bumped, committed on a named sync branch (`sync/<old>-to-<new>`), per normal process (commit → PR → merge → verify). Generalize any local absolute paths in synced content.
3. **Sweep for old-repo references.** Case-insensitive search for the old repo name across: the canonical repo (all tracked files), every profile's `skills/` dir, and `.hub/` cache. Skip `.git`, `node_modules`.
4. **Classify every hit before editing** (see table below). Batch-replace only the "fix" class.
5. **Resync profile copies.** For each safe (verified-superset, no local-unique content) skill×profile: `rmtree` the profile copy, `copytree` from canonical. Never resync a divergent copy until step 1 merged its unique content.
6. **Verify with a hash-parity table.** Per profile × per skill, compare sha256 of the profile's `SKILL.md` to canonical's. Emit the table with three states: `=canonical`, `preserved-divergent (reason)`, `missing (not installed)`. Re-verify AFTER all text edits in step 4/5 — earlier-pass "OK" can be stale.
7. **Report the residual list explicitly**: which references were kept and why (provenance, rename record, false positive), which profile copies are preserved and what unique content each holds.

## Reference-classification table (case-insensitive old-name grep)

| Class | Examples | Action |
|---|---|---|
| Live pointer | "the Toolbox repo is the canonical source" in a SKILL.md | Fix to new canonical name |
| Auto-generated cache | `.hub/lock.json` install-source URLs, index/scan caches | Repoint URLs or regenerate on next `hub sync` — never hand-edit as if source |
| Changelog provenance | "v0.5.0 — Old→New union merge", "Old #11 issue refs" | Keep — documents the migration |
| Valid rename record | docs describing the rename/remote conversion itself | Keep |
| Substring false-positive | `etoolbox` (LaTeX), `MxToolbox`, `dynamodb-toolbox` | Keep — different words that contain the old name |
| Dated historical example | dated weekly-pass entries, dated worked examples | Fix if they read as live pointers; otherwise acceptable as history |

## Pitfalls

- **Exact-string bulk replace misses variants.** Backticks around a path, different parenthesization, or rewording make a file report 0 replacements while still containing the old name. After every batch replace, re-grep each 0-replacement file and edit the actual line, not the assumed one.
- **Clobbering deletes team rules.** Profile copies legitimately drift with local-unique content (pitfall sections added in the field). Always diff unique lines before clobber; merge into canonical first.
- **"1 file clean" ≠ "repo clean".** A narrow first sweep (case-sensitive, one file type) understates the surface. Run the broad case-insensitive, multi-filetype sweep before reporting state.
- **Parity tables can be wrong if files were edited mid-pass.** Hash everything in one pass at the end, not incrementally across edits.
- **Watched-repo lists imply a relationship.** A third-party repo in a monitored list suggests we contribute to it — remove entries that don't hold; don't leave stale curated entries.
- **filter-repo deletes the `origin` remote.** Re-add it before pushing after any history rewrite.

## Verification gate (done means)

- Canonical repo: 0 unclassified live references to the old name (kept ones all justified by the table).
- Parity table: every expected profile×skill is `=canonical` or explicitly preserved with a named reason.
- Branch merged to canonical main; old repo left untouched (deprecated) except as a read source.
- Report to user includes the residual/kept list and the preserved-divergent list.
