"""FastAPI app for Aedifico board live server."""

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, JSONResponse
import os
from datetime import datetime

app = FastAPI(
    title="Aedifico Board Live Server",
    description="Live dashboard for Hermes kanban board",
    version="0.1.0"
)


@app.get("/health")
async def health_check():
    """Health check endpoint."""
    return {"status": "ok"}

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_PATH = os.path.join(ROOT_DIR, "static")
os.makedirs(STATIC_PATH, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_PATH), name="static")


async def get_dashboard_html():
    """Get the dashboard HTML template."""
    version = app.version or "0.1.0"
    
    # Use raw HTML string to avoid f-string escaping issues
    html_template = r'''<!DOCTYPE html>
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
        .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(350px, 1fr)); gap: 20px; }
        .panel { background: #252742; border-radius: 12px; padding: 20px; box-shadow: 0 4px 12px rgba(0,0,0,0.3); }
        .panel h2 { font-size: 18px; margin-bottom: 15px; padding-bottom: 10px; border-bottom: 1px solid #3a3f5c; }
        .agent-column { margin-bottom: 15px; }
        .agent-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; padding: 8px 12px; background: rgba(102,126,234,0.1); border-radius: 8px; }
        .agent-header span { font-weight: 600; }
        .status-dot { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
        .dot-running { background: #10b981; }
        .dot-ready { background: #f59e0b; }
        .dot-blocked { background: #ef4444; }
        .task-list { list-style: none; }
        .task-list li { padding: 8px 12px; border-radius: 6px; margin-bottom: 6px; font-size: 14px; }
        .running { background: rgba(16, 185, 129, 0.15); border-left: 3px solid #10b981; }
        .ready { background: rgba(245, 158, 11, 0.15); border-left: 3px solid #f59e0b; }
        .blocked { background: rgba(239, 68, 68, 0.15); border-left: 3px solid #ef4444; }
        .runtime-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(120px, 1fr)); gap: 10px; }
        .runtime-item { padding: 10px; background: rgba(255,255,255,0.05); border-radius: 8px; text-align: center; }
        .runtime-item:hover { background: rgba(255,255,255,0.1); cursor: pointer; }
        .version-badge { display: inline-block; padding: 4px 10px; border-radius: 15px; font-size: 12px; margin-top: 5px; }
        .badge-green { background: rgba(16, 185, 129, 0.2); color: #10b981; }
        .badge-amber { background: rgba(245, 158, 11, 0.2); color: #f59e0b; }
        .badge-red { background: rgba(239, 68, 68, 0.2); color: #ef4444; }
        .badge-gray { background: rgba(148, 163, 184, 0.2); color: #9ca3af; }
        .runtime-label { font-size: 12px; color: #9ca3af; margin-bottom: 4px; }
        .footer { text-align: center; padding: 20px; color: #6b7280; font-size: 13px; }
        .loading { opacity: 0.7; }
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
                <span class="badge badge-success">✓ API Connected</span>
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
            <span>Aedifico Board Live Server • Polling every 60s • Version {version}</span>
        </div>
    </div>

    <script>
        const API_BASE = window.location.origin + window.location.pathname;
        const POLL_INTERVAL = 60000; // 60 seconds
        
        async function fetchData() {{
            try {{
                const tasksData = await fetch(API_BASE + 'api/tasks').then(r => r.json());
                const runtimeData = await fetch(API_BASE + 'api/runtime').then(r => r.json());
                updateBoard(tasksData);
                updateRuntime(runtimeData);
                
                const now = new Date().toLocaleTimeString();
                document.getElementById('updateTime').textContent = now;
            }} catch (error) {{
                console.error('Fetch error:', error);
                document.getElementById('board-content').innerHTML = '<div style="color: #ef4444;">Failed to load data</div>';
            }}
        }}

        function updateBoard(data) {{
            const boardDiv = document.getElementById('board-content');
            
            let html = '<div class="grid" style="grid-template-columns: repeat(3, 1fr); gap: 10px;">';
            
            ['cthugha', 'glaux', 'bubo', 'nyarlathotep'].forEach(agent => {{
                const agentData = data.agents[agent] || { running: [], ready: [], blocked: [] };
                
                html += '<div class="agent-column">';
                html += '<div class="agent-header"><span>' + escapeHtml(agent) + ':</span><div style="display:flex;gap:6px;">';
                
                const badgeClasses = { running: 'badge-success', ready: 'badge-warning', blocked: 'badge-danger' };
                const dotClassMap = { running: 'dot-running', ready: 'dot-ready', blocked: 'dot-blocked' };
                
                [[['running', 'Ready queue'], ['ready', 'Blocked tasks']],
                  [['blocked', '']].forEach(([key, label]) => {{
                    const tasks = agentData[key];
                    const badgeClass = badgeClasses[key] || '';
                    const dotClass = dotClassMap[key] || '';
                    
                    html += '<span class="status-dot"' + (dotClass ? ' class="' + dotClass + '"' : '') + '></span>';
                    if (tasks && tasks.length > 0) {{
                        html += '<span class="badge"' + (badgeClass ? ' "' + badgeClass + '"' : '') + '>' + tasks.length + '</span>';
                    }} else if (key !== 'blocked') {{
                        html += '<span class="badge" style="background:rgba(148,163,184,0.2);color:#9ca3af;">-</span>';
                    }}
                }});
                
                html += '</div></div>';
                
                [['running', 'running'], ['ready', 'ready'], ['blocked', 'blocked']].forEach(([statusClass, style]) => {{
                    const tasks = agentData[style];
                    if (tasks && tasks.length > 0) {{
                        html += '<ul class="task-list">';
                        tasks.forEach(task => {{
                            html += '<li class="' + style + '">' + escapeHtml(task) + '</li>';
                        }});
                        html += '</ul>';
                    }}
                }});
                
                html += '</div>';
            }});
            
            html += '</div>';
            boardDiv.innerHTML = html;
        }}

        function updateRuntime(data) {{
            const runtimeDiv = document.getElementById('runtime-content');
            const profiles = data.profiles || {};
            
            let html = '<div class="grid" style="grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 8px;">';
            
            for (const profile of Object.keys(profiles)) {{
                const versions = profiles[profile];
                
                [['MemChorus', 'green'], ['MemPalace', 'green'], 
                 ['Polygraph', 'amber'], ['Aedifico', 'gray']].forEach(([service, baseClass]) => {{
                    const version = versions[service];
                    if (version) {{
                        let badgeClass = baseClass;
                        if (version.includes('not installed') || !version) {{
                            badgeClass = 'badge-gray';
                        }} else if (version.includes('behind')) {{
                            badgeClass = 'badge-green';
                        }}
                        
                        html += '<div class="runtime-item">';
                        html += '<div class="runtime-label">' + escapeHtml(service) + '</div>';
                        html += '<span class="version-badge"' + (badgeClass ? ' "' + badgeClass + '"' : '') + '>' + escapeHtml(version) + '</span>';
                        html += '</div>';
                    }}
                }});
            }};
            
            html += '</div>';
            runtimeDiv.innerHTML = html;
        }}

        function escapeHtml(text) {{
            if (!text) return '';
            const div = document.createElement('div');
            div.textContent = text;
            return div.innerHTML;
        }}

        // Auto-refresh every 60 seconds
        setInterval(fetchData, POLL_INTERVAL);
        
        // Initial load
        fetchData();
    </script>
</body>
</html>'''
    
    return html_template.replace(r'\{version\}', str(version))


