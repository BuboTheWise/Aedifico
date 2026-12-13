#!/usr/bin/env python3
"""
test_dev_work_report.py — Seeded synthetic fixtures firing all 8 DWR rules.

Author: BuboTheWise
License: MIT
Platform: Linux/Unix
"""

import sys
import time
from datetime import timedelta

sys.path.insert(0, "team-health/scripts")
from dev_work_report import (
    compute_flags,
    build_ledger_entry,
    fetch_window_tasks,
)


# Synthetic fixtures — simulating the 997-task board with various conditions
FIXTURE_TASKS = [
    # Ready task that should trigger TU-1 (stale run)
    {
        "id": "TU1_TEST",
        "title": "Stale feature ready for 3 days",
        "status": "ready",
        "started_at": time.time() - timedelta(hours=48).total_seconds(),
        "assignee": "bubo",
        "body_preview": "This task has been waiting in the queue...",
    },
    # Blocked task (should trigger TU-2)
    {
        "id": "TU2_TEST",
        "title": "Blocked on upstream API change", 
        "status": "blocked",
        "block_kind": "awaiting",
        "started_at": time.time() - timedelta(days=2).total_seconds(),
        "assignee": "cthugha",
        "body_preview": "",
    },
    # Task with retry keyword (should trigger TU-3)
    {
        "id": "TU3_TEST",
        "title": "Retry loop for auth service",
        "status": "running",
        "started_at": time.time() - timedelta(hours=6).total_seconds(),
        "assignee": "nyarlathotep",
        "body_preview": "retry attempts increasing...",
    },
    # Task with cycle keyword (should trigger TU-4)
    {
        "id": "TU4_TEST",
        "title": "Circular dependency between modules A and B",
        "status": "running",
        "started_at": time.time() - timedelta(hours=1).total_seconds(),
        "assignee": "bubo",
        "body_preview": "",
    },
    # Task with dup keyword (should trigger TU-5)
    {
        "id": "TU5_TEST",
        "title": "Duplication of login logic across 3 files",
        "status": "running",
        "started_at": time.time() - timedelta(hours=12).total_seconds(),
        "assignee": "cthugha",
        "body_preview": "",
    },
    # Admin work type (should trigger LV-1)
    {
        "id": "LV1_TEST",
        "title": "Admin dashboard review meeting notes",
        "status": "running",
        "started_at": time.time() - timedelta(hours=2).total_seconds(),
        "assignee": "bubo",
        "body_preview": "",
        "work_type": "admin",
    },
    # Task without completed_at but status="done" (should trigger LV-2)
    {
        "id": "LV2_TEST",
        "title": "Missed milestone — deployed but not marked complete",
        "status": "done",
        "completed_at": None,
        "started_at": time.time() - timedelta(days=14).total_seconds(),
        "assignee": "nyarlathotep",
        "body_preview": "",
    },
    # Task with bloat keyword (should trigger LV-3)
    {
        "id": "LV3_TEST",
        "title": "Feature bloat — adding 5 new endpoints to existing API",
        "status": "running",
        "started_at": time.time() - timedelta(hours=8).total_seconds(),
        "assignee": "cthugha",
        "body_preview": "",
    },
]


def run_tests():
    """Run all seeded tests against the fixtures."""
    print("Running DWR v1.1 Seeded Tests", file=sys.stderr)
    print("-" * 60, file=sys.stderr)
    
    # Test compute_flags for each fixture
    test_results = []
    for task in FIXTURE_TASKS:
        flags = compute_flags(task)
        expected_rules = []
        
        # Build expected rules based on task content
        if task.get("status") == "ready" and task.get("started_at"):
            expected_rules.append("TU-1")
        if task.get("block_kind"):
            expected_rules.append("TU-2")
        if task.get("body_preview", "") and "retry" in (task.get("body_preview") or "").lower():
            expected_rules.append("TU-3")
        if "cycle" in (task.get("title", "") + " " + task.get("body_preview", "")).lower():
            expected_rules.append("TU-4")
        if "dup" in (task.get("title", "") + " " + task.get("body_preview", "")).lower():
            expected_rules.append("TU-5")
        if task.get("work_type") in ("admin", "meeting"):
            expected_rules.append("LV-1")
        if task.get("status") == "done" and not task.get("completed_at"):
            expected_rules.append("LV-2")
        if "bloat" in (task.get("title", "") + " " + task.get("body_preview", "")).lower():
            expected_rules.append("LV-3")
        
        status = "PASS" if set(flags) == set(expected_rules) else "FAIL"
        test_results.append({
            "task_id": task["id"],
            "title": task["title"][:40],
            "expected": sorted(expected_rules),
            "got": sorted(flags),
            "status": status,
        })
    
    # Print results
    for result in test_results:
        print(f"[{result['status']}] {result['task_id']}: expected={result['expected']}, got={result['got']}", file=sys.stderr)
    
    # Summary
    passed = sum(1 for r in test_results if r["status"] == "PASS")
    total = len(test_results)
    
    print(f"\nTotal: {passed}/{total} tests passed", file=sys.stderr)
    
    if passed != total:
        print("Some tests failed — inspect compute_flags implementation", file=sys.stderr)
        return 1
    
    return 0


if __name__ == "__main__":
    sys.exit(run_tests())
