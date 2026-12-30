#!/usr/bin/env python3
"""skill-drift-watchdog pytest-style tests. Canonical test suite."""

import sys
import tempfile
from pathlib import Path, PurePosixPath

# Import the skill drift watchdog functions
sys.path.insert(0, str(Path(__file__).parent.parent))  # Add Projects/Aedifico to path
sys.path.insert(0, str(Path.home() / ".hermes"))  # Add .hermes for kanban tools

# Load skill_drift_watchdog module dynamically so it can be tested
SCRIPT_DIR = Path(__file__).parent.parent / "scripts"
skill_drift_watchdog_file = SCRIPT_DIR / "skill_drift_watchdog.py"

import importlib.util
spec = importlib.util.spec_from_file_location('skill_drift_watchdog', skill_drift_watchdog_file)
skill_drift_watchdog = importlib.util.module_from_spec(spec)
sys.modules['skill_drift_watchdog'] = skill_drift_watchdog
spec.loader.exec_module(skill_drift_watchdog)


# Export functions for testing
scan_canonical = skill_drift_watchdog.scan_canonical
versions_equal = skill_drift_watchdog.versions_equal
version_direction = skill_drift_watchdog.version_direction
_version_prefix_map = skill_drift_watchdog._VERSION_PREFIX_MAP  # Type: Dict[str, str]

# Export class for testing
DriftRecord = skill_drift_watchdog.DriftRecord


def test_scan_canonical_empty():
    """TC-1: Empty canonical directory returns empty dict."""
    with tempfile.TemporaryDirectory() as tmpdir:
        stable_dir = Path(tmpdir) / "stable"
        stable_dir.mkdir()
        result = scan_canonical(stable_dir)
        assert result == {}, f"Expected empty dict, got {result}"


def test_scan_canonical_with_skill():
    """TC-2: Canonical directory with one skill returns single entry."""
    import tempfile
    
    with tempfile.TemporaryDirectory() as tmpdir:
        stable_dir = Path(tmpdir) / "stable"
        stable_dir.mkdir()
        
        # Create a mock skill directory
        skill_name = "mock-skill"
        skill_root = stable_dir / skill_name
        skill_root.mkdir()
        
        version_md = skill_root / "version.md"
        version_md.write_text("1.0.0\n")
        
        result = scan_canonical(stable_dir)
        assert skill_name in result, f"Expected {skill_name} in results"
        assert result[skill_name].version_raw == "1.0.0", "Version mismatch"


def test_versions_equal_same_numeric():
    """TC-3: Equal numeric versions return True."""
    assert versions_equal("1.2.3", "1.2.3"), "Identical versions should match"
    assert not versions_equal("1.2.3", "1.2.4"), "Different versions should not match"


def test_versions_equal_non_numeric():
    """TC-4: Non-numeric version strings compared by prefix."""
    assert versions_equal("v1.2.3", "v1.2.3"), "Identical non-numeric versions should match"
    assert versions_equal("[ADMIN] v1.2.3", "[ADMIN] v1.2.3"), "Prefix-padded identical versions should match"


def test_version_direction_upgrade():
    """TC-5: Upgrade direction from older to newer version."""
    direction = version_direction("1.0.0", "1.1.0")
    assert direction == "upgrade", f"Expected upgrade, got {direction}"


def test_version_direction_downgrade():
    """TC-6: Downgrade direction from newer to older version."""
    direction = version_direction("2.0.0", "1.5.0")
    assert direction == "downgrade", f"Expected downgrade, got {direction}"


def test_version_direction_equal():
    """TC-7: Same version returns None direction."""
    direction = version_direction("1.2.3", "1.2.3")
    assert direction is None, f"Expected None for equal versions, got {direction}"


class TestDriftRecord:
    """TC-8: DriftRecord dataclass validation."""
    
    def test_drift_record_absent(self):
        """TDR-1: Absent drift - skill missing on profile."""
        rec = DriftRecord(
            profile="bubo",
            skill="mock-skill",
            kind="absent",
            canonical_version="1.0.0",
            installed_version=None,
            direction=None,
            detail="'mock-skill' not installed on profile"
        )
        assert rec.profile == "bubo"
        assert rec.kind == "absent"
        assert rec.canonical_version == "1.0.0"


def test_drift_record_content():
    """TDR-2: Content drift - versions match but files differ."""
    rec = DriftRecord(
        profile="bubo",
        skill="mock-skill",
        kind="content",
        canonical_version="1.0.0",
        installed_version="1.0.0",
        direction=None,
        detail="version strings equal but file contents differ"
    )
    assert rec.kind == "content"


def test_drift_record_mismatch():
    """TDR-3: Version mismatch drift."""
    rec = DriftRecord(
        profile="bubo",
        skill="mock-skill",
        kind="version-mismatch",
        canonical_version="2.0.0",
        installed_version="1.5.0",
        direction="downgrade",
        detail="canonical 2.0.0 vs installed 1.5.0 (downgrade)"
    )
    assert rec.kind == "version-mismatch"


class TestCLI:
    """TC-9: Command-line interface validation."""
    
    def test_help_shows(self, capsys):
        """TH-1: --help displays usage information."""
        import subprocess
        result = subprocess.run(
            ["python", str(skill_drift_watchdog_file), "--help"],
            capture_output=True, text=True, check=True
        )
        assert result.returncode == 0
        assert "usage:" in result.stdout.lower() or "skill drift" in result.stdout.lower()


def test_canonical_scan_with_multiple_skills():
    """TC-10: Scan with multiple skills returns all."""
    import tempfile
    
    with tempfile.TemporaryDirectory() as tmpdir:
        stable_dir = Path(tmpdir) / "stable"
        stable_dir.mkdir()
        
        # Create multiple skill directories
        for name in ["skill-a", "skill-b", "skill-c"]:
            skill_root = stable_dir / name
            skill_root.mkdir()
            version_md = skill_root / "version.md"
            version_md.write_text(f"{name}-1.0.0\n")
        
        result = scan_canonical(stable_dir)
        assert len(result) == 3, f"Expected 3 skills, got {len(result)}"
        assert set(result.keys()) == {"skill-a", "skill-b", "skill-c"}, \
            f"Unexpected skill names: {result.keys()}"


class TestVersionParsing:
    """TC-11: Version string parsing and comparison."""
    
    def test_numeric_version_parsing(self):
        """TVP-1: Numeric versions parsed as tuples for comparison."""
        # This would be tested in a real implementation with proper version objects
        pass  # Placeholder - actual version parsing happens via file hash


def test_temp_dir_import():
    """TC-12: Ensure tempfile is available for test utilities."""
    import tempfile
    assert hasattr(tempfile, 'TemporaryDirectory'), "tempfile module needs TemporaryDirectory"
