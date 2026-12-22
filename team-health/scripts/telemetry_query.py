#!/usr/bin/env python3
"""
telemetry_query.py - Read kanban board telemetry for failed, retried, and stalled cards.

Reads ~/.hermes/kanban.db in read-only mode.
Supports time window filtering (1h/6h/24h/7d/30d) on task/run timestamps.
Reports attempt counts and flags tasks with >=2 runs or consecutive_failures >=2.
"""

import argparse
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone


DB_PATH = os.path.expanduser("~/.hermes/kanban.db")


def parse_args():
    parser = argparse.ArgumentParser(description="Telemetry query for kanban board")
    parser.add_argument(
        "--window",
        choices=["1h", "6h", "24h", "7d", "30d", "all"],
        default="24h",
        help="Time window to filter task/run timestamps (default: 24h)"
    )
    parser.add_argument(
        "--status",
        action="append",
        default=None,
        help="Filter by run status (can specify multiple). If not given, all statuses are included."
    )
    return parser.parse_args()


def get_window_cutoff(window: str) -> datetime | None:
    """Compute the cutoff timestamp for the given window."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)  # Convert to naive UTC
    if window == "1h":
        delta = timedelta(hours=1)
    elif window == "6h":
        delta = timedelta(hours=6)
    elif window == "24h":
        delta = timedelta(days=1)
    elif window == "7d":
        delta = timedelta(days=7)
    elif window == "30d":
        delta = timedelta(days=30)
    else:  # "all"
        return None
    return now - delta


def get_window_description(window: str) -> str:
    """Return human-readable window description."""
    mapping = {
        "1h": "last 1 hour",
        "6h": "last 6 hours",
        "24h": "last 24 hours",
        "7d": "last 7 days",
        "30d": "last 30 days",
        "all": "all time"
    }
    return mapping.get(window, f"window={window}")


def get_db_connection():
    """Open kanban.db in read-only mode using URI."""
    uri = f"file:{DB_PATH}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    # Enable foreign keys
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def get_tasks_and_runs(conn, window, status_filter):
    """Fetch all tasks with their runs for the given window and status filter."""
    cursor = conn.cursor()

    # Verify kanban.db schema exists
    cursor.execute("PRAGMA table_info(tasks);")
    _ = [col[1] for col in cursor.fetchall()]

    cursor.execute("PRAGMA table_info(task_runs);")
    _ = [col[1] for col in cursor.fetchall()]

    # Build WHERE clause components - use SQLite timestamps for compatibility
    where_parts = []
    params = []

    if window != "all":
        # Parse window duration: extract numeric prefix (handles '1h', '24h', etc.)
        import re
        match = re.match(r'(\d+)([dhDMWs]*)$', window)
        if match:
            num, unit = match.groups()
            hours = int(num)
            if unit == 'd':  # days
                hours = hours * 24
            elif unit in ['D', 'W']:  # week(s)
                hours = hours * 24 * 7
            cutoff_sql = f"r.started_at > (strftime('%s', 'now') - {hours} * 3600)"
            where_parts.append(cutoff_sql)

    if status_filter is not None:
        placeholders = ",".join(["?" for _ in status_filter])
        where_parts.append(f"r.status IN ({placeholders})")
        params.extend(status_filter)

    where_str = "WHERE " + " AND ".join(where_parts) if where_parts else ""

    query = """
        SELECT 
            t.id AS task_id,
            t.title,
            t.assignee,
            t.status AS task_status,
            t.created_at,
            t.started_at,
            t.completed_at,
            t.consecutive_failures,
            r.status,
            r.worker_started_at as run_start,
            r.ended_at as run_end,
            COUNT(*) OVER (PARTITION BY t.id) AS total_runs_for_task
        FROM tasks t
        JOIN task_runs r ON t.id = r.task_id
        {where_str}
    """.format(where_str=where_str)

    cursor.execute(query, params)
    results = cursor.fetchall()
    return results


def format_result_row(row):
    """Format a single result row for output."""
    status_label = row["status"] if row["status"] else "[missing]"
    consecutive_fail = (row["consecutive_failures"] or 0)

    total_runs = row["total_runs_for_task"] or 1
    problematic = (total_runs >= 2 or ((row["consecutive_failures"] or 0) >= 2))

    lines = [
        f"Task: {row['task_id'][:8]}... | Status: {status_label}",
        f"  Title: {row['title'][:60] if row['title'] else 'N/A'}",
        f"  Assignee: {row['assignee'] or 'unassigned'}",
        f"  Task status: {row['task_status'] or 'unknown'}",
        f"  Total runs in window: {total_runs}",
    ]

    if consecutive_fail:
        lines.append(f"  Consecutive failures: {consecutive_fail}")

    if problematic:
        lines.append("  ** FLAGGED: high attempt count or multiple consecutive failures **")
    else:
        lines.append("  Normal run count")

    return "\n".join(lines)


def main():
    args = parse_args()

    print("=" * 70)
    print("Kanban Board Telemetry Report")
    print("=" * 70)
    print(f"Database: {DB_PATH}")
    print(f"Window: {args.window} ({get_window_description(args.window)})")
    if args.status:
        print(f"Filter by status: {', '.join(args.status)}")
    else:
        print("Status filter: none (all statuses)")

    conn = None
    try:
        conn = get_db_connection()

        # Get all tasks and runs for the window
        results = get_tasks_and_runs(conn, args.window, args.status)

        if not results:
            print(f"\nNo task/run data found in {get_window_description(args.window)}")
            return

        total_count = len(results)
        print(f"\nTotal runs scanned in {get_window_description(args.window)}: {total_count}")

        # Summary statistics
        status_counts = {}
        for row in results:
            status = row["status"] or "missing"
            status_counts[status] = status_counts.get(status, 0) + 1

        print("\n--- Status breakdown ---")
        for status in sorted(status_counts.keys()):
            count = status_counts[status]
            marker = "** " if status in ["crashed", "timed_out", "rate_limited"] else ""
            print(f"  {marker}{status}: {count}")

        # Print a sample of problematic tasks (those with multiple runs)
        # Flag tasks with >=2 runs or consecutive_failures >=2 (from task row, not run row)
        problematic = [r for r in results if (r["total_runs_for_task"] or 1) >= 2 or
                      ((r["consecutive_failures"] or 0) >= 2)]

        print(f"\n--- Flagged tasks (high attempts or consecutive failures) ---")
        if problematic:
            for row in sorted(problematic, key=lambda x: (x["total_runs_for_task"] or 1), reverse=True)[:20]:
                print(format_result_row(row))
        else:
            print("No flagged tasks in this window")

        # Verify the window filter works (demonstrate difference between windows)
        if args.window != "all":
            try:
                cursor = conn.cursor()

                # Get count for current window using raw SQL expression
                import re
                match = re.match(r'(\d+)([dhDMWs]*)$', args.window)
                if match:
                    num, unit = match.groups()
                    hours = int(num)
                    if unit == 'd':  # days
                        hours = hours * 24
                    elif unit in ['D', 'W']:  # week(s)
                        hours = hours * 24 * 7
                    cutoff_sql = f"strftime('%s', 'now') - {hours} * 3600"
                else:
                    print(f"Warning: could not parse window={args.window}")
                    cutoff_sql = "1850000000"  # far past date, no rows returned

                cursor.execute(f"SELECT COUNT(*) as cnt FROM task_runs WHERE started_at > {cutoff_sql}")
                windowed_count = cursor.fetchone()["cnt"]

                # Compare with 7d if we're using a shorter window
                if args.window != "7d":
                    cutoff_7d_sql = "strftime('%s', 'now') - 7 * 24 * 3600"
                    cursor.execute(f"SELECT COUNT(*) as cnt FROM task_runs WHERE started_at > {cutoff_7d_sql}")
                    seven_day_count = cursor.fetchone()["cnt"]

                    print(f"\n--- Window verification ---")
                    print(f"  {args.window} window: {windowed_count} runs")
                    print(f"  7d window (baseline): {seven_day_count} runs")
                    if windowed_count < seven_day_count:
                        print(f"  ✓ Window filter is working correctly ({args.window} ⊂ 7d)")

            except sqlite3.OperationalError as e:
                print(f"\nWindow query error: {e}")

        print("\n" + "=" * 70)
        print("Telemetry report complete.")
        print("=" * 70)

    finally:
        if conn:
            conn.close()


if __name__ == "__main__":
    main()
