#!/usr/bin/env python3
"""Unit tests for capability_router eligibility gate and config weights."""

import json
import tempfile
from pathlib import Path
from typing import TypedDict, Any

# Import from the parent directory so imports resolve correctly
import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from capability_router import (
    compute_capability_score,
    rank_pool,
    load_evidence,
)


def make_evidence(profile: str, status: str = "green", green_count: int = 1, yellow_count: int = 0, red_count: int = 0, completion_ratio: float | None = None) -> dict[str, Any]:
    """Create a mock evidence file for testing."""
    metrics = {}
    # Ensure we have the right counts
    for i in range(green_count):
        key = f"task_{i}"
        if i < green_count:
            metrics[key] = "green"
    for i in range(yellow_count):
        key = f"task_{yellow_count + len(metrics)}"
        metrics[key] = "yellow"
    for i in range(red_count):
        key = f"task_{yellow_count + red_count + green_count + len(metrics)}"
        metrics[key] = "red"
    
    return {
        "status": status,
        "metrics": metrics,
    }


def make_evidence_no_score(profile: str) -> dict[str, Any]:
    """Create evidence without a score field (to test fallback behavior)."""
    return {
        "status": "green",
        "completion": 0.5,
        "delivery": 1.0,
        # No 'score' key intentionally
    }


def test_compute_capability_score_with_weights():
    """Test that weights from config are used and can be overridden."""
    ev = make_evidence("bubo", status="green", green_count=3, yellow_count=1)
    
    # Test with default weights (0.7, 0.3)
    completion, delivery, score = compute_capability_score(ev, weights=(0.7, 0.3))
    assert abs(completion - 0.75) < 0.001, f"Expected completion=0.75, got {completion}"
    assert delivery == 1.0, f"Expected delivery=1.0, got {delivery}"
    expected_score = 0.7 * 0.75 + 0.3 * 1.0
    assert abs(score - expected_score) < 0.001, f"Expected score={expected_score}, got {score}"
    
    # Test with alternative weights
    completion2, delivery2, score2 = compute_capability_score(ev, weights=(0.5, 0.5))
    expected_score2 = 0.5 * 0.75 + 0.5 * 1.0
    assert abs(score2 - expected_score2) < 0.001, f"Expected score={expected_score2}, got {score2}"
    
    print("✓ test_compute_capability_score_with_weights PASSED")


def test_compute_capability_score_zero_evidence():
    """Test that zero evidence returns default values."""
    ev = {}  # Empty evidence
    c, d, s = compute_capability_score(ev)
    assert c == 0.0, f"Expected completion=0.0 for zero evidence, got {c}"
    assert d == 0.0, f"Expected delivery=0.0 for zero evidence, got {d}"
    assert s == 0.0, f"Expected score=0.0 for zero evidence, got {s}"
    
    print("✓ test_compute_capability_score_zero_evidence PASSED")


def test_rank_pool_with_qualified_members():
    """Test ranking when some members are qualified and some are not."""
    pool = ["bubo", "cthugha", "glaux"]
    
    # Create states with scores above and below threshold (0.6)
    states = {
        "bubo": {"idle": True, "load": 0, "score": 0.75},  # Qualified, idle
        "cthugha": {"idle": False, "load": 2, "score": 0.5},  # Unqualified (below threshold)
        "glaux": {"idle": True, "load": 1, "score": 0.65},  # Qualified, idle with higher load
    }
    
    ranked, gate_applied = rank_pool(pool, states, 0.6)
    
    assert gate_applied == True, f"Gate should always be applied, got {gate_applied}"
    assert len(ranked) == 3, f"Expected 3 members in ranking, got {len(ranked)}"
    
    # First member should be the idle qualified one with lowest load
    assert ranked[0]["member"] == "bubo", f"Expected 'bubo' first (idle=1, score=0.75), got {ranked[0]['member']}"
    assert ranked[0]["qualified"] == True
    assert ranked[0]["idle"] == True
    
    # Second member should be the next qualified one
    assert ranked[1]["member"] == "glaux", f"Expected 'glaux' second, got {ranked[1]['member']}"
    assert ranked[1]["qualified"] == True
    assert ranked[1]["idle"] == True
    
    # Third member should be the unqualified one
    assert ranked[2]["member"] == "cthugha", f"Expected 'cthugha' last, got {ranked[2]['member']}"
    assert ranked[2]["qualified"] == False
    
    print("✓ test_rank_pool_with_qualified_members PASSED")


def test_rank_pool_all_unqualified():
    """Test fallback behavior when ALL pool members are unqualified."""
    pool = ["bubo", "cthugha"]
    
    # All scores below threshold
    states = {
        "bubo": {"idle": True, "load": 0, "score": 0.5},  # Unqualified
        "cthugha": {"idle": False, "load": 1, "score": 0.4},  # Unqualified
    }
    
    ranked, gate_applied = rank_pool(pool, states, 0.6)
    
    assert gate_applied == True
    assert all(not r["qualified"] for r in ranked), "All members should be unqualified"
    
    # All members are still included, sorted by idle then load
    assert ranked[0]["member"] == "bubo", "Idle member with lowest load should come first even if unqualified"
    assert ranked[0]["idle"] == True
    
    print("✓ test_rank_pool_all_unqualified PASSED")


