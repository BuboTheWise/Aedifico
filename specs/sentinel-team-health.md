# Aedifico Sentinel — Team Health Dashboard

## Purpose

A lightweight, self-contained web dashboard that provides a **snapshot view** of team health — agent status, skill freshness, service health, and workload balance. Auto-refreshes every 60–120 seconds. Designed to be OPSEC-safe, generic (usable by any Hermes team), and deployable with zero external dependencies beyond Python stdlib.

This replaces the informal "is everyone working?" question that surfaces during sessions with a persistent, glanceable answer. It is **not** a real-time monitoring system; it is a health pulse check that answers: *"Can I trust the team to do what it says today?"*

## Scope — What Sentinel Shows

### 1. Team Pulse (top banner)
- Active vs idle vs offline agents
- Total ready + running tasks across kanban board
- Critical failures count (MemChorus KG empty, cron jobs failing, etc.)

### 2. Agent Cards (expandable detail per agent)
Each card shows:
- **Name + Status**: colored dot (green = healthy heartbeat, yellow = stale >5min, red = offline/stalled)
- **Current Work**: task list with status badges
- **Skill Freshness**: up-to-date vs behind badge per tracked skill (local SHA vs git remote)
- **Capacity Estimate**: uptime + system health → "good", "stressed", or "low"
- **Last Seen**: timestamp of last heartbeat

### 3. Service Health
- **Kanban DB**: read/write probe at startup
- **Ollama**: HTTP probe on configured port — model list, response time, VRAM usage
- **MemChorus KG**: file existence + size check (empty = structural gap flagged yellow)
- **Cron Jobs**: last-run timestamps for configured jobs

### 4. Rebalancing Signals (observation only — never automated)
| Signal | Detection Logic | Alert Example |
|---|---|---|
| Work Concentration | Any agent holding >40% of active tasks | "gpu-host has 6 tasks, node-2 has 1" |
| Blocked Queue Depth | Tasks in todo/blocked >24h old | "3 tasks blocked on t_f9fcf158 (12h)" |
| Stale Work | Assigned tasks to agents with no heartbeat in >N hours | "t_b1617290 assigned to node-2 — no heartbeat in 4h" |
| Skill Divergence | Multiple profiles behind on tracked skills | "team-sitrep: 3 at abc123, 2 at def456" |
| Capacity Mismatch | Agent with low uptime/high stress holding work | "orchestrator-host: cpu 92%, running t_1a0ec761 (heavy)" |

### 5. Skill Version Audit (per profile)
This addresses the gpu-host stale-skill issue from December 3rd:
- Per-profile installed skills + their commit/SHA
- Latest known version from git remote (`git ls-remote origin refs/heads/main`)
- Badge: `✓ up-to-date` / `⚠ N commits behind` / `✗ forked (local SHA != upstream)`
- Configurable skill list — teams track only what matters to them

## Architecture

```
┌──────────────┐     ┌──────────────────┐     ┌─────────────────┐
│  User Browser │────▶│  Sentinel server │────▶│ Heartbeat files │
│   (HTML/JS)  │◀────│  (port 9100)     │◀────│  /shared/status │
│              │◀────│                  │     └─────────────────┘
│              │     │                  │
│              │◀────│ kanban CLI probe │
│              │     │ git status probes│
│              │     │ Ollama HTTP probe│
└──────────────┘     └──────────────────┘
```

### Data Flow

1. **Heartbeat writers** (one per agent/box) run `heartbeat.py` every 5–10 minutes, writing JSON to a shared directory:
   ```json
   {
     "profile": "orchestrator-host",
     "hostname": "orchestrator-host",
     "timestamp": "2026-12-04T18:30:00Z",
     "status": "running|idle|blocked|offline",
     "current_tasks": ["t_edd389b2", "t_abfe90c5"],
     "skill_versions": {
       "team-sitrep": {"local_sha": "abc123", "remote_sha": "def456"},
       "kanban-task-management": {"local_sha": "ghi789", "remote_sha": "jkl012"}
     },
     "uptime_seconds": 86400,
     "system": {
       "cpu_percent": 45.2,
       "memory_percent": 67.8
     }
   }
   ```

2. **Sentinel server** reads heartbeat files + runs lightweight probes (kanban CLI, git status, Ollama HTTP) on demand when the dashboard refreshes.

3. **Dashboard** renders HTML/JS that auto-refreshes every 60–120 seconds via polling. No WebSocket needed.

### OPSEC & Privacy Design
- Each agent writes only its own data — no external data collection, no scraping credentials
- Heartbeat files are readable JSON on disk; agents control what they publish
- No SSH to remote boxes; remote reachability is determined by whether an agent's heartbeat arrives
- Configurable skill list per team — teams decide what to track
- Zero hardcoded credentials in the dashboard code

## Implementation Plan

### Phase 1 (MVP)
**Goal**: Observable health snapshot. Nothing automated.

| Component | Details |
|---|---|
| `server.py` | Single Python stdlib script, HTTP server on configurable port |
| `heartbeat.py` | Agent heartbeat writer — runs via cron or background process |
| `config.example.toml` | Template for teams to fill: shared dir path, refresh interval, tracked skills, probe targets |
| HTML/JS dashboard | Auto-refreshing single page, no frameworks, zero deps |
| Data probes | kanban CLI (`kanban_list`), git status, Ollama HTTP probe, MemChorus file check |

**File structure**:
```
sentinel/
├── server.py            # HTTP server + data aggregation
├── heartbeat.py         # Heartbeat writer (per-agent)
├── config.example.toml  # Template for teams
├── templates/health.html  # Auto-refreshing dashboard
├── README.md            # Setup instructions, OPSEC notes
└── scripts/
    └── start-sentinel.sh  # Convenience launcher
```

### Phase 2 (When MVP proves useful)
- Rebalancing signal table with configurable thresholds
- Optional push notifications on critical failures (email/IM via existing channels)
- Historical data aggregation for velocity trends (per-agent completion rates over rolling window)
- Per-team configuration presets (solar-powered teams vs always-on teams have different thresholds)

## Design Constraints
- **No external Python dependencies** — stdlib only, or `tomllib` (3.11+) / fallback to manual TOML parsing
- **No SSH, no creds in code** — heartbeat-based data model only
- **Generic by design** — any Hermes team should be able to copy this repo and configure it
- **Single binary/server process** — easy to deploy on any Linux/Mac box
- **Manual start or systemd service** — no orchestration complexity

## Open Questions (for iteration)
1. Heartbeat frequency: 5min vs 10min tradeoff?
2. Skill tracking granularity: configurable per team, but should there be default recommendations?
3. Rebalancing thresholds: what feels like "too much work" for one agent? 4 tasks? 5?
4. MemChorus KG status: shown as yellow (known-empty) vs red (unexpected)? Or both with user-configurable classification?
5. Data retention: heartbeat files keep latest state only, or historical log per agent for velocity calculations?
