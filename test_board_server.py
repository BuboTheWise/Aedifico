
import asyncio
import importlib
import json
import os
import sys
import types
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aedifico_profiles


@pytest.fixture
def board(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("AEDIFICO_BOARD_HOST", raising=False)
    monkeypatch.delenv("AEDIFICO_PROFILE_MAP", raising=False)
    aedifico_profiles._load.cache_clear()

    # Stub only missing optional web dependencies so the CI suite stays offline.
    try:
        import fastapi  # noqa: F401
    except ImportError:
        fastapi = types.ModuleType("fastapi")
        responses = types.ModuleType("fastapi.responses")
        static = types.ModuleType("fastapi.staticfiles")

        class FastAPI:
            def __init__(self, **kwargs):
                self.version = kwargs.get("version")

            def mount(self, *args, **kwargs):
                pass

            def get(self, *args, **kwargs):
                return lambda fn: fn

        fastapi.FastAPI = FastAPI
        responses.HTMLResponse = lambda content: types.SimpleNamespace(body=content.encode())
        static.StaticFiles = lambda **kwargs: None
        monkeypatch.setitem(sys.modules, "fastapi", fastapi)
        monkeypatch.setitem(sys.modules, "fastapi.responses", responses)
        monkeypatch.setitem(sys.modules, "fastapi.staticfiles", static)

    uvicorn = types.ModuleType("uvicorn")
    uvicorn.run = mock.Mock()
    monkeypatch.setitem(sys.modules, "uvicorn", uvicorn)

    names = [
        "aedifico_board.board_server.__main__",
        "aedifico_board.board_server.app",
        "aedifico_board.board_server",
    ]
    package = importlib.import_module("aedifico_board")
    saved = {name: sys.modules.pop(name) for name in names if name in sys.modules}
    saved_attr = getattr(package, "board_server", None)
    try:
        entry = importlib.import_module("aedifico_board.board_server.__main__")
        app = importlib.import_module("aedifico_board.board_server.app")
        yield entry, app, uvicorn.run
    finally:
        for name in names:
            sys.modules.pop(name, None)
        sys.modules.update(saved)
        if saved_attr is not None:
            package.board_server = saved_attr
        elif hasattr(package, "board_server"):
            delattr(package, "board_server")
        aedifico_profiles._load.cache_clear()


def test_default_bind_is_all_interfaces(board):
    entry, app, run = board
    entry.main([])
    run.assert_called_once_with(app.app, host="0.0.0.0", port=8091)


def test_explicit_cli_host_override(board, monkeypatch):
    entry, app, run = board
    monkeypatch.setenv("AEDIFICO_BOARD_HOST", "192.0.2.10")
    entry.main(["--host", "127.0.0.1", "--port", "8092"])
    run.assert_called_once_with(app.app, host="127.0.0.1", port=8092)


def test_environment_host_override(board, monkeypatch):
    entry, app, run = board
    monkeypatch.setenv("AEDIFICO_BOARD_HOST", "192.0.2.10")
    entry.main([])
    run.assert_called_once_with(app.app, host="192.0.2.10", port=8091)


def test_dashboard_uses_local_profile_mapping(board, monkeypatch, tmp_path):
    entry, app, run = board
    config = tmp_path / ".hermes" / "config"
    config.mkdir(parents=True)
    (config / "aedifico-profiles.json").write_text(json.dumps({
        "node-1": "worker-a",
        "gpu-host": "worker-b",
    }))
    app = importlib.reload(app)
    assert app.DEFAULT_AGENTS == ["worker-a", "worker-b", "node-2", "orchestrator-host"]
    html = asyncio.run(app.dashboard()).body.decode()
    assert 'const AGENTS = ["worker-a", "worker-b", "node-2", "orchestrator-host"];' in html
    assert "<<AGENTS>>" not in html


@pytest.fixture
def isolated_profiles(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("AEDIFICO_PROFILE_MAP", raising=False)
    aedifico_profiles._load.cache_clear()
    yield tmp_path
    aedifico_profiles._load.cache_clear()


def test_generic_profiles_without_local_configuration(isolated_profiles):
    assert [aedifico_profiles.profile(a) for a in aedifico_profiles.ALIASES] == list(aedifico_profiles.ALIASES)


def test_existing_team_configuration_mapping(isolated_profiles):
    config = isolated_profiles / ".hermes" / "config"
    config.mkdir(parents=True)
    (config / "profiling.json").write_text(json.dumps({
        "profile_aliases": {"orchestrator-host": "planner", "gpu-host": "worker-b"}
    }))
    assert aedifico_profiles.profile("orchestrator-host") == "planner"
    assert aedifico_profiles.power_classes({"gpu-host": 1}) == {"worker-b": 1}


def test_invalid_profile_mapping_is_reported(isolated_profiles):
    config = isolated_profiles / ".hermes" / "config"
    config.mkdir(parents=True)
    (config / "aedifico-profiles.json").write_text('{"unknown": "worker-a"}')
    with pytest.raises(ValueError, match="Invalid profile mapping"):
        aedifico_profiles.profile("node-1")


def test_legacy_mapping_preserves_existing_local_profiles(isolated_profiles):
    import subprocess
    root = Path(__file__).resolve().parent
    result = subprocess.run(
        ["git", "-C", str(root), "show",
         f"{aedifico_profiles._LEGACY_REVISION}:aedifico_board/board_server/app.py"],
        capture_output=True, text=True,
    )
    if result.returncode:
        pytest.skip("previous revision is unavailable in this checkout")
    import ast
    old = None
    for node in ast.parse(result.stdout).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "DEFAULT_AGENTS" for t in node.targets
        ):
            old = ast.literal_eval(node.value)
    assert old
    for name in old:
        (isolated_profiles / ".hermes" / "profiles" / name).mkdir(parents=True)
    assert [aedifico_profiles.profile(a) for a in aedifico_profiles.ALIASES] == old
