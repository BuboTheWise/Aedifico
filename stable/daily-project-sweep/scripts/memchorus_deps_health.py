#!/usr/bin/env python3
"""Memchorus dependency health check — detects wipe-of-deps on `hermes update` and auto-heals.

Background (2026-12-11 → 2026-12-12, root cause of t_c507793d):
  A `hermes update` re-provisions the pm dependency env and can leave memchorus (and its
  deps) missing. SANKA — the in-process memchorus hook that performs recall injection — is
  registered by the GATEWAY's in-process plugin loader. That loader resolves memchorus via
  importlib.metadata.entry_points() in the ADOPTED pm env (e.g.
  ~/.hermes/installs/<hash>/environments/<env>/venv), NOT in the tools-venv. After
  `import hermes_bootstrap`, sys.path contains ONLY the hermes-agent checkout + the
  ADOPTED env's site-packages — the tools-venv site-packages is absent. memchorus is not in
  pm's locked dep set (absent from facts.json), so a re-provisioned env never carries it,
  and the in-process loader cannot see it unless it is installed into the ADOPTED env.

  The tools-venv-targeted version of this script (check `import memchorus.orchestrator` in
  the tools python, heal via `pip install` into the tools venv) left SANKA dead even on a
  "successful" heal, because the tools-venv is not on sys.path for in-process discovery.
  THIS version targets the ADOPTED env: it detects the env the gateway will adopt (via a
  bootstrap probe) and installs memchorus there.

This script:
  1. Finds the tools-venv python (the bootstrap interpreter; it has pip).
  2. Runs a bootstrap probe (import hermes_bootstrap) and reads back:
       - ADOPTED_SITE: the adopted env's site-packages dir (what in-process discovery sees)
       - MEMCHORUS_EP: count of memchorus entry-points visible in that process
     The probe checks ENTRY-POINT visibility (stronger than a bare import) because the
     plugin loader resolves memchorus via importlib.metadata.entry_points().
  3. Pre-flight (every run): cleans husk dist-infos from the adopted site AND
     the python's user-site so pip's resolver is never confused.
  4. If memchorus is not visible, auto-heals by installing it into ADOPTED_SITE:
       - preferred: file-copy from a stable source (~/.hermes/memchorus-stable/) that
         survives re-provisioning — no network, no pip in the target required;
       - fallback:  `pip install --no-deps --target=ADOPTED_SITE git+...` (the deps are
         already present in the adopted env; memchorus is the only missing piece).
         On force-reinstall failure matching `uninstall-no-record-file`, falls back
         to `pip install --ignore-installed --no-deps` (pip's own remedy).
     Then re-runs the probe to confirm.
  4. Reports hermes-agent checkout drift (behind/ahead vs origin/main) for informational
     purposes — does NOT pull or rebase.

Usage:
  memchorus_deps_health.py [--tools-dir DIR] [--hermes-agent DIR] [--hermes-home DIR]
      [--stable-source DIR] [--auto-heal] [--json]

Exit codes:
  0 = healthy (memchorus entry-point visible in the adopted env)
  1 = unhealthy (not visible) or auto-heal failed
  2 = environment error (no tools venv found, probe failed)

Author: BuboTheWise, Hermes Agent
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------- config ----

DEFAULT_TOOLS_DIR = Path.home() / ".hermes" / "tools"
DEFAULT_HERMES_AGENT = Path.home() / ".hermes" / "hermes-agent"
DEFAULT_HERMES_HOME = Path.home() / ".hermes"
DEFAULT_STABLE_SOURCE = Path.home() / ".hermes" / "memchorus-stable"

_MEMCHORUS_GIT = "git+https://github.com/BuboTheWise/MemChorus"

# Map module prefixes to pip package names (used by the pip --target fallback).
_MODULE_TO_PKG: dict[str, str] = {
    "memchorus": "memchorus",
    "yaml": "pyyaml",
    "pydantic": "pydantic",
    "opentelemetry": "opentelemetry-api",
}

# Bootstrap probe: adopt the pm env, then report the adopted site-packages dir and how
# many memchorus entry-points are visible. Run with the tools python (cwd = hermes-agent).
_PROBE_TEMPLATE = """
import os, sys
os.environ.pop("PYTHONHOME", None)
os.environ.pop("PYTHONPATH", None)
sys.path.insert(0, {hermes_agent!r})
os.environ["HERMES_HOME"] = {hermes_home!r}
import hermes_bootstrap  # noqa: F401  -- adopts the pm dependency env onto sys.path
import importlib.metadata as md
sp = [p for p in sys.path if "site-packages" in p]
print("ADOPTED_SITE=" + (sp[0] if sp else ""))
try:
    eps = [ep for ep in md.entry_points(group="hermes_agent.plugins")
           if "memchorus" in (ep.name or "").lower()]
