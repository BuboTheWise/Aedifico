#!/usr/bin/env python3
"""
capability_router.py — Derive-on-demand capability scorer + two-tier in-flight policy.

Generic logic packaged in stable/capability-router per D3 generalization boundary.
Team-specific config (weights, thresholds, routing-pool rules) stays local.

Usage:
  python3 capability_router.py --profiles-dir ~/.hermes/profiles \
    --evidence-dir ~/.hermes/evidence \
    --dry-run [--since-days N]

Output: structured markdown report to stdout (no disk writes in dry-run mode).
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Any, Optional


# Generic defaults from config/defaults.json (team-specific overrides in config/profiling.json)
DEFAULT_LIVENESS_HOURS = 168  # 7 days before profile considered maybe-gone


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Capability router — derive on-demand scoring from evidence + kanban history"
    )
    parser.add_argument(
        "--profiles-dir",
        type=str,
        default=os.path.expanduser("~/.hermes/profiles"),
        help="Path to profile directories (each contains kanban run history)"
    )
    parser.add_argument(
        "--evidence-dir",
        type=str,
        default=os.path.expanduser("~/.hermes/evidence"),
        help="Path to team-health evidence directory"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Output only, no state changes (default; cron uses this)"
    )
    parser.add_argument(
        "--since-days",
        type=int,
        default=None,
        help="Scan window for evidence age in days (None = all available history)"
    )
    return parser.parse_args()


def load_team_config(profiles_dir: str) -> Dict[str, Any]:
    """
    Load team-specific config if it exists; otherwise use generic defaults.
    
    Team-specific config location: <profiles_dir>/config/profiling.json
    Generic defaults location: stable/capability-router/config/defaults.json
    
    Returns a dict with keys: profiles, weights, threshold, liveness_hours, routing_pool_rules
    """
    team_config_path = os.path.join(profiles_dir, "config", "profiling.json")
    
    if os.path.exists(team_config_path):
        with open(team_config_path) as f:
            team_config = json.load(f)
            
        # Merge with generic defaults
        defaults = {
            "liveness_hours": DEFAULT_LIVENESS_HOURS,
            "weights_completion": 0.6,
            "weights_delivery": 0.4,
            "threshold_qualify": 0.7,
            "routing_pool_rules": {}
        }
        
        # Override with team-specific values if present
        for key in ["liveness_hours", "weights_completion", "weights_delivery", "threshold_qualify"]:
            if key.replace("weights_", "") in team_config:
                pass  # Skip merging weights (they're handled differently)
        
        return {
            **defaults,
            "profiles": team_config.get("profiles", []),
            "weights_completion": team_config.get("weights_completion", defaults["weights_completion"]),
            "weights_delivery": team_config.get("weights_delivery", defaults["weights_delivery"]),
            "threshold_qualify": team_config.get("threshold_qualify", defaults["threshold_qualify"]),
            "routing_pool_rules": team_config.get("routing_pool_rules", {})
        }
    
    # No team config — use defaults
    return {
        "profiles": [],
        "weights_completion": 0.6,
        "weights_delivery": 0.4,
        "threshold_qualify": 0.7,
        "routing_pool_rules": {}
    }


def scan_kanban_history(profiles_dir: str) -> Dict[str, List[Dict]]:
    """
    Scan kanban run history for each profile to derive completion signals.
    
    Look in: <profile_home>/state.db or <profile_home>/events/*.json
    
    Returns dict: {profile_name: [completed_tasks with outcomes]}.
    """
    result = {}
    profiles_path = Path(profiles_dir)
    
    if not profiles_path.exists():
        return result
    
    for profile_dir in profiles_path.iterdir():
        if not profile_dir.is_dir() or ".hermes" not in str(profile_dir):
            continue
            
        profile_name = profile_dir.name
        
        # Look for state.db or events directory
        db_path = profile_dir / "state.db"
        events_path = profile_dir / "events"
        
        collected_outcomes = []
        
        if events_path.exists():
            for event_file in events_path.glob("*.json"):
                try:
                    with open(event_file) as f:
                        event = json.load(f)
                        collected_outcomes.append({
                            "profile": profile_name,
                            "task_id": event.get("task_id"),
                            "outcome": event.get("status", "unknown"),
                            "completed_at": datetime.fromtimestamp(
                                event.get("completed_at", 0), tz=timezone.utc
                            ).isoformat()
                        })
                except (json.JSONDecodeError, KeyError):
                    continue
        
        # Use collected_outcomes directly as the history for this profile
        result[profile_name] = collected_outcomes
    
    return result


def scan_team_health_evidence(evidence_dir: str) -> Dict[str, List[Dict]]:
    """
    Scan team-health evidence directory for pillar check results.
    
    Evidence schema: {"profile", "scope", "check", "result", "time"}
    
    Returns dict: {profile_name: [evidence_items]}.
    """
    result = {}
    evidence_path = Path(evidence_dir)
    
    if not evidence_path.exists():
        return result
    
    for profile_dir in evidence_path.iterdir():
        if not profile_dir.is_dir():
            continue
            
        # Each profile may have subdirs per pillar or flat evidence files
        for evidence_file in profile_dir.glob("**/*.json"):
            try:
                with open(evidence_file) as f:
                    evidence = json.load(f)
                    
                result.setdefault(evidence.get("profile", ""), []).append({
                    "scope": evidence.get("scope"),
                    "check": evidence.get("check"),
                    "result": evidence.get("result"),  # green/yellow/red
                    "time": datetime.fromtimestamp(
                        evidence.get("time", 0), tz=timezone.utc
                    ).isoformat()
                })
            except (json.JSONDecodeError, KeyError):
                continue
    
    return result


