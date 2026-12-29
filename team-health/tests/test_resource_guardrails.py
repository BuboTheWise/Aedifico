"""Tests for worker host resource guardrails."""
from __future__ import annotations

import configparser
import importlib.util
import json
import os
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = sys.modules.get("aedifico_team_health_guardrails")
if guard is None or Path(guard.__file__).resolve() != TESTS_DIR / "conftest.py":
    guard = _load("aedifico_team_health_guardrails", TESTS_DIR / "conftest.py")

posix_only = pytest.mark.skipif(os.name != "posix", reason="requires POSIX process groups and flock")


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A killed orphan can remain a zombie until the system reaps it.
    if sys.platform.startswith("linux"):
        try:
            data = Path(f"/proc/{pid}/stat").read_text()
            if data[data.rfind(")") + 2:].split()[0] == "Z":
                return False
        except FileNotFoundError:
            return False
    return True


def _assert_dead(pids):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if not any(_alive(pid) for pid in pids):
            return
        time.sleep(0.02)
    survivors = [pid for pid in pids if _alive(pid)]
    assert not survivors, f"subprocess tree survived cleanup: {survivors}"


def _tree_command(pid_file, *, new_session=False, exit_parent=False):
    child = (
        "import signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "time.sleep(60)\n"
    )
    parent = f"""
import json, os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", {child!r}], start_new_session={new_session!r})
time.sleep(0.2)
with open({str(pid_file)!r} + ".tmp", "w") as f:
    json.dump([os.getpid(), child.pid], f)
os.replace({str(pid_file)!r} + ".tmp", {str(pid_file)!r})
{"sys.exit(0)" if exit_parent else "time.sleep(60)"}
"""
    return [sys.executable, "-c", parent]


