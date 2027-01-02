"""Tests for qa_gate.py judgment. Board writes are not applied."""
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "qa_gate.py"


def run_gate(tmp_path, text: str):
    handoff = tmp_path / "handoff.txt"
    handoff.write_text(text, encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--handoff", str(handoff),
         "--repo", "BuboTheWise/Aedifico", "--issue", "25", "--parent", "t_qa"],
        capture_output=True, text=True,
    )


def test_failing_tests_send_back(tmp_path):
    proc = run_gate(tmp_path, "426 passed, 26 failed\nQA ACCEPT\n")
    assert proc.returncode == 1
    assert "send_back" in proc.stdout
    assert "failing tests" in proc.stdout


def test_no_evidence_send_back(tmp_path):
    proc = run_gate(tmp_path, "looks good, QA ACCEPT\n")
    assert proc.returncode == 1
    assert "no recorded test evidence" in proc.stdout


def test_clean_accept(tmp_path):
    proc = run_gate(tmp_path, "pytest: 12 passed\nexit_status: 0\nQA ACCEPT\n")
    assert proc.returncode == 0
    assert proc.stdout.startswith("accept:")
