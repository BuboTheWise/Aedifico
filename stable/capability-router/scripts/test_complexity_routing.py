#!/usr/bin/env python3
"""Tests for complexity class routing in capability_router.py."""

import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from capability_router import (
    classify_task_complexity,
    parse_complexity_class,
    select_model_for_complexity_class,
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


def test_select_model_for_complexity_class():
    """Test model/provider selection based on complexity class."""
    config = {"default_model": "qwen:14b", "default_provider": "ollama"}
    
    result = select_model_for_complexity_class("small", config)
    assert result[0] == "bc-250-class", f"Expected bc-250-class, got {result[0]}"
    assert result[1] == "ollama"
    
    result = select_model_for_complexity_class("medium", config)
    assert result[0] == "qwen:14b"
    
    result = select_model_for_complexity_class("heavy", config)
    assert result[1] == "glaux"
    print("✓ test_select_model_for_complexity_class passed")


def test_complexity_class_integration():
    """Integration test: parse -> classify -> select model."""
    config = {"default_model": "qwen:14b", "default_provider": "ollama"}
    
    # Test heavy routing
    class_name = classify_task_complexity("complexity: heavy", default="medium")
    model, provider = select_model_for_complexity_class(class_name, config)
    assert class_name == "heavy"
    assert provider == "glaux"
    
    # Test small routing  
    class_name = classify_task_complexity("complexity: small", default="medium")
    model, provider = select_model_for_complexity_class(class_name, config)
    assert class_name == "small"
    assert model == "bc-250-class"
    
    print("✓ test_complexity_class_integration passed")


def main():
    """Run all tests."""
    test_parse_complexity_class()
    test_classify_task_complexity()
    test_select_model_for_complexity_class()
    test_complexity_class_integration()
    
    print("\n✅ All complexity class routing tests passed!")


if __name__ == "__main__":
    main()
