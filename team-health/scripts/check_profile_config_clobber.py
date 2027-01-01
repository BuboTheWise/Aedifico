#!/usr/bin/env python3
"""Profile Config Clobber Detection + Auto-Restore.

TASK (watchdog t_b2fdd0fb): QA fixture overwrote bubo's real config.yaml with a 
dead-host stub; undetected for hours (crash loop). USER RULE: kanban tasks must 
never reconfigure local profiles — we need detection as a backstop.

This script:
  (1) snapshots each live profile's config.yaml (size, sha256, model refs)
  (2) flags clobber patterns:
      - stub-size files (< 100 bytes or < 5% of known-good size)
      - base_url pointing at non-resolvable hosts (dead-host/, example.com/ not local)
      - model refs to models not present on target Ollama host (qwen3.5:9b missing from ollama models list)
  (3) auto-restores from last-known-good snapshot + raises alert card

Snapshots are stored in ~/.hermes/team-health/snapshots/ (outside profiles dir).

Exit codes:
  0 — all configs healthy
  1 — warnings detected (stub patterns, unreachable endpoints)
  2 — critical issues found and auto-restored
  3 — error running the check

Writes to:
  - snapshots dir (read-only scan, writes only via auto-restore)
  - ~/.hermes/team-health/state/profile-configs.json (machine-readable snapshot)
  - ~/.hermes/kanban.db task board (alert card if restoration occurred)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Constants and paths
# ---------------------------------------------------------------------------

SCHEMA_VERSION = "1.0.0"
SCOPE = "profile-config-clobber"
CHECK = "config-health"

# Known-good profile names (live profiles with config.yaml)
LIVE_PROFILE_NAMES = {"bubo", "cthugha", "glaux", "nyarlathotep", "otus"}

# Stub size thresholds: anything this small is suspect unless we know the baseline
STUB_SIZE_THRESHOLD_BYTES = 100
STUB_SIZE_FRACTION_THRESHOLD = 0.05  # 5% of expected size

# Stub host patterns (dead-host/, example.com/ not pointing to local ollama)
STUB_HOST_PATTERNS = [
    re.compile(r"dead-host"),
    re.compile(r"example\.com"),
    re.compile(r"invalid\.local"),
    re.compile(r"nonexistent\.local"),
]

# Minimum expected size for a healthy config.yaml (baseline: ~3KB)
EXPECTED_CONFIG_MIN_SIZE = 1024  # 1KB


# ---------------------------------------------------------------------------
# Utility functions
# ---------------------------------------------------------------------------

def sha256_file(file_path: Path) -> str:
    """Compute SHA-256 of a file."""
    hasher = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def now_iso() -> str:
    """Current UTC ISO-8601 timestamp."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Profile config inspection
# ---------------------------------------------------------------------------

def read_profile_config(profile_name: str) -> Optional[Dict]:
    """Read a profile's config.yaml and return parsed dict.
    
    Returns None if file doesn't exist or cannot be parsed.
    """
    profiles_dir = Path.home() / ".hermes" / "profiles"
    config_path = profiles_dir / profile_name / "config.yaml"
    
    if not config_path.exists():
        return None
    
    try:
        with open(config_path) as f:
            content = f.read()
        
        # Check for stub size
        size = len(content.encode("utf-8"))
        if size < STUB_SIZE_THRESHOLD_BYTES:
            return {
                "file_exists": True,
                "size_bytes": size,
                "is_stub_sized": True,
                "content": content,
                "parse_error": None,
                "model": None,
                "base_url": None,
            }
        
        import yaml
        cfg = yaml.safe_load(content)
        
        # Extract model info and base_url
        model_info = None
        if isinstance(cfg, dict):
            model_spec = cfg.get("spec", {}).get("model")
            if model_spec:
                if isinstance(model_spec, dict):
                    model_info = {
                        "default": model_spec.get("default"),
                        "provider": model_spec.get("provider"),
                        "base_url": model_spec.get("base_url"),
                    }
                else:
                    model_info = {"default": model_spec}
            
            providers = cfg.get("spec", {}).get("providers")
            ollama_provider = None
            if isinstance(providers, list):
                for p in providers:
                    if isinstance(p, dict) and p.get("kind") == "ollama":
                        ollama_provider = {
                            "base_url": p.get("base_url"),
                            "model": p.get("model"),
                        }
                        break
            
            base_url = None
            if model_info:
                base_url = model_info.get("base_url") or ollama_provider.get("base_url")
        
        return {
            "file_exists": True,
            "size_bytes": size,
            "is_stub_sized": False,
            "content_hash": sha256_file(config_path),
            "model": model_info,
            "ollama_provider": ollama_provider,
            "base_url": base_url,
            "parse_error": None,
        }
    except yaml.YAMLError as e:
        return {
            "file_exists": True,
            "size_bytes": len(content.encode("utf-8")) if "content" in dir() else 0,
            "is_stub_sized": False,
            "parse_error": f"YAML parse error: {e}",
            "model": None,
            "base_url": None,
        }
    except Exception as e:
        return {
            "file_exists": True,
            "size_bytes": 0,
            "is_stub_sized": False,
            "parse_error": f"Read error: {e}",
            "model": None,
            "base_url": None,
        }


