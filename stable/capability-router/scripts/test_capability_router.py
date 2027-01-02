#!/usr/bin/env python3
"""Unit tests for capability_router eligibility gate and config weights."""

import json
import sqlite3
import tempfile
from pathlib import Path
from typing import TypedDict, Any

# Import from the parent directory so imports resolve correctly
import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from capability_router import (
    compute_capability_score,
    rank_pool,
    load_evidence,
    main,
)


def make_evidence(profile: str, status: str = "green", green_count: int = 1, yellow_count: int = 0, red_count: int = 0, completion_ratio: float | None = None) -> dict[str, Any]:
    """Create a mock evidence file for testing."""
    metrics = {}
    # Ensure we have the right counts
    for i in range(green_count):
        key = f"task_{i}"
        if i < green_count:
            metrics[key] = "green"
    for i in range(yellow_count):
        key = f"task_{yellow_count + len(metrics)}"
        metrics[key] = "yellow"
    for i in range(red_count):
        key = f"task_{yellow_count + red_count + green_count + len(metrics)}"
        metrics[key] = "red"
    
    return {
        "status": status,
        "metrics": metrics,
    }


def make_evidence_no_score(profile: str) -> dict[str, Any]:
    """Create evidence without a score field (to test fallback behavior)."""
    return {
        "status": "green",
        "completion": 0.5,
        "delivery": 1.0,
        # No 'score' key intentionally
    }


def test_compute_capability_score_with_weights():
    """Test that weights from config are used and can be overridden."""
    ev = make_evidence("node-1", status="green", green_count=3, yellow_count=1)
    
    # Test with default weights (0.7, 0.3)
    completion, delivery, score = compute_capability_score(ev, weights=(0.7, 0.3))
    assert abs(completion - 0.75) < 0.001, f"Expected completion=0.75, got {completion}"
    assert delivery == 1.0, f"Expected delivery=1.0, got {delivery}"
    expected_score = 0.7 * 0.75 + 0.3 * 1.0
    assert abs(score - expected_score) < 0.001, f"Expected score={expected_score}, got {score}"
    
    # Test with alternative weights
    completion2, delivery2, score2 = compute_capability_score(ev, weights=(0.5, 0.5))
    expected_score2 = 0.5 * 0.75 + 0.5 * 1.0
    assert abs(score2 - expected_score2) < 0.001, f"Expected score={expected_score2}, got {score2}"
    
    print("✓ test_compute_capability_score_with_weights PASSED")


def test_compute_capability_score_zero_evidence():
    """Test that zero evidence returns default values."""
    ev = {}  # Empty evidence
    c, d, s = compute_capability_score(ev)
    assert c == 0.0, f"Expected completion=0.0 for zero evidence, got {c}"
    assert d == 0.0, f"Expected delivery=0.0 for zero evidence, got {d}"
    assert s == 0.0, f"Expected score=0.0 for zero evidence, got {s}"
    
    print("✓ test_compute_capability_score_zero_evidence PASSED")


def test_rank_pool_with_qualified_members():
    """Test ranking when some members are qualified and some are not."""
    pool = ["node-1", "gpu-host", "node-2"]
    
    # Create states with scores above and below threshold (0.6)
    states = {
        "node-1": {"idle": True, "load": 0, "score": 0.75},  # Qualified, idle
        "gpu-host": {"idle": False, "load": 2, "score": 0.5},  # Unqualified (below threshold)
        "node-2": {"idle": True, "load": 1, "score": 0.65},  # Qualified, idle with higher load
    }
    
    ranked, gate_applied = rank_pool(pool, states, 0.6)
    
    assert gate_applied == True, f"Gate should always be applied, got {gate_applied}"
    assert len(ranked) == 3, f"Expected 3 members in ranking, got {len(ranked)}"
    
    # First member should be the idle qualified one with lowest load
    assert ranked[0]["member"] == "node-1", f"Expected 'node-1' first (idle=1, score=0.75), got {ranked[0]['member']}"
    assert ranked[0]["qualified"] == True
    assert ranked[0]["idle"] == True
    
    # Second member should be the next qualified one
    assert ranked[1]["member"] == "node-2", f"Expected 'node-2' second, got {ranked[1]['member']}"
    assert ranked[1]["qualified"] == True
    assert ranked[1]["idle"] == True
    
    # Third member should be the unqualified one
    assert ranked[2]["member"] == "gpu-host", f"Expected 'gpu-host' last, got {ranked[2]['member']}"
    assert ranked[2]["qualified"] == False
    
    print("✓ test_rank_pool_with_qualified_members PASSED")


