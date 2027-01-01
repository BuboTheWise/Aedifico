#!/usr/bin/env python3
"""
Curation writer for exemplar library.
Nightly review of candidates, promote high-value to MemChorus palace + append pointers.json, evict low-confidence.

Usage:
    python -m exemplars.curate --candidates-dir ~/Paths/to/candidates/

This script:
- Scans a candidates directory (default from environment or --candidates-dir)
- Loads each candidate as an exemplar object (dict with source field traceable to MemChorus memories/MISTAKE/candidates/)
- Computes merit score based on quality metrics (placeholder: simple heuristics - can be extended)
- Promotes high-confidence candidates (> 0.6 threshold) to the palace and registers in pointers.json
- Evicts low-confidence candidates (< 0.4 threshold) from tracking
- Writes updated pointers.json to exemplars/pointers.json

Schema for pointers.json entries: see exemplars/schema.json
"""

import json
import os
import sys
from pathlib import Path
from datetime import datetime
from typing import Any

# Try to import memchorus-recall; fall back gracefully if not available in path
try:
    import memchorus_recall as mcr
except ImportError:
    mcr = None  # type: ignore


def load_schema() -> dict[str, Any]:
    """Load exemplar schema for validation and field reference."""
    exemplars_dir = Path(__file__).resolve().parent
    schema_path = exemplars_dir / "schema.json"
    if not schema_path.exists():
        raise FileNotFoundError(f"Schema not found at {schema_path}")
    return json.loads(schema_path.read_text(encoding="utf-8"))


def validate_exemplar(exemplar: dict[str, Any], schema: dict[str, Any]) -> bool:
    """Basic validation that required fields exist (adjust based on schema)."""
    required = schema.get("properties", {}).keys()
    return all(k in exemplar for k in required if not k.startswith("_"))


def compute_merit(exemplar: dict[str, Any], candidates_dir: Path) -> float:
    """
    Compute merit score for a candidate exemplar.
    
    Current implementation uses simple heuristics:
    - Confidence field if present (higher is better)
    - Length penalty (favor concise snippets <= 4KB)
    - Source recency heuristic (optional timestamp in source field)
    
    Extend with more sophisticated metrics as needed.
    """
    score = 0.0
    
    # Normalize confidence to [0, 1] if present
    conf = exemplar.get("confidence", None)
    if conf is not None:
        try:
            score += float(conf) / 100.0
        except (TypeError, ValueError):
            pass
    
    # Length bonus for shorter snippets (target ~1KB, cap at 4KB)
    length = len(exemplar.get("text", ""))
    if isinstance(length, int) and length > 0:
        target_length = 1024
        max_length = 4096
        if length <= max_length:
            # Prefer closer to target_length but not too short
            length_bonus = min(0.4, (length / target_length) ** 0.5 * 0.4)
            score += length_bonus
    
    # Optional: recency bonus from source field if timestamp present
    source = exemplar.get("source", "")
    if isinstance(source, str) and ":" in source:
        # Heuristic: assume "file.txt" or embedded metadata might have dates
        try:
            parts = source.split(":")
            for part in parts:
                if "20" in part and "-" in part:  # YYYY-MM-DD pattern
                    year, month, day = map(int, part.split("-"))
                    date_val = year * 100 + month
                    score += min(0.2, (date_val - 2400) / 2000.0)  # tiny bonus for newer dates
                    break
        except (ValueError, IndexError):
            pass
    
    return float(score)


def promote_exemplar(exemplar: dict[str, Any], palace_dir: Path) -> None:
    """
    Promote an exemplar to the MemChorus palace.
    
    Writes to memories/MISTAKE/candidates/<slug>.json in palace directory.
    Uses source field (or text slug) for slug derivation.
    """
    if mcr is None:
        # Standalone mode: just write to local palace path if available
        palace_file = None
    
    if mcr and palace_dir is not None:
        try:
            mcr.rewrite(exemplar, destination=palace_dir / "memories/MISTAKE/candidates")
        except Exception as e:
            print(f"Warning: Could not call mcr.rewrite for exemplar; skipping palace write: {e}")
    elif palace_dir is not None and (palace_dir / "memories").exists():
        # Fallback: write raw JSON to candidates directory if memchorus-recall not usable
        slug = exemplar.get("source", f"exemplar-{datetime.now().strftime('%Y%m%d%H%M%S')}")
        palace_file = palace_dir / "memories" / "MISTAKE" / "candidates" / str(slug).replace("/", "_") + ".json"
        palace_file.parent.mkdir(parents=True, exist_ok=True)
        with open(palace_file, "w", encoding="utf-8") as f:
            json.dump(exemplar, f, indent=2)