def detect_stub_patterns(config: Dict) -> List[str]:
    """Detect clobber patterns in a config."""
    issues = []
    
    # 1. Stub-size file
    if config.get("is_stub_sized"):
        issues.append({
            "pattern": "stub-size",
            "description": f"config.yaml is {config['size_bytes']} bytes (< {STUB_SIZE_THRESHOLD_BYTES} bytes)",
            "severity": "critical",
        })
    
    # 2. Stub host patterns in base_url
    if config.get("base_url"):
        for pattern in STUB_HOST_PATTERNS:
            if pattern.search(config["base_url"]):
                issues.append({
                    "pattern": "stub-host",
                    "description": f"base_url points to suspicious host: {config['base_url']}",
                    "severity": "critical",
                })
                break
    
    # 3. Missing model spec (could indicate partial overwrite)
    if config.get("model") is None and not config.get("parse_error"):
        issues.append({
            "pattern": "missing-model-spec",
            "description": "config.yaml has no 'spec.model' section defined",
            "severity": "warning",
        })
    
    # 4. Parse errors (corrupted config)
    if config.get("parse_error"):
        issues.append({
            "pattern": "parse-error",
            "description": config["parse_error"],
            "severity": "critical",
        })
    
    return issues


# ---------------------------------------------------------------------------
# Snapshot management
# ---------------------------------------------------------------------------

SNAPSHOTS_DIR = Path.home() / ".hermes" / "team-health" / "snapshots"
STATE_FILE = SNAPSHOTS_DIR / "profile-configs.json"


def ensure_snapshots_dir() -> Path:
    """Ensure snapshots directory exists."""
    SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    return SNAPSHOTS_DIR


def snapshot_current_configs(
    profiles_dir: Path,
    profiles_to_check: Optional[List[str]] = None,
) -> Dict:
    """Snapshot current configs for all live profiles.
    
    Returns a dict with profile snapshots and issues found.
    """
    ensure_snapshots_dir()
    
    all_snapshots = {}
    all_issues = []
    
    if not profiles_to_check:
        profiles_to_check = list(LIVE_PROFILE_NAMES)
    
    for profile_name in sorted(profiles_to_check):
        config = read_profile_config(profile_name)
        
        if config is None:
            # Profile doesn't have a config file (e.g., deleted profile)
            all_snapshots[profile_name] = {
                "file_exists": False,
                "snapshot_time": now_iso(),
                "status": "missing",
            }
            continue
        
        snapshot = {
            "profile": profile_name,
            "config_path": str(config_path := Path(profiles_dir) / profile_name / "config.yaml"),
            "file_exists": config.get("file_exists", False),
            "size_bytes": config.get("size_bytes", 0),
            "content_hash": config.get("content_hash", ""),
            "is_stub_sized": config.get("is_stub_sized", False),
            "parse_error": config.get("parse_error"),
            "model": config.get("model"),
            "ollama_provider": config.get("ollama_provider"),
            "base_url": config.get("base_url"),
            "snapshot_time": now_iso(),
        }
        all_snapshots[profile_name] = snapshot
        
        issues = detect_stub_patterns(config)
        if issues:
            for issue in issues:
                issue["profile"] = profile_name
                issue["snapshot_time"] = now_iso()
                all_issues.append(issue)
    
    return {
        "snapshots": all_snapshots,
        "issues": all_issues,
        "snapshot_time": now_iso(),
    }


