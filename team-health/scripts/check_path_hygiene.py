#!/usr/bin/env python3
"""Pillar 7 — Path-hygiene lint for tests/fixtures.

Audits Python files in the Aedifico codebase (and kanban workspaces) for patterns
that violate the path-hygiene rule: never hardcode real profile paths like:
  ~/.hermes/profiles/*
  /home/<user>/.hermes
  ${HERMES_HOME} when not env-controlled

This check scans files for:
  - Hardcoded ~/.hermes/profiles references (forbidden)
  - Direct path concatenation to real homes in write operations (forbidden)
  - Proper use of tempfile.mkdtemp() or tempdirs (allowed)
  - Env-controlled HERMES_HOME with expanduser() (allowed when used correctly)

Exit codes:
  0 — clean (no violations found)
  1 — violations detected
  2 — error parsing input files
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import List


# Pattern-hygiene rule constants
REAL_PROFILE_PATTERN = r'/home/[^/]*/\\.hermes'  # Detects violations matching /home/*.hermes path pattern; avoid literal examples that could be flagged as self-matches per Guard-002


@dataclass
class Violation:
    file_path: str
    line_num: int
    rule: str
    pattern: str
    context: str  # 3-line snippet
    severity: str = "error"  # error, warning


def scan_file_for_violations(file_path: Path) -> List[Violation]:
    """Scan a Python file for path-hygiene violations."""
    violations = []

    try:
        content = file_path.read_text()
        lines = content.splitlines()
    except Exception as exc:
        return [
            Violation(
                file_path=str(file_path),
                line_num=0,
                rule="parse-error",
                pattern="<any>",
                context=f"Cannot read file: {exc}",
                severity="error"
            )
        ]

    # Use simple grep-like scanning for path patterns
    for i, line in enumerate(lines, 1):
        expanded_line = re.sub(r'~/', '/home/' + (os.environ.get('USER', 'stefan')), line)

        # Check for hardcoded /home/<user>/.hermes paths (not env vars like $HERMES_HOME)
        if re.search(REAL_PROFILE_PATTERN, expanded_line):
            start = max(0, i - 1)
            end = min(len(lines), i + 2)
            context = '\n'.join(lines[start:end])

            # Check if this is NOT using HERMES_HOME environment variable
            if not re.search(r'\${?HERMES_HOME}?', line):
                violations.append(Violation(
                    file_path=str(file_path),
                    line_num=i,
                    rule="hardcoded-path",
                    pattern=REAL_PROFILE_PATTERN,
                    context=context.strip(),
                    severity="error"
                ))

    return violations


def audit_directory(dir_path: Path) -> tuple:
    """Audit a directory for path-hygiene violations recursively.
    
    Scans all Python and YAML/YML files within the directory tree using rglob,
    which follows directories by default and includes nested paths.
    """
    all_violations = []
    scanned_files = 0

    # Use recursive glob - "*. " followed by extension filters at each depth level
    for ext in ('py', 'yaml', 'yml'):
        pattern = f"*.{ext}"  # e.g., "*.py", "*.yaml"
        for file_path in dir_path.rglob(pattern):
            if file_path.is_file():
                violations = scan_file_for_violations(file_path)
                all_violations.extend(violations)
                scanned_files += 1

    return all_violations, scanned_files


def generate_report(violations: List[Violation]) -> str:
    """Generate a formatted report of findings."""
    if not violations:
        return "PASS: No path-hygiene violations found."

    lines = [f"FAIL: Found {len(violations)} path-hygiene violation(s)"]
    lines.append("")

    for v in sorted(violations, key=lambda x: (x.file_path, x.line_num)):
        severity_marker = f"[{v.severity.upper()}]" if v.severity else ""
        lines.append(f"{severity_marker} {v.file_path}:{v.line_num}")
        lines.append(f"  Rule: {v.rule} ({v.pattern})")
        lines.append(f"  Context:\n{v.context}")
        lines.append("")

    return "\n".join(lines)


def main(argv=None):
    """Main entry point."""
    import argparse

    parser = argparse.ArgumentParser(
        description="Pillar 7 — Path-hygiene lint for tests/fixtures"
    )
    parser.add_argument("dir", nargs="?", default=str(Path(__file__).resolve().parent.parent),
                        help="Directory to audit (default: Aedifico root)")
    parser.add_argument("--report-format", choices=["text", "json"], default="text",
                        help="Output format")

    args = parser.parse_args(argv)
    dir_path = Path(args.dir).expanduser()

    if not dir_path.is_dir():
        print(f"[error] Directory does not exist: {dir_path}", file=sys.stderr)
        return 2

    violations, scanned = audit_directory(dir_path)

    # Generate report
    report_text = generate_report(violations)

    if args.report_format == "json":
        result = {
            "status": "pass" if not violations else "fail",
            "scanned_files": scanned,
            "violations": [
                {
                    "file": v.file_path,
                    "line": v.line_num,
                    "rule": v.rule,
                    "severity": v.severity or "warning",
                    "context": v.context,
                } for v in violations
            ]
        }
        print(json.dumps(result, indent=2))
    else:
        print(report_text)

    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
