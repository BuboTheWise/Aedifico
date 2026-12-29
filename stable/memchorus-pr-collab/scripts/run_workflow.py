#!/usr/bin/env python3
"""
memchorus-pr-collab Workflow Orchestrator

Handles the daily loop for MemChorus QA, PR Monitoring, and MemPalace Issue triage.
Designed to be called by a Hermes Cron Job, one phase per job:

  run_workflow.py --phase memchorus_qa      # Phase 1 (memchorus-pr-intake)
  run_workflow.py --phase pr_monitor        # Phase 2 (memchorus-pr-response)
  run_workflow.py --phase mempalace_triage  # Phase 3 (memchorus-pr-triage)

Each phase has its own 12-hour lock (workflow_<phase>.lock). Running one phase
per session keeps each session's context bounded — the legacy full sequential
run (all 3 phases in one session, 55+ API calls) overflowed the 65,536-token
context window. Without --phase, the phase recorded in state.json is run
(legacy fallback, preserves agent-driven state advancement).
"""

import argparse
import subprocess
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

def _load_profile_mapper():
    import importlib.util
    from pathlib import Path as _Path
    candidates = [p / "aedifico_profiles.py" for p in _Path(__file__).resolve().parents]
    candidates.append(_Path.home() / "Projects" / "Aedifico" / "aedifico_profiles.py")
    for candidate in candidates:
        if candidate.is_file():
            spec = importlib.util.spec_from_file_location("_aedifico_profiles", candidate)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    return None

_profile_mapper = _load_profile_mapper()

def _profile(alias):
    return _profile_mapper.profile(alias) if _profile_mapper else alias


# State file location (shared with the cron job's workspace)
STATE_FILE = Path(__file__).parent / "state.json"

# Phase-scoped locks: each phase gets its own 12-hour TTL lock file so a single
# phase can run in a bounded session. The legacy full sequential run (all 3
# phases in one session, 55+ API calls) overflowed the 65,536-token context
# window — splitting by phase keeps each session small.
PHASES = ["memchorus_qa", "pr_monitor", "mempalace_triage"]
LOCK_TTL_SECONDS = 43200  # 12 hours (per-phase)


def lock_file_for(phase: str) -> Path:
    """Per-phase lock file: workflow_<phase>.lock."""
    return Path(__file__).parent / f"workflow_{phase}.lock"


# Configuration
MEMCHORUS_GIT_URL = "github.com/BuboTheWise/MemChorus"
MONITORED_PR_REPOS: list = ["MemPalace/mempalace"]  # only third-party repo where BuboTheWise has open PRs; verify via gh search prs; never add repos we don't contribute to (ollama/ollama + huggingface/transformers purged 2026-12-13)
TARGET_AGENTS = [_profile(n) for n in ("node-1", "gpu-host")]

class StateManager:
    def __init__(self, phase: str = "memchorus_qa"):
        self.phase = phase
        self.state = {
            "current_phase": "memchorus_qa",
            "last_run": None,
            "issues": [], # List of GH issue numbers being tracked
            "qa_passes": [], # Log of successful QA runs
            "broadcast_sent": False,
            "lock_until": None
        }
        self.load()

    def load(self):
        if STATE_FILE.exists():
            with open(STATE_FILE) as f:
                self.state = json.load(f)
    
    def save(self):
        self.state["last_run"] = datetime.now(timezone.utc).isoformat()
        with open(STATE_FILE, "w") as f:
            json.dump(self.state, f, indent=2)

    def is_locked(self, phase: str):
        """Check if the given phase is locked (12-hour TTL)."""
        lock_file = lock_file_for(phase)
        if not lock_file.exists():
            return False
        try:
            with open(lock_file) as f:
                lock_time = datetime.fromisoformat(f.read())
                if (datetime.now(timezone.utc) - lock_time).total_seconds() < LOCK_TTL_SECONDS:
                    return True
        except Exception:
            pass
        return False

    def acquire_lock(self, phase: str):
        """Stamp the phase's lock file (12-hour TTL, checked by timestamp not PID)."""
        with open(lock_file_for(phase), "w") as f:
            f.write(datetime.now(timezone.utc).isoformat())