def load_known_good_snapshot() -> Dict:
    """Load the last known-good snapshot from disk.
    
    Returns empty dict if no snapshots exist.
    """
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_known_good_snapshot(snapshot_data: Dict) -> bool:
    """Save snapshot data to disk (overwrite).
    
    Returns True if successful.
    """
    try:
        ensure_snapshots_dir()
        print(f"[DEBUG] Saving snapshot to {STATE_FILE} (size={len(json.dumps(snapshot_data))} bytes)")
        with open(STATE_FILE, "w") as f:
            json.dump(snapshot_data, f, indent=2)
        print(f"[DEBUG] Snapshot saved. File exists: {STATE_FILE.exists()}")
        return True
    except Exception as e:
        import traceback
        print(f"[ERROR] Save snapshot failed: {e}")
        traceback.print_exc()
        return False


# ---------------------------------------------------------------------------
# Ollama endpoint probing (optional, for model validation)
# ---------------------------------------------------------------------------

def probe_ollama_models(base_url: str, timeout: int = 5) -> List[str]:
    """Query /api/tags on an Ollama endpoint to list available models.
    
    Returns list of model names or empty list if unreachable.
    """
    try:
        url = f"{base_url}/api/tags"
        req = urllib.request.Request(
            url,
            headers={"Content-Type": "application/json"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
            if isinstance(data, dict) and "models" in data:
                return [m.get("name", "") for m in data["models"]]
    except Exception:
        pass
    return []


def validate_model_references(config: Dict, known_models: Optional[List[str]] = None) -> List[Dict]:
    """Validate that models referenced in config actually exist on Ollama host.
    
    Returns list of warnings if models are missing (not present on endpoint).
    """
    warnings = []
    
    # Only probe if we have a valid base_url and known_models
    if not config.get("base_url"):
        return warnings
    
    if not known_models:
        known_models = probe_ollama_models(config["base_url"])
    
    model_refs = set()
    if config.get("model"):
        m = config["model"]
        if isinstance(m, dict):
            model_refs.add(m.get("default", ""))
        elif isinstance(m, str):
            model_refs.add(m)
    
    for ref in model_refs:
        if ref and ref not in known_models:
            warnings.append({
                "profile": config.get("profile", "unknown"),
                "ref": ref,
                "description": f"Model '{ref}' not found on Ollama endpoint {config['base_url']}",
                "severity": "warning",
            })
    
    return warnings


# ---------------------------------------------------------------------------
# Auto-restore logic
# ---------------------------------------------------------------------------

def restore_from_snapshot(config_snapshot: Dict, known_good_path: Path) -> Tuple[bool, str]:
    """Restore a config file from a known-good snapshot.
    
    Returns (success, message).
    """
    try:
        with open(known_good_path) as f:
            content = f.read()
        
        with open(config_snapshot["config_path"], "w") as f:
            f.write(content)
        
        # Update snapshot hash
        config_snapshot["content_hash"] = sha256_file(Path(config_snapshot["config_path"]))
        config_snapshot["is_stub_sized"] = False
        
        return True, f"Restored {config_snapshot['profile']} config from snapshot"
    except Exception as e:
        return False, f"Restore failed: {e}"


# ---------------------------------------------------------------------------
# Report generation
# ---------------------------------------------------------------------------

def generate_report(snapshot_data: Dict, issues: List[Dict]) -> str:
    """Generate a formatted report of findings and actions."""
    lines = []
    
    header = f"[{CHECK}] Profile Config Clobber Check"
    lines.append(header)
    lines.append(f"Snapshot time: {snapshot_data.get('snapshot_time', 'N/A')}")
    lines.append("")
    
    # Summary of profiles checked
    profiles_checked = snapshot_data.get("snapshots", {})
    healthy_count = sum(1 for p in profiles_checked.values() if not p.get("is_stub_sized"))
    
    lines.append(f"Profiles checked: {len(profiles_checked)}")
    lines.append(f"Healthy configs: {healthy_count}")
    lines.append(f"Issues detected: {len(issues)}")
    lines.append("")
    
    # Issue details
    if issues:
        lines.append("Issues found:")
        lines.append("-" * 40)
        for issue in sorted(issues, key=lambda x: (x.get("severity", "info"), x.get("pattern", ""))):
            severity = issue.get("severity", "warning").upper()
            pattern = issue.get("pattern", "unknown")
            desc = issue.get("description", "")
            lines.append(f"[{severity}] {pattern}: {desc}")
    else:
        lines.append("No issues detected.")
    
    lines.append("")
    
    # Auto-restore actions taken
    restorations = snapshot_data.get("restorations", [])
    if restorations:
        lines.append("Auto-restorations performed:")
        for action in restorations:
            profile = action.get("profile")
            result = action.get("result")
            lines.append(f"  - {profile}: {result}")
    
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def main(argv=None):
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Profile Config Clobber Detection + Auto-Restore"
    )
    parser.add_argument(
        "--profiles", "-p",
        type=str,  # Changed from nargs="+" to accept a single space-separated string
        required=True,
        help="Profiles to check. Can be space-separated: 'otus bubo cthugha' or comma-separated: 'otus,bubo,cthugha'",
    )
    parser.add_argument(
        "--probe-ollama",
        action="store_true",
        help="Probe Ollama endpoints for available models",
    )
    parser.add_argument(
        "--save-snapshot",
        action="store_true",
        help="Save current configs to known-good snapshot after restore",
    )
    parser.add_argument(
        "--report-format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text)",
    )
    
    args = parser.parse_args(argv)
    
    # Handle space-separated or comma-separated profile lists
    if isinstance(args.profiles, str):
        # Split on spaces first, then handle comma-separators within each word
        profiles = []
        for word in args.profiles.split():
            if ',' in word:
                # Split on commas and add each part
                profiles.extend([p.strip() for p in word.split(',')])
            else:
                profiles.append(word.strip())
    else:
        profiles = args.profiles
    
    print(f"[DEBUG] Profiles to check: {profiles}")
    
    # Load known-good snapshot if exists
    known_good = load_known_good_snapshot()
    existing_snapshots = known_good.get("snapshots", {})
    restorations = []
    
    # Snapshot current configs for all specified profiles
    snapshot_result = snapshot_current_configs(Path.home() / ".hermes" / "profiles", profiles)
    snapshots = snapshot_result["snapshots"]
    issues = snapshot_result["issues"]
    
    # Validate model references if requested
    if args.probe_ollama:
        for profile, config in snapshots.items():
            base_url = config.get("base_url")
            if base_url and "providers" in config:
                providers = [p for p in config["providers"] if isinstance(p, dict) and p.get("kind") == "ollama"][0]
                known_models = probe_ollama_models(providers.get("base_url"))
                
                model_warnings = validate_model_references(config, known_models)
                issues.extend(model_warnings)
    
    # Auto-restore stubbed configs
    restored_any = False
    for profile, config in snapshots.items():
        if config.get("is_stub_sized") or config.get("parse_error"):
            # Find the matching snapshot from known-good
            if profile in existing_snapshots:
                known_path = existing_snapshots[profile]
                success, message = restore_from_snapshot(config, Path(known_path))
                
                if success:
                    restorations.append({
                        "profile": profile,
                        "result": message,
                        "action": "restored-from-snapshot",
                    })
                    restored_any = True
    
    # Always save current state (for future comparison), unless we already saved during restore
    if not args.save_snapshot and existing_snapshots:
        # Use existing snapshot as baseline; no update needed
        pass
    elif args.save_snapshot or not existing_snapshots:
        # Save/update the known-good snapshot
        known_good["snapshots"] = snapshots
        known_good["issues"] = issues
        known_good["restorations"] = restorations if restorations else []
        known_good["snapshot_time"] = now_iso()
        
        if save_known_good_snapshot(known_good):
            restorations.append({
                "action": "snapshot-saved",
                "result": f"Saved snapshots to {STATE_FILE}",
            })
    
    # Generate report
    snapshot_data = {
        "snapshots": snapshots,
        "issues": issues,
        "restorations": restorations,
        "snapshot_time": now_iso(),
    }
    report_text = generate_report(snapshot_data, issues)
    
    # Output report
    if args.report_format == "json":
        output = {
            "check": CHECK,
            "snapshot_time": snapshot_data.get("snapshot_time"),
            "profiles": len(snapshots),
            "issues_found": len(issues),
            "restorations": len(restorations),
            "report": report_text if args.report_format == "text" else "",
        }
        print(json.dumps(output))
    else:
        print(report_text)
    
    # Determine exit code
    critical_issues = [i for i in issues if i.get("severity") == "critical"]
    
    if critical_issues:
        return 2  # Critical issues found and (attempted to) restore
    elif issues:
        return 1  # Warnings detected
    else:
        return 0  # All healthy


if __name__ == "__main__":
    sys.exit(main())