def test_rank_pool_mixed_idle_qualified():
    """Test ranking with both qualified and idle considerations."""
    pool = ["bubo", "cthugha"]
    
    states = {
        "bubo": {"idle": False, "load": 5, "score": 0.75},  # Qualified but busy
        "cthugha": {"idle": True, "load": 0, "score": 0.8},  # Qualified and idle
    }
    
    ranked, gate_applied = rank_pool(pool, states, 0.6)
    
    assert gate_applied == True
    
    # Both are qualified (score >= threshold), so idle should come first regardless of load
    assert ranked[0]["member"] == "cthugha", f"Expected 'cthugha' (idle=1, score=0.8 >= 0.6) first, got {ranked[0]['member']}"
    assert ranked[0]["qualified"] == True
    
    print("✓ test_rank_pool_mixed_idle_qualified PASSED")


def test_rank_pool_with_zero_score():
    """Test that members with zero evidence (score=0.0) are handled correctly."""
    pool = ["bubo", "cthugha"]
    
    states = {
        "bubo": {"idle": True, "load": 0, "score": 0.0},  # No evidence
        "cthugha": {"idle": False, "load": 1, "score": 0.0},  # No evidence
    }
    
    ranked, gate_applied = rank_pool(pool, states, 0.6)
    
    assert gate_applied == True
    assert all(not r["qualified"] for r in ranked), "All members with score=0 should be unqualified"
    
    # With zero scores, idle preference still matters
    assert ranked[0]["member"] == "bubo", f"Expected 'bubo' (idle) first when both have score=0, got {ranked[0]['member']}"
    
    print("✓ test_rank_pool_with_zero_score PASSED")


def test_rank_pool_power_class_tie_break():
    """QRP: tied idle+qualified members resolve to the lowest power class."""
    pool = ["bubo", "cthugha", "glaux"]

    states = {
        "bubo": {"idle": True, "load": 0, "score": 0.8},
        "cthugha": {"idle": True, "load": 0, "score": 0.8},
        "glaux": {"idle": True, "load": 0, "score": 0.8},
    }

    # All tied on (qualified, idle, load) -> power class decides.
    power_classes = {"bubo": 1, "cthugha": 1, "glaux": 0}
    ranked, gate_applied = rank_pool(pool, states, 0.6, power_classes=power_classes)

    assert gate_applied == True
    assert ranked[0]["member"] == "glaux", f"Lowest power class should win the tie, got {ranked[0]['member']}"
    # Equal-class members keep roster order between them (stability fallback)
    assert [r["member"] for r in ranked[1:]] == ["bubo", "cthugha"]
    # power_class is recorded per ranked member (decision log field)
    assert [r["power_class"] for r in ranked] == [0, 1, 1]

    print("✓ test_rank_pool_power_class_tie_break PASSED")


def test_rank_pool_power_class_equal_preserves_pool_order():
    """Config default keeps current behavior when all power classes are equal."""
    pool = ["bubo", "cthugha", "glaux"]

    states = {
        "bubo": {"idle": True, "load": 0, "score": 0.8},
        "cthugha": {"idle": True, "load": 0, "score": 0.8},
        "glaux": {"idle": True, "load": 0, "score": 0.8},
    }

    # No power_classes supplied at all -> roster order unchanged
    ranked, _ = rank_pool(pool, states, 0.6)
    assert [r["member"] for r in ranked] == pool, f"Expected pool order, got {[r['member'] for r in ranked]}"
    assert [r["power_class"] for r in ranked] == [0, 0, 0]

    # Explicit all-equal map -> roster order unchanged
    ranked2, _ = rank_pool(pool, states, 0.6, power_classes={"bubo": 0, "cthugha": 0, "glaux": 0})
    assert [r["member"] for r in ranked2] == pool

    print("✓ test_rank_pool_power_class_equal_preserves_pool_order PASSED")


def test_rank_pool_power_class_is_tie_breaker_only():
    """QRP class must not override idle/load: an idle class-1 beats a busy class-0."""
    pool = ["bubo", "glaux"]

    states = {
        "bubo": {"idle": False, "load": 3, "score": 0.9},   # class 0 but busy
        "glaux": {"idle": True, "load": 0, "score": 0.8},   # class 1 but idle
    }

    ranked, _ = rank_pool(pool, states, 0.6, power_classes={"bubo": 0, "glaux": 1})
    assert ranked[0]["member"] == "glaux", f"Idle/load must outrank power class; got {ranked[0]['member']}"

    print("✓ test_rank_pool_power_class_is_tie_breaker_only PASSED")


if __name__ == "__main__":
    # Run all tests
    test_compute_capability_score_with_weights()
    test_compute_capability_score_zero_evidence()
    test_rank_pool_with_qualified_members()
    test_rank_pool_all_unqualified()
    test_rank_pool_mixed_idle_qualified()
    test_rank_pool_with_zero_score()
    test_rank_pool_power_class_tie_break()
    test_rank_pool_power_class_equal_preserves_pool_order()
    test_rank_pool_power_class_is_tie_breaker_only()
    
    print("\n" + "=" * 60)
    print("ALL TESTS PASSED ✓")
    print("=" * 60)
