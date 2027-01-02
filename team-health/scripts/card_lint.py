#!/usr/bin/env python3
"""card_lint.py — mechanical card-body lint.

Enforces the authoring-time gates:
  1. verdict/summary line-1 discipline
  2. byte budget < 4096
  3. repo path ref (~/Projects/Aedifico)
  4. ## Acceptance section
  5. live GitHub issue reference (repo: owner/name and issue: N)
  6. repo_kind: own|third-party
  7. chain_step: implement|qa|landing|rework
  8. exit_check present and chain-shaped
  9. own-repo cards must not treat PR submission or an open PR as done

Usage:  card_lint.py <body-file> [<body-file> ...]
Exit:   0 = all pass, 1 = any fail.
"""
import re
import sys

BUDGET = 4096
VERDICT_RE = re.compile(
    r"^lint:\s*(?:PASS\s*(?:[—–-]\s*)?)?(\d+)\s+coherent changes?(?:\s+group)?\b",
    re.IGNORECASE,
)
REPO_PATH_PATTERNS = [
    r"~/Projects/Aedifico",
    r"/home/[a-z][a-z0-9_-]*/Projects/Aedifico",
]
ACCEPTANCE_SECTION_RE = re.compile(r"^##\s+Acceptance", re.MULTILINE | re.IGNORECASE)
REPO_FIELD_RE = re.compile(r"^repo:\s+\S+/\S+\s*$", re.MULTILINE)
ISSUE_FIELD_RE = re.compile(r"^issue:\s+[0-9]+\s*$", re.MULTILINE)
REPO_KIND_RE = re.compile(r"^repo_kind:\s+(own|third-party)\s*$", re.MULTILINE)
CHAIN_STEP_RE = re.compile(
    r"^chain_step:\s+(implement|qa|landing|rework)\s*$", re.MULTILINE
)
EXIT_CHECK_RE = re.compile(r"exit_check", re.IGNORECASE)
OWN_REPO_DONE_RE = re.compile(
    r"PR submitted\s*=\s*done|no merge gate|open PR as done|"
    r"PR submission is complete|submitted PR is done",
    re.IGNORECASE,
)
CHAIN_EXIT = {
    "implement": re.compile(r"qa card|kanban_request_review|chain_step:\s*qa", re.I),
    "qa": re.compile(r"landing|rework|send-back|send_back", re.I),
    "landing": re.compile(r"verify_landing\.py", re.I),
    "rework": re.compile(r"qa card|kanban_request_review|chain_step:\s*qa", re.I),
}


def lint(path: str):
    """Return list of failure strings (empty = pass)."""
    fails = []
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        return [f"{path}: unreadable ({e})"]

    nbytes = len(raw)
    if nbytes >= BUDGET:
        fails.append(
            f"{path}: body {nbytes} B >= {BUDGET} B budget — "
            "split the card or move bulk to an attachment (v0.1.32)"
        )
        return fails

    text = raw.decode("utf-8", errors="replace")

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

    if not any(re.search(p, text) for p in REPO_PATH_PATTERNS):
        fails.append(
            f"{path}: card body must include repository path reference "
            "(~/Projects/Aedifico or matches pattern r'/home/[a-z][a-z0-9_-]*/Projects/Aedifico')"
        )

    if not ACCEPTANCE_SECTION_RE.search(text):
        fails.append(
            f"{path}: card body must contain '## Acceptance' section "
            "with machine-verifiable acceptance criteria"
        )

    if not REPO_FIELD_RE.search(text):
        fails.append(
            f"{path}: card body must contain a `repo: owner/name` line "
            "(live GitHub issue reference)"
        )
    if not ISSUE_FIELD_RE.search(text):
        fails.append(
            f"{path}: card body must contain an `issue: N` line "
            "(live GitHub issue reference)"
        )

    kind_m = REPO_KIND_RE.search(text)
    if not kind_m:
        fails.append(
            f"{path}: card body must contain `repo_kind: own` or "
            "`repo_kind: third-party`"
        )
        repo_kind = None
    else:
        repo_kind = kind_m.group(1)

    step_m = CHAIN_STEP_RE.search(text)
    if not step_m:
        fails.append(
            f"{path}: card body must contain `chain_step: implement|qa|landing|rework`"
        )
        chain_step = None
    else:
        chain_step = step_m.group(1)

    if not EXIT_CHECK_RE.search(text):
        fails.append(f"{path}: card body must contain an exit_check field")
    elif chain_step and not CHAIN_EXIT[chain_step].search(text):
        fails.append(
            f"{path}: exit_check does not match chain_step {chain_step} "
            "(implement/rework → QA; qa → landing or rework; landing → verify_landing.py)"
        )

    if repo_kind == "own" and OWN_REPO_DONE_RE.search(text):
        fails.append(
            f"{path}: own-repo card treats PR submission or an open PR as done; "
            "own repos land on the default branch after QA ACCEPT"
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