def run_command(cmd, **kwargs):
    """Helper to run CLI commands."""
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=True, **kwargs)
        return result.stdout
    except subprocess.CalledProcessError as e:
        print(f"Command failed ({cmd}): {e.stderr}")
        return None

def get_open_tasks(status="running", assignee=None):
    """Delegate Kanban checks via the Hermes prompt context."""
    # This function doesn't execute tools directly; it instructs the Agent
    # to perform the check. We print a structured "Agenda Item" instead.
    pass

def main():
    parser = argparse.ArgumentParser(
        description="memchorus-pr-collab Workflow Orchestrator (single-phase runner)")
    parser.add_argument(
        "--phase",
        choices=PHASES,
        default=None,
        help="Run only this phase (bypasses state.json current_phase). "
             "Without this flag, the phase recorded in state.json is used "
             "(legacy fallback).")
    args = parser.parse_args()

    state = StateManager(phase=args.phase or "memchorus_qa")
    if args.phase:
        phase = args.phase
    else:
        # Fallback (legacy job): run the phase recorded in state.json
        phase = state.state.get("current_phase", "memchorus_qa")
        state.phase = phase

    # Validate: unknown phase resets to memchorus_qa (matches legacy behavior)
    if phase not in PHASES:
        print(f">> Unknown phase '{phase}'. Resetting to memchorus_qa.")
        phase = "memchorus_qa"
        state.phase = phase
        state.state["current_phase"] = "memchorus_qa"
        state.save()

    # Phase-scoped 12-hour lock check
    if state.is_locked(phase):
        print(f">> WORKFLOW SKIP: Phase '{phase}' is still running (locked, 12h TTL). Skipping this tick.")
        return

    state.acquire_lock(phase)
    print(f">> STARTING PHASE '{phase}' at {datetime.now(timezone.utc).isoformat()}")

    if phase == "memchorus_qa":
        handle_memchorus_qa(state)
    elif phase == "pr_monitor":
        handle_pr_monitor(state)
    else:  # mempalace_triage
        handle_mempalace_triage(state)

def handle_memchorus_qa(state):
    """Phase 1: Install, Test, and Verify MemChorus."""
    
    # --- Step 1: Check Kanban for active dev tasks related to MemChorus ---
    print(">> ACTION REQUIRED: Check Kanban board for tasks assigned to @node-1 or @gpu-host involving 'MemChorus'.")
    print("   - If any are still in 'running' or 'ready': STOP and report status. Do not proceed.")
    print("   - If all MemChorus dev tasks are 'done': Proceed to Step 2.")

    # --- Step 2: Fresh Install from GitHub ---
    print("\n>> ACTION REQUIRED: Execute the following to install fresh MemChorus:")
    print(f"   `pip install memchorus@{MEMCHORUS_GIT_URL}`")
    print("   - Verify version update via `pip show memchorus`.")

    # --- Step 3: Run Test Harness (Natural Language) ---
    print("\n>> ACTION REQUIRED: Execute the MemChorus Test Harness.")
    print("   - Use a natural-language test prompt that exercises installed features end-to-end.")
    print("   - Reference the `QA Harness` documentation found in the MemChorus project root or installed docs.")

    # --- Step 4: Memory Injection Verification (The "Sanka" Check) ---
    print("\n>> MEMORY INJECTION CHECK:")
    print("   Verify that your current context was FORCED by MemChorus to include:")
    print("   - This workflow's status and history.")
    print("   - The specific MemChorus QA testing procedures you should be following.")
    print("   - Relevant cross-session context regarding our project architecture.")
    print("   - If these items are NOT in your active memory, FAIL the test and file an issue.")

    # --- Step 4: Bug Triage — scan MemChorus GitHub issues and decompose actionable ones ---
    print("\n>> STEP 4: MEMCHORUS ISSUE TRIAGE")
    triage_memchorus_issues()
    
    # --- Step 5: Update State ---
    print("\n>> STATE UPDATE:")
    print("   If QA passed and Memory Check passed:")
    print("   - Change state to 'pr_monitor' and save state.json")
    print("   - Report success here so the workflow can proceed.")
    
    # Save lock so we don't loop forever in one turn, but allow resumption
    state.save()