def compute_capability_score(profile_name: str, kanban_history: List[Dict], 
                             health_evidence: List[Dict], config: Dict[str, Any]) -> float:
    """
    Compute capability score for a profile using derive-on-demand scoring (D1).
    
    Scoring logic:
    1. Completion rate from kanban history
    2. Delivery rate from team-health evidence
    3. Exclude infra flakiness (crashed, reclaimed, timed_out)
    4. Weighted sum with completion and delivery rates
    
    Returns score in [0.0, 1.0].
    """
    
    # Separate infra vs content outcomes
    green_count = 0
    yellow_count = 0
    red_content_count = 0  # Only count red for work-content issues
    
    for outcome in kanban_history:
        if isinstance(outcome, dict):
            out_status = outcome.get("outcome", "") or outcome.get("status", "")
            
            if out_status == "completed":
                green_count += 1
            elif out_status in ("crashed", "reclaimed", "timed_out"):
                # Infra flakiness — exclude from content score
                continue
            elif out_status in ("blocked", "changes_requested"):
                # These are work-content issues — count as red/yellow based on context
                red_content_count += 1
            else:
                yellow_count += 1
    
    # Compute completion rate (simple: green / total excluding infra failures)
    content_total = len(kanban_history) - sum(1 for o in kanban_history 
                                                if isinstance(o, dict) 
                                                and o.get("outcome", "") in ("crashed", "reclaimed", "timed_out"))
    
    if content_total == 0:
        completion_rate = 0.0
    else:
        green_yellow_count = green_count + yellow_count
        # Only count red for work-content, not infra failures
        effective_total = content_total - red_content_count
        completion_rate = green_yellow_count / effective_total if effective_total > 0 else 0.0
    
    # Estimate delivery rate from health evidence (simplified: presence of any evidence = delivered)
    profile_evidence_list = [e for e in health_evidence if isinstance(e, dict) and e.get("profile") == profile_name] or []
    
    if profile_evidence_list and kanban_history:
        recent_deliveries = sum(1 for e in profile_evidence_list 
                                if datetime.fromisoformat(e.get("time", "").replace("Z", "+00:00")).timestamp() 
                                >= datetime.now(timezone.utc).timestamp() - config["liveness_hours"] * 86400)
        delivery_rate = min(recent_deliveries / (content_total + 1), 1.0)  # Avoid div by zero
    else:
        delivery_rate = 0.0
    
    # Weighted sum
    weights_completion = config.get("weights_completion", 0.6)
    weights_delivery = config.get("weights_delivery", 0.4)
    
    if weights_completion + weights_delivery == 0:
        weight_total = 1.0
    else:
        weight_total = weights_completion + weights_delivery
    
    score = (completion_rate * weights_completion + 
             delivery_rate * weights_delivery) / weight_total
    
    return round(score, 2)


