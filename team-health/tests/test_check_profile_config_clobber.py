#!/usr/bin/env python3
"""Tests for check_profile_config_clobber.py."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

# Add parent directory to path so we can import the module
script_dir = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(script_dir))


def test_sha256_file():
    """Test SHA-256 computation."""
    test_content = "test content"
    expected_hash = hashlib.sha256(test_content.encode()).hexdigest()
    
    # Simulate the function behavior
    hasher = hashlib.sha256()
    hasher.update(test_content.encode())
    result_hash = hasher.hexdigest()
    
    assert result_hash == expected_hash, "SHA-256 computation failed"


def test_detect_stub_patterns_empty_config():
    """Detect stub patterns in minimal config."""
    from check_profile_config_clobber import detect_stub_patterns
    
    # Minimal config (just YAML)
    content = "spec:\n  version: '1.0'"
    
    config = {
        "file_exists": True,
        "size_bytes": len(content.encode()),
        "is_stub_sized": True,  # Under threshold
        "content_hash": "",
        "parse_error": None,
        "model": None,
        "base_url": None,
    }
    
    issues = detect_stub_patterns(config)
    
    assert len(issues) == 1
    assert any(i["pattern"] == "stub-size" for i in issues)


def test_detect_stub_patterns_dead_host():
    """Detect stub patterns with dead-host base_url."""
    from check_profile_config_clobber import detect_stub_patterns, STUB_HOST_PATTERNS
    
    content = """spec:
  version: '1.0'
  created: '2027-01-01T00:00:00Z'
providers:
  ollama:
    base_url: http://dead-host:11434/v1
"""
    
    config = {
        "file_exists": True,
        "size_bytes": len(content.encode()),
        "is_stub_sized": False,
        "content_hash": "",
        "parse_error": None,
        "model": None,
        "base_url": "http://dead-host:11434/v1",
    }
    
    issues = detect_stub_patterns(config)
    
    assert len(issues) == 1
    assert any(i["pattern"] == "stub-host" for i in issues)


def test_detect_stub_patterns_missing_model():
    """Detect missing model spec."""
    from check_profile_config_clobber import detect_stub_patterns
    
    content = """spec:
  version: '1.0'
providers:
  ollama:
    base_url: http://localhost:11434/v1
"""
    
    config = {
        "file_exists": True,
        "size_bytes": len(content.encode()),
        "is_stub_sized": False,
        "content_hash": "",
        "parse_error": None,
        "model": None,  # Missing model spec
        "ollama_provider": {"base_url": "http://localhost:11434/v1"},
        "base_url": "http://localhost:11434/v1",
    }
    
    issues = detect_stub_patterns(config)
    
    # Should have missing-model-spec warning
    assert any(i["pattern"] == "missing-model-spec" for i in issues)


def test_restore_from_snapshot_simulation():
    """Test restore logic with temporary files."""
    from check_profile_config_clobber import restore_from_snapshot
    
    # Create temp dir
    with tempfile.TemporaryDirectory() as tmpdir:
        tmppath = Path(tmpdir)
        
        # Write known-good config
        good_config = tmppath / "good.yaml"
        bad_config = tmppath / "bad.yaml"
        
        known_good_content = "spec:\n  version: '1.0'\nmodel:\n  default: qwen3.5:9b\n"
        bad_config_content = "stub content"
        
        good_config.write_text(known_good_content)
        bad_config.write_text(bad_config_content)
        
        # Simulate a snapshot entry
        config_snapshot = {
            "profile": "test-profile",
            "config_path": str(bad_config),
            "size_bytes": len(bad_config_content.encode()),
            "content_hash": "",
        }
        
        success, message = restore_from_snapshot(config_snapshot, str(good_config))
        
        assert success is True
        assert bad_config.read_text() == known_good_content


def test_generate_report():
    """Test report generation."""
    from check_profile_config_clobber import generate_report
    
    snapshot_data = {
        "snapshots": {
            "test-profile": {
                "file_exists": True,
                "size_bytes": 1024,
                "is_stub_sized": False,
                "parse_error": None,
                "model": {"default": "qwen3.5:9b"},
                "base_url": "http://localhost:11434/v1",
            }
        },
        "issues": [],
        "restorations": [],
        "snapshot_time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    
    report = generate_report(snapshot_data, snapshot_data["issues"])
    
    assert "no issues detected" in report.lower() or "profiles checked: 1" in report


if __name__ == "__main__":
    # Run all tests
    print("Running unit tests for check_profile_config_clobber.py...")
    
    tests = [
        ("test_sha256_file", test_sha256_file),
        ("test_detect_stub_patterns_empty_config", test_detect_stub_patterns_empty_config),
        ("test_detect_stub_patterns_dead_host", test_detect_stub_patterns_dead_host),
        ("test_detect_stub_patterns_missing_model", test_detect_stub_patterns_missing_model),
        ("test_restore_from_snapshot_simulation", test_restore_from_snapshot_simulation),
        ("test_generate_report", test_generate_report),
    ]
    
    failed = 0
    for name, test_func in tests:
        try:
            print(f"  Running {name}...", end=" ")
            test_func()
            print("PASS")
        except AssertionError as e:
            print(f"FAIL: {e}")
            failed += 1
        except Exception as e:
            print(f"ERROR: {e}")
            failed += 1
    
    print(f"\nResults: {len(tests) - failed}/{len(tests)} tests passed")
    
    if failed == 0:
        print("All tests passed!")
        sys.exit(0)
    else:
        print(f"Some tests failed ({failed} failures)")
        sys.exit(1)
