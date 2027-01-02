#!/usr/bin/env python3
"""Debug run for capability router integration tests with extra diagnostic output."""

import sys
sys.path.insert(0, '/home/stefan/Projects/Aedifico')

from pathlib import Path
import tempfile
import json
import sqlite3

# Read the main module and patch it to add debug output
with open('/home/stefan/Projects/Aedifico/stable/capability-router/scripts/capability_router.py', 'r') as f:
    source = f.read()

# Replace rank_pool call at L841 with debug version
old_call = """        ranked, gate_applied = rank_pool(pool, states, threshold, scores, power_classes)"""
new_call = """        # DEBUG: print pool, states, threshold, scores types
        print(f"DEBUG: pool={pool}, threshold={threshold}")
        print(f"DEBUG: states type={type(states)}, keys={list(states.keys()) if isinstance(states, dict) else 'NOT DICT'}")
        print(f"DEBUG: states content for pool members:")
        for name in pool:
            if name in states:
                print(f"  {name}: {states[name]}")
        ranked, gate_applied = rank_pool(pool, states, threshold, scores, power_classes)"""

source = source.replace(old_call, new_call)

# Also add debug output when entry is created without member
old_entry = """        entry = {
            \"ts\": int(time.time()),
            \"task_id\": card[\"id\"],
            \"title\": card[\"title\"],
            \"status\": card[\"status\"],
            # FIX D5: Always set member for PREVIEW tag visibility in dry-run
            \"member\": top[\"member\"] if applied else (top[\"member\"] if args.dry_run else None),"""

new_entry = """        entry = {
            \"ts\": int(time.time()),
            \"task_id\": card[\"id\"],
            \"title\": card[\"title\"],
            \"status\": card[\"status\"],
            # FIX D5: Always set member for PREVIEW tag visibility in dry-run
            \"member\": top[\"member\"] if applied else (top[\"member\"] if args.dry_run else None),
            \"DEBUG_member_source\": \"applied=\" + str(applied) + \", dry_run=\" + str(args.dry_run) + \", top_member=\" + repr(top.get(\"member\", \"MISSING\")),
"""

source = source.replace(old_entry, new_entry)

# Write patched version to temp location
debug_file = Path('/home/stefan/Projects/Aedifico/debug_capability_router.py')
debug_file.write_text(source)
print(f"DEBUG file written to {debug_file}")
print("Running debug tests...")
"  # type: ignore