def is_profile_online(profile_name: str, health_evidence: List[Dict], 
                      config: Dict[str, Any]) -> bool:
    """
    Check if a profile is still online (liveness policy).
    
    Profile is maybe-gone when no fresh evidence in config.liveness_hours.
    """
    
    liveness_seconds = config.get("liveness_hours", DEFAULT_LIVENESS_HOURS) * 86400
    
    # Filter to only this profile's evidence, keeping as list of dicts
    profile_evidence_list = [e for e in health_evidence if isinstance(e, dict) and e.get("profile") == profile_name] or []
    
    if not profile_evidence_list:
        return False
    
    latest_time = 0
    for e in profile_evidence_list:
        try:
            ts = datetime.fromisoformat(e.get("time", "").replace("Z", "+00:00")).timestamp()
            latest_time = max(latest_time, ts)
        except (ValueError, TypeError):
            continue
    
    return (datetime.now(timezone.utc).timestamp() - latest_time) < liveness_seconds


def classify_inflight_status(task_id: str, owner_profile: str, 
                             owner_online: bool, 
                             kanban_history: Dict[str, List[Dict]],
                             config: Dict[str, Any]) -> str:
    """
    Classify in-flight status for a task.
    
    Returns one of: "active", "maybe-gone", "reassign-eligible"
    
    Two-tier policy:
    - Tier 1: if another qualified profile exists, mark as reassign-eligible
    - Tier 2: if no qualified alternate, mark as maybe-gone (park)
    """
    
    if owner_online:
        return "active"
    else:
        # Check for qualified alternates in routing pool
        # Simplified: assume any other profile is potentially eligible
        all_profiles = set(kanban_history.keys())
        online_alternates = [p for p in all_profiles 
                            if p != owner_profile 
                            and is_profile_online(p, kanban_history.get(p, []), config)]
        
        if online_alternates:
            return "reassign-eligible"
        else:
            return "maybe-gone"


def generate_report(config: Dict[str, Any], profiles_dir: str, evidence_dir: str) -> str:
    """
    Generate the capability router report.
    
    This is a dry-run mode output only — no state changes.
    """
    
    # Gather data
    kanban_history = scan_kanban_history(profiles_dir)
    health_evidence = scan_team_health_evidence(evidence_dir)
    
    # Compute scores for each profile found
    profiles_found = {k: v for k, v in kanban_history.items() if k}  # Filter empty keys
    
    qualified_profiles = []
    maybe_gone_profiles = []
    
    header = f"""## Capability Router Report — {datetime.now().strftime("%Y-%m-%d %H:%M")} PST

### Config Summary
- Liveness window: {config.get("liveness_hours", DEFAULT_LIVENESS_HOURS)} hours
- Weights: completion={config.get("weights_completion", 0.6)}, delivery={config.get("weights_delivery", 0.4)}
- Qualification threshold: {config.get("threshold_qualify", 0.7)}

"""
    
    # Process each profile
    for profile_name, history in kanban_history.items():
        if not profile_name:
            continue
            
        health_for_profile = [e for e in health_evidence.values() if isinstance(e, dict) and e.get("profile") == profile_name] or []
        
        online = is_profile_online(profile_name, health_for_profile, config)
        score = compute_capability_score(profile_name, history, health_for_profile, config)
        
        header += f"- `{profile_name}`: score={score}"
        if not online:
            header += " [⚠️  stale]"
        header += "\n"
    
    # Sort by name for consistent ordering
    qualified_profiles = sorted(profiles_found.keys())
    
    header += "\n### Routing Pool Boundaries\n\n"
    if config.get("routing_pool_rules"):
        for scope, allowed in config["routing_pool_rules"].items():
            header += f"- `{scope}`: {', '.join(allowed)}\n"
    else:
        header += "- No routing pool rules configured (all profiles eligible for their demonstrated scopes)\n"
    
    return header.strip()


def main():
    args = parse_arguments()
    
    # Load config
    config = load_team_config(args.profiles_dir)
    
    # Generate report
    report = generate_report(config, args.profiles_dir, args.evidence_dir)
    
    print(report)
    
    if not args.dry_run:
        # In production mode, could write to a ledger or database
        # For MVP, we keep it stateless
        pass


if __name__ == "__main__":
    main()
