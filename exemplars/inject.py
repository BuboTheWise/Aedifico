#!/usr/bin/env python3
"""Few-shot dispatch injection: select top-k exemplars for a card and render
the canonical snippet block for the card body.

Usage:
  python -m exemplars.inject --title "..." [--body "..."]
      [--k 3] [--max-bytes 4096] [--json]
      [--dynamic | --no-dynamic] [--seeds-dir PATH] [--pointers PATH]

Dynamic mode (default ON when memchorus-recall is on PATH) retrieves each
pointer in the registry live via `memchorus-recall retrieve <key>` and
validates the body (envelope guard + budget) before it may be injected.
Dynamic failures are visible on stderr and never drop a static match.

Exit codes:
  0  block rendered (stdout) — or JSON report with --json
  3  no exemplar matched (stdout empty, marker on stderr)
  1  library error (seeds dir missing/unreadable)
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

from .selector import (
    BUDGET_DEFAULT,
    load_entries,
    load_pointers,
    render_block,
    is_internal_artifact,
    select,
)

HERE = Path(__file__).resolve().parent


def dynamic_entries(pointers, max_bytes, *, timeout=20, log=print):
    """Fetch registry pointers live; validate each body before injection.

    Returns (entries, notes). All failures are reported in `notes` —
    never silent. Missing CLI, non-zero exit, timeout, envelope artifact,
    or over-budget body all skip that pointer and keep going.
    """
    exe = shutil.which("memchorus-recall")
    if not exe:
        return [], ["dynamic: memchorus-recall not on PATH — static layer only"]
    entries, notes = [], []
    for p in pointers:
        key = str(p["key"])
        try:
            r = subprocess.run(
                [exe, "retrieve", key],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            notes.append(f"dynamic: retrieve {key} failed: {exc}")
            continue
        if r.returncode != 0:
            notes.append(
                f"dynamic: retrieve {key} exit {r.returncode}: "
                f"{(r.stderr or '').strip()[:200]}"
            )
            continue
        body = (r.stdout or "").strip()
        if not body:
            notes.append(f"dynamic: retrieve {key} returned empty body")
            continue
        if is_internal_artifact(body, size_limit=max_bytes):
            notes.append(
                f"dynamic: {key} rejected — internal artifact "
                f"({len(body)} chars, skill_view/tool-result envelope signatures)"
            )
            continue
        if len(body.encode("utf-8")) > max_bytes:
            notes.append(f"dynamic: {key} over budget ({len(body.encode('utf-8'))} chars); skipped")
            continue
        entries.append(
            {
                "id": key,
                "pattern": str(p.get("pattern") or body.splitlines()[0][:200]),
                "context": str(p.get("context", "Live recall (MemChorus palace)")),
                "applicable_scope": p.get("applicable_scope") or ["dynamic"],
                "snippet": body,
                "source": f"memchorus-recall {key}",
                "status": "dynamic",
                "created": str(p.get("created", "")),
            }
        )
    return entries, notes


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--title", required=True, help="Card title")
    ap.add_argument("--body", default="", help="Card body (context for selection)")
    ap.add_argument("--k", type=int, default=3, help="Max exemplars to consider (default 3)")
    ap.add_argument("--max-bytes", type=int, default=BUDGET_DEFAULT, help="Rendered block budget (default 4096)")
    ap.add_argument("--json", action="store_true", help="Emit a JSON report on stdout")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dynamic", action="store_true", default=None, help="Force dynamic retrieval (default)")
    mode.add_argument("--no-dynamic", action="store_true", help="Static layer only")
    ap.add_argument("--seeds-dir", default=str(HERE / "seeds"))
    ap.add_argument("--pointers", default=str(HERE / "pointers.json"))
    ap.add_argument("--timeout", type=int, default=20, help="Per-pointer retrieve timeout (s)")
    args = ap.parse_args(argv)

    notes: list[str] = []
    seeds, seed_warnings = load_entries(args.seeds_dir, log=lambda m: notes.append(m))
    if seeds is None:
        for n in seed_warnings:
            print(f"error: {n}", file=sys.stderr)
        return 1
    pool = list(seeds)

    dynamic_enabled = (not args.no_dynamic) and shutil.which("memchorus-recall") is not None
    if args.dynamic and shutil.which("memchorus-recall") is None:
        notes.append("dynamic: requested but memchorus-recall not on PATH — static layer only")
        dynamic_enabled = False
    dynamic_report = {"enabled": dynamic_enabled, "retrieved": 0, "rejected_or_failed": 0}
    if dynamic_enabled:
        pointers, pointer_notes = load_pointers(args.pointers)
        notes.extend(pointer_notes)
        dyn, dyn_notes = dynamic_entries(pointers, args.max_bytes, timeout=args.timeout)
        notes.extend(dyn_notes)
        dynamic_report["retrieved"] = len(dyn)
        dynamic_report["rejected_or_failed"] = len(dyn_notes)
        pool.extend(dyn)

    task_text = f"{args.title}\n{args.body}"
    selected = select(pool, task_text, k=args.k)
    block, stats = render_block(selected, max_bytes=args.max_bytes)

    for n in notes:
        print(f"warn: {n}", file=sys.stderr)

    if args.json:
        report = {
            "block": block,
            "selected": [e.get("id") for e in selected],
            "stats": stats,
            "dynamic": dynamic_report,
            "pool_size": len(pool),
            "seed_count": len(seeds),
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif block:
        sys.stdout.write(block + "\n")

    if block is None:
        print("no-exemplar: no exemplar matched this card (0 matches)", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