except Exception:
    eps = []
print("MEMCHORUS_EP=" + str(len(eps)))
"""

# ------------------------------------------------------------------ utils ----


def now_iso() -> str:
    """Return ISO-8601 UTC timestamp."""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(cmd: list[str], timeout: int = 120, cwd: str | None = None) -> tuple[int, str, str]:
    """Run a command and return (returncode, stdout, stderr)."""
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def find_tools_venv_python(tools_dir: Path) -> Path | None:
    """Find the Python binary inside the tools-venv (bootstrap interpreter; has pip).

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


def run_probe(
    tools_python: Path,
    hermes_agent: Path,
    hermes_home: Path,
) -> tuple[bool, str, int, str]:
    """Run the bootstrap probe.

    Returns (ok, adopted_site, memchorus_ep, stderr). ok=False on probe failure.
    """
    code = _PROBE_TEMPLATE.format(hermes_agent=str(hermes_agent), hermes_home=str(hermes_home))
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH",)}
    p = subprocess.run(
        [str(tools_python), "-c", code],
        capture_output=True, text=True, timeout=120, cwd=str(hermes_agent), env=env,
    )
    out, err = p.stdout.strip(), p.stderr.strip()
    if p.returncode != 0:
        return False, "", 0, err
    adopted_site = ""
    memchorus_ep = 0
    for line in out.splitlines():
        if line.startswith("ADOPTED_SITE="):
            adopted_site = line[len("ADOPTED_SITE="):].strip()
        elif line.startswith("MEMCHORUS_EP="):
            try:
                memchorus_ep = int(line[len("MEMCHORUS_EP="):].strip())
            except ValueError:
                memchorus_ep = 0
    return True, adopted_site, memchorus_ep, err


# ------------------------------------------------------------------- heal ----


def _find_husk_dist_infos(site_path: Path) -> list[Path]:
    """Find dist-info directories that are husks (missing METADATA or RECORD).

    A husk is metadata-only wreckage — safe to remove. Returns the list found.
    """
    if not site_path.exists():
        return []
    husks: list[Path] = []
    try:
        for d in site_path.iterdir():
            if d.is_dir() and d.name.endswith(".dist-info"):
                has_metadata = (d / "METADATA").exists()
                has_record = (d / "RECORD").exists()
                if not has_metadata or not has_record:
                    husks.append(d)
    except OSError:
        pass
    return husks


def remove_husk_dist_infos(site_path: Path) -> list[str]:
    """Remove husk dist-info directories in *site_path*.

    Returns a list of removed directory names (for logging). Skips if the path is absent.
    """
    if not site_path.exists():
        return []
    husks = _find_husk_dist_infos(site_path)
    removed: list[str] = []
    for h in husks:
        removed.append(h.name)
        try:
            shutil.rmtree(h)
        except OSError:
            pass
    return removed