def evict_exemplar(slug: str) -> None:
    """
    Evict a low-confidence exemplar from tracking.
    
    Implementation note: Since we only write new entries and promote to palace,
    eviction means NOT promoting them or optionally removing old low-value pointers.json entries.
    For now, we simply skip eviction in the registry update if score < threshold.
    """
    # Placeholder: actual eviction would require a separate history/index tracking removed exemplars
    pass


def load_pointers_json() -> list[dict[str, Any]]:
    """Load existing pointers.json or return empty list."""
    exemplars_dir = Path(__file__).resolve().parent
    pointers_path = exemplars_dir / "pointers.json"
    if not pointers_path.exists():
        return []
    with open(pointers_path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_pointers_json(entries: list[dict[str, Any]]) -> None:
    """Append new high-value exemplars to pointers.json."""
    exemplars_dir = Path(__file__).resolve().parent
    pointers_path = exemplars_dir / "pointers.json"
    
    current = load_pointers_json()
    # Deduplicate by source slug or id if present
    existing_sources = {str(e.get("source")) for e in current}
    new_entries = [e for e in entries if str(e.get("source", "")) not in existing_sources]
    
    current.extend(new_entries)
    
    with open(pointers_path, "w", encoding="utf-8") as f:
        json.dump(current, f, indent=2)


def main():
    import argparse
    
    parser = argparse.ArgumentParser(description="Curation writer for exemplar library")
    parser.add_argument(
        "--candidates-dir",
        type=str,
        default=os.environ.get("HERMES_KANBAN_WORKSPACE"),
        help="Directory containing candidate exemplars JSON files (default: HERMES_KANBAN_WORKSPACE or null)"
    )
    parser.add_argument(
        "--palace-dir",
        type=str,
        default=None,
        help="Path to palace directory (memories/MISTAKE/candidates subdirectory expected)"
    )
    parser.add_argument(
        "--promote-threshold",
        type=float,
        default=0.6,
        help="Merit threshold for promotion (default: 0.6)"
    )
    parser.add_argument(
        "--evict-threshold",
        type=float,
        default=0.4,
        help="Merit threshold below which exemplars are considered low-value"
    )
    
    args = parser.parse_args()
    
    if not args.candidates_dir:
        print("Error: No candidates directory specified. Set via --candidates-dir or HERMES_KANBAN_WORKSPACE environment variable.", file=sys.stderr)
        sys.exit(1)
    
    candidates_path = Path(args.candidates_dir).resolve()
    if not candidates_path.exists():
        print(f"Error: Candidates directory does not exist: {candidates_path}", file=sys.stderr)
        sys.exit(2)
    
    palace_path = Path(args.palace_dir) if args.palace_dir else None
    
    exemplars_dir = Path(__file__).resolve().parent
    
    # Load schema for reference
    try:
        schema = load_schema()
    except FileNotFoundError as e:
        print(f"Error: Cannot load schema at {e}", file=sys.stderr)
        sys.exit(3)
    
    candidates_files = list(candidates_path.glob("**/*.json"))
    if not candidates_files:
        print(f"No JSON files found in candidates directory: {candidates_path}", file=sys.stderr)
        # Still exit 0; no work to do
        sys.exit(0)
    
    processed_count = 0
    promoted_count = 0
    
    for candidate_file in candidates_files:
        try:
            with open(candidate_file, "r", encoding="utf-8") as f:
                exemplar = json.load(f)
            
            if not validate_exemplar(exemplar, schema):
                print(f"Skipping invalid exemplar at {candidate_file}")
                continue
            
            merit_score = compute_merit(exemplar, candidates_path)
            slug = str(exemplar.get("source", f"unknown-{candidate_file.stem}"))
            
            if merit_score >= args.promote_threshold:
                print(f"Promoting high-value exemplar '{slug}' (score={merit_score:.3f}) to palace and registry")
                
                promote_exemplar(exemplar, palace_path)
                save_pointers_json([exemplar])
                
                promoted_count += 1
            elif merit_score < args.evict_threshold:
                print(f"Skipping low-confidence exemplar '{slug}' (score={merit_score:.3f})")
                # Eviction is handled by not promoting; optionally track in a separate history file if needed
            else:
                print(f"Exemplar '{slug}' held for later review (score={merit_score:.3f})")
                
            processed_count += 1
            
        except json.JSONDecodeError as e:
            print(f"Skipping corrupted JSON at {candidate_file}: {e}", file=sys.stderr)
        except Exception as e:
            print(f"Error processing {candidate_file}: {e}", file=sys.stderr)
    
    if promoted_count == 0 and processed_count > 0:
        print("\nNo exemplars were promoted today. Candidates either didn't meet the threshold or the directory is empty of promotable items.")
    
    sys.exit(0)


if __name__ == "__main__":
    main()
