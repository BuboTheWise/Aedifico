"""FastAPI app for Aedifico board live server.

Standalone product code: no harness kernel imports. The kanban board
is read directly from the SQLite database (read-only URI), defaulting to
~/.hermes/kanban.db and overridable via the HERMES_KANBAN_DB env var.
"""

import json
import os
import sqlite3
from datetime import datetime

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

def _load_profile_mapper():
    import importlib.util
    from pathlib import Path as _Path
    candidates = [p / "aedifico_profiles.py" for p in _Path(__file__).resolve().parents]
    candidates.append(_Path.home() / "Projects" / "Aedifico" / "aedifico_profiles.py")
    for candidate in candidates:
        if candidate.is_file():
            spec = importlib.util.spec_from_file_location("_aedifico_profiles", candidate)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    return None

_profile_mapper = _load_profile_mapper()

def _profile(alias):
    return _profile_mapper.profile(alias) if _profile_mapper else alias


app = FastAPI(
    title="Aedifico Board Live Server",
    description="Live dashboard for Hermes kanban board",
    version="0.1.0"
)

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_PATH = os.path.join(ROOT_DIR, "static")
os.makedirs(STATIC_PATH, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_PATH), name="static")

# Agents shown on the board (team pool). DB rows for any other assignee are
# added dynamically, so the board never silently drops work.
DEFAULT_AGENTS = [_profile(n) for n in ("node-1", "gpu-host", "node-2", "orchestrator-host")]
BOARD_STATUSES = ["running", "ready", "blocked"]


def kanban_db_path():
    """Kanban SQLite path: env override, default ~/.hermes/kanban.db."""
    return os.environ.get("HERMES_KANBAN_DB") or os.path.expanduser(
        "~/.hermes/kanban.db"
    )


def empty_agents(names=None):
    """Empty per-agent buckets; known team agents first, then extras."""
    ordered = [n for n in (names or []) if n]
    for n in DEFAULT_AGENTS:
        if n not in ordered:
            ordered.append(n)
    return {n: {s: [] for s in BOARD_STATUSES} for n in ordered}


@app.get("/health")
async def health_check():
    """Health check endpoint."""
    return {"status": "ok"}


@app.get("/")
async def dashboard():
    """Serve the dashboard HTML page."""
    version = app.version or "0.1.0"
    safe_version = str(version).replace("{", "<<{").replace("}", "}}>>")
    html = HTML_TEMPLATE.replace("<<VERSION>>", safe_version)
    agents_json = json.dumps(DEFAULT_AGENTS).replace("<", "\\u003c")
    html = html.replace("<<AGENTS>>", agents_json)
    return HTMLResponse(content=html)


@app.get("/api/tasks")
async def get_tasks():
    """Live kanban board state, grouped by assignee and status.

    Reads the `tasks` table read-only. Never falls back to a hardcoded
    empty structure: errors surface in an `error` field.
    """
    agents = empty_agents()
    total = 0
    completed_14d = 0
    error = None

    conn = None
    try:
        conn = sqlite3.connect(f"file:{kanban_db_path()}?mode=ro", uri=True)
        cur = conn.cursor()
        cur.execute(
            "SELECT assignee, status, title FROM tasks "
            "WHERE status IN ('running', 'ready', 'blocked') "
            "ORDER BY assignee, status, title"
        )
        for assignee, status, title in cur.fetchall():
            if not assignee or assignee.startswith("."):
                continue
            if assignee not in agents:
                agents[assignee] = {s: [] for s in BOARD_STATUSES}
            if status not in agents[assignee]:
                continue
            agents[assignee][status].append(title or "(untitled)")
            total += 1

        cutoff = int(datetime.now().timestamp()) - 14 * 86400
        cur.execute(
            "SELECT COUNT(*) FROM tasks WHERE status = 'done' AND completed_at >= ?",
            (cutoff,),
        )
        completed_14d = cur.fetchone()[0]
    except sqlite3.Error as e:
        error = f"kanban db read failed: {e}"
    finally:
        if conn is not None:
            conn.close()

    return {
        "agents": agents,
        "summary": {
            "total": total,
            "completed_14d": completed_14d,
            "critical_path": [],
        },
        "generated_at": datetime.now().isoformat(),
        "error": error,
    }


def _service_present(*paths):
    """True if any candidate path exists (file or dir)."""
    return any(os.path.exists(p) for p in paths)


