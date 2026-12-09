#!/usr/bin/env python3
"""Test for rework-split metrics in check_completion.py."""

import sys
sys.path.insert(0, '/home/stefan/Projects/Aedifico/team-health/scripts')

from pathlib import Path

from check_completion import (
    INFRA_FLAKY_OUTCOMES, CONTENT_ISSUE_OUTCOMES, SUCCESS_OUTCOMES, REWORK_OUTCOMES,
    classify_rate
)

def test_outcome_sets():
    """Test that outcome sets are properly defined."""
    assert "completed" not in INFRA_FLAKY_OUTCOMES
    assert "completed" not in CONTENT_ISSUE_OUTCOMES
    assert "crashed" in INFRA_FLAKY_OUTCOMES
    assert "reclaimed" in INFRA_FLAKY_OUTCOMES
    assert "timed_out" in INFRA_FLAKY_OUTCOMES
    assert "blocked" in CONTENT_ISSUE_OUTCOMES
    assert "changes_requested" in CONTENT_ISSUE_OUTCOMES
    
    # Verify they're disjoint (no overlap)
    assert not (INFRA_FLAKY_OUTCOMES & CONTENT_ISSUE_OUTCOMES)
    
    # Verify REWORK_OUTCOMES contains both sets plus extras
    assert INFRA_FLAKY_OUTCOMES.issubset(REWORK_OUTCOMES)
    assert CONTENT_ISSUE_OUTCOMES.issubset(REWORK_OUTCOMES)
    
    print("✓ test_outcome_sets passed")

def test_classify_rate():
    """Test the classification rate function."""
    status, reason = classify_rate(90.0, 10, 5)
    assert status == "green"
    
    status, reason = classify_rate(70.0, 10, 5)
    assert status == "yellow"
    
    status, reason = classify_rate(40.0, 10, 5)
    assert status == "red"
    
    print("✓ test_classify_rate passed")

if __name__ == "__main__":
    test_outcome_sets()
    test_classify_rate()
    print("\n✅ All tests passed!")