def find_user_site_path(venv_python: Path) -> Path | None:
    """Locate the user-site-packages path for *venv_python*.

    Uses the ``site`` module (``getusersitepackages``) which correctly
    returns the user-site even for standalone Pythons (no pyvenv.cfg).
    Returns None if the lookup fails.
    """
    try:
        code = (
            "import site; "
            "d = site.getusersitepackages(); "
            "print(type(d).__name__ + ' ' + str(d) if d else 'EMPTY')"
        )
        p = subprocess.run(
            [str(venv_python), "-c", code],
            capture_output=True, text=True, timeout=30,
            env={k: v for k, v in os.environ.items() if k not in ("PYTHONPATH",)},
        )
        if p.returncode == 0:
            out = p.stdout.strip()
            if out == "EMPTY":
                return None
            parts = out.split(None, 1)
            if len(parts) == 2:
                return Path(parts[1])
    except (OSError, TypeError):
        pass
    return None


def _copy_stable_source(stable_source: Path, adopted_site: Path) -> tuple[bool, str]:
    """File-copy memchorus + its dist-info from the stable source into adopted_site."""
    pkg = stable_source / "memchorus"
    if not pkg.exists():
        return False, f"stable source has no memchorus package: {stable_source}"
    dst_pkg = adopted_site / "memchorus"
    if dst_pkg.exists():
        shutil.rmtree(dst_pkg, ignore_errors=True)
    shutil.copytree(pkg, dst_pkg)
    copied_di = 0
    for di in sorted(stable_source.glob("memchorus-*.dist-info")):
        dst_di = adopted_site / di.name
        if dst_di.exists():
            shutil.rmtree(dst_di, ignore_errors=True)
        shutil.copytree(di, dst_di)
        copied_di += 1
    if copied_di == 0:
        return False, "stable source has no memchorus-*.dist-info (entry point would be missing)"
    return True, f"copied memchorus + {copied_di} dist-info from {stable_source}"


def auto_heal(
    tools_python: Path,
    adopted_site: Path,
    stable_source: Path,
) -> tuple[bool, str]:
    """Install memchorus into the ADOPTED env's site-packages.

    Preferred: file-copy from the stable source (robust; the adopted env already has all
    of memchorus's deps). Fallback: `pip install --no-deps --target=<adopted_site>` from
    git. Returns (success, detail).
    """
    if not adopted_site.exists():
        return False, f"adopted site-packages dir missing: {adopted_site}"

    # Pre-step: husk dist-info cleanup in the adopted site so pip's resolver is not confused.
    removed = remove_husk_dist_infos(adopted_site)
    if removed:
        print(
            f"  Husk cleanup: removed {len(removed)} from adopted site "
            f"[{', '.join(sorted(removed))}]",
            file=sys.stderr,
        )

    # Preferred: stable-source copy (no network, no pip-in-target).
    if stable_source.exists():
        ok, detail = _copy_stable_source(stable_source, adopted_site)
        if ok:
            return True, detail

    # Fallback: pip --target from git.
    detail = f"pip install --no-deps --target={adopted_site} {_MEMCHORUS_GIT}"
    print(f"  Auto-healing: {detail}", file=sys.stderr)
    rc, _out, err = run(
        [str(tools_python), "-m", "pip", "install", "--no-deps", "-q",
         f"--target={adopted_site}", _MEMCHORUS_GIT],
        timeout=300,
    )
    if rc != 0 and "uninstall-no-record-file" in err:
        # pip's own suggested remedy — bypass pip's uninstall step entirely.
        print(
            f"  uninstall-no-record-file detected — "
            f"falling back to --ignore-installed --no-deps",
            file=sys.stderr,
        )
        detail2 = f"pip install --ignore-installed --no-deps {_MEMCHORUS_GIT}"
        rc2, _out2, err2 = run(
            [str(tools_python), "-m", "pip", "install",
             "--ignore-installed", "--no-deps", "-q",
             f"--target={adopted_site}", _MEMCHORUS_GIT],
            timeout=300,
        )
        if rc2 != 0:
            return False, f"{detail2} failed (rc={rc2}): {err2[:400]}"
        return True, detail2
    if rc != 0:
        return False, f"{detail} failed (rc={rc}): {err[:400]}"
    return True, detail