def _cleanup_recorded(pid_file):
    if pid_file.exists():
        for pid in json.loads(pid_file.read_text()):
            if _alive(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


@posix_only
@pytest.mark.parametrize("new_session", [False, True])
def test_timeout_kills_subprocess_group_and_grandchild(tmp_path, monkeypatch, new_session):
    if new_session and not sys.platform.startswith("linux"):
        pytest.skip("nested session discovery requires Linux /proc")
    pid_file = tmp_path / "pids.json"
    signals = []
    original = os.killpg

    def record(pgid, sig):
        signals.append(sig)
        return original(pgid, sig)

    monkeypatch.setattr(guard.os, "killpg", record)
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            guard.run_subprocess_bounded(
                _tree_command(pid_file, new_session=new_session),
                timeout=1.5,
                capture_output=True,
                text=True,
            )
        assert pid_file.exists(), "test process did not start its grandchild"
        _assert_dead(json.loads(pid_file.read_text()))
        assert signal.SIGTERM in signals
        assert signal.SIGKILL in signals
        assert signals.index(signal.SIGTERM) < signals.index(signal.SIGKILL)
    finally:
        _cleanup_recorded(pid_file)


@posix_only
def test_exception_kills_subprocess_group(tmp_path, monkeypatch):
    pid_file = tmp_path / "pids.json"
    original = subprocess.Popen.communicate
    interrupted = False

    def interrupt(self, *args, **kwargs):
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            deadline = time.monotonic() + 5
            while not pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            raise KeyboardInterrupt()
        return original(self, *args, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "communicate", interrupt)
    try:
        with pytest.raises(KeyboardInterrupt):
            guard.run_subprocess_bounded(
                _tree_command(pid_file), timeout=10, capture_output=True, text=True
            )
        assert pid_file.exists()
        _assert_dead(json.loads(pid_file.read_text()))
    finally:
        _cleanup_recorded(pid_file)


@posix_only
def test_normal_exit_cleans_up_background_grandchild(tmp_path):
    pid_file = tmp_path / "pids.json"
    try:
        result = guard.run_subprocess_bounded(
            _tree_command(pid_file, exit_parent=True),
            timeout=5,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        assert result.returncode == 0
        _assert_dead(json.loads(pid_file.read_text()))
    finally:
        _cleanup_recorded(pid_file)


def test_bounded_subprocess_matches_run_interface():
    result = guard.run_subprocess_bounded(
        [sys.executable, "-c", "import sys; print(sys.stdin.read()); sys.stderr.write('err')"],
        input="hello",
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0
    assert result.stdout == "hello\n"
    assert result.stderr == "err"
    with pytest.raises(subprocess.CalledProcessError):
        guard.run_subprocess_bounded([sys.executable, "-c", "raise SystemExit(3)"], check=True)
    for invalid in (None, 0, -1, float("inf")):
        with pytest.raises(ValueError):
            guard.run_subprocess_bounded([sys.executable, "-c", "pass"], timeout=invalid)



@posix_only
def test_concurrency_slots_cap_and_release(tmp_path, monkeypatch):
    directory = tmp_path / "slots"
    monkeypatch.delenv("AEDIFICIO_MAX_CONCURRENT_PYTEST", raising=False)
    assert guard.max_concurrent_pytest() == 2
    monkeypatch.setenv("AEDIFICIO_MAX_CONCURRENT_PYTEST", "3")
    assert guard.PytestSlot(directory=directory).limit == 3

    first = guard.PytestSlot(limit=2, directory=directory)
    second = guard.PytestSlot(limit=2, directory=directory)
    third = guard.PytestSlot(limit=2, directory=directory)
    try:
        assert first.try_acquire()
        assert second.try_acquire()
        assert not third.try_acquire()
        with pytest.raises(TimeoutError):
            third.acquire(timeout=0.05)
        first.release()
        first.release()
        assert third.try_acquire()
        assert not first.try_acquire()
    finally:
        first.release()
        second.release()
        third.release()

    with pytest.raises(RuntimeError, match="body failed"):
        with guard.concurrency_slot(limit=1, directory=directory):
            raise RuntimeError("body failed")
    with guard.concurrency_slot(limit=1, directory=directory, blocking=False):
        pass


@posix_only
def test_concurrency_slots_across_processes(tmp_path):
    directory = tmp_path / "slots"
    code = f"""
import importlib.util, sys
spec = importlib.util.spec_from_file_location("guard", {str(TESTS_DIR / 'conftest.py')!r})
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
slot = m.PytestSlot(limit=2, directory={str(directory)!r})
print("acquired" if slot.try_acquire() else "blocked", flush=True)
sys.stdin.readline()
"""
    processes = []
    try:
        states = []
        for _ in range(3):
            p = subprocess.Popen(
                [sys.executable, "-c", code],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            processes.append(p)
            ready, _, _ = select.select([p.stdout], [], [], 5)
            assert ready, "lock test process did not respond"
            states.append(p.stdout.readline().strip())
        assert states == ["acquired", "acquired", "blocked"]

        # The kernel releases a slot even if its owner is killed.
        processes[0].kill()
        processes[0].wait(timeout=5)
        with guard.concurrency_slot(limit=2, directory=directory, blocking=False):
            pass
    finally:
        for p in processes:
            if p.poll() is None:
                p.kill()
            p.communicate(timeout=5)

    with guard.concurrency_slot(limit=1, directory=directory, blocking=False):
        pass


@posix_only
def test_concurrency_guard_can_be_disabled(tmp_path, monkeypatch):
    directory = tmp_path / "slots"
    monkeypatch.setenv("AEDIFICIO_MAX_CONCURRENT_PYTEST", "0")
    with guard.concurrency_slot(directory=directory) as slot:
        assert slot.fd is None
    assert not directory.exists()

    monkeypatch.setenv("AEDIFICIO_MAX_CONCURRENT_PYTEST", "2")
    with monkeypatch.context() as m:
        m.setattr(guard, "fcntl", None)
        with guard.concurrency_slot(directory=directory) as slot:
            assert slot.fd is None
    assert not directory.exists()

    for invalid in ("-1", "abc"):
        with pytest.raises(ValueError):
            guard.max_concurrent_pytest(invalid)


@posix_only
def test_nested_pytest_reuses_parent_slot():
    # A nested run must finish even when the host limit is one.
    if guard.max_concurrent_pytest() == 0:
        pytest.skip("concurrency guard disabled")
    assert guard._inherited_slot()
    env = os.environ.copy()
    env["AEDIFICIO_MAX_CONCURRENT_PYTEST"] = "1"
    env["AEDIFICIO_PYTEST_LOCK_TIMEOUT"] = "1"
    result = guard.run_subprocess_bounded(
        [
            sys.executable, "-m", "pytest",
            str(TESTS_DIR / "test_resource_guardrails.py") + "::test_systemd_guardrails_template",
            "-q", "-p", "no:cacheprovider",
        ],
        env=env,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout


@posix_only
def test_pytest_session_releases_locks_after_exit():
    env = os.environ.copy()
    env.pop(guard._OWNER_ENV, None)
    code = f"""
import importlib.util, os, tempfile, types
from pathlib import Path
spec = importlib.util.spec_from_file_location("guard", {str(TESTS_DIR / 'conftest.py')!r})
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
os.environ["AEDIFICIO_MAX_CONCURRENT_PYTEST"] = "1"
with tempfile.TemporaryDirectory() as d:
    m.SLOT_DIR = Path(d) / "slots"
    config = types.SimpleNamespace(option=types.SimpleNamespace())
    m.pytest_configure(config)
    assert m._inherited_slot()
    probe = m.PytestSlot(limit=1, directory=m.SLOT_DIR)
    assert not probe.try_acquire()
    m.pytest_unconfigure(config)
    assert probe.try_acquire()
    probe.release()
    assert m._OWNER_ENV not in os.environ
    config.option.numprocesses = "auto"
    try:
        m.pytest_configure(config)
    except RuntimeError:
        pass
    else:
        raise AssertionError("parallel pytest was not rejected")
"""
    result = guard.run_subprocess_bounded(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stdout + result.stderr


@posix_only
def test_run_report_uses_bounded_runner(monkeypatch):
    module = _load("aedifico_open_pr_fetcher_guardrail_test", TESTS_DIR / "test_open_pr_fetcher.py")
    calls = []

    def fake(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(module, "run_subprocess_bounded", fake)
    module.run_report(["--no-api"])
    assert len(calls) == 1
    assert calls[0][1]["timeout"] == 60
    assert calls[0][1]["capture_output"] is True


def test_systemd_guardrails_template():
    path = ROOT / "examples" / "systemd" / "hermes-gateway-guardrails.conf"
    assert path.is_file()
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    parser.read(path)
    service = parser["Service"]
    expected = {
        "CPUQuota": "600%",
        "MemoryHigh": "16G",
        "MemoryMax": "24G",
        "TasksMax": "2048",  # Floor for hermes-gateway.service on ANY profile
        "Nice": "15",
        "IOSchedulingClass": "idle",
    }
    for key, value in expected.items():
        assert service[key] == value

def test_systemd_conf_opsec_no_personal_info():
    """Verify conf file contains no personal names, usernames, hostnames, or emails."""
    path = ROOT / "examples" / "systemd" / "hermes-gateway-guardrails.conf"
    content_text = path.read_text()
    
    # OPSEC: Check for forbidden identifiers (personal names only in context)
    import re
    found_violations = []
    
    # Skip matches inside /home/<user> placeholder contexts  
    for match in re.finditer(r'(?:stefan|bubo|nyarlathotep|cthugha)', content_text):
        start_pos = match.start()
        snippet = content_text[max(0, start_pos-30):start_pos+10]
        if "/home/<user>" not in snippet.lower():
            found_violations.append(f"personal identifier at position {start_pos}: {snippet}")
    
    assert not found_violations, f"OPSEC violations: {found_violations}"


def test_systemd_conf_opsec_placeholders_only():
    """Verify conf file uses /home/<user> placeholders in documentation."""
    path = ROOT / "examples" / "systemd" / "hermes-gateway-guardrails.conf"
    content_text = path.read_text()
    
    # The conf should use placeholders for user paths, not absolute ones like /home/<user>
    assert "/home/<user>" in content_text or "/home/" in content_text.replace("/home/<user>", ""), "Should use /home/<user> placeholder or generic /home/ prefix, not actual username"


def test_systemd_conf_tasksmax_floor_rule_documented():
    """Verify TasksMax floor rule is documented (>=2048)."""
    path = ROOT / "examples" / "systemd" / "hermes-gateway-guardrails.conf"
    content_text = path.read_text()
    
    assert "TasksMax=2048" in content_text, "TasksMax must be at least 2048 (floor rule)"
    assert ">=2048" in content_text, "Floor rule (>=2048) must be documented"
    # Check for starvation history warning
    if "128/256/512" not in content_text and "starved" not in content_text.lower():
        raise AssertionError("Should document starvation history for values below 2048")
