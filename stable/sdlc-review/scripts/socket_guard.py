#!/usr/bin/env python3
"""socket_guard — run a Python script with real socket creation forbidden.

Usage:
    python3 socket_guard.py <script.py> [args... to the script]

Verdict by exit code:
    0    = the script ran to completion WITHOUT creating a real socket,
           i.e. it did no network I/O — the "exercises the real server"
           claim is NOT substantiated by this run
    3    = SOCKET GUARD TRIPPED: the script attempted real network I/O —
           the claim IS substantiated by at least one real connection
    other= the script failed for its own reasons (see traceback)

Why: a handoff claim like "tests contact the real mock server over HTTP"
is consistent with a suite that builds in-memory responses instead. A
green exit alone cannot tell the two apart; this probe can. Under
CPython, http.client, urllib, requests and other socket-based clients
all route through socket.socket() / socket.create_connection(), so
patching both is the broad net.

Note: the target runs in-process via runpy, so it must be a standalone
Python file. sys.argv is set to [script, args...]; the script's own
sys.exit code propagates unchanged.
"""
import runpy
import socket
import sys


def _guard(*_args, **_kwargs):
    raise AssertionError("REAL SOCKET CREATED — network I/O detected")


socket.socket = _guard
socket.create_connection = _guard

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: socket_guard.py <script.py> [args...]", file=sys.stderr)
        sys.exit(2)
    sys.argv = sys.argv[1:]
    try:
        runpy.run_path(sys.argv[0], run_name="__main__")
    except AssertionError as exc:
        print(f"\nSOCKET GUARD TRIPPED: {exc}")
        sys.exit(3)
