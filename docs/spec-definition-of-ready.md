# Definition-of-Ready (DoR) Gate for Kanban Cards

## Purpose

Move quality gates left to card creation to prevent context-window deaths and reduce re-cut frequency. This spec codifies the intake gate that rejects malformed card bodies at dispatch time.

## Anchor

- Implementation: `team-health/scripts/card_lint.py`
- Create-time enforcement: `scripts/aedifico card create` (refuses a failing development card)
- Dispatch guard: `team-health/scripts/guard_card_lint.py` (blocks todo/ready development cards that fail lint)

## Acceptance Criteria (Required in Every Card Body)

Every new Kanban card body must include all of the following:

1. **Verdict/Summary Line 1**: First line matches pattern:
   ```
   lint: PASS — N coherent change(s) [group], ...
   ```
   
2. **Byte Budget**: Total UTF-8 encoded body < 4096 bytes

3. **Repository Path**: Body includes explicit reference to `~/Projects/Aedifico` or generic pattern matching any user's home directory (e.g., `/home/<user>/Projects/Aedifico`)

4. **Acceptance Criteria**: Card body contains clearly labeled "## Acceptance" section with machine-verifiable criteria
5. **GitHub issue**: `repo: owner/name` and `issue: N`
6. **Chain**: `repo_kind: own|third-party|third_party` and `chain_step: implement|qa|landing|rework|hw_qa`
6b. **Hardware QA**: `requires_hardware: true` cards use `chain_step: hw_qa` and exit with request-review
7. **Own-repo exit rule**: must not treat PR submission or an open PR as done
8. **Third-party exit rule**: done when our PR is submitted, complete, CI not red, and QA ACCEPT is recorded. Landing confirms the PR is open and linked with `--repo` readback. Do not wait for the maintainer to merge.

## Machine-Verifiable Rules

### Rule 1: Verdict Line Format
The first line must match:
```python
import re
VERDICT_RE = re.compile(r"^lint:\s*(?:PASS\s*(?:[—–-]\s*)?)(\d+)\s+coherent changes?(?:\s+group)?\b", re.IGNORECASE)
m = VERDICT_RE.match(text.split("\n")[0].strip())
if not m:
    FAIL("Missing valid verdict line on line 1")
```

### Rule 2: Byte Budget
```python
BUDGET = 4096
try:
    with open(path, "rb") as f:
        raw = f.read()
except OSError:
    FAIL("File unreadable")
if len(raw) >= BUDGET:
    FAIL(f"Body {len(raw)} B >= {BUDGET} B budget — split the card or move bulk to an attachment")
```

### Rule 3: Repository Path Reference
```python
REPO_PATH_PATTERNS = [
    r"~/Projects/Aedifico",
    r"/home/[a-z][a-z0-9_-]*/Projects/Aedifico",
]
import re
text = raw.decode("utf-8", errors="replace")
found_repo_path = any(re.search(p, text) for p in REPO_PATH_PATTERNS)
if not found_repo_path:
    FAIL("Card body must reference repository path ~/Projects/Aedifico")
```

### Rule 4: Acceptance Criteria Section
```python
ACCEPTANCE_SECTION_RE = re.compile(r"##\s+Acceptance\s*[:–—]\s*(.+)", re.IGNORECASE)
matches = ACCEPTANCE_SECTION_RE.findall(text)
if not matches:
    FAIL("Card body must contain '## Acceptance' section with criteria")
```

## Test Suite

A test suite validates these rules against malformed card bodies and ensures the gate rejects them at intake. Tests are located at `team-health/scripts/test_card_lint.py`.

### Test Cases
1. Valid card with all four requirements → PASS
2. Missing verdict line → FAIL
3. Body >= 4KB → FAIL
4. No repository path reference → FAIL
5. No acceptance criteria section → FAIL

## Evidence Schema

Generate evidence JSONL per `evidence/README.md` schema:

```json
{
  "component": "kanban",
  "metric": "card-lint-gate",
  "period": "weekly",
  "generated_at": "...",
  "tests_run": <count>,
  "results": [
    {"test": "verdict_line", "status": "PASS/FAIL"},
    {"test": "byte_budget", "status": "PASS/FAIL"},
    {"test": "repo_path", "status": "PASS/FAIL"},
    {"test": "acceptance_criteria", "status": "PASS/FAIL"}
  ]
}
```

## Implementation Order (Spec-First)

1. Commit this spec to `docs/spec-definition-of-ready.md`
2. Enhance `card_lint.py` with additional checks (repo path, acceptance criteria)
3. Create test suite at `team-health/scripts/test_card_lint.py`
4. Generate evidence report to `evidence/card-lint-gate-weekly.json`
5. Commit + push; verify lint status before pushing

## Agnosticism Compliance

This spec uses generic placeholders and no hardcoded team identity (profile names, hardware classes, org/repo names) except documented examples in untracked config overlays. All tracked code is third-party leveragable.

---

**Version**: v0.1.0  
**Created**: 2026-12-29  
**Author**: BuboTheWise
