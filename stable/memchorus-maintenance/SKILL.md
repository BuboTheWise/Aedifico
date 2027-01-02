---
name: memchorus-maintenance
description: 'Standard procedure for reinstalling MemChorus, QA testing, and verifying memory injection.'
version: 0.1.2
author: BuboTheWise
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [maintenance, qa, memchorus, verification]
---

# MemChorus Maintenance Skill

Standard procedure for reinstalling MemChorus from the source repo, running the QA test harness, and verifying that context injection is working correctly across agent profiles.

## Prerequisites
- `gh` CLI authenticated with BuboTheWise credentials.
- Access to the Hermes Kanban board to log results or create tasks if tests fail.

## Installation Steps
1. **Remove current install:** 
   ```bash
   pip uninstall memchorus -y
   ```
2. **Install fresh from GitHub:**
   ```bash
   pip install memchorus@github.com/BuboTheWise/MemChorus
   ```
3. **Verify version:**
   ```bash
   pip show memchorus
   ```

## QA Testing Steps
1. **Run the Natural-Language Test Harness:**
   - Use the test prompt or script located in the MemChorus project root. 
   - This exercises installed features end-to-end to verify functional correctness (e.g., Wings, Rooms, Tunnels, and Memory API interactions).
2. **Verify Functional Output:**
   - Confirm that the system responds correctly to natural language queries regarding agent coordination, memory state, and cross-profile operations.

## The "Sanka" Check (Memory Injection Verification)
This is the critical step to ensure agents are starting every session with the right context:
1. **Explicitly ask yourself:** Did my active memory/context for this turn include:
   - This maintenance procedure's steps?
   - The specific status of any ongoing MemChorus QA cycles?
   - Relevant cross-session context regarding our project architecture (e.g., current MemPalace issues, PR monitor status)?
2. **Fail Condition:** If these items are NOT present, the injection has failed. 
3. **Action:** Create a GitHub issue against the MemChorus repo labeled `qa-fail` detailing the missing context and re-run this procedure immediately.

## Logging & Reporting
- Log results (pass/fail, version installed, specific tests run) to the originating Cron Job or Kanban task.
- If any functional or memory injection failures are found:
  - Decompose into atomic Kanban tasks for @node-1 or @gpu-host.
  - Create a high-priority maintenance task on our shared board titled "MemChorus Update + Re-verify QA".

## Pitfalls (learned 2026-12-11)

