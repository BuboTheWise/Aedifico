#!/usr/bin/env python3
"""Test for rework-split metrics in check_completion.py."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_completion import (
    INFRA_FLAKY_OUTCOMES, CONTENT_ISSUE_OUTCOMES, SUCCESS_OUTCOMES, REWORK_OUTCOMES,
    classify_rate, build_evidence, analyze_task, fetch_window, connect
)


def test_outcome_sets():
    """Test that outcome sets are properly defined."""
    assert "completed" not in INFRA_FLAKY_OUTCOMES
    assert "completed" not in CONTENT_ISSUE_OUTCOMES
    assert "crashed" in INFRA_FLAKY_OUTCOMES
    assert "reclaimed" in INFRA_FLAKY_OUTCOMES
    assert "timed_out" in INFRA_FLAKY_OUTCOMES
    assert "blocked" in CONTENT_ISSUE_OUTCOMES
    assert "changes_requested" in CONTENT_ISSUE_OUTCOMES
    
    # Verify they're disjoint (no overlap)
    assert not (INFRA_FLAKY_OUTCOMES & CONTENT_ISSUE_OUTCOMES)
    
    # Verify REWORK_OUTCOMES contains both sets plus extras
    assert INFRA_FLAKY_OUTCOMES.issubset(REWORK_OUTCOMES)
    assert CONTENT_ISSUE_OUTCOMES.issubset(REWORK_OUTCOMES)
    
    print("✓ test_outcome_sets passed")


def test_classify_rate():
    """Test the classification rate function."""
    status, reason = classify_rate(90.0, 10, 5)
    assert status == "green"
    
    status, reason = classify_rate(70.0, 10, 5)
    assert status == "yellow"
    
    status, reason = classify_rate(40.0, 10, 5)
    assert status == "red"
    
    print("✓ test_classify_rate passed")


def test_evidence_metrics_calculation():
    """Test that build_evidence correctly calculates infra vs content buckets."""
    # Test with all outcomes being clean (no rework)
    from unittest.mock import MagicMock
    
    # Mock analyzed tasks - all clean
    clean_task = {
        "id": 1,
        "title": "Clean task",
        "assignee": "test",
        "clean": True,
        "blocked_events": 0,
        "runs": ["completed"],
        "rework_runs": []
    }
    
    evidence = build_evidence(
        profile="test-profile",
        db_path=Path("/fake/db.sqlite"),
        analyzed=[clean_task],
        limit=1,
        min_tasks=0,
        now="2026-12-10T00:00:00Z"
    )
    
    metrics = evidence["result"]["metrics"]
    assert metrics["infra_rework_runs"] == 0
    assert metrics["content_rework_runs"] == 0
    assert metrics["completion_rate"] == 100.0
    
    print("✓ test_evidence_metrics_calculation passed")


def test_infra_flakiness_bucket():
    """Test that infra flakiness outcomes are counted separately."""
    from unittest.mock import MagicMock
    
    # Task with infra flaky outcomes (crashed, reclaimed, timed_out)
    infra_task = {
        "id": 2,
        "title": "Infra-flaky task",
        "assignee": "test",
        "clean": False,
        "blocked_events": 0,
        "runs": ["completed", "crashed"],  # One clean, one infra failure
        "rework_runs": [{"outcome": "crashed"}]
    }
    
    evidence = build_evidence(
        profile="test-profile",
        db_path=Path("/fake/db.sqlite"),
        analyzed=[infra_task],
        limit=1,
        min_tasks=0,
        now="2026-12-10T00:00:00Z"
    )
    
    metrics = evidence["result"]["metrics"]
    assert metrics["infra_rework_runs"] == 1
    assert metrics["content_rework_runs"] == 0
    
    print("✓ test_infra_flakiness_bucket passed")


def test_content_issues_bucket():
    """Test that content issue outcomes are counted separately."""
    # Task with content issue outcomes (blocked, changes_requested)
    blocked_task = {
        "id": 3,
        "title": "Blocked task",
        "assignee": "test",
        "clean": False,
        "blocked_events": 1,
        "runs": ["crashed", "blocked"],  # Infra failure then blocked
        "rework_runs": [
            {"outcome": "crashed"},  # This is infra
            {"outcome": "blocked"}   # This is content
        ]
    }
    
    evidence = build_evidence(
        profile="test-profile",
        db_path=Path("/fake/db.sqlite"),
        analyzed=[blocked_task],
        limit=1,
        min_tasks=0,
        now="2026-12-10T00:00:00Z"
    )
    
    metrics = evidence["result"]["metrics"]
    assert metrics["infra_rework_runs"] == 1  # crashed
    assert metrics["content_rework_runs"] == 1  # blocked
    
    print("✓ test_content_issues_bucket passed")


def test_mixed_outcomes():
    """Test mixed infra and content outcomes in same task."""
    # Task with multiple rework runs of different types
    mixed_task = {
        "id": 4,
        "title": "Mixed task",
        "assignee": "test",
        "clean": False,
        "blocked_events": 0,
        "runs": ["completed", "crashed", "timed_out", "blocked", "changes_requested", "spawn_failed"],
        "rework_runs": [
            {"outcome": "crashed"},      # infra
            {"outcome": "timed_out"},    # infra
            {"outcome": "blocked"},      # content
            {"outcome": "changes_requested"},  # content
            {"outcome": "spawn_failed"}  # other rework
        ]
    }
    
    evidence = build_evidence(
        profile="test-profile",
        db_path=Path("/fake/db.sqlite"),
        analyzed=[mixed_task],
        limit=1,
        min_tasks=0,
        now="2026-12-10T00:00:00Z"
    )
    
    metrics = evidence["result"]["metrics"]
    assert metrics["infra_rework_runs"] == 2      # crashed + timed_out
    assert metrics["content_rework_runs"] == 2    # blocked + changes_requested
    
    print("✓ test_mixed_outcomes passed")


def test_multiple_tasks_bucket_counts():
    """Test that bucket counts aggregate correctly across multiple tasks."""
    from unittest.mock import MagicMock
    
    tasks = [
        {
            "id": 5,
            "title": "All infra flaky",
            "assignee": "test",
            "clean": False,
            "blocked_events": 0,
            "runs": ["crashed", "timed_out"],
            "rework_runs": [
                {"outcome": "crashed"},
                {"outcome": "timed_out"}
            ]
        },
        {
            "id": 6,
            "title": "All content issues",
            "assignee": "test",
            "clean": False,
            "blocked_events": 1,
            "runs": ["blocked"],
            "rework_runs": [
                {"outcome": "blocked"}
            ]
        },
        {
            "id": 7,
            "title": "All clean",
            "assignee": "test",
            "clean": True,
            "blocked_events": 0,
            "runs": ["completed"],
            "rework_runs": []
        },
    ]
    
    evidence = build_evidence(
        profile="test-profile",
        db_path=Path("/fake/db.sqlite"),
        analyzed=tasks,
        limit=3,
        min_tasks=0,
        now="2026-12-10T00:00:00Z"
    )
    
    metrics = evidence["result"]["metrics"]
    assert metrics["infra_rework_runs"] == 2      # crashed + timed_out from task 5
    assert metrics["content_rework_runs"] == 1    # blocked from task 6
    # Only task 7 is clean (has rework_runs=[]), so rate = 1/3 * 100 = 33.3%
    assert metrics["completion_rate"] == 33.3
    
    print("✓ test_multiple_tasks_bucket_counts passed")


def test_evidence_schema_preservation():
    """Test that evidence output maintains the standard schema with new fields."""
    from unittest.mock import MagicMock
    
    task = {
        "id": 8,
        "title": "Schema test",
        "assignee": "test",
        "clean": False,
        "blocked_events": 0,
        "runs": ["crashed"],
        "rework_runs": [{"outcome": "crashed"}]
    }
    
    evidence = build_evidence(
        profile="test-profile",
        db_path=Path("/fake/db.sqlite"),
        analyzed=[task],
        limit=1,
        min_tasks=0,
        now="2026-12-10T00:00:00Z"
    )
    
    # Check required fields are present
    assert "profile" in evidence
    assert "scope" in evidence
    assert "check" in evidence
    assert "result" in evidence
    assert "time" in evidence
    
    metrics = evidence["result"]["metrics"]
    assert "completion_rate" in metrics
    assert "total_tasks" in metrics
    assert "clean_tasks" in metrics
    assert "blocked_tasks" in metrics
    assert "rework_tasks" in metrics
    # NEW FIELDS - ensure they're present
    assert "infra_rework_runs" in metrics
    assert "content_rework_runs" in metrics
    assert "window" in metrics
    
    print("✓ test_evidence_schema_preservation passed")


def test_edge_cases():
    """Test edge cases like empty results, spawn_failed, gave_up."""
    from unittest.mock import MagicMock
    
    # Test with spawn_failed and gave_up outcomes
    task = {
        "id": 9,
        "title": "Spawn failed task",
        "assignee": "test",
        "clean": False,
        "blocked_events": 0,
        "runs": ["spawn_failed"],
        "rework_runs": [{"outcome": "spawn_failed"}]
    }
    
    evidence = build_evidence(
        profile="test-profile",
        db_path=Path("/fake/db.sqlite"),
        analyzed=[task],
        limit=1,
        min_tasks=0,
        now="2026-12-10T00:00:00Z"
    )
    
    metrics = evidence["result"]["metrics"]
    # spawn_failed is counted in rework but not in infra_rework_runs or content_rework_runs
    assert metrics["infra_rework_runs"] == 0
    assert metrics["content_rework_runs"] == 0
    
    print("✓ test_edge_cases passed")


def test_give_up_outcome():
    """Test that gave_up outcome is handled correctly."""
    task = {
        "id": 10,
        "title": "Gave up task",
        "assignee": "test",
        "clean": False,
        "blocked_events": 0,
        "runs": ["gave_up"],
        "rework_runs": [{"outcome": "gave_up"}]
    }
    
    evidence = build_evidence(
        profile="test-profile",
        db_path=Path("/fake/db.sqlite"),
        analyzed=[task],
        limit=1,
        min_tasks=0,
        now="2026-12-10T00:00:00Z"
    )
    
    metrics = evidence["result"]["metrics"]
    # gave_up is separate from infra/content buckets
    assert metrics["infra_rework_runs"] == 0
    assert metrics["content_rework_runs"] == 0
    
    print("✓ test_give_up_outcome passed")


def _make_board_db(path, tasks):
    """Create a minimal kanban-shaped DB with the given (id, title, assignee, completed_at) rows."""
    import sqlite3
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT, "
                "assignee TEXT, status TEXT, completed_at TEXT)")
    con.execute("CREATE TABLE task_runs (task_id INTEGER, outcome TEXT, error TEXT, started_at TEXT)")
    con.execute("CREATE TABLE task_events (task_id INTEGER, kind TEXT, payload TEXT, created_at TEXT)")
    con.executemany(
        "INSERT INTO tasks (id, title, assignee, status, completed_at) VALUES (?, ?, ?, 'done', ?)",
        tasks)
    con.commit()
    con.close()


def test_fetch_window_profile_scoped():
    """Regression (t_df170a72): two interleaved profiles in one window —
    profile A's window/evidence must contain ONLY A's tasks."""
    import tempfile
    tasks = [(i, f"task {i}", "alpha" if i % 2 else "beta",
              f"2026-12-{10 + i:02d}T00:00:00Z") for i in range(1, 11)]
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "kanban.db"
        _make_board_db(db, tasks)
        con = connect(db)
        win_a = fetch_window(con, 20, "alpha")
        win_b = fetch_window(con, 20, "beta")
        con.close()
    assert len(win_a) == 5 and len(win_b) == 5
    assert all(t["assignee"] == "alpha" for t in win_a)
    assert all(t["assignee"] == "beta" for t in win_b)
    # Most-recent-first ordering preserved within the scoped window.
    assert win_a[0]["completed_at"] >= win_a[-1]["completed_at"]
    # Profile A's evidence carries only A's tasks.
    analyzed = [{"id": t["id"], "title": t["title"], "assignee": t["assignee"],
                 "clean": True, "blocked_events": 0, "runs": [], "rework_runs": []}
                for t in win_a]
    evidence = build_evidence("alpha", Path("/fake/db.sqlite"), analyzed,
                              20, 10, "2026-12-30T00:00:00Z")
    assert all(t["assignee"] == "alpha" for t in evidence["_evidence"]["tasks"])
    assert len(evidence["_evidence"]["tasks"]) == 5
    print("✓ test_fetch_window_profile_scoped passed")


def test_no_data_verdict_below_min_tasks():
    """Regression (t_df170a72): a profile with only 5 done tasks gets a
    'no-data' verdict — a data gap, not YELLOW/RED failure."""
    analyzed = [{"id": i, "title": f"t{i}", "assignee": "solo",
                 "clean": True, "blocked_events": 0, "runs": [], "rework_runs": []}
                for i in range(1, 6)]
    evidence = build_evidence("solo", Path("/fake/db.sqlite"), analyzed,
                              20, 10, "2026-12-30T00:00:00Z")
    assert evidence["result"]["status"] == "no-data"
    assert "no tasks in window" in evidence["result"]["details"]
    # And the empty-window case is also no-data, never a failure verdict.
    evidence0 = build_evidence("solo", Path("/fake/db.sqlite"), [],
                               20, 10, "2026-12-30T00:00:00Z")
    assert evidence0["result"]["status"] == "no-data"
    print("✓ test_no_data_verdict_below_min_tasks passed")


if __name__ == "__main__":
    test_outcome_sets()
    test_classify_rate()
    test_evidence_metrics_calculation()
    test_infra_flakiness_bucket()
    test_content_issues_bucket()
    test_mixed_outcomes()
    test_multiple_tasks_bucket_counts()
    test_evidence_schema_preservation()
    test_edge_cases()
    test_give_up_outcome()
    test_fetch_window_profile_scoped()
    test_no_data_verdict_below_min_tasks()
    print("\n✅ All tests passed!")
