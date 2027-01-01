#!/usr/bin/env python3
"""
Exemplar merit selector: ranks candidates by merit score, returns top-k for few-shot injection.

Usage:
    python -m exemplars.selector --candidates-dir /path/to/candidates --top-k 3

Returns a JSON array of the top-k exemplars sorted by merit score descending.
"""

import json
import argparse
from pathlib import Path


def load_exemplar(filepath: Path) -> dict:
    """Load an exemplar from JSON file."""
    with open(filepath, "r", encoding="utf-8") as f:
        return json.load(f)


def compute_merit(exemplar: dict, candidates_dir: Path) -> float:
    """
    Compute merit score for a candidate exemplar.
    
    Current implementation uses simple heuristics:
    - Confidence field if present (higher is better)
    - Length bonus for concise snippets (~1KB target, max 4KB)
    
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
    text = exemplar.get("text", "")
    if isinstance(text, str) and len(text) > 0:
        length = len(text)
        target_length = 1024
        max_length = 4096
        if length <= max_length:
            # Prefer closer to target_length but not too short
            length_bonus = min(0.4, (length / target_length) ** 0.5 * 0.4)
            score += length_bonus
    
    return float(score)


def select_top_k(candidates_dir: Path, top_k: int = 3) -> list[dict]:
    """Select top-k exemplars by merit score."""
    candidate_files = sorted(candidates_dir.glob("**/*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    
    exemplars = []
    for filepath in candidate_files:
        try:
            exemplar = load_exemplar(filepath)
            meritscore = compute_merit(exemplar, candidates_dir)
            exemplars.append({"merit": meritscore, "exemplar": exemplar})
        except (json.JSONDecodeError, FileNotFoundError):
            continue
    
    # Sort by merit descending and take top-k
    exemplars.sort(key=lambda x: x["merit"], reverse=True)
    return [e["exemplar"] for e in exemplars[:top_k]]


def main():
    parser = argparse.ArgumentParser(description="Exemplar selector for few-shot injection")
    parser.add_argument(
        "--candidates-dir",
        type=str,
        required=True,
        help="Directory containing candidate exemplar JSON files"
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=3,
        help="Number of exemplars to select (default: 3)"
    )
    
    args = parser.parse_args()
    
    candidates_path = Path(args.candidates_dir).resolve()
    if not candidates_path.exists():
        print(f"Error: Candidates directory does not exist: {candidates_path}", file=sys.stderr)
        exit(2)
    
    selected = select_top_k(candidates_path, top_k=args.top_k)
    
    if not selected:
        print("Warning: No candidates found or all failed to load", file=sys.stderr)
    
    print(json.dumps(selected, indent=2))
    exit(0)


if __name__ == "__main__":
    main()
