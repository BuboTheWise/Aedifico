"""Lightweight host-wide concurrency and subprocess guardrails for team-health tests."""
from __future__ import annotations

import atexit
import contextlib
import errno
import hashlib
import json
import math
import os
import random
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # non-POSIX
    fcntl = None

SLOT_DIR = Path("/tmp/aedifico-pytest-slots")
DEFAULT_MAX_CONCURRENT = 2
DEFAULT_LOCK_TIMEOUT = 600.0
TERM_GRACE = 1.0
_OWNER_ENV = "_AEDIFICIO_PYTEST_SLOT_OWNER"
_MISSING = object()


def _posix():
    return os.name == "posix" and fcntl is not None


def _positive_seconds(value, name, *, allow_zero=False):
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{name} must be a finite number of seconds")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a finite number of seconds") from None
    if not math.isfinite(number) or number < 0 or (number == 0 and not allow_zero):
        raise ValueError(f"{name} must be a finite {'non-negative' if allow_zero else 'positive'} number")
    return number


def max_concurrent_pytest(value=None):
    if value is None:
        value = os.environ.get("AEDIFICIO_MAX_CONCURRENT_PYTEST", str(DEFAULT_MAX_CONCURRENT))
    if isinstance(value, bool):
        raise ValueError("AEDIFICIO_MAX_CONCURRENT_PYTEST must be a non-negative integer")
    try:
        limit = int(value)
    except (TypeError, ValueError):
        raise ValueError("AEDIFICIO_MAX_CONCURRENT_PYTEST must be a non-negative integer") from None
    if limit < 0 or (isinstance(value, float) and value != limit):
        raise ValueError("AEDIFICIO_MAX_CONCURRENT_PYTEST must be a non-negative integer")
    return limit


def _open_lock(directory, name):
    directory = Path(directory)
    try:
        os.mkdir(directory, 0o700)
    except FileExistsError:
        pass
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(dfd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise RuntimeError(f"Unsafe pytest lock directory: {directory}")
        fd = os.open(
            name,
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
            0o600,
            dir_fd=dfd,
        )
    finally:
        os.close(dfd)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise RuntimeError(f"Unsafe pytest lock file in {directory}")
    return fd


class PytestSlot:
    """One lease from a fixed pool of flock-based slots. Release is idempotent."""

    def __init__(self, *, limit=None, directory=None, names=None):
        self.limit = max_concurrent_pytest(limit)
        self.directory = Path(directory) if directory is not None else SLOT_DIR
        self.names = list(names) if names is not None else [f"slot-{i}.lock" for i in range(self.limit)]
        self.fd = None
        self.name = None
        self.pid = None
        self.token = None

    def try_acquire(self):
        if self.fd is not None:
            return True
        if self.limit == 0 or not _posix():
            return True
        for name in self.names:
            fd = _open_lock(self.directory, name)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                os.close(fd)
                if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                    continue
                raise
            except BaseException:
                os.close(fd)
                raise
            self.fd = fd
            self.name = name
            self.pid = os.getpid()
            return True
        return False

    def acquire(self, *, timeout=DEFAULT_LOCK_TIMEOUT, blocking=True):
        timeout = _positive_seconds(timeout, "lock timeout", allow_zero=True)
        deadline = time.monotonic() + timeout
        delay = 0.02
        while True:
            if self.try_acquire():
                return self
            if not blocking:
                raise TimeoutError("No pytest concurrency slot is available")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timed out after {timeout:g}s waiting for a pytest concurrency slot "
                    f"in {self.directory} (limit {self.limit})"
                )
            time.sleep(min(remaining, delay * random.uniform(0.8, 1.2)))
            delay = min(delay * 1.5, 0.5)

    def mark_owner(self):
        if self.fd is None:
            return None
        self.token = os.urandom(16).hex()
        os.ftruncate(self.fd, 0)
        os.lseek(self.fd, 0, os.SEEK_SET)
        os.write(self.fd, self.token.encode("ascii"))
        return json.dumps({"directory": str(self.directory), "name": self.name, "token": self.token})

    def release(self):
        fd = self.fd
        if fd is None:
            return
        self.fd = None
        try:
            if self.pid == os.getpid():
                try:
                    if self.token is not None:
                        os.ftruncate(fd, 0)
                finally:
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
            self.name = None
            self.pid = None
            self.token = None
        # Never unlink lock files: another process may already be waiting on the inode.

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()


