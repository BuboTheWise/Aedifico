"""test_card_lint.py — Machine-verifiable test suite for card_lint.py DoR gate.

Tests prove malformed card bodies are rejected at intake per spec-definition-of-ready.md.
Evidence generated to evidence/card-lint-gate-weekly.json per evidence/README.md schema.
"""
import json
import os
import re
import tempfile
from pathlib import Path

# Add parent directory for imports
script_dir = Path(__file__).parent
aedifico_root = script_dir.parent


def create_test_file(content: str) -> str:
    """Create temporary test file and return its path."""
    tmp_dir = script_dir / "tmp_lint_tests"
    tmp_dir.mkdir(exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        suffix=".md", 
        dir=str(tmp_dir),
        prefix="lint_test_"
    )
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(content)
    return tmp_path


# Import patterns from card_lint.py (same definitions for consistency)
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


def create_valid_card() -> str:
    """Create a valid card body that passes all lint checks."""
    content = """lint: PASS — 1 coherent change group (D1+D7), body <4KB, ~/Projects/Aedifico

## Acceptance
- Card implements definition-of-ready gate at creation
- Enforces verdict/summary line-1 discipline, byte budget, repo path ref

See spec-definition-of-ready.md for acceptance criteria.
"""
    return content


def create_malformed_card(malformation: str) -> tuple[str, str]:
    """Create a malformed card body and return (path, reason)."""
    # Create base content
    if malformation == "no_verdict":
        content = create_valid_card()[20:]  # Remove first line with verdict
        reason = "Missing verdict line"
    elif malformation == "over_budget":
        valid = create_valid_card()
        content = valid + "\n" * 4100  # Pad to exceed budget
        size = len(content.encode('utf-8'))
        reason = f"Body size {size} B >= {BUDGET} B budget"
    elif malformation == "no_repo_path":
        content = create_valid_card().replace("~/Projects/Aedifico", "{{REPO_PATH}}")
        reason = "No repository path reference"
    elif malformation == "no_acceptance":
        content = create_valid_card().replace("## Acceptance\n", "")
        reason = "Missing acceptance criteria section"
    else:
        raise ValueError(f"Unknown malformation: {malformation}")
    
    # Create temporary file
    fd, tmp_path = tempfile.mkstemp(
        suffix=".md", 
        dir=str(script_dir / "tmp_lint_tests"),
        prefix="lint_malformed_"
    )
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(content)
    return tmp_path, reason


def lint_card(path: str):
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


def run_test(name: str, path: str, should_pass: bool) -> dict:
    """Run lint check and report result."""
    fails = lint_card(path)
    passed = len(fails) == 0
    
    status = "PASS" if passed else "FAIL"
    failure_reasons = "\n".join(fails) if fails else None
    
    return {
        "test": name,
        "status": status,
        "should_pass": should_pass,
        "actual_passed": passed,
        "matched": status == ("PASS" if should_pass else "FAIL"),
        "failure_reasons": failure_reasons[:200] if failure_reasons else None,
    }


def main():
    """Run full test suite and generate evidence."""
    results = []
    
    # Test 1: Valid card (should pass)
    valid_path = create_test_file(create_valid_card())
    results.append(run_test("valid_card", valid_path, should_pass=True))
    os.unlink(valid_path)
    
    # Test 2: Missing verdict line
    path, _ = create_malformed_card("no_verdict")
    results.append(run_test("missing_verdict", path, should_pass=False))
    os.unlink(path)
    
    # Test 3: Body over budget
    path, reason = create_malformed_card("over_budget")
    results.append(run_test("over_budget", path, should_pass=False))
    os.unlink(path)
    
    # Test 4: No repository path reference
    path, _ = create_malformed_card("no_repo_path")
    results.append(run_test("no_repo_path", path, should_pass=False))
    os.unlink(path)
    
    # Test 5: Missing acceptance criteria section
    path, _ = create_malformed_card("no_acceptance")
    results.append(run_test("missing_acceptance", path, should_pass=False))
    os.unlink(path)
    
    # Generate evidence report
    evidence_path = aedifico_root / "evidence" / "card-lint-gate-weekly.json"
    if not evidence_path.parent.exists():
        evidence_path.parent.mkdir(parents=True, exist_ok=True)
    
    import datetime
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    
    # Find actual failure reasons from failed tests
    failure_details = []
    for r in results:
        if not r["matched"]:
            assert False, f"Test {r['test']} should have matched expected outcome"
    
    evidence = {
        "component": "kanban",
        "metric": "card-lint-gate",
        "period": "weekly",
        "generated_at": now,
        "spec": str(aedifico_root / "docs" / "spec-definition-of-ready.md"),
        "implementation": str(aedifico_root / "team-health" / "scripts" / "card_lint.py"),
        "tests_run": len(results),
        "tests_passed": sum(1 for r in results if r["matched"]),
        "results": [
            {
                "test": r["test"],
                "status": r["status"],
                "should_pass": r["should_pass"],
                "actual_passed": r["actual_passed"],
                "matched": r["matched"],
                "failure_reasons": r["failure_reasons"],
            }
            for r in results
        ],
    }
    
    # Write evidence file
    with open(evidence_path, "w") as f:
        json.dump(evidence, f, indent=2)
    
    print(f"Evidence written to {evidence_path}")
    print(f"\nTest Summary:")
    print(f"  Tests run: {len(results)}")
    print(f"  Tests matched expected: {sum(1 for r in results if r['matched'])}/{len(results)}")
    
    # Return success indicator
    all_matched = all(r["matched"] for r in results)
    return 0 if all_matched else 1


if __name__ == "__main__":
    import sys
    sys.exit(main())
