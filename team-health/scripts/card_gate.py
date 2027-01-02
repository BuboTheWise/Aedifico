#!/usr/bin/env python3
"""Shared helpers for create-time card lint and the todo/ready guard."""
from __future__ import annotations

import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple

import card_lint

DEV_TITLE_RE = re.compile(
    r"^(FIX|RUN|spec|QA|REWORK|DEFECT|LANDING)\b",
    re.IGNORECASE,
)
HEALTH_TITLE_RE = re.compile(r"^\[(HEALTH|WATCHDOG|TRIAGE)\]", re.IGNORECASE)
KIND_RE = re.compile(r"(?im)^repo_kind:\s+(own|third-party|third_party)\s*$")
CHAIN_STEP_RE = re.compile(r"(?im)^chain_step:\s*\S+")
TYPE_RE = re.compile(r"(?im)^type:\s*(FIX|RUN|spec)\b")
REPO_RE = re.compile(r"(?im)^repo:\s+\S+/\S+\s*$")
ISSUE_RE = re.compile(r"(?im)^issue:\s+[0-9]+\s*$")
ACCEPTANCE_RE = re.compile(r"(?im)^##\s+Acceptance")
EXIT_CHECK_RE = re.compile(r"exit_check", re.IGNORECASE)


def hermes_bin() -> str:
    return os.environ.get("HERMES_BIN") or shutil.which("hermes") or "hermes"


def normalize_repo_kind(value: str) -> str:
    """Accept repo_kind third_party or third-party; return the canonical hyphen form."""
    text = (value or "").strip().lower().replace("_", "-")
    if text in ("third-party", "own"):
        return text
    return text


def is_dev_card(title: str, body: str) -> bool:
    """True when the card is development work that must pass card_lint."""
    title = title or ""
    body = body or ""
    if HEALTH_TITLE_RE.search(title):
        return False
    if DEV_TITLE_RE.search(title) or title.startswith("[HW:human]") or title.startswith("[HW:agent]"):
        return True
    if CHAIN_STEP_RE.search(body) or TYPE_RE.search(body):
        return True
    if REPO_RE.search(body) and ISSUE_RE.search(body):
        return True
    if ACCEPTANCE_RE.search(body) and EXIT_CHECK_RE.search(body):
        return True
    return False


def lint_body(body: str, label: str = "card") -> List[str]:
    """Run card_lint against a body string. Empty list means pass."""
    fd, path = tempfile.mkstemp(suffix=".md", prefix="card_gate_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body or "")
        fails = card_lint.lint(path)
        return [f.replace(path, label) for f in fails]
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def read_body(body: Optional[str], body_file: Optional[str]) -> Tuple[str, Optional[str]]:
    """Return (body_text, error). error is set when the body cannot be read."""
    if body is not None and body_file is not None:
        return "", "--body and --body-file are mutually exclusive"
    if body_file is not None:
        try:
            if body_file == "-":
                import sys
                return sys.stdin.read(), None
            return Path(body_file).read_text(encoding="utf-8-sig"), None
        except OSError as exc:
            return "", f"--body-file: {exc}"
    return body or "", None
