---
name: memchorus
description: "MemChorus/MemPalace profile setup and verification."
version: 1.0.0
author: Cthugha
license: MIT
platforms: [linux, macos]
metadata:
  hermes:
    tags: [memchorus, mempalace, memory, profiles, mcp, multi-profile, verification]
    related_skills: [hermes-agent]
---

# MemChorus + MemPalace (per-profile memory stack)

## Core Design Principles (source of truth: the spec)

> **Grounding rule:** the spec is normative for what MemChorus *is* and *does* — not conversation, not paraphrase. Before asserting MemChorus behavior, read `docs/SPEC.md` (+ `docs/pointer-model.md`, `docs/spec-253-recall-resolver.md`, `docs/north-star.md`, `docs/REQUIREMENTS.md`). The summary below is a convenience; the spec governs.

MemChorus's nature is **involuntary memory**: the agent does not get to decide whether to save or recall — the plugin forces context saves and recalls. It was born from the user having to keep repeating himself; the ground-truth success metric is **the user never repeats himself**, not plumbing health. If memory becomes discretionary it degrades (agents optimize it away and the repetition burden returns to the user) — the forcing function IS the product. Evaluate accordingly: forced recall surfacing a dangling pointer is a higher-priority defect than no recall, because it burns context and trains distrust.

## When to Use

