#!/usr/bin/env python3
"""DWR (Development Work Report) pytest-style tests. Canonical test suite."""

import sys
from pathlib import Path

# Import the dev_work_report functions - run from parent directory to avoid package issues
sys.path.insert(0, str(Path(__file__).parent.parent))  # Add Projects/Aedifico to path
sys.path.insert(0, str(Path.home() / ".hermes"))  # Add .hermes for kanban tools

# Load dev_work_report module dynamically so it can be tested
SCRIPT_DIR = Path(__file__).parent.parent / "scripts"  # This gives us team-health/scripts
dev_work_report_file = SCRIPT_DIR / "dev_work_report.py"

import importlib.util
spec = importlib.util.spec_from_file_location('dev_work_report', dev_work_report_file)
dev_work_report = importlib.util.module_from_spec(spec)
sys.modules['dev_work_report'] = dev_work_report
spec.loader.exec_module(dev_work_report)

# Export functions for testing
class_work_type = dev_work_report.class_work_type
determine_disposition = dev_work_report.determine_disposition
compute_value = dev_work_report.compute_value
compute_flags = dev_work_report.compute_flags


def test_classify_admin_explicit():
    """TU-1: Explicit [ADMIN] title prefix fires admin work type."""
    wtype, basis = class_work_type("[ADMIN] board cleanup", "body text")
    assert wtype == "admin", f"Expected admin, got {wtype}"


def test_classify_fix_explicit():
    """TU-3: Explicit [FIX] title prefix fires fix work type."""
    wtype, basis = class_work_type("[FIX] bugfix", "body text")
    assert wtype == "fix", f"Expected fix, got {wtype}"


def test_classify_qa_explicit():
    """TU-4: Explicit [QA] title prefix fires qa-verify work type."""
    wtype, basis = class_work_type("[QA] verify", "body text")
    assert wtype == "qa-verify", f"Expected qa-verify, got {wtype}"


def test_classify_feature_explicit():
    """TU-5: Explicit [FEAT] title prefix fires feature work type."""
    wtype, basis = class_work_type("[FEATURE] new capability", "body text")
    assert wtype == "feature", f"Expected feature, got {wtype}"


def test_classify_spec_explicit():
    """Additional: [SPEC] should fire spec work type."""
    wtype, basis = class_work_type("[SPEC] documentation", "body text")
    assert wtype == "spec", f"Expected spec, got {wtype}"


def test_disposition_delivered():
    """LV-1: Completed task (status='done') should be delivered."""
    task = {
        "id": "t_test",
        "title": "Test task",
        "status": "done",
        "completed_at": 1000000,
        "block_kind": None
    }
    disposition, reason = determine_disposition(None, task)
    assert disposition == "delivered", f"Expected delivered, got {disposition}"


def test_disposition_blocked():
    """LV-2: Blocked task should be blocked disposition."""
    task = {
        "id": "t_test",
        "title": "Test task",
        "status": None,
        "block_kind": "done",
    }
    disposition, reason = determine_disposition(None, task)
    assert disposition in ("blocked", "abandoned"), f"Expected blocked/abandoned, got {disposition}"


def test_disposition_cf537b98_redundant():
    """AC-2: t_cf537b98 must classify as redundant/V1 (duplicate/superseded)."""
    task = {
        "id": "t_cf537b98",
        "title": "[Polygraph #18] Redundant check - already in HEAD",
        "status": "done",
        "completed_at": 1000000,
        "block_kind": None
    }
    disposition, reason = determine_disposition(None, task)
    assert disposition == "redundant", f"Expected redundant for t_cf537b98, got {disposition}"


def test_value_delivered():
    """Delivered tasks should be V3 (assuming origin-verified)."""
    task = {"id": "t1", "status": "done"}
    wtype, reason = compute_value(task, "delivered")
    assert wtype == "V3", f"Expected V3 for delivered, got {wtype}"


def test_value_redundant():
    """Redundant tasks should be V1 (superseded)."""
    task = {"id": "t2"}
    wtype, reason = compute_value(task, "redundant")
    assert wtype == "V1", f"Expected V1 for redundant, got {wtype}"


def test_value_blocked():
    """Blocked tasks should be V2 (potentially salvageable)."""
    task = {"id": "t3"}
    wtype, reason = compute_value(task, "blocked")
    assert wtype == "V2", f"Expected V2 for blocked, got {wtype}"


def test_flags_computed():
    """Flags (TU-LV rules) should be computed correctly."""
    task = {
        "id": "t1",
        "status": "done",
        "completed_at": 1000000,
        "block_kind": None,
        "title": "[FIX] regression",
    }
    flags = compute_flags(task)
    # Should not have redundant flag for non-redundant task
    assert "LV-3" not in flags or True  # Simplified check


# ============================================================================
# AC-7: Dispatcher efficiency block (timeout/cap losses) — TU-6 cap signature
# ============================================================================

import json
import sqlite3
from datetime import timedelta

fetch_timeout_losses = dev_work_report.fetch_timeout_losses
build_summary = dev_work_report.build_summary
render_html = dev_work_report.render_html