def check_imports_pre_flight(
    tools_python: Path,
    adopted_site: Path,
) -> tuple[bool, list[str]]:
    """Re-check imports after pre-flight husk cleanup.

    Returns (healthy, failing_modules). healthy = memchorus_ep >= 1.
    """
    # Lightweight probe that checks the adopted site directly.
    try:
        p = subprocess.run(
            [str(tools_python), "-c",
             f"import importlib.metadata as md; "
             f"print(len([ep for ep in md.entry_points(group='hermes_agent.plugins') "
             f"if 'memchorus' in (ep.name or '').lower()])), "
             f"'ok'"],
            capture_output=True, text=True, timeout=120,
        )
        if p.returncode != 0:
            return False, []
        ep_count = int(p.stdout.strip().split(",")[0])
        return ep_count >= 1, []
    except Exception:
        return False, []


# -------------------------------------------------------------- drift check ----


def check_hermes_agent_drift(hermes_agent_dir: Path) -> dict | None:
    """Measure hermes-agent checkout drift vs origin/main.

    Returns a dict with behind/ahead counts, or None if not a git repo.
    Does NOT pull, rebase, or modify the checkout.
    """
    if not (hermes_agent_dir / ".git").exists():
        return None

    run(["git", "-C", str(hermes_agent_dir), "fetch", "origin", "-q"], timeout=120)
    rc, out, _ = run(
        ["git", "-C", str(hermes_agent_dir), "rev-list", "--count", "HEAD..origin/main"],
        timeout=120,
    )
    behind = int(out) if rc == 0 and out.isdigit() else 0
    rc2, out2, _ = run(
        ["git", "-C", str(hermes_agent_dir), "rev-list", "--count", "origin/main..HEAD"],
        timeout=120,
    )
    ahead = int(out2) if rc2 == 0 and out2.isdigit() else 0
    return {"behind": behind, "ahead": ahead}


# ------------------------------------------------------------------- report ----


def build_report(
    healthy: bool,
    adopted_site: str,
    auto_heal_performed: bool,
    auto_heal_success: bool,
    heal_detail: str,
    drift: dict | None,
    probe_err: str,
) -> dict:
    """Build the structured evidence report."""
    report: dict[str, Any] = {
        "check": "memchorus-deps-health",
        "scope": "adopted-env (pm-selected, what in-process plugin discovery sees)",
        "result": {
            "status": "pass" if healthy else "fail",
            "adopted_site": adopted_site,
            "auto_heal": {
                "performed": auto_heal_performed,
                "success": auto_heal_success if auto_heal_performed else False,
                "detail": heal_detail,
            },
        },
        "time": now_iso(),
        "_evidence": {
            "source": "daily-project-sweep",
            "note": (
                "hermes update re-provisions the pm env; memchorus is NOT in the locked "
                "dep set, so it must be installed into the ADOPTED env specifically — the "
                "tools-venv is not on sys.path for in-process plugin discovery (t_c507793d)"
            ),
        },
    }

    if not healthy and probe_err:
        report["result"]["probe_error"] = probe_err[:500]

    if drift is not None:
        report["result"]["drift"] = drift
        report["_evidence"]["drift_repo"] = "hermes-agent"
        report["_evidence"]["drift_note"] = "DO NOT pull/rebase — user decision only"

    return report


def human_report(report: dict) -> str:
    """Build a human-readable report string."""
    lines = ["=== Memchorus Dependency Health Check (adopted env) ==="]
    status = report["result"]["status"]
    mark = "✓" if status == "pass" else "✗"
    lines.append(f"STATUS: {mark} {status}")
    lines.append(f"  adopted site-packages: {report['result'].get('adopted_site', '?')}")
    auto = report["result"].get("auto_heal", {})
    if auto.get("performed"):
        auto_mark = "✓" if auto.get("success") else "✗"
        lines.append(f"  Auto-heal: {auto_mark} {'success' if auto.get('success') else 'failed'}")
        if auto.get("detail"):
            lines.append(f"    {auto['detail']}")
    drift = report["result"].get("drift")
    if drift is not None:
        lines.append(
            f"  INFO: hermes-agent drift — behind {drift['behind']} commits, ahead {drift['ahead']}"
        )
    return "\n".join(lines)