def test_rank_pool_all_unqualified():
    """Test fallback behavior when ALL pool members are unqualified."""
    pool = ["node-1", "gpu-host"]
    
    # All scores below threshold
    states = {
        "node-1": {"idle": True, "load": 0, "score": 0.5},  # Unqualified
        "gpu-host": {"idle": False, "load": 1, "score": 0.4},  # Unqualified
    }
    
    ranked, gate_applied = rank_pool(pool, states, 0.6)
    
    assert gate_applied == True
    assert all(not r["qualified"] for r in ranked), "All members should be unqualified"
    
    # All members are still included, sorted by idle then load
    assert ranked[0]["member"] == "node-1", "Idle member with lowest load should come first even if unqualified"
    assert ranked[0]["idle"] == True
    
    print("✓ test_rank_pool_all_unqualified PASSED")


def test_rank_pool_mixed_idle_qualified():
    """Test ranking with both qualified and idle considerations."""
    pool = ["node-1", "gpu-host"]
    
    states = {
        "node-1": {"idle": False, "load": 5, "score": 0.75},  # Qualified but busy
        "gpu-host": {"idle": True, "load": 0, "score": 0.8},  # Qualified and idle
    }
    
    ranked, gate_applied = rank_pool(pool, states, 0.6)
    
    assert gate_applied == True
    
    # Both are qualified (score >= threshold), so idle should come first regardless of load
    assert ranked[0]["member"] == "gpu-host", f"Expected 'gpu-host' (idle=1, score=0.8 >= 0.6) first, got {ranked[0]['member']}"
    assert ranked[0]["qualified"] == True
    
    print("✓ test_rank_pool_mixed_idle_qualified PASSED")


def test_rank_pool_with_zero_score():
    """Test that members with zero evidence (score=0.0) are handled correctly."""
    pool = ["node-1", "gpu-host"]
    
    states = {
        "node-1": {"idle": True, "load": 0, "score": 0.0},  # No evidence
        "gpu-host": {"idle": False, "load": 1, "score": 0.0},  # No evidence
    }
    
    ranked, gate_applied = rank_pool(pool, states, 0.6)
    
    assert gate_applied == True
    assert all(not r["qualified"] for r in ranked), "All members with score=0 should be unqualified"
    
    # With zero scores, idle preference still matters
    assert ranked[0]["member"] == "node-1", f"Expected 'node-1' (idle) first when both have score=0, got {ranked[0]['member']}"
    
    print("✓ test_rank_pool_with_zero_score PASSED")


def test_rank_pool_power_class_tie_break():
    """QRP: tied idle+qualified members resolve to the lowest power class."""
    pool = ["node-1", "gpu-host", "node-2"]

    states = {
        "node-1": {"idle": True, "load": 0, "score": 0.8},
        "gpu-host": {"idle": True, "load": 0, "score": 0.8},
        "node-2": {"idle": True, "load": 0, "score": 0.8},
    }

    # All tied on (qualified, idle, load) -> power class decides.
    power_classes = {"node-1": 1, "gpu-host": 1, "node-2": 0}
    ranked, gate_applied = rank_pool(pool, states, 0.6, power_classes=power_classes)

    assert gate_applied == True
    assert ranked[0]["member"] == "node-2", f"Lowest power class should win the tie, got {ranked[0]['member']}"
    # Equal-class members keep roster order between them (stability fallback)
    assert [r["member"] for r in ranked[1:]] == ["node-1", "gpu-host"]
    # power_class is recorded per ranked member (decision log field)
    assert [r["power_class"] for r in ranked] == [0, 1, 1]

    print("✓ test_rank_pool_power_class_tie_break PASSED")


def test_rank_pool_power_class_equal_preserves_pool_order():
    """Config default keeps current behavior when all power classes are equal."""
    pool = ["node-1", "gpu-host", "node-2"]

    states = {
        "node-1": {"idle": True, "load": 0, "score": 0.8},
        "gpu-host": {"idle": True, "load": 0, "score": 0.8},
        "node-2": {"idle": True, "load": 0, "score": 0.8},
    }

    # No power_classes supplied at all -> roster order unchanged
    ranked, _ = rank_pool(pool, states, 0.6)
    assert [r["member"] for r in ranked] == pool, f"Expected pool order, got {[r['member'] for r in ranked]}"
    assert [r["power_class"] for r in ranked] == [0, 0, 0]

    # Explicit all-equal map -> roster order unchanged
    ranked2, _ = rank_pool(pool, states, 0.6, power_classes={"node-1": 0, "gpu-host": 0, "node-2": 0})
    assert [r["member"] for r in ranked2] == pool

    print("✓ test_rank_pool_power_class_equal_preserves_pool_order PASSED")