@contextlib.contextmanager
def concurrency_slot(*, limit=None, directory=None, timeout=DEFAULT_LOCK_TIMEOUT, blocking=True):
    slot = PytestSlot(limit=limit, directory=directory)
    try:
        slot.acquire(timeout=timeout, blocking=blocking)
        yield slot
    finally:
        slot.release()


def _inherited_slot():
    """A nested pytest run shares its live parent's slot instead of deadlocking."""
    raw = os.environ.get(_OWNER_ENV)
    if not raw or not _posix():
        return False
    try:
        data = json.loads(raw)
        directory = Path(data["directory"])
        name = data["name"]
        token = data["token"]
        if directory != SLOT_DIR or not isinstance(name, str) or not name.startswith("slot-") or not name.endswith(".lock"):
            return False
        if Path(name).name != name or not token:
            return False
        fd = _open_lock(directory, name)
    except (ValueError, KeyError, TypeError, OSError, RuntimeError):
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                raise
            return os.read(fd, 128).decode("ascii", errors="replace") == token
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


_active = {}
_active_lock = threading.RLock()
_shutting_down = False


def _group_exists(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _send_group(proc, sig):
    try:
        os.killpg(proc.pid, sig)
    except ProcessLookupError:
        pass
    except PermissionError:
        # macOS can report EPERM for a group containing only zombies.
        if proc.poll() is None:
            raise


def _descendant_groups(pid):
    """Find nested sessions on Linux, where helpers may create their own groups."""
    if not sys.platform.startswith("linux"):
        return set()
    children = {}
    groups = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return set()
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat", "r", encoding="ascii", errors="replace") as fh:
                data = fh.read()
            fields = data[data.rfind(")") + 2:].split()
            child = int(entry)
            ppid = int(fields[1])
            pgrp = int(fields[2])
        except (OSError, ValueError, IndexError):
            continue
        children.setdefault(ppid, []).append(child)
        groups[child] = pgrp
    found = set()
    stack = list(children.get(pid, []))
    seen = set()
    own = os.getpgrp()
    while stack:
        child = stack.pop()
        if child in seen:
            continue
        seen.add(child)
        stack.extend(children.get(child, []))
        group = groups.get(child)
        if group and group != pid and group != own and group > 1:
            found.add(group)
    return found


def _signal_extra(groups, sig):
    for group in groups:
        try:
            os.killpg(group, sig)
        except (ProcessLookupError, PermissionError):
            pass


def _terminate_tree(proc, *, grace=None):
    if not _posix():
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=TERM_GRACE if grace is None else grace)
            except subprocess.TimeoutExpired:
                pass
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)
        return

    if grace is None:
        grace = 0.2 if _shutting_down else TERM_GRACE
    extra = _descendant_groups(proc.pid)
    _send_group(proc, signal.SIGTERM)
    _signal_extra(extra, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while True:
        proc.poll()  # reap the direct child
        alive = _group_exists(proc.pid) or any(_group_exists(g) for g in extra)
        if not alive:
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(0.02)
    # Always escalate for any group that still exists, including descendants
    # that ignored SIGTERM after the direct child exited.
    if _group_exists(proc.pid):
        _send_group(proc, signal.SIGKILL)
    _signal_extra([g for g in extra if _group_exists(g)], signal.SIGKILL)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _close_pipes(proc):
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


def run_subprocess_bounded(cmd, *, timeout=60, **kwargs):
    """Run a command like subprocess.run, with a mandatory timeout and tree cleanup."""
    timeout = _positive_seconds(timeout, "timeout")
    input_data = kwargs.pop("input", _MISSING)
    capture_output = kwargs.pop("capture_output", False)
    check = kwargs.pop("check", False)

    if input_data is not _MISSING:
        if kwargs.get("stdin") is not None:
            raise ValueError("stdin and input arguments may not both be used")
        kwargs["stdin"] = subprocess.PIPE
    if capture_output:
        if kwargs.get("stdout") is not None or kwargs.get("stderr") is not None:
            raise ValueError("stdout and stderr arguments may not be used with capture_output")
        kwargs["stdout"] = subprocess.PIPE
        kwargs["stderr"] = subprocess.PIPE

    if kwargs.get("process_group") is not None:
        raise ValueError("process_group cannot override the bounded subprocess session")
    kwargs.pop("process_group", None)
    if _posix():
        kwargs["start_new_session"] = True
    else:
        kwargs.pop("start_new_session", None)

    proc = subprocess.Popen(cmd, **kwargs)
    with _active_lock:
        _active[id(proc)] = proc
    try:
        try:
            if input_data is _MISSING:
                stdout, stderr = proc.communicate(timeout=timeout)
            else:
                stdout, stderr = proc.communicate(input=input_data, timeout=timeout)
        except BaseException as exc:
            _terminate_tree(proc)
            try:
                out, err = proc.communicate(timeout=1)
            except (subprocess.TimeoutExpired, OSError, ValueError):
                out, err = None, None
            if isinstance(exc, subprocess.TimeoutExpired):
                if out is not None:
                    exc.output = out
                if err is not None:
                    exc.stderr = err
            raise

        # The direct child exited normally; do not leave background descendants.
        if _posix() and _group_exists(proc.pid):
            _terminate_tree(proc)

        result = subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)
        if check:
            result.check_returncode()
        return result
    finally:
        _close_pipes(proc)
        with _active_lock:
            _active.pop(id(proc), None)


