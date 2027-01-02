#!/usr/bin/env python3
"""Create a kanban card after card_lint. Dev cards that fail lint are refused.

Usage:
  card_create.py TITLE [--body-file PATH] [--parent ID] [--priority N]
                       [--idempotency-key KEY] [--json] [other hermes kanban create flags]

  aedifico card create TITLE --body-file CARD.md ...

Non-dev cards (health, triage) skip lint. Dev cards must pass card_lint.py
before this wrapper calls ``hermes kanban create`` with a positional title
and the same remaining flags. Never writes kanban.db.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import card_gate  # noqa: E402


def parse_wrapper_args(argv: Sequence[str]) -> Tuple[argparse.Namespace, List[str]]:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("title", nargs="?")
    parser.add_argument("--title", dest="title_flag")
    parser.add_argument("--body")
    parser.add_argument("--body-file")
    parser.add_argument("--skip-lint", action="store_true")
    parser.add_argument("--force-lint", action="store_true")
    parser.add_argument("-h", "--help", action="store_true")
    known, rest = parser.parse_known_args(list(argv))
    return known, rest


def parse_task_id(stdout: str) -> str:
    text = (stdout or "").strip()
    if not text:
        return ""
    try:
        payload = json.loads(text)
        if isinstance(payload, dict):
            return str(payload.get("id") or payload.get("task_id") or "")
    except json.JSONDecodeError:
        pass
    return text.split()[-1]


def hermes_create(title: str, passthrough: List[str], body_file: Optional[str],
                  body: Optional[str]) -> subprocess.CompletedProcess:
    cmd = [card_gate.hermes_bin(), "kanban", "create", title]
    if body_file is not None:
        cmd.extend(["--body-file", body_file])
    elif body is not None:
        cmd.extend(["--body", body])
    cmd.extend(passthrough)
    return subprocess.run(cmd, capture_output=True, text=True)


def create_checked(title: str, body: str, extra: Optional[Sequence[str]] = None,
                   force_lint: bool = False) -> str:
    """Lint a development card, then create it. Returns the task id."""
    extra = list(extra or [])
    dev = force_lint or card_gate.is_dev_card(title, body)
    if dev:
        fails = card_gate.lint_body(body, label=title)
        if fails:
            raise RuntimeError("card_lint failed: " + "; ".join(fails))
    handle = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8")
    try:
        handle.write(body)
        handle.close()
        args = list(extra)
        if "--json" not in args:
            args.append("--json")
        proc = hermes_create(title, args, handle.name, None)
    finally:
        Path(handle.name).unlink(missing_ok=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr or proc.stdout or "kanban create failed")
    task_id = parse_task_id(proc.stdout)
    if not task_id:
        raise RuntimeError("kanban create returned no task id")
    return task_id


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    known, rest = parse_wrapper_args(argv)
    if known.help or not (known.title or known.title_flag):
        print(__doc__.strip())
        print("\nPasses remaining flags through to: hermes kanban create")
        return 0 if known.help else 2

    title = known.title_flag or known.title
    if known.title_flag and known.title:
        rest = [known.title, *rest]

    body, err = card_gate.read_body(known.body, known.body_file)
    if err:
        print(f"REFUSE {err}", file=sys.stderr)
        return 2

    dev = known.force_lint or card_gate.is_dev_card(title, body)
    if known.skip_lint and dev:
        print("REFUSE --skip-lint is not allowed on a development card", file=sys.stderr)
        return 1
    if dev:
        if not (body or "").strip():
            print("REFUSE development card has an empty body", file=sys.stderr)
            return 1
        fails = card_gate.lint_body(body, label=title)
        if fails:
            for fail in fails:
                print("FAIL " + fail, file=sys.stderr)
            print("REFUSE card_lint failed; card was not created", file=sys.stderr)
            return 1

    body_file = known.body_file
    tmp_path = None
    try:
        if known.body_file == "-" or (known.body is None and known.body_file is None and body):
            handle = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8")
            handle.write(body)
            handle.close()
            tmp_path = handle.name
            body_file = tmp_path
            known.body = None
        proc = hermes_create(title, rest, body_file, known.body)
        if proc.stdout:
            sys.stdout.write(proc.stdout)
        if proc.stderr:
            sys.stderr.write(proc.stderr)
        return proc.returncode
    finally:
        if tmp_path:
            Path(tmp_path).unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