def handle_pr_monitor(state):
    """Phase 2: Monitor external PRs."""
    
    # --- Step 1: Scan Open PRs ---
    print(">> ACTION REQUIRED: Scan for comments on our open PRs in:")
    for repo in MONITORED_PR_REPOS:
        print(f"   - {repo}")
    print("   Use `gh` CLI to list PRs created by us and check recent comments.")

    # --- Step 2: Reply or Decompose ---
    print("\n>> ACTION REQUIRED:")
    print("- For 'Nit' / 'Praise' / 'Question' comments: Draft a professional response with full ownership.")
    print("- For comments indicating bugs/flaws:")
    print("   1. Decompose the fix onto our Kanban board (Atomic Task).")
    print("   2. Wait for @node-1/@gpu-host to finish dev/QA/Merge.")
    print("   3. Once merged: Reply professionally on the PR confirming the fix.")

    # --- Step 3: Update State ---
    print("\n>> STATE UPDATE:")
    print("   If all PR comments are handled (or no new actionable items):")
    print("   - Change state to 'mempalace_triage' and save state.json")

def handle_mempalace_triage(state):
    """Phase 3: Triage MemPalace issues."""

    # --- Step 0: Contributing-Guidelines Gate (NEW) ---
    print("\n>> CONTRIBUTING-GUIDELINES GATE:")
    print("   For every PR you open on a third-party repo, you MUST:")
    print("   1. Fetch the repo's CONTRIBUTING.md / CONTRIBUTING.rst (gh api repos/{owner}/{repo}/readme?path=CONTRIBUTING.md)")
    print("   2. Match their conventions exactly: commit style, PR template fields, branch naming.")
    print("   3. Pass ALL their local CI/linting/style checks BEFORE opening the PR — never submit untested work.")
    print("   4. Document in your PR body how you satisfied their contributing requirements (checklist of applied rules).")
    print("   This is non-negotiable: throwing unvetted code over the wall burns political capital and signals carelessness.")

    # --- Step 1: Evaluate Issues ---
    print("\n>> ACTION REQUIRED: Analyze open MemPalace issues.")
    print("   - Filter for issues affecting our architecture (Wings, Rooms, Tunnels, etc.).")
    print("   - Prioritize blocking bugs or architectural misalignments.")
    
    # Also triage MemChorus issues in this phase as per cron prompt Phase 3 requirement
    print("\n>> MEMCHORUS ISSUE TRIAGE (Phase 3):")
    triage_memchorus_issues()

    # --- Step 2: Select and Decompose ---
    print("\n>> ACTION REQUIRED:")
    print("- Select the highest-impact issue.")
    print("- Decompose the work onto our Kanban board using standard development process (Spec -> QA -> Dev -> Merge).")
    print("- Note: We submit PRs, we do not merge 3rd party repos ourselves.")

    # --- Step 3: Finalize ---
    print("\n>> FINALIZE:")
    print("   If a task is created: Set broadcast_sent=false and save state. Next run resumes here to check dev progress.")
    print("   If NO MemPalace issues affect us: Reset cycle (memchorus_qa) and handle broadcasts.")