@app.get("/api/runtime")
async def get_runtime():
    """Per-profile service state: MemChorus / MemPalace / Aedifico / Polygraph.

    Detection is file-based and synchronous (no subprocess, no venv
    dependence): config file, data dir, or skill dir inside each profile.
    Profiles starting with '.' are filtered out.
    """
    profiles = {}
    profiles_dir = os.path.join(os.path.expanduser("~"), ".hermes", "profiles")
    if os.path.isdir(profiles_dir):
        for name in sorted(os.listdir(profiles_dir)):
            if name.startswith("."):
                continue
            ppath = os.path.join(profiles_dir, name)
            if not os.path.isdir(ppath):
                continue
            skills = os.path.join(ppath, "skills")
            profiles[name] = {
                "MemChorus": "installed"
                if _service_present(
                    os.path.join(ppath, "memchorus.yaml"),
                    os.path.join(skills, "memchorus"),
                )
                else "not installed",
                "MemPalace": "installed"
                if os.path.isdir(os.path.join(ppath, ".mempalace"))
                else "not installed",
                "Aedifico": "installed"
                if os.path.isdir(os.path.join(skills, "aedifico"))
                else "not installed",
                "Polygraph": "installed"
                if os.path.isdir(os.path.join(skills, "polygraph"))
                else "not installed",
            }

    return {
        "profiles": profiles,
        "last_check": datetime.now().isoformat(),
    }


