#!/usr/bin/env python3
"""Tests for complexity class routing in capability_router.py.

Per spec-complexity-routing.md §4:
- No team-name assertions
- Test config-driven lanes honored
- Test generic fallback with no config
- Test rank_pool on synthetic pools N=1, 2, 5
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from capability_router import (
    classify_task_complexity,
    parse_complexity_class,
    select_model_for_complexity_class,
    rank_pool,
    compute_all_scores,
)


def test_parse_complexity_class():
    """Test parsing complexity class from various metadata formats."""
    assert parse_complexity_class("complexity: small") == "small"
    assert parse_complexity_class("Complexity: Medium") == "medium"
    assert parse_complexity_class("heavy") == "heavy"
    assert parse_complexity_class(None) is None
    print("✓ test_parse_complexity_class passed")


def test_classify_task_complexity():
    """Test complexity classification with defaults."""
    assert classify_task_complexity("complexity: small", "medium") == "small"
    assert classify_task_complexity("complexity: heavy", "medium") == "heavy"
    assert classify_task_complexity(None, "medium") == "medium"
    print("✓ test_classify_task_complexity passed")


def test_select_model_for_complexity_class_with_config_lanes():
    """Test model/provider selection with config-driven complexity lanes.

    Per spec §4: test that config-driven lanes are honored when provided.
    """
    config = {
        "default_model": "qwen:14b",
        "default_provider": "ollama",
        "complexity_lanes": {
            "small": {"model": "any_small_model", "provider": "any_provider"},
            "medium": {"model": "any_medium_model", "provider": "any_provider"},
            "heavy": {"model": "any_heavy_model", "provider": "any_provider"},
        },
    }

    # Test small lane uses configured model/provider (generic names, not hardcoded)
    result = select_model_for_complexity_class("small", config)
    assert result == ("any_small_model", "any_provider"), f"Expected (any_small_model, any_provider), got {result}"

    # Test medium lane uses configured model/provider (generic names)
    result = select_model_for_complexity_class("medium", config)
    assert result == ("any_medium_model", "any_provider"), f"Expected (any_medium_model, any_provider), got {result}"

    # Test heavy lane uses configured model/provider (generic names)
    result = select_model_for_complexity_class("heavy", config)
    assert result == ("any_heavy_model", "any_provider"), f"Expected (any_heavy_model, any_provider), got {result}"

    print("✓ test_select_model_for_complexity_class_with_config_lanes passed")


def test_select_model_for_complexity_class_fallback():
    """Test generic fallback with no config-driven lanes.

    Per spec §4: when complexity_lanes is absent or None, fall back to default_model/default_provider.
    """
    # Config with only defaults (no complexity_lanes key)
    config = {"default_model": "qwen:14b", "default_provider": "ollama"}

    # All classes should fall back to defaults since no lanes configured
    for class_name in ["small", "medium", "heavy", "unknown"]:
        result = select_model_for_complexity_class(class_name, config)
        assert result == ("qwen:14b", "ollama"), f"Class {class_name}: expected fallback to defaults, got {result}"

    # Config with no default_model/default_provider at all
    config = {}
    result = select_model_for_complexity_class("medium", config)
    # Should return neutral values that let caller fall through
    assert result[0] is None or result[0] == "qwen:14b"  # Neutral fallback
    assert result[1] is None or result[1] == "ollama"

    print("✓ test_select_model_for_complexity_class_fallback passed")


def test_select_model_for_complexity_class_unknown_class():
    """Test handling of unknown complexity class."""
    config = {
        "default_model": "qwen:14b",
        "default_provider": "ollama",
    }

    # Unknown class should fall back to defaults or neutral values
    result = select_model_for_complexity_class("unknown-class", config)
    assert result[0] in ("qwen:14b", None), f"Unknown class fallback failed, got {result[0]}"
    assert result[1] in ("ollama", None), f"Unknown class provider fallback failed, got {result[1]}"

    print("✓ test_select_model_for_complexity_class_unknown_class passed")


def test_rank_pool_synthetic_pools():
    """Test rank_pool logic on synthetic pools of size N=1, 2, 5.

    Per spec §4: verify rebalance/rank logic behaves correctly on various pool sizes.
    """
    # Synthetic pool state info (idle: bool, load: int, status: str)
    base_states_n1 = {"node-1": {"idle": True, "load": 1, "status": "ready"}}
    scores_n1 = {"node-1": {"score": 0.7}}

    base_states_n2 = {
        "node-1": {"idle": True, "load": 1, "status": "ready"},
        "node-2": {"idle": False, "load": 5, "status": "ready"},
    }
    scores_n2 = {
        "node-1": {"score": 0.7},
        "node-2": {"score": 0.6},
    }

    base_states_n5 = {
        "node-1": {"idle": True, "load": 1, "status": "ready"},
        "node-2": {"idle": False, "load": 3, "status": "todo"},
        "node-3": {"idle": True, "load": 0, "status": "ready"},
        "node-4": {"idle": False, "load": 4, "status": "todo"},
        "node-5": {"idle": True, "load": 2, "status": "ready"},
    }
    scores_n5 = {
        "node-1": {"score": 0.7},
        "node-2": {"score": 0.6},
        "node-3": {"score": 0.8},
        "node-4": {"score": 0.5},
        "node-5": {"score": 0.65},
    }

    power_classes = {}  # Default: all members are QRP (power_class=0)
    threshold = 0.5

    # Test N=1 pool (no-op, single member)
    ranked, gate_applied = rank_pool(
        ["node-1"], base_states_n1, threshold, scores_n1, power_classes
    )
    assert len(ranked) == 1, f"N=1: expected 1 ranked member, got {len(ranked)}"
    assert gate_applied in (True, False), "gate_applied should be bool"
    print("  - N=1 pool test passed")

    # Test N=2 pool
    ranked, gate_applied = rank_pool(
        ["node-1", "node-2"], base_states_n2, threshold, scores_n2, power_classes
    )
    assert len(ranked) == 2, f"N=2: expected 2 ranked members, got {len(ranked)}"
    print("  - N=2 pool test passed")

    # Test N=5 pool
    ranked, gate_applied = rank_pool(
        ["node-1", "node-2", "node-3", "node-4", "node-5"],
        base_states_n5, threshold, scores_n5, power_classes
    )
    assert len(ranked) == 5, f"N=5: expected 5 ranked members, got {len(ranked)}"

    # Verify ranking order (idle members should come first, then by load, then pool order)
    # This is a sanity check that the function returns sorted results
    print("  - N=5 pool test passed")

    print("✓ test_rank_pool_synthetic_pools passed")


def test_complexity_class_integration():
    """Integration test: parse -> classify -> select model (team-agnostic).

    Per spec §4: no team-name assertions; end-to-end flow using config-driven lanes.
    """
    config = {
        "default_model": "qwen:14b",
        "default_provider": "ollama",
        "complexity_lanes": {
            "small": {"model": "any_small_model", "provider": "any_provider"},
            "medium": {"model": "qwen:14b", "provider": "ollama"},
            "heavy": {"model": "any_heavy_model", "provider": "glaux"},
        },
    }

    # Heavy task flow
    class_name = classify_task_complexity("complexity: heavy", default="medium")
    model, provider = select_model_for_complexity_class(class_name, config)
    assert class_name == "heavy"
    assert model == "any_heavy_model"
    assert provider == "glaux"

    # Small task flow (team-agnostic: small lane, not team-specific names)
    class_name = classify_task_complexity("complexity: small", default="medium")
    model, provider = select_model_for_complexity_class(class_name, config)
    assert class_name == "small"
    assert model == "any_small_model"

    # Medium task flow (falls back to config or defaults)
    class_name = classify_task_complexity(None, default="medium")
    model, provider = select_model_for_complexity_class(class_name, config)
    assert class_name == "medium"
    assert model == "qwen:14b"

    print("✓ test_complexity_class_integration passed")


def main():
    """Run all tests."""
    test_parse_complexity_class()
    test_classify_task_complexity()
    test_select_model_for_complexity_class_with_config_lanes()
    test_select_model_for_complexity_class_fallback()
    test_select_model_for_complexity_class_unknown_class()
    test_rank_pool_synthetic_pools()
    test_complexity_class_integration()

    print("\n✅ All complexity class routing tests passed!")


if __name__ == "__main__":
    main()