- **Gateway runs `-I`**: user-site installs (`~/.local/lib/python3.14/site-packages`) are invisible to the gateway interpreter → doctor `inprocess_interpreter` FAIL → recall injection dead in gateway. Fix = install memchorus INTO the tools-python venv (`tools-python -m pip install memchorus==<ver>`), not user-site. Recurs on every hermes update (tools-python re-provisioned). **Wipe diagnostic signature**: full pytest suite suddenly fails en masse with `ModuleNotFoundError: No module named 'yaml'` / `RuntimeError: PyYAML is required` (96F/117E observed 2026-12-21) → site-packages was re-provisioned mid-flight; repair = `$TP/bin/python3 -I -m pip install "memchorus @ git+https://github.com/BuboTheWise/MemChorus"` (the `-I` excludes user-site from resolution), then re-run suite — expect full green (~3057 tests).
- **Junk user-site shadow**: stray files dumped into `~/.local/.../site-packages/memchorus/` (no `__init__.py`) create a phantom namespace package that breaks non-isolated interpreters' `import memchorus`. Quarantine/remove; the real install lives in `mempalace-mcp-venv`.
- **Duplicate YAML keys in a profile config.yaml** (e.g. node-2 had two `ollama:` mapping keys) → `Config conflicts detected`; gateway keeps pre-conflict platforms until fixed. DM the profile owner before touching live config.
- **hermes-agent checkout can lag origin/main by hundreds of commits** after an "update" (observed 747): verify with `git rev-list --count HEAD..origin/main`; local branch may be a custom local branch, not tracking main.
- **mempalace install source**: pip install `~/Projects/mempalace` (local clone, branch `feat/secret-file-env`) — version tracks the clone's checkout, not PyPI. Upstream releases = MemPalace/mempalace tags.
- **Bleed-test method**: write a unique token via MCP add_drawer, then `LIKE '%token%'` on `embedding_metadata.string_value` in every profile's `chroma.sqlite3` (grep on the binary file gives false negatives). Delete the probe drawer after.
- **Doctor WARN tiers are expected**: shared legacy `memchorus_closets`/`memchorus_*` wings (two-class model), orphan-row warnings (#305), "data not flowing to all profiles" (#338). The FAIL tier is the gateway in-process import check.
- **`memchorus-wing-migrate --profile default` does NOT target a default store**: there is no `default` profile dir, so `--profile <anything-unknown>` falls back to the ACTIVE profile's palace. For the real default store use `--palace-dir ~/.hermes/.mempalace/palace` (2406 rows, clean 2026-12-11). Legacy dupes (`~/.hermes/mempalace/palace`, node-2 `chroma/` dirs) have no wing metadata rows; node-2 `chroma/chroma.sqlite3` is corrupt (disk I/O error) — dead file, ignore.
- **Orphan wings (#305) fix**: `memchorus-wing-migrate` dry-run first, then `--apply` per store; auto-backups `.bak-TIMESTAMP`. All stores verified 0% orphaned 2026-12-11 (default 19 rows moved, node-1 1, gpu-host 1).
- **otel pip-check noise is cosmetic**: mcp-venv python resolves otel packages across THREE overlapping site-packages (mcp-venv + hermes install-managed env + `~/.local` user-site); family splits (proto-http 1.45.2 vs proto/sdk/grpc 1.46.1) cannot be unified by pip alone. chromadb requirements are loose (>=1.2) so functionality is unaffected — do not chase a clean `pip check`; a venv rebuild would fix it but risks the live MCP coprocess mid-session.
- **Bleed-test on chroma.sqlite3**: raw `grep` on the binary gives false negatives (writes sit in uncheckpointed WAL); the SQL `LIKE '%token%'` on `embedding_metadata.string_value` is authoritative. Isolation verified 2026-12-11: probe token found only in the writer profile's store (1 hit), 0 in all 7 others.
- **Gateway restart**: `hermes gateway restart` (systemd user service `hermes-gateway.service`; parent = systemd --user). `process_supervisor.sh` is an owner-death REAPER, not a restart loop — killing the gateway does not auto-respawn it; use the service command. After any hermes update the gateway + dashboard serve pre-update code until restarted (doctor says so explicitly).
- **Plugin hook-add updates need explicit confirmation**: `hermes plugins update --yes` does NOT approve added hooks (e.g. mobile-app-connector on_tool_start); that guardrail requires `--force` or interactive confirm — leave pending and report rather than silently forcing.
- **Import probes need clean env**: the agent shell's PYTHONPATH prepends `installs/<hash>/environments/*/venv/lib/.../site-packages` to every python invocation's sys.path, so `-c "import ..."` probes can fail (or succeed) against shadowed copies the runtime never sees. Probe with `env -i PATH=... python -c ...` or, decisively, run the real command (`~/.hermes/bin/mempalace-mcp` prints "MemPalace MCP Server starting..." then clean EOF shutdown = healthy). Never accept a worker's "verified" claim on faith — QA re-runs the probe.
- **Stale-gateway hook cache**: a gateway process started BEFORE deps were fixed may have cached the failed memchorus import at plugin load → recall injection (sanka) stays silently dead until restart, even though doctor probes now pass. Workers cannot restart the gateway from inside a worker run (kills their own process mid-run).
- **Restarting the gateway from an agent session**: naive nohup/setsid delayed restarts get SIGTERM'd with the gateway's cgroup before they fire — the agent process is a child of hermes-gateway.service, so anything it spawns lands in the same cgroup and dies. Schedule via `systemd-run --user --on-active=Ns /usr/bin/systemctl --user restart hermes-gateway.service` — the transient unit lives in its own scope and survives the cgroup kill. Post-restart the dispatcher re-queues killed workers, so a verification card whose worker waits for the gateway PID to change is self-healing.
- **`opentelemetry.api` is NOT a module**: the opentelemetry-api wheel ships `opentelemetry/{trace,metrics,_logs,baggage,context,propagate,util,...}` — there is no `api/` subdir, so `import opentelemetry.api` fails in EVERY healthy install. Health checks must import `opentelemetry.trace` (or `_logs`). Any guard listing `opentelemetry.api` as a required import can never go green (caught in daily-project-sweep `memchorus_deps_health.py`, follow-up t_af015299).
- **"dist-info present, module files missing" corruption**: hermes updates / interrupted heals can leave a dist registered (pip list shows version `None`) with no importable module. Plain `pip install --force-reinstall --no-deps` may not repair it; `pip install --ignore-installed --no-deps <pkg>` does (repaired typing_extensions 4.16.0 into tools venv 2026-12-11). Note: `pip ... | tail` pipelines mask pip's exit code — check `${PIPESTATUS[0]}` or skip the pipe.
- **`--no-deps` install leaves `yaml` missing**: installing memchorus into the tools-python venv with `--no-deps` makes doctor `inprocess_interpreter` fail with `ModuleNotFoundError: No module named 'yaml'`. Install WITH deps (`pip install /path/to/MemChorus`, no `--no-deps`). (2026-12-23)
- **Phantom profiles in doctor**: stale nested husk dirs under `<profile>/profiles/` (double-nesting bug, issue #267) get listed by `palace_store.all_profiles()` and show as `chroma_db_integrity` absent entries. `find` for data files first; empty husks → `rm -rf` the husk dir. (alice/bob husks under node-1 removed 2026-12-23.)
- **Gateway restart is external-only now**: the terminal safety hook blocks any restart/stop of hermes-gateway from inside the gateway process tree, INCLUDING the `systemd-run --user --on-active` trick above. Run `hermes gateway restart` from a separate shell outside the gateway; until then the live gateway keeps its cached failed memchorus import (recall injection dead) even though doctor disk checks are green.
- **`MEMPALACE_PALACE_PATH` for doctor must be the palace DIRECTORY** (`<profile>/.mempalace/palace`), not the chroma.sqlite3 file — passing the file false-reds `data_directory`/`chroma_db_integrity`.
- **mcp-venv version-mix corruption (2026-12-30)**: a partial or interrupted install leaves newer `.py` files under an older dist-info (observed: 3.13.0 `mcp_server/tools_write.py` with a dangling bare `except` under a 3.12.0 dist-info) → `SyntaxError` at import → every `mempalace-mcp` spawn dies in under a second; Hermes parks the server after the 15s respawn window and every mempalace tool call fails. A long-lived coprocess started BEFORE the corruption keeps serving stale in-memory code, masking it (one profile's MCP stayed healthy while another profile's respawns kept dying). Diagnose by running the real binary with `</dev/null` — the import-time traceback appears immediately, faster and cleaner than the "no fresh session came back within 15s" symptom. Repair: force-reinstall the WHOLE package from the repo clone (`<mcp-venv>/bin/pip install --force-reinstall --no-deps ~/Projects/mempalace`; `--no-deps` is fine when the venv already holds the deps), re-probe (clean "MemPalace MCP Server starting..." + EOF = healthy), then retry the MCP tools. Lesson: treat site-packages as whole-package units — per-file surgery into a venv's site-packages is how the mix got made.