# Raw string: not interpolated, so JS keeps single braces. The template
# tokens are the <<VERSION>> and <<AGENTS>> placeholders.
HTML_TEMPLATE = r'''<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Aedifico Board Live</title>
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; }
        body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: #1a1b2e; color: #e8e9f0; line-height: 1.5; }
        .container { max-width: 1400px; margin: 0 auto; padding: 20px; }
        header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 20px; padding: 15px 20px; background: linear-gradient(135deg, #2d2f4a 0%, #1f2138 100%); border-radius: 12px; box-shadow: 0 4px 12px rgba(0,0,0,0.3); }
        header h1 { font-size: 24px; font-weight: 600; background: linear-gradient(90deg, #667eea 0%, #764ba2 100%); -webkit-background-clip: text; -webkit-text-fill-color: transparent; }
        .refresh-btn { padding: 10px 20px; background: linear-gradient(135deg, #667eea 0%, #764ba2 100%); color: white; border: none; border-radius: 8px; cursor: pointer; font-weight: 500; transition: all 0.2s; }
        .refresh-btn:hover { transform: translateY(-1px); box-shadow: 0 4px 12px rgba(102,126,234,0.4); }
        .refresh-btn:active { transform: translateY(0); }
        .status-bar { display: flex; gap: 15px; padding: 12px 20px; background: #252742; border-radius: 8px; margin-bottom: 20px; font-size: 14px; }
        .status-item { display: flex; align-items: center; gap: 8px; }
        .badge { padding: 4px 12px; border-radius: 20px; font-size: 13px; font-weight: 500; }
        .badge-success { background: rgba(16, 185, 129, 0.2); color: #10b981; }
        .badge-warning { background: rgba(245, 158, 11, 0.2); color: #f59e0b; }
        .badge-danger { background: rgba(239, 68, 68, 0.2); color: #ef4444; }
        .badge-gray { background: rgba(148, 163, 184, 0.2); color: #9ca3af; }
        .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(350px, 1fr)); gap: 20px; }
        .panel { background: #252742; border-radius: 12px; padding: 20px; box-shadow: 0 4px 12px rgba(0,0,0,0.3); }
        .panel h2 { font-size: 18px; margin-bottom: 15px; padding-bottom: 10px; border-bottom: 1px solid #3a3f5c; }
        .agent-column { margin-bottom: 15px; }
        .agent-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; padding: 8px 12px; background: rgba(102,126,234,0.1); border-radius: 8px; }
        .agent-header > span { font-weight: 600; }
        .task-list { list-style: none; }
        .task-list li { padding: 8px 12px; border-radius: 6px; margin-bottom: 6px; font-size: 14px; }
        .li-running { background: rgba(16, 185, 129, 0.15); border-left: 3px solid #10b981; }
        .li-ready { background: rgba(245, 158, 11, 0.15); border-left: 3px solid #f59e0b; }
        .li-blocked { background: rgba(239, 68, 68, 0.15); border-left: 3px solid #ef4444; }
        .runtime-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 10px; }
        .runtime-item { padding: 10px; background: rgba(255,255,255,0.05); border-radius: 8px; text-align: center; }
        .runtime-item:hover { background: rgba(255,255,255,0.1); }
        .runtime-label { font-size: 12px; color: #9ca3af; margin-bottom: 4px; }
        .version-badge { display: inline-block; padding: 4px 10px; border-radius: 15px; font-size: 12px; }
        .footer { text-align: center; padding: 20px; color: #6b7280; font-size: 13px; }
        .loading { opacity: 0.7; }
        .error-box { color: #ef4444; padding: 8px 12px; }
    </style>
</head>
<body>
    <div class="container">
        <header>
            <h1>Aedifico Board Live</h1>
            <button class="refresh-btn" onclick="fetchData()">Refresh Board</button>
        </header>

        <div class="status-bar">
            <div class="status-item">
                <span class="badge badge-success" id="apiState">&#10003; API Connected</span>
            </div>
            <div class="status-item" id="lastUpdate">
                Last update: <strong id="updateTime">--</strong>
            </div>
        </div>

        <div class="grid">
            <div class="panel">
                <h2>Board State</h2>
                <div id="board-content" class="loading">Loading...</div>
            </div>

            <div class="panel">
                <h2>Service Runtime</h2>
                <div id="runtime-content" class="loading">Loading...</div>
            </div>
        </div>

        <div class="footer">
            <span>Aedifico Board Live Server &bull; Polling every 60s &bull; Version <<VERSION>></span>
        </div>
    </div>

    <script>
        const API_BASE = window.location.origin;
        const POLL_INTERVAL = 60000; // 60 seconds
        const AGENTS = <<AGENTS>>;
        const STATUSES = ['running', 'ready', 'blocked'];
        const STATUS_LABELS = { running: 'Running', ready: 'Ready', blocked: 'Blocked' };
        const STATUS_BADGES = { running: 'badge-success', ready: 'badge-warning', blocked: 'badge-danger' };
        const STATUS_LI = { running: 'li-running', ready: 'li-ready', blocked: 'li-blocked' };
        const SERVICES = ['MemChorus', 'MemPalace', 'Aedifico', 'Polygraph'];

        function escapeHtml(text) {
            if (text === undefined || text === null) return '';
            const div = document.createElement('div');
            div.textContent = String(text);
            return div.innerHTML;
        }

        async function fetchData() {
            try {
                const tasksData = await fetch(API_BASE + '/api/tasks').then(r => r.json());
                const runtimeData = await fetch(API_BASE + '/api/runtime').then(r => r.json());
                updateBoard(tasksData);
                updateRuntime(runtimeData);
                document.getElementById('apiState').className = 'badge badge-success';
                document.getElementById('apiState').innerHTML = '&#10003; API Connected';
                document.getElementById('updateTime').textContent = new Date().toLocaleTimeString();
            } catch (error) {
                console.error('Fetch error:', error);
                document.getElementById('apiState').className = 'badge badge-danger';
                document.getElementById('apiState').textContent = 'API error';
                document.getElementById('board-content').innerHTML =
                    '<div class="error-box">Failed to load board data: ' + escapeHtml(error) + '</div>';
            }
        }

        function updateBoard(data) {
            const boardDiv = document.getElementById('board-content');
            const agents = (data && data.agents) || {};

            // Union of known team agents and anything the API reports.
            const names = AGENTS.slice();
            Object.keys(agents).forEach(n => { if (names.indexOf(n) === -1) names.push(n); });

            let html = '<div class="grid" style="grid-template-columns: repeat(3, 1fr); gap: 10px;">';

            names.forEach(agent => {
                const agentData = agents[agent] || {};
                html += '<div class="agent-column">';
                html += '<div class="agent-header"><span>' + escapeHtml(agent) + ':</span><div style="display:flex;gap:6px;">';

                STATUSES.forEach(status => {
                    const tasks = agentData[status] || [];
                    const badgeClass = STATUS_BADGES[status] || 'badge-gray';
                    if (tasks.length > 0) {
                        html += '<span class="badge ' + badgeClass + '" title="' + STATUS_LABELS[status] + '">' + tasks.length + '</span>';
                    } else {
                        html += '<span class="badge badge-gray" title="' + STATUS_LABELS[status] + '">0</span>';
                    }
                });

                html += '</div></div>';

                STATUSES.forEach(status => {
                    const tasks = agentData[status] || [];
                    if (tasks.length > 0) {
                        html += '<ul class="task-list">';
                        tasks.forEach(task => {
                            html += '<li class="' + STATUS_LI[status] + '">' + escapeHtml(task) + '</li>';
                        });
                        html += '</ul>';
                    }
                });

                html += '</div>';
            });

            html += '</div>';
            boardDiv.innerHTML = html;
        }

        function updateRuntime(data) {
            const runtimeDiv = document.getElementById('runtime-content');
            const profiles = (data && data.profiles) || {};

            let html = '<div class="grid" style="grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 8px;">';

            Object.keys(profiles).sort().forEach(profile => {
                const versions = profiles[profile] || {};
                SERVICES.forEach(service => {
                    const version = versions[service];
                    if (version === undefined || version === null) return;
                    const badgeClass = /not installed/i.test(version) ? 'badge-gray' : 'badge-success';
                    html += '<div class="runtime-item">';
                    html += '<div class="runtime-label">' + escapeHtml(profile) + ' &bull; ' + escapeHtml(service) + '</div>';
                    html += '<span class="version-badge ' + badgeClass + '">' + escapeHtml(version) + '</span>';
                    html += '</div>';
                });
            });

            html += '</div>';
            runtimeDiv.innerHTML = html;
        }

        // Auto-refresh every 60 seconds + initial load.
        setInterval(fetchData, POLL_INTERVAL);
        fetchData();
    </script>
</body>
</html>
'''
