#!/usr/bin/env python3
"""card_lint.py — mechanical card-body lint.

Enforces the authoring-time gates:
  1. verdict/summary line-1 discipline
  2. byte budget < 4096
  3. repo path ref (~/Projects/Aedifico)
  4. ## Acceptance section
  5. live GitHub issue reference (repo: owner/name and issue: N)
  6. repo_kind: own|third-party|third_party
  7. chain_step: implement|qa|landing|rework|hw_qa
 11. hw_qa / requires_hardware cards request review; they do not complete
     before the owner result comment
  8. exit_check present and chain-shaped
  9. own-repo cards must not treat PR submission or an open PR as done
 10. third-party landing cards confirm an open linked PR via --repo readback;
     they must not wait for the maintainer to merge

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
REPO_KIND_RE = re.compile(
    r"^repo_kind:\s+(own|third-party|third_party)\s*$", re.MULTILINE
)
CHAIN_STEP_RE = re.compile(
    r"^chain_step:\s+(implement|qa|landing|rework|hw_qa)\s*$", re.MULTILINE
)
REQUIRES_HW_RE = re.compile(
    r"^requires_hardware:\s*(true|yes|1)\s*$", re.MULTILINE | re.IGNORECASE
)
HW_STEPS_RE = re.compile(r"(?m)^\s*\d+\.\s+\S+")
HW_PASS_RE = re.compile(r"pass/?fail|PASS|FAIL", re.I)
HW_PASTE_RE = re.compile(r"paste|comment", re.I)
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
    "hw_qa": re.compile(r"request-review|kanban_request_review", re.I),
}
THIRD_PARTY_LANDING_RE = re.compile(
    r"verify_landing\.py.*--repo\s+\S+/\S+|--repo\s+\S+/\S+.*verify_landing\.py",
    re.I | re.S,
)
THIRD_PARTY_OPEN_PR_RE = re.compile(
    r"\b(open PR|PR is open|pr view|submitted)\b", re.I
)
WAIT_FOR_MERGE_RE = re.compile(
    r"(?<!not )(?<!never )wait(?:ing)? for (?:the )?maintainer|"
    r"awaiting (?:upstream )?merge|"
    r"until (?:the )?(?:PR|pull request) is merged|merge and delete the branch",
    re.I,
)


def normalize_repo_kind(value: str) -> str:
    return (value or "").strip().lower().replace("_", "-")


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
            "`repo_kind: third-party` or `repo_kind: third_party`"
        )
        repo_kind = None
    else:
        repo_kind = normalize_repo_kind(kind_m.group(1))

    step_m = CHAIN_STEP_RE.search(text)
    if not step_m:
        fails.append(
            f"{path}: card body must contain "
            "`chain_step: implement|qa|landing|rework|hw_qa`"
        )
        chain_step = None
    else:
        chain_step = step_m.group(1)

    if not EXIT_CHECK_RE.search(text):
        fails.append(f"{path}: card body must contain an exit_check field")
    elif chain_step and not CHAIN_EXIT[chain_step].search(text):
        fails.append(
            f"{path}: exit_check does not match chain_step {chain_step} "
            "(implement/rework → QA; qa → landing or rework; "
            "landing → verify_landing.py; hw_qa → request-review)"
        )

    if repo_kind == "own" and OWN_REPO_DONE_RE.search(text):
        fails.append(
            f"{path}: own-repo card treats PR submission or an open PR as done; "
            "own repos land on the default branch after QA ACCEPT"
        )

    if repo_kind == "third-party" and WAIT_FOR_MERGE_RE.search(text):
        fails.append(
            f"{path}: third-party card waits for the maintainer to merge; "
            "a complete open PR with CI not red and QA ACCEPT is done"
        )

    if repo_kind == "third-party" and chain_step == "landing":
        if not THIRD_PARTY_LANDING_RE.search(text) or "--repo" not in text:
            fails.append(
                f"{path}: third-party landing exit_check must run "
                "verify_landing.py with an explicit --repo OWNER/NAME"
            )
        if not THIRD_PARTY_OPEN_PR_RE.search(text):
            fails.append(
                f"{path}: third-party landing must confirm the PR is open and "
                "linked on the card; merge is not the done state"
            )

    requires_hw = bool(REQUIRES_HW_RE.search(text))
    if chain_step == "hw_qa" or requires_hw:
        if chain_step != "hw_qa":
            fails.append(
                f"{path}: requires_hardware cards must set `chain_step: hw_qa`"
            )
        if not requires_hw:
            fails.append(
                f"{path}: hw_qa cards must set `requires_hardware: true`"
            )
        if re.search(r"\bkanban_complete\b|\bcomplete without QA\b", text, re.I):
            fails.append(
                f"{path}: hw_qa cards must not complete before the owner "
                "result comment; exit with request-review"
            )
        if "request-review" not in text and "kanban_request_review" not in text:
            fails.append(
                f"{path}: hw_qa exit_check must call request-review, "
                "not complete or block"
            )
        if not HW_STEPS_RE.search(text):
            fails.append(
                f"{path}: hw_qa cards must include numbered QA steps"
            )
        if not HW_PASS_RE.search(text):
            fails.append(
                f"{path}: hw_qa cards must state pass/fail criteria"
            )
        if not HW_PASTE_RE.search(text):
            fails.append(
                f"{path}: hw_qa cards must say where to paste output"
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
