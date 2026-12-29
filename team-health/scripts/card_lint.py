#!/usr/bin/env python3
"""card_lint.py — mechanical card-body lint (team-dev-process v0.1.42).

Enforces the authoring-time gates that were previously doctrine-only:
  1. verdict/summary line-1 discipline — line 1 matches `lint: [PASS —] N coherent change(s) ...` (v0.1.23/31)
  2. byte budget   — body < 4096 bytes UTF-8 (v0.1.32)
  3. repo path ref — body includes reference to ~/Projects/Aedifico or matches generic user path r"/home/[a-z][a-z0-9_-]*/Projects/Aedifico"
  4. acceptance criteria present — body contains "## Acceptance" section

The v0.1.31 dispatcher gate ("rejects to the author any card missing the
verdict line") is doctrine; this script is its mechanical enforcement.
Card authors run it before `hermes kanban create --body-file`; the
orchestrator lints every body it authors.

Usage:  card_lint.py <body-file> [<body-file> ...]
Exit:   0 = all pass, 1 = any fail. Each failure names the rule and the fix.
"""
import re
import sys

BUDGET = 4096
# Accepts both canonical verdict-line forms:
#   v0.1.31: "lint: 1 coherent change, ~18 k tokens estimated, ..."
#   today:    "lint: PASS — 1 coherent change group (D1+D7), body <4KB, ..."
VERDICT_RE = re.compile(
    r"^lint:\s*(?:PASS\s*(?:[—–-]\s*)?)?(\d+)\s+coherent changes?(?:\s+group)?\b",
    re.IGNORECASE,
)

# Repository path patterns to detect in card body (agnostic form for any user)
REPO_PATH_PATTERNS = [
    r"~/Projects/Aedifico",
    r"/home/[a-z][a-z0-9_-]*/Projects/Aedifico",
]

# Acceptance criteria section pattern (just check for the heading exists)
ACCEPTANCE_SECTION_RE = re.compile(r"^##\s+Acceptance", re.MULTILINE | re.IGNORECASE)


def lint(path: str):
    """Return list of failure strings (empty = pass)."""
    fails = []
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        return [f"{path}: unreadable ({e})"]

    # Rule 1: Byte budget check
    nbytes = len(raw)
    if nbytes >= BUDGET:
        fails.append(
            f"{path}: body {nbytes} B >= {BUDGET} B budget — "
            "split the card or move bulk to an attachment (v0.1.32)"
        )

    # Decode for string checks (early exit if byte budget already failed)
    if not fails:
        text = raw.decode("utf-8", errors="replace")
        
        # Rule 2: Verdict line on line 1
        first = text.split("\n", 1)[0].strip()
        m = VERDICT_RE.match(first)
        if not m:
            fails.append(
                f"{path}: line 1 is not a lint verdict line "
                "(expected `lint: [PASS —] N coherent change(s) [group] ...`) — v0.1.23/31"
            )
        else:
            n_changes = int(m.group(1))
            if n_changes > 1:
                fails.append(
                    f"{path}: verdict declares {n_changes} coherent changes — "
                    "split into one-change cards before dispatch (v0.1.23)"
                )

        # Rule 3: Repository path reference (only check if byte budget passed)
        if not fails:
            found_repo_path = any(re.search(p, text) for p in REPO_PATH_PATTERNS)
            if not found_repo_path:
                fails.append(
                    f"{path}: card body must include repository path reference "
                    "(~/Projects/Aedifico or matches pattern r'/home/[a-z][a-z0-9_-]*/Projects/Aedifico')"
                )

        # Rule 4: Acceptance criteria section (only check if byte budget passed)
        if not fails:
            matches = ACCEPTANCE_SECTION_RE.findall(text)
            if not matches:
                fails.append(
                    f"{path}: card body must contain '## Acceptance' section "
                    "with machine-verifiable acceptance criteria"
                )

    return fails


def main(argv):
    if len(argv) < 2:
        print(__doc__.strip().splitlines()[0])
        print("usage: card_lint.py <body-file> [...]")
        return 2
    bad = 0
    for path in argv[1:]:
        fails = lint(path)
        if fails:
            bad += 1
            for f in fails:
                print("FAIL " + f)
        else:
            print(f"PASS {path}")
    print(f"{len(argv) - 1 - bad}/{len(argv) - 1} pass")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))