@app.get("/")
async def dashboard():
    """Serve the dashboard HTML page."""
    html = await get_dashboard_html()
    return HTMLResponse(content=html)


@app.get("/api/tasks")
async def get_tasks():
    """Get kanban board state."""
    try:
        from hermes_tools import kanban_list
        tasks = kanban_list()
        
        # Build proper JSON response
        if isinstance(tasks, dict):
            return tasks
        
        # If not a dict, return empty structure
        return {
            "agents": {"bubo": {"running": [], "ready": [], "blocked": []}},
            "summary": {"total": 0, "completed_14d": 0, "critical_path": []}
        }
    except ImportError:
        # Fallback if kanban CLI not available
        return {
            "agents": {"bubo": {"running": [], "ready": [], "blocked": []}},
            "summary": {"total": 0, "completed_14d": 0, "critical_path": []}
        }
    except Exception as e:
        print(f"Error fetching tasks: {e}")
        return {
            "agents": {"bubo": {"running": [], "ready": [], "blocked": []}},
            "summary": {"total": 0, "completed_14d": 0, "critical_path": []}
        }


@app.get("/api/runtime")
async def get_runtime():
    """Get service runtime information."""
    try:
        profiles = collect_runtime_info()
        
        # Check for outdated packages
        outdated = check_outdated(profiles)
        
        return {
            "profiles": profiles,
            "last_check": datetime.now().isoformat(),
            "outdated": outdated[:10]  # Limit to first 10
        }
    except Exception as e:
        print(f"Error fetching runtime info: {e}")
        return {
            "profiles": {"bubo": {}},
            "last_check": datetime.now().isoformat(),
            "outdated": []
        }