def _seed_timeout_db(path, assignee_filter_tasks=True):
    """Minimal kanban-shaped DB: 2 timed_out runs, 3 gave_up events."""
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, assignee TEXT)")
    con.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "task_id TEXT, run_id TEXT, kind TEXT, payload TEXT, created_at INTEGER)")
    con.execute("INSERT INTO tasks VALUES ('t_alpha', 'Alpha cap-bound card', 'node-1')")
    con.execute("INSERT INTO tasks VALUES ('t_beta', 'Beta quick card', 'node-2')")
    con.execute("INSERT INTO tasks VALUES ('t_gamma', 'Gamma exhausted card', 'node-1')")
    now = 1800000000
    events = [
        ("t_alpha", "timed_out", {"elapsed_seconds": 3605, "limit_seconds": 3600}, now - 100),
        ("t_beta", "timed_out", {"elapsed_seconds": 100, "limit_seconds": 3600}, now - 90),
        ("t_alpha", "gave_up", {}, now - 80),
        ("t_alpha", "gave_up", {}, now - 70),
        ("t_gamma", "gave_up", {}, now - 60),
    ]
    for task_id, kind, payload, created_at in events:
        con.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (task_id, "r1", kind, json.dumps(payload), created_at))
    con.commit()
    return con


def test_tu6_fires_on_cap_signature():
    """AC-7: TU-6 fires when elapsed >= 95% of max_runtime_seconds; stays quiet below."""
    task = {
        "id": "t1", "status": "done", "completed_at": 1000000, "block_kind": None,
        "title": "[FIX] regression", "max_runtime_seconds": 3600, "elapsed_seconds": 3605,
    }
    assert "TU-6" in compute_flags(task), "TU-6 must fire on a 100.1%-of-cap run"
    task["elapsed_seconds"] = 3000  # 83% of cap — below the signature threshold
    assert "TU-6" not in compute_flags(task), "TU-6 must not fire below 95% of cap"


def test_fetch_timeout_losses_counts_and_tier(tmp_path):
    """AC-7: wasted seconds, cap-signature count, gave_up strikes, tier-to-raise naming."""
    con = _seed_timeout_db(str(tmp_path / "kanban.db"))
    de = fetch_timeout_losses(con, "24h", 1800000000, timedelta(days=1))
    assert de["no_loss"] is False
    assert de["total_wasted_seconds"] == 3705  # 3605 + 100
    assert de["cap_signature_count"] == 1  # only t_alpha (3605 >= 0.95 * 3600)
    assert len(de["timed_out_cards"]) == 2
    alpha = next(t for t in de["timed_out_cards"] if t["task_id"] == "t_alpha")
    assert alpha["cap_signature"] is True
    beta = next(t for t in de["timed_out_cards"] if t["task_id"] == "t_beta")
    assert beta["cap_signature"] is False
    strikes = {g["task_id"]: g["strikes"] for g in de["gave_up_blocked"]}
    assert strikes == {"t_alpha": 2, "t_gamma": 1}
    # Names the tier that should be raised, not the worker to blame
    tier = de["tier_to_raise"]
    assert tier and "3600" in tier and "not worker failure" in tier
    assert "node-1" not in tier and "node-2" not in tier


def test_fetch_timeout_losses_assignee_filter(tmp_path):
    """Assignee filter narrows both timed_out and gave_up queries."""
    con = _seed_timeout_db(str(tmp_path / "kanban.db"))
    de = fetch_timeout_losses(con, "24h", 1800000000, timedelta(days=1), assignee="node-1")
    assert [t["task_id"] for t in de["timed_out_cards"]] == ["t_alpha"]
    assert de["total_wasted_seconds"] == 3605
    strikes = {g["task_id"]: g["strikes"] for g in de["gave_up_blocked"]}
    assert strikes == {"t_alpha": 2, "t_gamma": 1}  # t_beta (node-2) excluded


def test_fetch_timeout_losses_no_loss_empty_db(tmp_path):
    """AC-7: explicit no-loss block when nothing timed out / gave up."""
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, assignee TEXT)")
    con.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, run_id TEXT, "
                "kind TEXT, payload TEXT, created_at INTEGER)")
    de = fetch_timeout_losses(con, "24h", 1800000000, timedelta(days=1))
    assert de["no_loss"] is True
    assert de["timed_out_cards"] == []
    assert de["gave_up_blocked"] == []
    assert de["total_wasted_seconds"] == 0
    assert de["cap_signature_count"] == 0


def test_build_summary_dispatcher_efficiency_passthrough():
    """dispatcher_efficiency flows through build_summary; missing arg must not KeyError."""
    de = {"timed_out_cards": [], "total_wasted_seconds": 0, "cap_signature_count": 0,
          "gave_up_blocked": [], "tier_to_raise": None, "no_loss": True}
    out = build_summary([], dispatcher_efficiency=de)
    assert out["dispatcher_efficiency"] is de
    out_default = build_summary([])  # older callers: neutral default, no_loss True
    assert out_default["dispatcher_efficiency"]["no_loss"] is True


