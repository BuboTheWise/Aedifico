"""Map public profile aliases to private, deployment-specific Hermes profiles.

The public repository uses generic aliases. Deployments can map them in
~/.hermes/config/aedifico-profiles.json (or the file named by
AEDIFICO_PROFILE_MAP), or under "profile_aliases" in the existing
~/.hermes/config/profiling.json.
"""
from __future__ import annotations

import ast
import json
import os
import subprocess
from functools import lru_cache
from pathlib import Path

ALIASES = ("node-1", "gpu-host", "node-2", "orchestrator-host")
# Last revision before public profile aliases were introduced. Existing clones
# retain this history locally; no previous profile names are stored here.
_LEGACY_REVISION = "056d6067f8e848dd5adec1ea1d337773ba130ba5"


def _read_json(path: Path, required: bool = False) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if required:
            raise
        return {}
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read local profile mapping: {path}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Local profile mapping must be a JSON object: {path}")
    return data


def _validate(data, path: Path) -> dict:
    if not isinstance(data, dict) or any(
        k not in ALIASES or not isinstance(v, str) or not v.strip()
        for k, v in data.items()
    ):
        raise ValueError(
            f"Invalid profile mapping in {path}; use aliases "
            + ", ".join(ALIASES) + " with non-empty profile names"
        )
    return dict(data)


def _legacy_mapping(home: Path) -> dict:
    root = Path(__file__).resolve().parent
    candidates = [root, home / "Projects" / "Aedifico"]
    for repo in candidates:
        if not (repo / ".git").exists():
            continue
        try:
            result = subprocess.run(
                ["git", "-C", str(repo), "show",
                 f"{_LEGACY_REVISION}:aedifico_board/board_server/app.py"],
                capture_output=True, text=True, timeout=5,
                env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
            )
            if result.returncode:
                continue
            for node in ast.parse(result.stdout).body:
                if isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "DEFAULT_AGENTS"
                    for t in node.targets
                ):
                    old = ast.literal_eval(node.value)
                    if isinstance(old, list) and len(old) == len(ALIASES):
                        mapping = {}
                        for alias, name in zip(ALIASES, old):
                            if isinstance(name, str) and (
                                home / ".hermes" / "profiles" / name
                            ).is_dir():
                                mapping[alias] = name
                        return mapping
        except (OSError, subprocess.SubprocessError, SyntaxError, ValueError):
            continue
    return {}


@lru_cache(maxsize=16)
def _load(home_text: str, override: str) -> dict:
    home = Path(home_text)
    config = home / ".hermes" / "config"
    if override:
        path = Path(override).expanduser()
        return _validate(_read_json(path, required=True), path)
    path = config / "aedifico-profiles.json"
    if path.exists():
        return _validate(_read_json(path), path)

    profiling = config / "profiling.json"
    try:
        team = json.loads(profiling.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        team = {}
    if not isinstance(team, dict):
        team = {}
    if "profile_aliases" in team:
        return _validate(team["profile_aliases"], profiling)

    legacy = _legacy_mapping(home)
    if legacy:
        return legacy

    # A shallow or copied installation may not have the previous revision.
    # Preserve the existing private team pool when its members are configured.
    pool = team.get("profiles")
    if isinstance(pool, list) and pool:
        return {
            alias: name
            for alias, name in zip(ALIASES[:3], pool)
            if isinstance(name, str) and name.strip()
        }
    return {}


def profile(alias: str) -> str:
    """Return the local profile for a public alias, or the alias itself."""
    return _load(
        str(Path.home()), os.environ.get("AEDIFICO_PROFILE_MAP", "")
    ).get(alias, alias)


def power_classes(values: dict) -> dict:
    """Translate generic power-class keys to local profile names."""
    return {profile(k): v for k, v in values.items()}