def triage_memchorus_issues():
    """Scan open MemChorus GitHub issues and output kanban task creation instructions.
    
    Called from Phase 1 Step 4 and Phase 3 to decompose actionable issues
    into Kanban tasks. Must be called by the cron agent, not executed directly.
    """
    import urllib.request
    
    print("\n>> MEMCHORUS ISSUE TRIAGE:")
    try:
        url = "https://api.github.com/repos/BuboTheWise/MemChorus/issues?state=open&per_page=100"
        req = urllib.request.Request(url, headers={"Accept": "application/vnd.github.v3+json"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            issues = json.loads(resp.read().decode())
        
        if not issues:
            print("   No open MemChorus issues found.")
            return
    
        actionable = 0
        for issue in issues:
            body_preview = (issue.get("body") or "")[:250].replace("\n", " ").strip()
            labels = [l["name"] for l in issue.get("labels", [])]
            is_actionable = any(
                t in body_preview.lower() or t in " ".join(labels).lower()
                for t in ["bug", "critical", "data", "install", "deploy", "config", "failure", "leak", "gap"]
            )
            # Also flag as actionable if it has 'bug' label
            if "bug" in labels:
                is_actionable = True
            
            print(f"\n   Issue #{issue['number']} [{issue['created_at'][:10]}] {'ACTIONABLE' if is_actionable else 'SKIP'} {issue['title'][:80]}")
            
            if is_actionable:
                actionable += 1
                print(f"     >> Create Kanban task: \"Fix #{issue['number']}: {issue['title']}\", assignee=node-1, body=See GH issue #{issue['number']} on BuboTheWise/MemChorus")
        
        if actionable == 0:
            print("   No actionable MemChorus issues found — cycle can proceed.")
        else:
            print(f"\n   >> ACTION REQUIRED: Create Kanban tasks for the {actionable} actionable issue(s) listed above, then verify dev progress before proceeding.")
            
    except Exception as e:
        print(f"  Warning: MemChorus issue triage failed: {e}")
        print("  Continue with other phases — triage will be retried next cycle.")


def check_open_issues(label):
    """Check if any open issues exist with the given label in monitored repos.
    
    Returns dict: {repo: [issue_numbers]} or empty if none found.
    Used to deduplicate before filing new issues/creating tasks.
    """
    from datetime import datetime, timezone, timedelta
    
    results = {}
    now = datetime.now(timezone.utc)
    
    for repo in MONITORED_PR_REPOS:  # dedup guard scoped to external contribution repos only
        try:
            # Use gh issue list with label filter; only return issues < 7 days old
            cmd = [
                "gh", "issue", "list",
                "--repo", repo,
                "--state", "open",
                "--label", label,
                "--json", "number,title,created_at",
                "--limit", 10
            ]
            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode == 0 and result.stdout.strip():
                issues = json.loads(result.stdout)
                recent = []
                for issue in issues:
                    created = datetime.fromisoformat(issue["created_at"])
                    if (now - created).days < 7:
                        recent.append(issue["number"])
                if recent:
                    results[repo] = recent
        except Exception as e:
            print(f"  Warning: issue check failed for {repo}: {e}")
    
    return results


def create_broadcast_tasks(state):
    """Phase 4: Notify other agents."""
    
    if state.state.get('broadcast_sent'):
        return

    # Dedup check: are there recent open issues on this?
    dedup = check_open_issues("memchorus-update")
    if dedup:
        repos_str = ", ".join(f"{repo}#{nums}" for repo, nums in dedup.items())
        print(f"\n>> DEDUP: Recent open memchorus-update issues found — {repos_str}")
        print("   No new broadcast tasks needed. Check existing issues first.")
        state.state['broadcast_sent'] = True
        state.save()
        return

    print("\n>> BROADCAST TASKS:")
    for agent in TARGET_AGENTS:
        print(f"   Create Kanban task 'Update MemChorus + Run QA' for @agent.")
        print("   - Include exact pip install command and link to test harness.")
        print("   - Mark as high priority (maintenance).")

    state.state['broadcast_sent'] = True
    state.save()
    print("\nBroadcast tasks created. Cycle complete for this tick.")

if __name__ == "__main__":
    main()
