# Aedifico Board Live Server — Spec

## Purpose
A lightweight web service that shows the Hermes kanban board as a live dashboard. Replaces manual `kanban_list` calls and stale report files with always-current visualization.

## Architecture
```
┌──────────────┐     ┌──────────────────┐     ┌─────────────┐
│  User Browser │────▶│  FastAPI server  │────▶│ kanban CLI  │
│   (HTML/JS)  │◀────│  (port 8091)     │◀────│ (hermes)    │
│              │◀────│                  │     └─────────────┘
│              │     │                  │
└──────────────┘     └──────────────────┘
```

- **Runtime:** Python 3.12+ — FastAPI + Uvicorn
- **Frontend:** Single-page HTML/JS served staticly (no build step)
- **Data fetch:** `hermes cron runs ...` / `kanban_list` CLI wrapper or direct API if available
- **Refresh model:** Polling every 60s (configurable) + manual `/refresh` button

## Endpoints

### `GET /`
Returns the dashboard HTML page. Client-side JS polls `/api/tasks` every 60s for updates. Shows:
- Agent WIP table (running/ready/blocked per profile)
- Task count summary (active, completed in 14d, total)
- Bottleneck heatmap (>2 queued = amber, >3 = red)
- Top-level blocker chain (HW gates, cron failures)

### `GET /api/tasks`
Returns fresh kanban data as JSON:
```json
{
  "agents": {
    "gpu-host": { "running": ["E4"], "ready": ["C1", "NOM-8 HW", "FW-3 HW"], "blocked": [] },
    "node-2":  { "running": ["F1 REWORK"], "ready": ["I1", "H1", "D1 land"], "blocked": [] },
    "node-1":   { "running": [], "ready": ["E6"], "blocked": [] }
  },
  "summary": {
    "total": 539,
    "completed_14d": 411,
    "critical_path": ["HW gate", "cron runtime"]
  }
}
```

### `GET /api/runtime`
Returns installed service versions per profile:
```json
{
  "profiles": {
    "orchestrator-host": {
      "MemChorus": "2.0.81",
      "MemPalace": "latest (git HEAD)",
      "Polygraph": "not installed",
      "Aedifico": "feature/aedifico-dry-run-feature"
    },
    "gpu-host": { ... },
    "node-1":     { ... },
    "node-2":    { ... }
  },
  "last_check": "2026-12-03T06:15:00Z",
  "outdated": ["gpu-host/MemPalace", "node-1/Aedifico"]  // not on latest/main
}
```

**Data collection method:**
- MemChorus: `pip show memchorus` or local repo `git rev-parse HEAD` vs upstream main
- MemPalace: clone path + `git status`/HEAD vs upstream main (if installed)
- Polygraph: `hermes skills list | grep polygraph` or local install check
- Aedifico: `git rev-parse --abbrev-ref HEAD` if cloned, else "not installed"
- Each profile's `~/.hermes/skills/` and `~/.hermes/plugins/` listing

**Display:** Per-agent badge grid. Green = on latest/main, amber = behind by ≤2 commits, red = behind or not installed, gray = N/A. Clickable badges show full version/detail popover.

### `POST /refresh`
Forces a fresh kanban data pull + returns updated JSON. UI button triggers this via fetch/JS.

### `GET /health`
Returns `{"status": "ok"}` for uptime monitoring.

## Data Layer
- **Primary:** `hermes cron runs ...` output or direct CLI call to fetch kanban state
- **Fallback cache:** Last-known JSON file (served when data fetch fails, marked `stale:true`)
- **Update strategy:** On each `/api/tasks` request — attempt live fetch → fall back to cache with staleness indicator

## UI Design
- Dark-themed card layout matching Hermes desktop aesthetic
- **Two-panel layout:** (1) Board state table (above), (2) Runtime health grid (below/right panel)
- Agent columns horizontally (gpu-host | node-2 | node-1) within each section
- **Board section** per column: Running tasks list (green accent), Ready queue (amber), Blocked (red)
- **Runtime section** per agent: badge grid — MemChorus, MemPalace, Polygraph, Aedifico, etc.
  - Green badge = on latest/main, amber = ≤2 behind, red = >2 behind or not installed, gray = N/A
  - Hover/click shows version detail + last-check timestamp
- Top summary bar: total tasks, completion velocity, bottleneck flags
- Refresh indicator: pulsing dot when fetching, checkmark on success
- Separate "Refresh board" and "Check runtimes" buttons (the latter is heavier — manual trigger only)

## Configuration
```ini
[board-server]
host = 0.0.0.0                       # default LAN/tailnet bind
port = 8091                          # listen port
refresh_interval = 60                # auto-poll seconds
cache_ttl = 300                      # stale threshold seconds
kanban_path = ~/.hermes              # hermes root for kanban data
```

## Dependencies
- `fastapi` + `uvicorn[standard]` (already in Aedifico's dependency pool or one new install)
- No frontend frameworks — vanilla JS fetch + DOM updates (~300 lines max)
- Optional: `jinja2` for server-side template if HTML gets complex

## Non-goals (out of scope)
- Authentication (localhost-only service, no auth needed)
- Task editing/management (read-only dashboard)
- Push notifications (polling model sufficient)
- Mobile responsive perfection (usable on desktop/laptop viewport primarily)

## Run Command
```fish
python3 -m aedifico_board.board_server
# or
python3 -m uvicorn aedifico_board.board_server:app --host 0.0.0.0 --port 8091
```

Access at: http://localhost:8091

The server binds to 0.0.0.0 by default for trusted LAN/tailnet access (override with `--host 127.0.0.1` or `AEDIFICO_BOARD_HOST=127.0.0.1` to restrict to loopback).
For intentional access from another trusted machine, explicitly set
--host <address> or AEDIFICO_BOARD_HOST. The CLI flag takes precedence over
the environment variable. Use --port to change the listen port.

```fish
python3 -m aedifico_board.board_server --host <address> --port 8091
```