def test_rank_pool_power_class_is_tie_breaker_only():
    """QRP class must not override idle/load: an idle class-1 beats a busy class-0."""
    pool = ["node-1", "node-2"]

    states = {
        "node-1": {"idle": False, "load": 3, "score": 0.9},   # class 0 but busy
        "node-2": {"idle": True, "load": 0, "score": 0.8},   # class 1 but idle
    }

    ranked, _ = rank_pool(pool, states, 0.6, power_classes={"node-1": 0, "node-2": 1})
    assert ranked[0]["member"] == "node-2", f"Idle/load must outrank power class; got {ranked[0]['member']}"

    print("✓ test_rank_pool_power_class_is_tie_breaker_only PASSED")



# ---------------------------------------------------------------------------
# main() integration tests (D2): end-to-end over a hermetic temp env.
#
# Each test builds an isolated environment (temp evidence dir, temp kanban.db,
# temp profile dir, temp team config) and drives main() through it via sys.argv,
# so no test reads or mutates the real ~/.hermes state.
# ---------------------------------------------------------------------------

def _hermetic_env(status_node_1: str = "green", status_gpu_host: str = "green",
                  task_status: str = "ready", assignee: str | None = None):
    """Build an isolated env for main(). Returns (tmpdir, ev_dir, prof_dir, db, cfg)."""
    tmpdir = Path(tempfile.mkdtemp(prefix="caprouter_"))
    ev_dir = tmpdir / "evidence"
    ev_dir.mkdir()
    prof_dir = tmpdir / "profiles"
    for p in ("node-1", "gpu-host"):
        (prof_dir / p / "state").mkdir(parents=True)

    # Evidence files must carry the "result" wrapper for load_evidence().
    for p, st in (("node-1", status_node_1), ("gpu-host", status_gpu_host)):
        payload = {"result": {"status": st, "metrics": {"task_0": st}}}
        (ev_dir / f"capability-{p}-2026-12-23.json").write_text(json.dumps(payload))

    # Create state.db for each profile so compute_pool_states() doesn't error
    for p in ("node-1", "gpu-host"):
        state_path = prof_dir / p / "state" / "state.db"
        conn = sqlite3.connect(str(state_path))
        conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, assignee TEXT)")
        conn.execute(f"INSERT INTO tasks VALUES ('{p}', '{p}', NULL)")
        conn.commit()
        conn.close()

    db = tmpdir / "kanban.db"
    con = sqlite3.connect(str(db))
    con.execute(
        "CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT, status TEXT, "
        "assignee TEXT, priority INTEGER DEFAULT 0, created_at INTEGER DEFAULT 0)"
    )
    con.execute(
        "CREATE TABLE task_events (task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER)"
    )
    con.execute(
        "INSERT INTO tasks (id, title, status, assignee, priority, created_at) "
        "VALUES (1, 'integration-card', ?, ?, 1, 0)",
        (task_status, assignee),
    )
    con.commit()
    con.close()

    cfg = tmpdir / "profiling.json"
    cfg.write_text(json.dumps({
        "profiles": ["node-1", "gpu-host"],
        "routing_pool_rules": {"dev_work": ["node-1", "gpu-host"]},
        "threshold": 0.6,
        "weights": {"completion": 0.7, "delivery": 0.3},
    }))
    return tmpdir, ev_dir, prof_dir, db, cfg


def _run_main(extra_args: list[str], ev_dir: Path, prof_dir: Path, db: Path, cfg: Path):
    """Drive main() through a hermetic env; returns its int code (or SystemExit code)."""
    argv = (
        ["capability_router.py", "--assign",
         "--evidence-dir", str(ev_dir),
         "--profile-dir", str(prof_dir),
         "--team-config", str(cfg),
         "--db", str(db)]
        + list(extra_args)
    )
    sys.argv = argv
    try:
        return main()
    except SystemExit as e:
        return e.code


def _card_assignee(db: Path, task_id: int = 1) -> str | None:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    row = con.execute("SELECT assignee FROM tasks WHERE id = ?", (task_id,)).fetchone()
    con.close()
    return (row[0] or "").strip() or None


def _decision_lines(ev_dir: Path) -> list[dict]:
    path = ev_dir / "capability-router" / "routing-decisions.jsonl"
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(json.loads(line))
    return out


