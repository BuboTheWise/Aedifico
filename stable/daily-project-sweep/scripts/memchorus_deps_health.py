#!/usr/bin/env python3
"""Memchorus dependency health check — detects wipe-of-deps on `hermes update` and auto-heals.

Background (2026-12-11): a `hermes update` reinstalled memchorus into the tools-venv
(~/.hermes/tools/python-*/) WITHOUT its dependencies → inprocess_interpreter RED on all
6 profiles. The next update will wipe it again.

This script:
  1. Finds the tools-venv python interpreter.
  2. Verifies `import memchorus.orchestrator` AND `import yaml, pydantic, opentelemetry.trace`
     resolve; fails loudly if any import is missing.
  3. Auto-heals by reinstalling memchorus with all deps via pip into the tools-venv,
     then re-running the import check.
  4. Reports hermes-agent checkout drift (behind/ahead vs origin/main) for informational
     purposes — does NOT pull or rebase.

Usage:
  memchorus_deps_health.py [--tools-dir DIR] [--hermes-agent DIR] [--auto-heal] [--json]

Exit codes:
  0 = healthy (all imports resolve)
  1 = unhealthy (import failure) or auto-heal failed
  2 = environment error (no tools venv found, no git repo)

Author: BuboTheWise, Hermes Agent
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------- config ----

DEFAULT_TOOLS_DIR = Path.home() / ".hermes" / "tools"
DEFAULT_HERMES_AGENT = Path.home() / ".hermes" / "hermes-agent"

# Required imports for memchorus to be functional after a `hermes update`
_REQUIRED_IMPORTS = [
    "memchorus.orchestrator",
    "yaml",
    "pydantic",
    "opentelemetry.trace",
]

# ------------------------------------------------------------------ utils ----


def now_iso() -> str:
    """Return ISO-8601 UTC timestamp."""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(cmd: list[str], timeout: int = 120) -> tuple[int, str, str]:
    """Run a command and return (returncode, stdout, stderr)."""
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def find_tools_venv_python(tools_dir: Path) -> Path | None:
    """Find the Python binary inside the tools-venv.

    Scans for python-*/bin/python under the tools directory.
    """
    try:
        candidates = list(tools_dir.glob("python-*/bin/python"))
    except (OSError, TypeError):
        return None
    if not candidates:
        return None
    # Pick the most recent by name (sorted descending)
    candidates.sort(key=lambda p: p.parent.name, reverse=True)
    return candidates[0]


def check_imports(venv_python: Path) -> tuple[bool, list[dict]]:
    """Check whether all required imports resolve in the given venv.

    Returns (all_ok, list of failed imports with module names and errors).
    """
    # Run with PYTHONPATH stripped so the venv itself—not the agent shell—
    # determines whether imports resolve.  Strip PYTHONPATH but keep PATH.
    _env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH",)}
    import_check_cmd = [
        str(venv_python),
        "-c",
        "import sys; " + "; ".join(
            [f"import {m}" for m in _REQUIRED_IMPORTS]
        ),
    ]
    p = subprocess.run(import_check_cmd, capture_output=True, text=True, timeout=120, env=_env)
    rc, _out, err = p.returncode, p.stdout.strip(), p.stderr.strip()
    if rc == 0:
        return True, []

    failures: list[dict] = []
    # Try each import individually to pinpoint
    for mod in _REQUIRED_IMPORTS:
        single_cmd = [str(venv_python), "-c", f"import {mod}"]
        p = subprocess.run(single_cmd, capture_output=True, text=True, timeout=120, env=_env)
        rc_single, _, err_single = p.returncode, p.stdout.strip(), p.stderr.strip()
        if rc_single != 0:
            # Extract the ModuleNotFoundError message
            err_msg = err_single.strip() if err_single else f"ImportError (rc={rc_single})"
            failures.append({"module": mod, "error": err_msg})

    return False, failures


# Map module prefixes to pip package names. Resolved via progressive prefix
# lookup: tries full module → first N-1 parts → … → first part.
# e.g. "opentelemetry.trace" → checks "opentelemetry.trace", "opentelemetry" → "opentelemetry-api"
_MODULE_TO_PKG: dict[str, str] = {
    "memchorus": "memchorus",
    "yaml": "pyyaml",
    "pydantic": "pydantic",
    "opentelemetry": "opentelemetry-api",
}


def _resolve_pkg(module: str) -> str:
    """Resolve a dotted module name to its pip package name.

    Tries exact match first, then progressive prefix lookup,
    then falls back to the first segment.
    """
    if module in _MODULE_TO_PKG:
        return _MODULE_TO_PKG[module]
    parts = module.split(".")
    for i in range(len(parts) - 1, 0, -1):
        prefix = ".".join(parts[:i])
        if prefix in _MODULE_TO_PKG:
            return _MODULE_TO_PKG[prefix]
    return parts[0]


def auto_heal(venv_python: Path) -> bool:
    """Attempt to reinstall memchorus with all deps into the tools venv.

    Step 1: pip install MemChorus (full install with deps).
    Step 2: If imports still fail after step 1, force-reinstall each
            remaining failing package with --force-reinstall so pip
            replaces dist-info-only / corrupt installs.
    Then re-runs the import check.
    """
    pip_cmd = [
        str(venv_python),
        "-m",
        "pip",
        "install",
        "-q",
        "git+https://github.com/BuboTheWise/MemChorus",
    ]

    print("  Auto-healing: installing memchorus with deps...", file=sys.stderr)
    rc, out, err = run(pip_cmd, timeout=300)
    if rc != 0:
        print(f"  Auto-heal FAILED: pip returned {rc}", file=sys.stderr)
        print(f"  stderr: {err[:500]}", file=sys.stderr)
        return False

    # Re-run import check after initial install
    all_ok, failures = check_imports(venv_python)
    if all_ok:
        print("  Auto-heal SUCCESS: all imports resolve.", file=sys.stderr)
        return True

    # Step 2: force-reinstall each remaining failing package.
    # dist-info present but module files missing is a state pip can't fix
    # with a plain reinstall; --force-reinstall forces re-extraction.
    for f in failures:
        pkg = _resolve_pkg(f["module"])
        reinstall_cmd = [
            str(venv_python),
            "-m",
            "pip",
            "install",
            "--force-reinstall",
            "-q",
            pkg,
        ]
        print(
            f"  Force-reinstalling package '{pkg}' for failed module '{f['module']}'",
            file=sys.stderr,
        )
        rc_r, _, err_r = run(reinstall_cmd, timeout=120)
        if rc_r != 0:
            print(
                f"  Force-reinstall of '{pkg}' failed (rc={rc_r}): {err_r[:500]}",
                file=sys.stderr,
            )

    # Final import check
    all_ok, failures = check_imports(venv_python)
    if all_ok:
        print("  Auto-heal SUCCESS: all imports resolve.", file=sys.stderr)
        return True

    print(
        f"  Auto-heal incomplete: {len(failures)} import(s) still failing.",
        file=sys.stderr,
    )
    for f in failures:
        print(f"    {f['module']}: {f['error']}", file=sys.stderr)
    return False


def check_hermes_agent_drift(hermes_agent_dir: Path) -> dict | None:
    """Measure hermes-agent checkout drift vs origin/main.

    Returns a dict with behind/ahead counts, or None if not a git repo.
    Does NOT pull, rebase, or modify the checkout.
    """
    if not (hermes_agent_dir / ".git").exists():
        return None

    # Fetch to refresh remote tracking branches
    run([*("git", "-C", str(hermes_agent_dir), "fetch", "origin", "-q")], timeout=120)

    # Get behind count
    rc, out, _ = run(
        [*("git", "-C", str(hermes_agent_dir), "rev-list", "--count", "HEAD..origin/main")],
        timeout=120,
    )
    behind = int(out) if rc == 0 else 0

    # Get ahead count
    rc2, out2, _ = run(
        [*("git", "-C", str(hermes_agent_dir), "rev-list", "--count", "origin/main..HEAD")],
        timeout=120,
    )
    ahead = int(out2) if rc2 == 0 else 0

    return {"behind": behind, "ahead": ahead}


# ------------------------------------------------------------------- report ----


def build_report(
    healthy: bool,
    auto_heal_performed: bool,
    auto_heal_success: bool,
    failures: list[dict],
    drift: dict | None,
) -> dict:
    """Build the structured evidence report."""
    report: dict[str, Any] = {
        "check": "memchorus-deps-health",
        "scope": "tools-venv",
        "result": {
            "status": "pass" if healthy else "fail",
            "auto_heal": {
                "performed": auto_heal_performed,
                "success": auto_heal_success if auto_heal_performed else False,
            },
        },
        "time": now_iso(),
        "_evidence": {
            "source": "daily-project-sweep",
            "note": "hermes update can wipe memchorus deps; this check detects and heals",
        },
    }

    if not healthy:
        report["result"]["failures"] = failures
        if auto_heal_performed and not auto_heal_success:
            report["result"]["status"] = "fail"

    if drift is not None:
        report["result"]["drift"] = drift
        report["_evidence"]["drift_repo"] = "hermes-agent"
        report["_evidence"]["drift_note"] = (
            "DO NOT pull/rebase — user decision only"
        )

    return report


def human_report(report: dict) -> str:
    """Build a human-readable report string."""
    lines = [
        "=== Memchorus Dependency Health Check ===",
    ]

    status = report["result"]["status"]
    mark = "✓" if status == "pass" else "✗"
    lines.append(f"STATUS: {mark} {status}")

    auto = report["result"].get("auto_heal", {})
    if auto.get("performed"):
        auto_mark = "✓" if auto.get("success") else "✗"
        lines.append(f"  Auto-heal: {auto_mark} {'success' if auto.get('success') else 'failed'}")

    failures = report["result"].get("failures", [])
    if failures:
        for f in failures:
            lines.append(f"  FAILED import: {f['module']}")

    drift = report["result"].get("drift")
    if drift is not None:
        lines.append(
            f"  INFO: hermes-agent drift — behind {drift['behind']} commits, ahead {drift['ahead']}"
        )

    return "\n".join(lines)


# --------------------------------------------------------------------- main ----


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Memchorus dependency health check and auto-heal for daily-project-sweep"
    )
    ap.add_argument(
        "--tools-dir",
        default=DEFAULT_TOOLS_DIR,
        help="Directory containing the tools venv (default: ~/.hermes/tools)",
    )
    ap.add_argument(
        "--hermes-agent",
        default=DEFAULT_HERMES_AGENT,
        help="Path to the hermes-agent checkout (default: ~/.hermes/hermes-agent)",
    )
    ap.add_argument(
        "--auto-heal",
        action="store_true",
        help="Auto-heal by reinstalling memchorus with deps if imports fail",
    )
    ap.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON (for sweep evidence) instead of the human report",
    )
    args = ap.parse_args(argv)

    tools_dir = Path(args.tools_dir).expanduser()
    hermes_agent_dir = Path(args.hermes_agent).expanduser()

    # Find the tools-venv python
    venv_python = find_tools_venv_python(tools_dir)
    if venv_python is None:
        print("env error: no Python binary found in tools venv", file=sys.stderr)
        return 2

    # Check imports
    healthy, failures = check_imports(venv_python)

    # Auto-heal if requested and unhealthy
    auto_heal_performed = False
    auto_heal_success = False
    if not healthy and args.auto_heal:
        auto_heal_performed = True
        auto_heal_success = auto_heal(venv_python)
        if auto_heal_success:
            healthy, failures = True, []

    # Check hermes-agent drift (always, regardless of health)
    drift = check_hermes_agent_drift(hermes_agent_dir)

    # Build report
    report = build_report(healthy, auto_heal_performed, auto_heal_success, failures, drift)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(human_report(report))

    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
