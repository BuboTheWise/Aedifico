"""Tests for card_lint.py, including the bad Opsis-shaped fixture."""
import os
import tempfile
from pathlib import Path

import card_lint

SCRIPT_DIR = Path(__file__).resolve().parent
FIXTURE = SCRIPT_DIR / "fixtures" / "opsis_bad_card.md"


def write_card(content: str) -> str:
    fd, path = tempfile.mkstemp(suffix=".md", prefix="lint_")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(content)
    return path


def valid_card(step: str = "implement") -> str:
    exit_lines = {
        "implement": "End with kanban_request_review so the separate QA card can run.",
        "qa": "If tests failed, send-back and create a rework card. If QA ACCEPT, release the landing card.",
        "landing": "Run python3 team-health/scripts/verify_landing.py --repo BuboTheWise/Aedifico --issue 25.",
        "rework": "End with kanban_request_review so the QA card can run again.",
    }
    return f"""lint: PASS — 1 coherent change, body <4KB, ~/Projects/Aedifico

repo: BuboTheWise/Aedifico
issue: 25
repo_kind: own
chain_step: {step}
type: FIX

## Acceptance
- One checkable condition

### exit_check
{exit_lines[step]}
"""


def test_valid_implement_card_passes():
    path = write_card(valid_card("implement"))
    try:
        assert card_lint.lint(path) == []
    finally:
        os.unlink(path)


def test_valid_qa_and_landing_cards_pass():
    for step in ("qa", "landing", "rework"):
        path = write_card(valid_card(step))
        try:
            assert card_lint.lint(path) == [], step
        finally:
            os.unlink(path)


def test_missing_issue_fails():
    path = write_card(valid_card().replace("issue: 25\n", ""))
    try:
        fails = card_lint.lint(path)
        assert any("issue:" in f for f in fails)
    finally:
        os.unlink(path)


def test_own_repo_pr_submitted_done_fails():
    body = valid_card() + "\nPR submitted = done; no merge gate\n"
    path = write_card(body)
    try:
        fails = card_lint.lint(path)
        assert any("PR submission" in f or "open PR" in f for f in fails)
    finally:
        os.unlink(path)


def test_third_party_may_use_open_pr_done():
    body = valid_card().replace("repo_kind: own", "repo_kind: third-party")
    body += "\nPR submitted = done is allowed only for third-party.\n"
    path = write_card(body)
    try:
        assert card_lint.lint(path) == []
    finally:
        os.unlink(path)


def test_opsis_bad_fixture_fails():
    fails = card_lint.lint(str(FIXTURE))
    assert fails
    joined = "\n".join(fails)
    assert "PR submission" in joined or "open PR" in joined


def test_template_example_passes():
    repo = SCRIPT_DIR
    while repo.name and not (repo / "stable" / "team-dev-process" / "templates" / "card-chain-bodies.md").exists():
        repo = repo.parent
    text = (repo / "stable" / "team-dev-process" / "templates" / "card-chain-bodies.md").read_text()
    start = text.index("```markdown\n") + len("```markdown\n")
    end = text.index("```", start)
    path = write_card(text[start:end])
    try:
        assert card_lint.lint(path) == []
    finally:
        os.unlink(path)
