#!/usr/bin/env python3
"""No-agent cron stager. Copy into the orchestrator profile scripts dir.

Hermes cron only runs scripts that resolve inside the profile scripts
directory. This file execs the canonical repo copy.
"""
from pathlib import Path
import runpy
import sys

CANDIDATES = [
    Path.home() / "Projects" / "Aedifico" / "team-health" / "scripts" / "guard_card_lint.py",
    Path(__file__).resolve().parents[1] / "guard_card_lint.py",
]


def main() -> int:
    for path in CANDIDATES:
        if path.is_file():
            sys.argv[0] = str(path)
            runpy.run_path(str(path), run_name="__main__")
            return 0
    print("guard_card_lint stager: canonical script not found", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