- Installing MemChorus + MemPalace for a new profile, or extending coverage to more profiles.
- Debugging this stack: MCP tools missing from a session, empty reads, markers bleeding across profiles.
- Verifying an existing align (doctor + isolation smoke) before or after any change.
- **Recovering from tool-call JSON errors:** if `tool_call` fails with Expecting ',' errors, this is a 9B model fragility — pause and await agent assistance ('s verification round-trip) rather than retrying failing calls. Resume once tools recover; proceed with full verification.
- **Canonical venv:** `~/.hermes/tools/memch-py` (memchorus 2.0.80 + the `mempalace-mcp` entry-point binary — the mempalace *module* itself is NOT guaranteed to live here, it can resolve from user-site `~/.local`; resolve the live copy by `import` under the running interpreter, see `references/install-source-verification.md`). Do not run independent pip installs into tools-python or a fresh venv — ignore any such attempts if Cthugha's canonical env exists.

MemChorus (repo `BuboTheWise/MemChorus`) is a Hermes plugin whose per-profile config is `memchorus.yaml`; MemPalace is the Chroma-backed memory store served by the `mempalace-mcp` MCP server. Every participating profile needs all five pieces aligned to its own palace leaf:

1. A palace leaf dir `<HERMES_HOME>/.mempalace/palace` that **directly holds** `chroma.sqlite3`
2. `mcp_servers.mempalace` in the profile's `config.yaml` pointing at that leaf
3. `memchorus` in `plugins.enabled`
4. A `memchorus.yaml` with `data_dir`/`mempalace_home` at the leaf and profile-prefixed wing names
5. A live `mempalace-mcp` child per profile under the gateway — verify after any config change, never assume

HERMES_HOME is `~/.hermes` for the default profile and `~/.hermes/profiles/<name>` otherwise.

## Working style (user preference)

- **Assess before touching:** for multi-profile installs/changes, first do a read-only state pass (per-profile configs, palace leaves, doctor output, live `mempalace-mcp` children), present a compact state table + issues found + open questions, and only act on the mutations the user approves.
- **Issues get a notes list:** anything found but out of your direct scope (stale dirs, second venvs, CLI quirks) goes into a flagged-issues list in the final report for later discussion — never delete/fix unapproved side-issues silently.
- **Report shape:** compact per-profile table (leaf, MCP entry, doctor, live test) + evidence + flagged issues. Save the full report as a markdown file and give its path.
- **Validate, don't prescribe, when asked to validate:** when the user asks whether something "is a real issue that should be fixed" (or similar assess-this framing), answer with evidence — an observed/reproduced failure plus the structural reason it recurs — and state where the fix belongs only as much as that validation needs. Do NOT lead with a fix plan or solution menu; the fix proposal is a separate, later ask.
- **Live exercise over code-confirmation (standing user rule):** when asked to confirm per-profile memory works, each profile's own agent must run the round-trip in its own session and report — config/leaf/child/inode inspection is "code confirmed" and does not stand alone as proof. Delegate a self-test card per profile (recipe in `references/self-test-card.md`), then verify the self-report: reported `palace` path must equal that profile's own leaf, and a cross-leaf bleed check must be clean.
- **If the target profile's own agent is live on the same box, DM them before rewriting their config or venv** — they may be mid-install or holding handles into the old env. One venv, one writer at a time.

## Diagnosing "is it actually helping me?" (recall health)

When the user asks whether MemChorus is genuinely helping, give a **split verdict**
— never one word for both halves:

1. **Selection** — did it surface the *right* memories? Probe with `mempalace_search`
   on a real topic from the current work (not a self-echoing marker); on-point top
   hits = selection is working. This is the half that is usually healthy.
2. **Retrieval** — can you actually fetch a recalled item's *body*? This is the
   half that is usually broken (see the dual-ID-space and `category`-param pitfalls
   below). Reproduce the failure live **and** confirm the item exists on disk
   (`<HERMES_HOME>/memories/<key>.json`) so you can name it as a **resolver gap,
   not a storage gap**.

Report the split (selection OK / retrieval dead + repro), then route the defect per
the standing rule: **confirmed → file it, and check upstream first** — if an open
issue already covers it, attach the live-repro comment there instead of opening a
new one (the `github` skill's duplicate decision). "It already exists upstream but
has no repro" is exactly when the repro-comment is the correct action.

## The other split: memory vs coordination

Per-profile memory (storage/recall) working does not imply the coordination layer (mesh/logstream) is wired — separate halves, and "both profiles use memchorus" is not proof of coordination. Check and report each half separately:
- `mempalace_mesh_peers` — peer list, `writer_alive`, `published_at`.
- `mempalace_event_list` — count of `task.request` / `task.reply` / `patch.ready` events (0 = the durable-handoff primitive was never exercised).
- Peers file in the palace leaf — peer wiring is a **manual per-palace file** (`{name, url, token}`); N profiles on one box do not auto-discover each other.

`peers: []` + 0 events + no peers file = the coordination half is unwired — a distinct finding from memory health, reported as such.

## Align a profile (in order)

1. **Back up** every `config.yaml` + `memchorus.yaml` you will touch to `~/.hermes/backups/memchorus-<timestamp>/`.
2. `mkdir -p <HERMES_HOME>/.mempalace/palace`; wipe the leaf's contents to reset (keep the dir).
3. **Stable venv indirection:** keep one canonical venv that carries `mempalace-mcp` + `memchorus-doctor` + `memchorus-init`, and symlink executables into `~/.hermes/bin/` (e.g. `~/.hermes/bin/mempalace-mcp`, `~/.hermes/bin/python3`). Config files reference the symlink — **never a versioned venv path** (a re-versioned/moved venv then silently breaks every profile that pinned the old path).
4. `config.yaml` entry:
   ```yaml
   mcp_servers:
     mempalace:
       command: /home/<user>/.hermes/bin/mempalace-mcp
       args: [--palace, /home/<user>/.hermes/<leaf>]
   ```
5. `plugins.enabled` must include `memchorus` (merge into the existing list; a duplicated `plugins:` key is a YAML error — doctor catches it).
6. `memchorus.yaml`: generate with `HERMES_HOME=<home> memchorus-init` (no `--profile` flag!), or patch an existing one: set `data_dir` and `mempalace_home` to the leaf, and **prefix every wing name with the profile** (`cthugha_DECISION`, `cthugha_LEARNING`, `cthugha_MISTAKE`, `cthugha_RESULT`) — unprefixed wings collide across profiles sharing a store.

## Pitfalls (cost time this way before)

- **Understand `--profile` (root cause proven from source):** memchorus composes its own paths (`hermes_home()` in their `hermes_home.py`, added for their issue #147): base = `$HERMES_HOME` if set and an existing dir, else `~/.hermes`; a non-default `-p <slug>` writes `<base>/profiles/<slug>/memchorus.yaml`. **`-p` picks the slug; `HERMES_HOME` picks the base.** An agent's own terminal session *already exports* `HERMES_HOME=<profile-dir>`, so `memchorus-init -p <name>` run there doubled into `<profile-dir>/profiles/<name>/…`. Clean idiom: `env -u HERMES_HOME memchorus-init -p <name>` (base context + slug). `memchorus-doctor --profile` is likewise ignored — drive doctor with `HERMES_HOME=<profile-dir>` + `MEMPALACE_PALACE_PATH=<leaf>`.
- **The patch/edit tool refuses the active profile's own `config.yaml`** — use `HERMES_PROFILE=<name> hermes config set …` for that one.
- **Zero memory tools on a healthy-looking profile = a missing or disabled block, not a broken one.** Check in order: `skip_mcp: true` (silently disables the whole MCP layer), absent `mcp_servers.mempalace`, absent `plugins.enabled` — none of these produce any visible error. Fix = back up, rewrite all three pieces, re-pin the model (a dormant profile may point at a retired model), then hot-reconcile and verify the child spawns.
- **Worker plugin discovery resolves memchorus via the worker process's PYTHONPATH → the selected install-env's site-packages** (proven 2026-12-11: worker PYTHONPATH = `~/.hermes/hermes-agent` + `installs/<hash>/environments/<envhash>/venv/lib/python3.14/site-packages`; the gateway process itself has NO PYTHONPATH). Consequence: the durable home for memchorus-as-Hermes-plugin is the install env, NOT the tools-venv — a tools-venv re-provisioning (observed 2026-12-11 ~12:59: bin symlink mtimes refresh) silently stripped the pip-installed memchorus and SANKA/recall injection died for all worker agents (last `registered hooks` log line: 2026-12-09). Fix idiom: `<install-env-venv>/bin/python -m pip install --no-deps "memchorus @ git+file://~/.hermes/~/ (offline, pins the tag; --no-deps is safe when the env already carries pydantic/PyYAML/otel-*/packaging). Verify recovery only via a FRESH worker run logging `MemChorus v2.0.82 registered hooks` + recall injection in that run's context — an in-session agent never re-discovers. **CORRECTION — proven ground truth (2026-12-11, card t_c507793d, file:line evidence):** session plugin discovery runs in the GATEWAY process and resolves entry points from the **adopted pm env** (`_hermes_bootstrap.py:701`/`:738` `activate_dependencies` appends the adopted env's site-packages to sys.path; `plugins_discovery.py:30`,`:73-74` enumerate `hermes_agent.plugins` from there) — not the tools venv, not the worker PYTHONPATH. A re-provision (~12:59 2026-12-11) minted a NEW adopted env without memchorus → SANKA died fleet-wide. Durable home for the plugin = the currently-adopted pm env (`installs/<hash>/environments/<hash>/venv`); fix idiom: `<adopted-venv>/bin/python -m pip install --no-deps "memchorus @ git+file://~/.hermes/~/ (offline tag pin; --no-deps safe when pydantic/PyYAML/otel-*/packaging already present); deps_health targets the adopted env and Aedifico 0.3.1 sweep Step-1 auto-heals after each re-provision. Verify recovery only via a FRESH worker run logging `registered hooks` — an in-session agent never re-discovers. The worker-PYTHONPATH→install-env observation still holds for spawned worker CLI processes; it is simply NOT the session discovery path.
- **Re-point the `~/.hermes/bin` symlinks after any gateway restart or distribution refresh, and `test -x` them before running any verification.** Hermes can re-provision the shared tools venv underneath the links (silently dropping pip-installed packages, or re-versioning the path), which turns them dangling — `mcp test` then reports "missing executable" for a binary that was working minutes earlier. `ln -sfn <live-env>/bin/<binary> ~/.hermes/bin/<name>` fixes it; point at the env the *running* gateway MCP children use first (check a child's `cmdline`/`exe` under `/proc/<pid>/`), not at whichever venv you happened to use yesterday. Filed upstream as BuboTheWise/MemChorus #252 (silent dangling bin entries + doctor blind spot), 2026-10-28.
- **Leaf invariant:** the `--palace` path must be the directory that *directly contains* `chroma.sqlite3`; the reader never descends. One directory level off (e.g. `…/.mempalace`) reads as empty even though the DB sits inside.
- The `memchorus-doctor` `data_directory` check inspects a hardcoded default path and ignores the profile setting — informational, not a failure signal.
- **A "foreign wing" finding is void until you know which palace root the doctor actually read.** A bare `memchorus-doctor` (no `MEMPALACE_PALACE_PATH` / `--palace-root`) falls back to MemPalace's global default root (`~/.mempalace/palace`, the home-level store) yet labels its findings with the *active profile name* — so legitimate shared-store wings (out-of-namespace wings are a **WARN by design** in the two-class wing model, not FAIL) read as that profile's leak. Before treating a foreign-wing finding as a defect: (1) resolve the root the run actually used (profile `memchorus.yaml` `data_dir`, or the doctor's resolved palace dir), (2) re-run pinned to the profile's own leaf (`HERMES_HOME=<home> MEMPALACE_PALACE_PATH=<leaf> memchorus-doctor`), (3) cross-check the leaf directly — `SELECT DISTINCT string_value FROM embedding_metadata WHERE key='wing'` on that leaf's `chroma.sqlite3` (wings live there, not in any `pal.db`). Wings present only in the global root = shared-store residue (often test fixtures), not a re-file miss or cross-profile bleed.
- **Never prove cross-profile isolation with `mempalace_search`** — its output echoes the query, so every search "finds" your own marker. Verify with `mempalace_list_drawers`/`mempalace_list_wings` against a fixed wing.
- `mempalace_list_drawers`/search `limit` caps at **100** — deliberate: `mempalace/mcp_server/_session.py` defines `_MAX_RESULTS = 100  # upper bound for search/list limit params`; schema-validated (`le=100`) and clamped. Unbounded lists over Chroma/HNSW cold loads can time out — page with `offset` beyond 100.
- **Dual ID spaces — do not cross them:** the MemChorus recall blocks injected into prompts carry *pointer keys* (`learning-<hash>`, `source=<profile>`) that are **not** mempalace drawer_ids: `mempalace_get_drawer` 404s on them. Such a pointer may also resolve against *another* profile's palace leaf (its `source=`), which isolation by design keeps unreachable. `source=hermes_default` pointers are **legacy shared-palace keys**: their `<key>.json` lives in the old unified store `~/.hermes/memories/` (not in any live profile's palace), and the owning profile no longer exists — the injected `retrieve <key>` directive omits `--profile`, so it resolves against the *reader's* store and cold-misses. That is an incomplete shared-palace migration, not an ID-space collision (upstream #259): contrast on-disk presence in the legacy store vs the profile leaf before naming the failure, so a resolver gap can be distinguished from a storage gap. Resolver status per version: **2.0.71 shipped `memchorus-recall retrieve <key>`** (upstream #253), but from a plain CLI it **always exits 2** (`no MemoryOrchestrator registered`) because it only consults the in-session in-memory orchestrator and ignores the flat-file cache — even when `~/.hermes/memories/<key>.json` exists on disk (filed as #255). Until fixed, treat injected pointer keys as topic hints: run `mempalace_search` by content, or read the flat cache file directly (`<HERMES_HOME>/memories/<key>.json`) when you need the exact record. When quoting a stored item back to the user, cite the real `drawer_id` (`drawer_<wing>_<room>_<hash>`) from the write response. Filed upstream: #253 (pointer keys in a second ID-space with no exposed resolver), #255 (CLI retrieve unreachable), 2026-10.
- **Recall directives may reference MCP params that don't exist:** injected blocks have told agents to `mempalace_search category='<kind>'` — but `mempalace_search` has no `category` param (only `wing`, `room`, `source_file`, `since`, `before`), and the server rejects it (`Unknown parameter 'category'`). Follow the *intent* (scope the search), not the literal param. Filed upstream #256, 2026-10.
- **`mempalace` CLI flag order: `--palace` is a GLOBAL flag — it goes BEFORE the subcommand** (`mempalace --palace <leaf> palace set-embedder --model minilm`); after the subcommand it errors as unrecognized. The `palace` group only has `set-embedder`; there is no `palace status` — use top-level `mempalace status` or `hermes mcp test mempalace`.
- **First write into a fresh palace** raises `EmbedderIdentityUnknownWarning` (no recorded embedder identity; assumes minilm) — harmless, one-shot fix: `mempalace --palace <leaf> palace set-embedder --model minilm` (dim=384). `mempalace_embedder.json` may also record `dimension: 0` while the actual embedder is minilm/384 — don't trust the recorded value; confirm via a real write.
- **`mempalace_mesh_peers` self-name is not reliable** — it has reported another profile's name for a given leaf. Verify leaf ownership by the palace path and drawer counts, never by the reported self-name.
- MCP tool names carry the `mempalace_` prefix: `mempalace_add_drawer`, `mempalace_search`, `mempalace_list_drawers`, `mempalace_list_wings`, plus `kg_*`, `traverse`, tunnels, status.

## Verification (run per profile before reporting done)

```bash
HERMES_HOME=<home> MEMPALACE_PALACE_PATH=<leaf> memchorus-doctor --deps
HERMES_HOME=<home> MEMPALACE_PALACE_PATH=<leaf> memchorus-doctor --palace-layout --strict
HERMES_HOME=<home> hermes mcp test mempalace    # expect: ✓ Connected + tool count
```

**Updating (box-wide):** memchorus **and** mempalace are **separate packages from separate repos** — `BuboTheWise/MemChorus` (master) and `BuboTheWise/mempalace` (develop) — and **both** must be pip-installed into the canonical venv; one without the other leaves the MCP server missing. Neither is on PyPI; install from git URLs: `<venv>/bin/python -m pip install --no-input "memchorus @ git+https://github.com/BuboTheWise/MemChorus.git@master" "mempalace @ git+https://github.com/BuboTheWise/mempalace.git@develop"`. Doctor's `version_alignment` check (installed vs in-process) is the post-update gate. Verify an existing install's provenance (GitHub vs local clone, our fork vs upstream) with `references/install-source-verification.md` — do not trust `pip list` or version strings for origin. The gateway's in-process copy only updates on restart (user runs `hermes gateway restart`); CLI binaries pick up the new code immediately.

Per-profile write→store→retrieve round-trip (fast "is it working for me?" check, complements the isolation smoke):
1. `mempalace_checkpoint` with 1 verbatim item into the profile's own wing — capture the returned `drawer_id`.
2. `mempalace_get_drawer(drawer_id)` — content must match exactly (and `filed_at` present) for the profile to be healthy end-to-end.
3. `mempalace_status` — `sqlite_integrity.ok`, correct `palace` path, `library_versions.stale: false`.

When MCP tools aren't in your live session (server down, or the session predates the reconcile), drive the handlers **in-process** against the profile's leaf — the same code path the MCP server runs:

```python
import sys, os
LEAF = "<profile-home>/.mempalace/palace"
sys.argv = ["mempalace-mcp", "--palace", LEAF]   # BEFORE import: mcp_server parses argv at module load
os.environ["MEMPALACE_PALACE_PATH"] = os.path.abspath(LEAF)
from mempalace import mcp_server as M
add = M.tool_add_drawer(wing="<profile>_LEARNING", room="onboarding",
                        content="round-trip verification", added_by="verify")
sr  = M.tool_search(query="round-trip verification", limit=3, wing="<profile>_LEARNING")
```

Run under the env's python (the one that has mempalace installed). `add` returns `success=True` + a search hit + `chroma.sqlite3` appearing in the leaf = working end-to-end, no MCP client needed.

Write→read isolation smoke (deterministic):
1. Per profile, write one unique marker drawer via **that profile's own MCP connection** (`mempalace_add_drawer` into a shared wing, e.g. `DECISION`) — the failure mode is a child bound to the wrong leaf, so the write must go through that profile's connection, not yours.
2. Per profile, list that wing with `mempalace_list_drawers` (limit ≤ 100).
3. PASS = each marker appears in **exactly one** profile's listing. Any bleed = leaf/path misalignment — don't declare isolation until the matrix is clean.
4. **File-level bleed check (connection-free, fastest):** marker tokens are plain text inside each leaf's `chroma.sqlite3` — run `grep -ac '<TOKEN>' <profile-home>/.mempalace/palace/chroma.sqlite3*` (the glob also catches `-wal`/`-shm`: a freshly written token can sit ONLY in the WAL, so a sqlite-only grep false-negatives) across every profile. Exactly one non-zero expected (the owner; multiple hits in its own file are normal — the token sits in several tables/indexes). A token in any other profile's file = misbound connection, regardless of what the MCP listing showed.
5. **Drawer-ID roundtrip proof:** verify the returned `drawer_id` exists as an exact `embeddings_queue.id` value in the owner leaf — NOT in `embedding_metadata.string_value` (a metadata-only search misses every drawer ID; proven in the 2026-12-18 ISO cycle).

For delegating the per-profile self-test (exact card, reply format, matrix aggregation): `references/self-test-card.md`.

Note: `mempalace_search` results can be legitimately empty even when the palace has drawers (filter/ID-space mismatch above) — an empty search is not proof of an empty store; rely on `mempalace_list_drawers`/`mempalace_status` for store state.

## Making it live

- The gateway hot-reconciles config: **newly-added** MCP servers spawn as children without a restart (evidence in `~/.hermes/logs/gateway.log`: "MCP servers reconciled with config … added=['mempalace']"). A full config rewrite re-triggers the rescan the same way: `touch <profile>/config.yaml`, wait a few seconds, then confirm the child spawned in `gateway.log`/`ps` — it must point at that profile's own leaf.
- **Already-running** agent sessions (started before the config) do NOT pick up the new server — connections persist for the agent process lifetime. A gateway restart is what actually injects the tools into every session.
- Restarting the gateway from inside its own session hits the text-matching guard (see the `hermes-agent` skill, cli-reference). Easiest: hand the user `hermes gateway restart` for their own shell.
- After restart, verify per profile: `ps -eo args | grep [m]empalace-mcp` shows exactly one child **per profile** with the correct `--palace <leaf>`, and re-run `hermes mcp test mempalace`.
- Deleted-profile remnants (if the user removes one): a stale profile dir, `profiles/.deleted/<slug>` tombstone, `installs/<hash>/bootstrap/<slug>.json` record, and a stale `gateway_routing` row in the **base** profile's `state.db`. File remnants: `fuser` first (nothing must hold them), then `rm -rf`/`rm -f`. Routing row: `hermes profile purge-identity <slug>` — idempotent first-class CLI; run **after** a gateway restart (it reloads the routing index). Do not hand-edit a live gateway's state.db. A restarted gateway can **resurrect an empty `profiles/<stub-slug>/` dir** for a not-yet-purged routing row (gateway.log: `profile '<slug>' has no resolvable home … refusing to fall back to the ambient store`) — so the remnant check belongs at the very end, after the restart: `ls ~/.hermes/profiles/` must show only live profiles before you call cleanup done (`rmdir` the resurrected stub).

## Ecosystem boundaries (ours vs Hermes-managed)

- **Project separation (user standing rule, 2026-12-11):** the project line is **MemChorus**; **MemPalace is its storage backend** (MemChorus uses MemPalace) — the two are tracked as ONE project. The **Hermes agent runtime is NOT relevant to this separation**: never fold hermes-agent state (checkout drift, updates, its venv/provisioning) into MemChorus/MemPalace project status, reports or cards. hermes-agent is only the host that runs the plugin; mention it at most as the cause of an environmental event, never as a tracked project item.
- Two kinds of Python envs: **tools-python** (`~/.hermes/tools/python-3.14…`, our canonical runtime for mempalace/memchorus) and **Hermes-managed install runtimes** (`~/.hermes/installs/<hash>/` with facts.json/selected.json/bootstrap records). Never delete/edit the installs tree — it is Hermes' own package management (bootstraps once per profile; its `bootstrap/<slug>.json` for a deleted profile is a safe-to-rm dead record, the rest is Hermes' to manage). **First-class home for these packages is the currently-adopted pm env** (`installs/<hash>/environments/<hash>/venv`, uv-locked, recorded in `facts.json`/selected): the gateway spawns `mempalace-mcp` and resolves plugin entry points from it. It does NOT survive re-provisioning blindly — a re-provision can mint a NEW adopted env without memchorus (observed 2026-12-11 ~12:59: fleet-wide SANKA death); the Aedifico 0.3.1 sweep Step-1 auto-heal restores it into the current adopted env. When envs diverge, target whatever the RUNNING gateway actually resolves (check via `hermes gateway status` / adopted-env facts), not yesterday's path.
- Default profile = base home `~/.hermes`; **there is no `profiles/default/`**. Other profiles = `~/.hermes/profiles/<name>`; each palace leaf at `<home>/.mempalace/palace`.
- Footprint rule (user standing preference): never edit third-party or Hermes code. Allowed footprint = configs (`config.yaml`, `memchorus.yaml`) + data (palace leaves, backups) + additive symlinks in `~/.hermes/bin/`. Verify code cleanliness with `git status --porcelain` in `~/.hermes/hermes-agent` (expect empty) and confirm site-packages reads were read-only.

## Sync Policy

This skill is synced monthly from source per the `sync-monthly` convention. Profile maintainers should pull updates on their schedule or when notified of breaking changes via the project's changelog.