def test_main_integration_qualified():
    """Qualified pool member -> card assigned, exactly one ASSIGN decision logged."""
    tmpdir, ev_dir, prof_dir, db, cfg = _hermetic_env("green", "green", "ready", None)
    code = _run_main([], ev_dir, prof_dir, db, cfg)
    assert code == 0, f"main() returned {code}"
    # The unassigned ready card was routed to a qualified pool member.
    assert _card_assignee(db) in ("node-1", "gpu-host"), \
        f"expected card assigned to node-1/gpu-host, got {_card_assignee(db)!r}"
    lines = _decision_lines(ev_dir)
    assert len(lines) == 1, f"expected exactly 1 decision line, got {len(lines)}"
    assert lines[0]["tag"] == "ASSIGN", f"expected tag ASSIGN, got {lines[0].get('tag')!r}"


def test_main_integration_unqualified_fallback():
    """All members unqualified -> D4 idle-pick fallback, exactly one decision logged."""
    tmpdir, ev_dir, prof_dir, db, cfg = _hermetic_env("red", "red", "ready", None)
    code = _run_main([], ev_dir, prof_dir, db, cfg)
    assert code == 0, f"main() returned {code}"
    lines = _decision_lines(ev_dir)
    assert len(lines) == 1, f"expected exactly 1 decision line, got {len(lines)}"
    assert lines[0]["tag"] in ("UNQUALIFIED_POOL_IDLE_PICK", "UNQUALIFIED_POOL"), \
        f"expected an UNQUALIFIED_POOL* tag, got {lines[0].get('tag')!r}"


def test_main_integration_preview():
    """--dry-run -> PREVIEW decision logged and the board is NOT mutated."""
    tmpdir, ev_dir, prof_dir, db, cfg = _hermetic_env("green", "green", "ready", None)
    code = _run_main(["--dry-run"], ev_dir, prof_dir, db, cfg)
    assert code == 0, f"main() returned {code}"
    # Dry-run must not write an assignee to the board.
    assert _card_assignee(db) is None, \
        f"expected no board mutation in dry-run, got assignee {_card_assignee(db)!r}"
    lines = _decision_lines(ev_dir)
    assert len(lines) == 1, f"expected exactly 1 decision line, got {len(lines)}"
    assert lines[0]["tag"] == "PREVIEW", f"expected tag PREVIEW, got {lines[0].get('tag')!r}"
    assert lines[0].get("member") in ("node-1", "gpu-host"), \
        "preview should name the would-be assignee"


def test_decision_log_writes():
    """D1: one applied decision produces EXACTLY ONE routing-decisions.jsonl line."""
    tmpdir, ev_dir, prof_dir, db, cfg = _hermetic_env("green", "green", "ready", None)
    code = _run_main([], ev_dir, prof_dir, db, cfg)
    assert code == 0, f"main() returned {code}"
    path = ev_dir / "capability-router" / "routing-decisions.jsonl"
    assert path.exists(), "routing-decisions.jsonl was not created"
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 1, \
        f"D1 double-logging: expected 1 line for 1 decision, got {len(lines)}"
    entry = json.loads(lines[0])
    assert entry.get("tag") == "ASSIGN"
    assert entry.get("task_id") == 1


def test_dry_run_no_mutation():
    """--dry-run must never assign (board untouched), regardless of qualification."""
    tmpdir, ev_dir, prof_dir, db, cfg = _hermetic_env("green", "green", "ready", None)
    code = _run_main(["--dry-run"], ev_dir, prof_dir, db, cfg)
    assert code == 0, f"main() returned {code}"
    assert _card_assignee(db) is None, "dry-run mutated the board"


if __name__ == "__main__":
    tests = [
        test_compute_capability_score_with_weights,
        test_compute_capability_score_zero_evidence,
        test_rank_pool_with_qualified_members,
        test_rank_pool_all_unqualified,
        test_rank_pool_mixed_idle_qualified,
        test_rank_pool_with_zero_score,
        test_rank_pool_power_class_tie_break,
        test_rank_pool_power_class_equal_preserves_pool_order,
        test_rank_pool_power_class_is_tie_breaker_only,
        test_main_integration_qualified,
        test_main_integration_unqualified_fallback,
        test_main_integration_preview,
        test_decision_log_writes,
        test_dry_run_no_mutation,
    ]
    failures = 0
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
        except AssertionError as e:
            failures += 1
            print(f"  FAIL  {t.__name__}: {e}")
        except Exception as e:
            failures += 1
            print(f"  ERROR {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failures}/{len(tests)} passed")
    raise SystemExit(1 if failures else 0)
