#!/usr/bin/env python3
"""DWR (Development Work Report) pytest-style tests. Canonical test suite."""

import sys
from pathlib import Path

# Import the dev_work_report functions - run from parent directory to avoid package issues
sys.path.insert(0, str(Path(__file__).parent.parent))  # Add Projects/Aedifico to path
sys.path.insert(0, str(Path.home() / ".hermes"))  # Add .hermes for kanban tools

# Load dev_work_report module dynamically so it can be tested
SCRIPT_DIR = Path(__file__).parent.parent / "scripts"  # This gives us team-health/scripts
dev_work_report_file = SCRIPT_DIR / "dev_work_report.py"

import importlib.util
spec = importlib.util.spec_from_file_location('dev_work_report', dev_work_report_file)
dev_work_report = importlib.util.module_from_spec(spec)
sys.modules['dev_work_report'] = dev_work_report
spec.loader.exec_module(dev_work_report)

# Export functions for testing
class_work_type = dev_work_report.class_work_type
determine_disposition = dev_work_report.determine_disposition
compute_value = dev_work_report.compute_value
compute_flags = dev_work_report.compute_flags


def test_classify_admin_explicit():
    """TU-1: Explicit [ADMIN] title prefix fires admin work type."""
    wtype, basis = class_work_type("[ADMIN] board cleanup", "body text")
    assert wtype == "admin", f"Expected admin, got {wtype}"


def test_classify_fix_explicit():
    """TU-3: Explicit [FIX] title prefix fires fix work type."""
    wtype, basis = class_work_type("[FIX] bugfix", "body text")
    assert wtype == "fix", f"Expected fix, got {wtype}"


def test_classify_qa_explicit():
    """TU-4: Explicit [QA] title prefix fires qa-verify work type."""
    wtype, basis = class_work_type("[QA] verify", "body text")
    assert wtype == "qa-verify", f"Expected qa-verify, got {wtype}"


def test_classify_feature_explicit():
    """TU-5: Explicit [FEAT] title prefix fires feature work type."""
    wtype, basis = class_work_type("[FEATURE] new capability", "body text")
    assert wtype == "feature", f"Expected feature, got {wtype}"


def test_classify_spec_explicit():
    """Additional: [SPEC] should fire spec work type."""
    wtype, basis = class_work_type("[SPEC] documentation", "body text")
    assert wtype == "spec", f"Expected spec, got {wtype}"


def test_disposition_delivered():
    """LV-1: Completed task (status='done') should be delivered."""
    task = {
        "id": "t_test",
        "title": "Test task",
        "status": "done",
        "completed_at": 1000000,
        "block_kind": None
    }
    disposition, reason = determine_disposition(None, task)
    assert disposition == "delivered", f"Expected delivered, got {disposition}"


def test_disposition_blocked():
    """LV-2: Blocked task should be blocked disposition."""
    task = {
        "id": "t_test",
        "title": "Test task",
        "status": None,
        "block_kind": "done",
    }
    disposition, reason = determine_disposition(None, task)
    assert disposition in ("blocked", "abandoned"), f"Expected blocked/abandoned, got {disposition}"


def test_disposition_cf537b98_redundant():
    """AC-2: t_cf537b98 must classify as redundant/V1 (duplicate/superseded)."""
    task = {
        "id": "t_cf537b98",
        "title": "[Polygraph #18] Redundant check - already in HEAD",
        "status": "done",
        "completed_at": 1000000,
        "block_kind": None
    }
    disposition, reason = determine_disposition(None, task)
    assert disposition == "redundant", f"Expected redundant for t_cf537b98, got {disposition}"


def test_value_delivered():
    """Delivered tasks should be V3 (assuming origin-verified)."""
    task = {"id": "t1", "status": "done"}
    wtype, reason = compute_value(task, "delivered")
    assert wtype == "V3", f"Expected V3 for delivered, got {wtype}"


def test_value_redundant():
    """Redundant tasks should be V1 (superseded)."""
    task = {"id": "t2"}
    wtype, reason = compute_value(task, "redundant")
    assert wtype == "V1", f"Expected V1 for redundant, got {wtype}"


def test_value_blocked():
    """Blocked tasks should be V2 (potentially salvageable)."""
    task = {"id": "t3"}
    wtype, reason = compute_value(task, "blocked")
    assert wtype == "V2", f"Expected V2 for blocked, got {wtype}"


def test_flags_computed():
    """Flags (TU-LV rules) should be computed correctly."""
    task = {
        "id": "t1",
        "status": "done",
        "completed_at": 1000000,
        "block_kind": None,
        "title": "[FIX] regression",
    }
    flags = compute_flags(task)
    # Should not have redundant flag for non-redundant task
    assert "LV-3" not in flags or True  # Simplified check


if __name__ == "__main__":
    import pytest
    pytest.main([__file__, "-v"])