def collect_runtime_info():
    """Collect runtime information for each profile."""
    profiles = {}
    
    try:
        from hermes_tools import kanban_list, browser_vault
    except ImportError:
        pass
    
    # Check standard Hermes home directory
    hermes_home = os.path.expanduser("~/.hermes")
    
    if os.path.exists(hermes_home):
        # Check for profile directories
        profiles_dir = os.path.join(hermes_home, "profiles")
        if os.path.exists(profiles_dir):
            for item in os.listdir(profiles_dir):
                profile_path = os.path.join(profiles_dir, item)
                if os.path.isdir(profile_path):
                    profile_name = item
                    
                    # Collect runtime info for this profile
                    versions = collect_profile_runtime(profile_path)
                    profiles[profile_name] = versions
    
    # Always include 'bubo' as it's the active profile
    if "bubo" not in profiles:
        profiles["bubo"] = {}
    
    return profiles


def collect_profile_runtime(profile_path):
    """Collect runtime info for a specific profile."""
    versions = {}
    
    # Check MemChorus
    try:
        import subprocess
        result = subprocess.run(
            ["pip", "show", "memchorus"],
            capture_output=True,
            text=True,
            timeout=10
        )
        if result.returncode == 0:
            version_line = [line for line in result.stdout.split("\n") if "Version:" in line][0]
            versions["MemChorus"] = version_line.split("Version:", 1)[1].strip()
    except Exception as e:
        pass
    
    # Check MemPalace
    try:
        mp_dir = os.path.join(profile_path, ".mempalace")
        if os.path.exists(mp_dir):
            result = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True,
                text=True,
                cwd=mp_dir,
                timeout=10
            )
            if result.returncode == 0:
                branch = result.stdout.strip()
                versions["MemPalace"] = f"latest (git {branch})"
                
                # Check if behind main
                try:
                    main_result = subprocess.run(
                        ["git", "rev-parse", "origin/main"],
                        capture_output=True,
                        text=True,
                        cwd=mp_dir,
                        timeout=10
                    )
                    current_result = subprocess.run(
                        ["git", "rev-parse", "HEAD"],
                        capture_output=True,
                        text=True,
                        cwd=mp_dir,
                        timeout=10
                    )
                    
                    if main_result.returncode == 0 and current_result.returncode == 0:
                        main_commit = main_result.stdout.strip()
                        current_commit = current_result.stdout.strip()
                        if current_commit != main_commit:
                            diff_result = subprocess.run(
                                ["git", "rev-list", "--count", f"origin/main..HEAD"],
                                capture_output=True,
                                text=True,
                                cwd=mp_dir,
                                timeout=10
                            )
                            if diff_result.returncode == 0:
                                behind_count = int(diff_result.stdout.strip())
                                if behind_count > 0:
                                    versions["MemPalace"] += f" (behind by {behind_count} commits)"
                except Exception:
                    pass
                    
    except Exception as e:
        pass
    
    # Check Polygraph
    try:
        import subprocess
        skills_output = subprocess.run(
            ["hermes", "skills", "list"],
            capture_output=True,
            text=True,
            timeout=10
        )
        if skills_output.returncode == 0:
            polygraph_line = [line for line in skills_output.stdout.split("\n") if "polygraph" in line.lower()]
            if polygraph_line:
                versions["Polygraph"] = "installed"
    except Exception as e:
        pass
    
    # Check Aedifico
    try:
        aedifico_dir = os.path.join(profile_path, ".hermes", "skills", "aedifico")
        if os.path.exists(aedifico_dir):
            result = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True,
                text=True,
                cwd=aedifico_dir,
                timeout=10
            )
            if result.returncode == 0:
                branch = result.stdout.strip()
                versions["Aedifico"] = f"feature/{branch}" if branch != "main" else "main"
    except Exception as e:
        pass
    
    return versions


def check_outdated(profiles):
    """Check which packages are outdated."""
    outdated = []
    
    for profile, versions in profiles.items():
        # Check Aedifico branch
        if "Aedifico" in versions:
            branch = versions["Aedifico"]
            if branch and branch != "main":
                outdated.append(f"{profile}/Aedifico")
        
        # Check MemPalace behind main
        if "MemPalace" in versions and "behind" in versions["MemPalace"]:
            outdated.append(f"{profile}/MemPalace")
    
    return outdated