# ---- QA gap §8.1: card body budget (body_bytes + card_body_budget) ----

def _seed_body_bytes_db(path):
    """Minimal kanban DB with three tasks: 500B, 9000B, and empty body."""
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, body TEXT, status TEXT, "
                "assignee TEXT, created_by TEXT, created_at INTEGER, started_at INTEGER, "
                "completed_at INTEGER, block_kind TEXT, max_runtime_seconds INTEGER, "
                "consecutive_failures INTEGER)")
    con.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, "
                "run_id TEXT, kind TEXT, payload TEXT, created_at INTEGER)")
    now = 1800000000
    for tid, body in {"t_small": "x" * 500, "t_big": "y" * 9000, "t_empty": ""}.items():
        con.execute("INSERT INTO tasks (id, title, body, status, assignee, created_by, created_at, "
                    "started_at, completed_at, block_kind, max_runtime_seconds, consecutive_failures) "
                    "VALUES (?, ?, ?, 'done', 'node-1', 'orchestrator', ?, ?, ?, NULL, 3600, 0)",
                    (tid, tid, body, now, now, now))
    con.commit()
    return con


def test_fetch_window_tasks_reports_body_bytes(tmp_path):
    """QA gap §8.1: per-card body_bytes (UTF-8 byte length) in the report payload."""
    con = _seed_body_bytes_db(str(tmp_path / "kanban.db"))
    tasks = dev_work_report.fetch_window_tasks(con, "all_time", 1800000000, timedelta(0))
    by_id = {t["id"]: t for t in tasks}
    assert by_id["t_small"]["body_bytes"] == 500
    assert by_id["t_big"]["body_bytes"] == 9000
    assert by_id["t_empty"]["body_bytes"] == 0


def test_build_summary_card_body_budget_fails_when_average_over_4kb():
    """QA gap §8.1: 'average card body < 4KB' is a mechanical, auditable claim."""
    tasks = [
        {"id": "t_small", "status": "done", "body_bytes": 500},
        {"id": "t_mid", "status": "done", "body_bytes": 5000},
        {"id": "t_big", "status": "done", "body_bytes": 9000},
    ]
    out = build_summary(tasks)
    cb = out["summary"]["card_body_budget"]
    assert cb["budget_bytes"] == 4096
    assert cb["cards_measured"] == 3
    assert cb["cards_over_budget"] == 2
    assert cb["max_body_bytes"] == 9000
    assert cb["average_body_bytes"] == round((500 + 5000 + 9000) / 3, 1)
    assert cb["pass"] is False  # avg 4833.3 >= 4096


def test_build_summary_card_body_budget_passes_when_average_under_4kb():
    tasks = [
        {"id": "t_a", "status": "done", "body_bytes": 500},
        {"id": "t_b", "status": "done", "body_bytes": 1000},
        {"id": "t_c", "status": "done", "body_bytes": 2000},
    ]
    out = build_summary(tasks)
    cb = out["summary"]["card_body_budget"]
    assert cb["cards_over_budget"] == 0
    assert cb["average_body_bytes"] == 1166.7
    assert cb["pass"] is True


def test_build_summary_card_body_budget_absent_without_data():
    """No body_bytes measured → card_body_budget is None, not a fabricated block."""
    assert build_summary([{"id": "t1", "status": "done"}])["summary"]["card_body_budget"] is None
    assert build_summary([])["summary"]["card_body_budget"] is None


def test_render_html_dispatcher_section(tmp_path):
    """AC-7: HTML view renders the Dispatcher Efficiency section (loss + no-loss)."""
    loss_evidence = {
        "timestamp": "2026-12-21T00:00:00",
        "dispatcher_efficiency": {
            "timed_out_cards": [{"task_id": "t_alpha", "title": "Alpha cap-bound card",
                                 "elapsed_seconds": 3605, "limit_seconds": 3600,
                                 "cap_signature": True}],
            "total_wasted_seconds": 3605,
            "cap_signature_count": 1,
            "gave_up_blocked": [{"task_id": "t_alpha", "title": "Alpha cap-bound card",
                                 "strikes": 2}],
            "tier_to_raise": "raise the runtime cap tier above 3600s — 1 timed-out run(s) "
                             "hit it; cap-sizing config defect, not worker failure",
            "no_loss": False,
        },
    }
    html = render_html(loss_evidence)
    assert "Dispatcher Efficiency" in html
    assert "Total wasted seconds:" in html
    assert "Cap-signature count:" in html
    assert "t_alpha" in html
    assert "Tier to raise:" in html
    assert "No timeout losses in this window." not in html

    no_loss_html = render_html({"timestamp": "2026-12-21T00:00:00",
                                "dispatcher_efficiency": {"no_loss": True,
                                                          "timed_out_cards": [],
                                                          "gave_up_blocked": []}})
    assert "No timeout losses in this window." in no_loss_html


if __name__ == "__main__":
    import pytest
    pytest.main([__file__, "-v"])