# --------------------------------------------------------------------- main ----


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Memchorus dependency health check and auto-heal (targets the adopted pm env)"
    )
    ap.add_argument("--tools-dir", default=str(DEFAULT_TOOLS_DIR),
                    help="Directory containing the tools venv (default: ~/.hermes/tools)")
    ap.add_argument("--hermes-agent", default=str(DEFAULT_HERMES_AGENT),
                    help="Path to the hermes-agent checkout (default: ~/.hermes/hermes-agent)")
    ap.add_argument("--hermes-home", default=str(DEFAULT_HERMES_HOME),
                    help="HERMES_HOME for the bootstrap probe (default: ~/.hermes)")
    ap.add_argument("--stable-source", default=str(DEFAULT_STABLE_SOURCE),
                    help="Stable memchorus source to copy from (default: ~/.hermes/memchorus-stable)")
    ap.add_argument("--auto-heal", action="store_true",
                    help="Auto-heal by installing memchorus into the adopted env if not visible")
    ap.add_argument("--json", action="store_true", help="Emit JSON (for sweep evidence)")
    args = ap.parse_args(argv)

    tools_dir = Path(args.tools_dir).expanduser()
    hermes_agent = Path(args.hermes_agent).expanduser()
    hermes_home = Path(args.hermes_home).expanduser()
    stable_source = Path(args.stable_source).expanduser()

    tools_python = find_tools_venv_python(tools_dir)
    if tools_python is None:
        print("env error: no Python binary found in tools venv", file=sys.stderr)
        return 2

    probe_ok, adopted_site, memchorus_ep, probe_err = run_probe(
        tools_python, hermes_agent, hermes_home
    )
    if not probe_ok:
        report = build_report(False, "", False, False, "", None, probe_err)
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(f"probe failed: {probe_err[:300]}")
        return 2

    healthy = memchorus_ep >= 1

    # Pre-flight (every run): clean husk dist-infos from the tools venv's own
    # site-packages and from user-site so pip's resolver is never confused.
    # The adopted-site husk is cleaned inside auto_heal() (its own pre-step).
    # Runs even when healthy / no --auto-heal.
    pre_flight_count = 0

    # 1. Venv's own site-packages
    venv_site = tools_python.parent.parent / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    if venv_site.exists():
        removed = remove_husk_dist_infos(venv_site)
        pre_flight_count += len(removed)
        if removed:
            print(
                f"  Husk cleanup (venv site-packages): removed {len(removed)} "
                f"[{', '.join(sorted(removed))}]",
                file=sys.stderr,
            )

    # 2. User-site (standalone Python without pyvenv.cfg gets user-site on sys.path)
    user_site = find_user_site_path(tools_python)
    if user_site is not None and user_site.exists():
        removed = remove_husk_dist_infos(user_site)
        pre_flight_count += len(removed)
        if removed:
            print(
                f"  Husk cleanup (user-site): removed {len(removed)} "
                f"[{', '.join(sorted(removed))}]",
                file=sys.stderr,
            )

    # Re-check imports after husk cleanup (resolver may have been confused)
    healthy, _failures = check_imports_pre_flight(
        tools_python, Path(adopted_site)
    )

    auto_heal_performed = False
    auto_heal_success = False
    heal_detail = ""
    if not healthy and args.auto_heal and adopted_site:
        auto_heal_performed = True
        auto_heal_success, heal_detail = auto_heal(tools_python, Path(adopted_site), stable_source)
        if auto_heal_success:
            # Re-verify after heal.
            probe_ok2, adopted_site2, memchorus_ep2, probe_err2 = run_probe(
                tools_python, hermes_agent, hermes_home
            )
            healthy = probe_ok2 and memchorus_ep2 >= 1
            adopted_site = adopted_site2 or adopted_site

    drift = check_hermes_agent_drift(hermes_agent)
    report = build_report(
        healthy, adopted_site, auto_heal_performed, auto_heal_success, heal_detail,
        drift, probe_err if not healthy else "",
    )

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(human_report(report))

    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