def _cleanup_active():
    with _active_lock:
        processes = list(_active.values())
    for proc in processes:
        try:
            _terminate_tree(proc, grace=0.2)
        except Exception:
            pass


_session_slots = []
_session_active = False
_previous_owner = _MISSING
_previous_handlers = {}


def _handle_termination(signum, frame):
    global _shutting_down
    _shutting_down = True
    # pytest records SystemExit as a single test failure and may continue;
    # KeyboardInterrupt stops the whole session after subprocess cleanup.
    raise KeyboardInterrupt(f"terminated by signal {signum}")


def _release_session():
    global _session_active, _previous_owner, _shutting_down
    if not _session_active:
        return
    try:
        _cleanup_active()
    finally:
        while _session_slots:
            _session_slots.pop().release()
        if _previous_owner is _MISSING:
            os.environ.pop(_OWNER_ENV, None)
        elif _previous_owner is not None:
            os.environ[_OWNER_ENV] = _previous_owner
        _previous_owner = None
        for signum, previous in list(_previous_handlers.items()):
            if signal.getsignal(signum) is _handle_termination:
                signal.signal(signum, previous)
        _previous_handlers.clear()
        _session_active = False
        _shutting_down = False


def pytest_configure(config):
    global _session_active, _previous_owner
    if _session_active:
        return

    workers = getattr(config.option, "numprocesses", None)
    if workers not in (None, 0, "0") and not hasattr(config, "workerinput"):
        raise RuntimeError(
            "team-health tests must run in a single process; remove -n/--numprocesses "
            "(or use -n 0 when pytest-xdist is installed)"
        )

    limit = max_concurrent_pytest()
    _session_active = True
    _previous_owner = os.environ.get(_OWNER_ENV, _MISSING)
    try:
        if threading.current_thread() is threading.main_thread() and _posix():
            for signum in (signal.SIGTERM, signal.SIGHUP):
                previous = signal.getsignal(signum)
                if previous == signal.SIG_DFL:
                    _previous_handlers[signum] = previous
                    signal.signal(signum, _handle_termination)

        if limit == 0 or not _posix():
            return
        if _inherited_slot():
            return

        timeout = _positive_seconds(
            os.environ.get("AEDIFICIO_PYTEST_LOCK_TIMEOUT", str(DEFAULT_LOCK_TIMEOUT)),
            "AEDIFICIO_PYTEST_LOCK_TIMEOUT",
            allow_zero=True,
        )
        deadline = time.monotonic() + timeout
        root = str(Path(__file__).resolve().parents[2])
        workspace = hashlib.sha256(root.encode("utf-8")).hexdigest()[:20]

        # Take the workspace lock first so a queued run cannot occupy a host slot
        # while waiting for another run in the same workspace.
        local = PytestSlot(limit=1, names=[f"workspace-{workspace}.lock"])
        local.acquire(timeout=timeout)
        _session_slots.append(local)

        host = PytestSlot(limit=limit)
        host.acquire(timeout=max(0.0, deadline - time.monotonic()))
        _session_slots.append(host)
        os.environ[_OWNER_ENV] = host.mark_owner()
    except BaseException:
        _release_session()
        raise


def pytest_sessionfinish(session, exitstatus):
    _cleanup_active()


def pytest_unconfigure(config):
    _release_session()


atexit.register(_release_session)

# Allow test modules to share this exact instance, including when run directly.
if __name__ in sys.modules:
    sys.modules.setdefault("aedifico_team_health_guardrails", sys.modules[__name__])
