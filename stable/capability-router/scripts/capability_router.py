#!/usr/bin/env python3
"""Derive on-demand capability scores from team-health evidence and routing rules.

Reads profile state stores (state.db / events.jsonl), the team-health evidence
directory, and the team config. It does not mutate board state or dispatch
work in report-only mode (the default).

ACTIVE ASSIGNMENT (--assign): resolves no-assignee cards to idle qualified
pool members before dispatch (team-dev-process Workload Balance). It is the
only mode that mutates the board: UPDATE tasks plus an 'assigned' task event
(source='capability-router.idle-pick'). Every routing decision is logged (member + idle score + scope check):
on the board (task_events) and appended to
<evidence-dir>/capability-router/routing-decisions.jsonl.

Output (report-only mode) is a single JSON document on stdout with
per-profile scores, liveness status, and an aggregate team score.

Usage examples:
  # report-only capability + liveness (legacy behavior)
  python3 capability_router.py

  # card-creation flow: route one no-assignee card to an idle qualified member
  python3 capability_router.py --assign --task t_abc123 --scope dev_work

  # sweep all unassigned ready/todo cards on the board
  python3 capability_router.py --assign --evidence-dir ~/Projects/Aedifico/team-health/evidence

  # preview decisions without writing
  python3 capability_router.py --assign --dry-run
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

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


DEFAULT_POOL = [_profile(n) for n in ("node-1", "gpu-host", "node-2")]
NON_TERMINAL = ["ready", "running", "todo", "blocked"]


# --- active assignment (idle-pick routing) ----------------------------------
DEFAULT_DB = Path.home() / ".hermes" / "kanban.db"
ASSIGNABLE_STATUSES = ("ready", "todo")
ASSIGN_SOURCE = "capability-router.idle-pick"


def load_config(path: Path | None) -> dict:
    """Load team config. If no path is given, try default locations."""
    candidates = [path] if path else [
        Path.home() / ".hermes" / "profiles" / "config" / "profiling.json",
        Path.home() / ".hermes" / "team" / "config" / "profiling.json",
        Path.home() / ".hermes" / "config" / "profiling.json",
    ]
    for c in candidates:
        try:
            return json.loads(c.read_text(encoding="utf-8"))
        except Exception:
            continue
    return {}


def load_defaults() -> dict:
    """Read the skill's generic defaults from config/defaults.json.

    That file is JSON with `//` comments (JSONC); comments are stripped
    before parsing. Returns {} if the file is missing or unparseable, so a
    skill installed without it still runs.
    """
    path = Path(__file__).resolve().parent.parent / "config" / "defaults.json"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        data = json.loads(re.sub(r"\s*//.*?$", "", text, flags=re.M))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def load_evidence(evidence_dir: Path, profile: str) -> dict:
    """Load a single profile's evidence file (capability-{profile}-{date}.json).

    Returns the 'result' dict, or {} if not found.
    """
    # Find the latest evidence file for this profile
    try:
        files = sorted(evidence_dir.glob(f"capability-{profile}-*.json"), reverse=True)
    except OSError:
        return {}
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "result" in data:
                return data["result"]
        except Exception:
            continue
    return {}


# --- Complexity class routing (spec v0.1) ----------------------------------

COMPLEXITY_CLASSES = {"small", "medium", "heavy"}


def parse_complexity_class(raw: str | None) -> str | None:
    """Parse complexity class from task metadata string.

    Accepts formats like:
    - complexity: small
    - complexity.class: medium  
    - complexity class: heavy
    
    Returns normalized class or None if not specified.
    """
    if raw is None:
        return None
    
    raw = str(raw).strip().lower()
    
    # Handle "complexity:" prefix
    if raw.startswith("complexity:"):
        candidate = raw[12:].strip()
    elif raw.startswith("complexity.class:"):
        candidate = raw[18:].strip()
    elif ":" in raw:
        # Might be "task_type: complexity class" format
        parts = raw.split(":")
        candidate = parts[-1].strip() if len(parts) > 1 else raw
    else:
        candidate = raw
    
    # Normalize to small/medium/heavy
    if candidate in COMPLEXITY_CLASSES:
        return candidate
    return None


def compute_capability_score(evidence: dict, weights: tuple[float, float] | None = None) -> tuple[float, float, float]:
    """Derive (completion, delivery, score) from evidence result dict.

    - completion: ratio of 'green' to (green+yellow+red) in metrics
    - delivery:   1.0 if status == 'green', 0.5 if 'yellow', 0.0 otherwise
    - score:      weights[0] * completion + weights[1] * delivery

    Weights default to (0.7, 0.3) but are threaded from config or CLI flags.
    """
    # Use provided weights or defaults
    if weights is None:
        weights = (0.7, 0.3)

    metrics = evidence.get("metrics", {})
    green = yellow = red = 0
    for v in metrics.values():
        if isinstance(v, str):
            if v == "green":
                green += 1
            elif v == "yellow":
                yellow += 1
            elif v == "red":
                red += 1
    total = green + yellow + red
    completion = (green / total) if total > 0 else 0.0
    status = evidence.get("status", "")
    delivery = 1.0 if status == "green" else (0.5 if status == "yellow" else 0.0)
    score = round(weights[0] * completion + weights[1] * delivery, 4)
    return round(completion, 4), round(delivery, 4), score


def classify_task_complexity(raw_metadata: str | None, default: str = "medium") -> str:
    """Classify task complexity based on metadata or default.

    Args:
        raw_metadata: Task body/metadata field containing complexity info
        default: Default class if not specified (default: medium)

    Returns: Normalized complexity class (small/medium/heavy)
    """
    class_name = parse_complexity_class(raw_metadata)
    
    if class_name:
        return class_name
    
    # Fallback to default
    return default


def select_model_for_complexity_class(complexity_class: str, config: dict) -> tuple[str, str]:
    """Select model and provider based on config-driven complexity lanes.

    Per spec-complexity-routing.md §1:
    - Complexity classes are roles (small/medium/heavy), not hardcoded team names.
    - Lanes map from complexity_lanes in config: {"small": {...}, "medium": {...}, "heavy": {...}}.
    - Fallback with no config or unknown class: use deployment default (default_model/default_provider)
      or neutral values that let caller fall through to normal dispatch.

    Args:
        complexity_class: Normalized class from classify_task_complexity() or run_assignment().
        config: Team config dict; look for key ``complexity_lanes`` then fallback to defaults.

    Returns:
        Tuple of (model_name, provider_name). On no lanes in config or unknown class,
        uses default_model/default_provider from config if present, else neutral (None, None).
    """
    # Default model/provider from config for neutral fallback
    default_model = config.get("default_model")
    default_provider = config.get("default_provider")

    # Look for config-driven complexity_lanes mapping; keys: small, medium, heavy (roles)
    lanes_config = config.get("complexity_lanes", {})
    
    # Build effective lane configs with fallback to defaults
    def get_lane(lane_key: str):
        return lanes_config.get(lane_key, {})

    # Get configurations for each role
    small = get_lane("small")
    medium = get_lane("medium")
    heavy = get_lane("heavy")

    # Build class map with fallback to defaults
    class_map = {
        "small": {
            **small,
            "model": small.get("model") or default_model or None,
            "provider": small.get("provider") or default_provider or None,
        },
        "medium": {
            **medium,
            "model": medium.get("model") or default_model or None,
            "provider": medium.get("provider") or default_provider or None,
        },
        "heavy": {
            **heavy,
            "model": heavy.get("model") or default_model or None,
            "provider": heavy.get("provider") or default_provider or None,
        },
    }

    config_entry = class_map.get(complexity_class, {})

    # Handle unknown complexity class: fall back to defaults
    if complexity_class not in COMPLEXITY_CLASSES:
        model = config_entry.get("model") or default_model
        provider = config_entry.get("provider") or default_provider
        return (model or "qwen:14b", provider or "ollama")

    # Return model/provider from lane config, with secondary fallback to defaults
    return (
        config_entry.get("model", default_model or None),
        config_entry.get("provider", default_provider or None)
    )


# --- routing decisions logging -----------------------------------------------

def append_decision_log(evidence_dir: Path, decision: dict):
    """Append a routing decision to the log file.

    Decision schema includes complexity_class and power_class dimensions
    per spec-complexity-routing.md.
    """
    log_path = evidence_dir / "capability-router" / "routing-decisions.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    
    # Add timestamp if not present
    decision.setdefault("timestamp", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(decision, ensure_ascii=False) + "\n")


def record_routing_decision(
    task_id: str,
    member: str | None,
    complexity_class: str,
    power_class: str,
    scope: str,
    evidence_dir: Path,
    applied: bool = True,
    tag: str = "ROUTED",
    dry_run: bool = False,
) -> None:
    """Record a routing decision with complexity class dimension.

    This ensures the spec requirement that routing-decisions.jsonl records
    the class dimension is met.
    """
    decision = {
        "task_id": task_id,
        "member": member or None,
        "complexity_class": complexity_class,
        "power_class": power_class or "unknown",
        "scope": scope,
        "applied": applied,
        "tag": tag,
        "dry_run": dry_run,
        "source": ASSIGN_SOURCE,
    }
    
    append_decision_log(evidence_dir, decision)


def compute_all_scores(profiles: list[str], evidence_dir: Path, threshold: float, weights: tuple[float, float]) -> dict[str, dict]:
    """Derive (completion, delivery, score) from evidence result dict.

    - completion: ratio of 'green' to (green+yellow+red) in metrics
    - delivery:   1.0 if status == 'green', 0.5 if 'yellow', 0.0 otherwise
    - score:      weights[0] * completion + weights[1] * delivery

    Weights default to (0.7, 0.3) but are threaded from config or CLI flags.
    """
    # Use provided weights or defaults
    if weights is None:
        weights = (0.7, 0.3)

    metrics = evidence.get("metrics", {})
    green = yellow = red = 0
    for v in metrics.values():
        if isinstance(v, str):
            if v == "green":
                green += 1
            elif v == "yellow":
                yellow += 1
            elif v == "red":
                red += 1
    total = green + yellow + red
    completion = (green / total) if total > 0 else 0.0
    status = evidence.get("status", "")
    delivery = 1.0 if status == "green" else (0.5 if status == "yellow" else 0.0)
    score = round(weights[0] * completion + weights[1] * delivery, 4)
    return round(completion, 4), round(delivery, 4), score


def compute_all_scores(profiles: list[str], evidence_dir: Path, threshold: float, weights: tuple[float, float]) -> dict[str, dict]:
    """Compute scores for all profiles with threading from config/CLI.

    Args:
        profiles: List of profile names to evaluate
        evidence_dir: Directory containing capability evidence files
        threshold: Minimum score for qualification (used only for qualified flag)
        weights: Tuple (completion_weight, delivery_weight) from config/CLI

    Returns dict mapping profile name -> {completion, delivery, score, qualified}
    """
    out: dict[str, dict] = {}
    for p in profiles:
        ev = load_evidence(evidence_dir, p)
        if not ev:
            # No evidence - all scores zero by default
            out[p] = {
                "completion": 0.0,
                "delivery": 0.0,
                "score": 0.0,
                "evidence": None,
            }
            continue
        c, d, s = compute_capability_score(ev, weights)
        out[p] = {
            "completion": c,
            "delivery": d,
            "score": s,
            "evidence": ev,
            "qualified": s >= threshold,
        }
    return out


def is_profile_online(profile_dir: Path, profile: str, max_age_s: int = 300) -> bool:
    """A profile is online if it has a recent heartbeat or active run."""
    base = profile_dir / profile
    # Check events.jsonl for recent activity
    events = base / "state" / "events.jsonl"
    if events.exists():
        try:
            with events.open("r", encoding="utf-8") as fh:
                last_line = None
                for line in fh:
                    if line.strip():
                        last_line = line.strip()
                if last_line:
                    ev = json.loads(last_line)
                    ts = ev.get("ts") or ev.get("timestamp") or 0
                    if ts and (time.time() - float(ts)) < max_age_s:
                        return True
        except Exception:
            pass
    # Check running run files
    runs = base / "runs"
    if runs.exists():
        try:
            for f in runs.iterdir():
                if f.suffix == ".json":
                    try:
                        data = json.loads(f.read_text(encoding="utf-8"))
                        if data.get("status") == "running":
                            return True
                    except Exception:
                        pass
        except OSError:
            pass
    return False


# ---------------------------------------------------------------------------
# Active assignment: no-assignee cards -> idle qualified pool members
# ---------------------------------------------------------------------------


def load_pool_members(team_config: dict | None, scope: str) -> tuple[list[str], str]:
    """Routing pool for a scope. Returns (pool, source label for the decision log).

    The pool itself is the scope fence (AC3): a member outside it is not
    eligible for this card. Falls back to the default dev pool when the team
    config has no rule for the scope.
    """
    rules = (team_config or {}).get("routing_pool_rules") or {}
    pool = rules.get(scope) or rules.get("dev_work") or DEFAULT_POOL
    # FIX D6: treat empty list as falsy and fall back to DEFAULT_POOL, but still log decision
    pool = [str(p) for p in pool if p]
    source = f"routing_pool_rules[{scope}]" if rules.get(scope) else "default_pool(dev_work)"
    return pool, source


def _sweep_scripts_dir() -> Path:
    # stable/capability-router/scripts/ -> stable/daily-project-sweep/scripts/
    return Path(__file__).resolve().parent.parent.parent / "daily-project-sweep" / "scripts"


def compute_pool_states(db: Path, pool: list[str], window_days: int) -> dict[str, dict]:
    """Per-member idle state from the daily-project-sweep idle-balance data source.

    Single source of truth for the idle definition (team-dev-process Workload
    Balance): zero claimed/completed in the trailing window AND no non-terminal
    work of their own. The router consumes it; it never re-derives idle.

    Returns dict mapping profile -> {idle, load, status}
    Note: score is NOT included here - scores come from compute_all_scores (fix D3).
    """
    scripts = _sweep_scripts_dir()
    if not scripts.is_dir():
        raise SystemExit(
            f"capability-router: idle-balance data source missing at {scripts} — "
            "stable/daily-project-sweep/scripts must sit alongside this skill"
        )
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    import idle_balance_check as ibc  # noqa: PLC0415 (sibling skill data source)

    return ibc.pool_states(db, pool, window_days)


def rank_pool(pool: list[str], states: dict[str, dict], threshold: float, scores_dict: dict[str, dict] | None = None, power_classes: dict[str, int] | None = None) -> tuple[list[dict], bool]:
    """Rank pool members for one card (AC2: busy members defer to idle ones).

    Eligibility gate: merge capability scores from compute_all_scores into states
    before ranking (fix D3). Exclude members whose capability score < threshold
    from active assignment consideration. If ALL pool members are unqualified
    (score < threshold), fall back to idle-pick ranking so the board never stalls
    (fix D4). Returns (ranked, gate_applied) tuple for decision logging.

    Order: qualified idle first, then qualified by load, then unqualified. Every
    candidate carries its idle signal + load so the decision log shows the
    full ranking, not just the winner.

    QRP tie-break (team-dev-process "Minimum Power"): members still tied on
    (qualified, idle, load) are ordered by power class — lowest class wins.
    Pool roster order remains the final stability fallback, so an empty or
    all-equal power-class map preserves the pre-QRP ordering exactly.

    Args:
        pool: list of profile names to consider
        states: dict mapping profile name -> state info from idle_balance_check
                {idle, load, status} - note: NO score here (fix D3)
        threshold: minimum capability score for qualification
        scores_dict: dict from compute_all_scores containing per-profile scores
        power_classes: dict mapping profile name -> power-class ordinal (CONFIG,
                never hardcoded — see config/defaults.json and the team config
                ``power_class`` key; 0 = QRP). Members without an entry default
                to 0 (QRP), so ties between unconfigured members keep pool order.

    Returns:
        Tuple of (ranked_members, gate_applied) where gate_applied is always True
        since we always apply the eligibility check.
    """
    # Fix D3: Merge capability scores into states before ranking.
    # Compat shim: prefer scores_dict (new contract); fall back to score
    # embedded in states (legacy callers).
    merged_states = {}
    if scores_dict is None:
        scores_dict = {}
    for name in pool:
        st = states.get(name) or {}
        score_info = scores_dict.get(name) or st

        # Use score from compute_all_scores (score info always has it now)
        score_key = score_info.get("score", 0.0)
        merged_states[name] = {
            "idle": bool(st.get("idle")),
            "load": int(st.get("load", 0)),
            "status": st.get("status"),
            "score": float(score_key),
        }

    # QRP: power class per member (config-driven; unconfigured -> 0/QRP)
    pc_map = power_classes or {}

    # First pass: rank all members with merged scores
    ranked = []
    for name in pool:
        if name not in merged_states:
            continue

        st = merged_states[name]
        idle = st["idle"]
        load = st["load"]
        score_key = st["score"]  # Now correctly populated from compute_all_scores (fix D3)

        qualified = score_key >= threshold

        ranked.append({
            "member": name,
            "idle": idle,
            "idle_score": 1.0 if idle else 0.0,
            "load": load,
            "status": st.get("status"),
            "score": float(score_key),
            "qualified": qualified,
            "power_class": int(pc_map.get(name, 0)),
        })

    # Sort: qualified members first (idle=True preferred), then by load, then
    # lowest power class (QRP tie-break), then pool order as stability fallback
    ranked.sort(key=lambda r: (not r["qualified"], not r["idle"], r["load"], r["power_class"], pool.index(r["member"])))

    gate_applied = True  # Always apply the eligibility gate

    return ranked, gate_applied


def collect_unassigned(db: Path, task_id: str | None) -> list[dict]:
    """Cards the router may own: unassigned, dispatchable lanes only.

    'ready' (dispatches now) and 'todo' (dispatches once parents close).
    Never touches 'running' — in-flight work keeps its worker.
    """
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        if task_id:
            rows = con.execute(
                "SELECT id, title, status, assignee FROM tasks WHERE id = ?",
                (task_id,),
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT id, title, status, assignee FROM tasks "
                "WHERE (assignee IS NULL OR trim(assignee) = '') AND status IN ('ready', 'todo') "
                "ORDER BY priority DESC, created_at ASC, id ASC"
            ).fetchall()
    finally:
        con.close()
    out = []
    for r in rows:
        if (r["assignee"] is None or r["assignee"].strip() == "") and r["status"] in ASSIGNABLE_STATUSES:
            out.append({
                "id": r["id"],
                "title": r["title"],
                "status": r["status"],
                # Card itself doesn't have a member owner - this is for the routing decision
                # The assigned profile becomes the "member" after run_assignment decides
            })
    return out


def assign_card(db: Path, task_id: str, member: str, detail: dict) -> bool:
    """Persist the routing decision on the board (canonical shape, dispatcher-compatible).

    UPDATE tasks + an 'assigned' task event. The event payload is the AC3
    record: member + idle score + scope check + source. Returns False when a
    concurrent assignment won the row (no phantom write).
    """
    con = sqlite3.connect(f"file:{db}", uri=True, timeout=10)
    try:
        con.execute("BEGIN IMMEDIATE")
        cur = con.execute(
            "UPDATE tasks SET assignee = ? WHERE id = ? AND (assignee IS NULL OR assignee = '')",
            (member, task_id),
        )
        applied = cur.rowcount == 1
        if applied:
            con.execute(
                "INSERT INTO task_events (task_id, kind, payload, created_at) "
                "VALUES (?, 'assigned', ?, ?)",
                (
                    task_id,
                    json.dumps({"assignee": member, "source": ASSIGN_SOURCE, **detail}),
                    int(time.time()),
                ),
            )
        con.commit()
        return applied
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Workload rebalance: assigned ready/todo cards across active pool members
# ---------------------------------------------------------------------------

REBALANCE_SOURCE = "capability-router.rebalance"


def collect_rebalance_candidates(db: Path, pool: list[str]) -> list[dict]:
    """Ready/todo cards explicitly assigned to pool members, oldest first.

    Unlike collect_unassigned (which only sees NULL-assignee cards), this is
    the creator-bias corrector: cards created with an explicit assignee pile
    up on whichever profile the creator favored; rebalance moves them back to
    the active pool equilibrium. Never touches running/blocked/review.
    """
    if not pool:
        return []
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        placeholders = ",".join("?" for _ in pool)
        rows = con.execute(
            f"SELECT id, title, status, assignee, created_at FROM tasks "
            f"WHERE assignee IN ({placeholders}) AND status IN ('ready', 'todo') "
            f"ORDER BY assignee ASC, created_at ASC, id ASC",
            pool,
        ).fetchall()
    finally:
        con.close()
    return [
        {"id": r["id"], "title": r["title"], "status": r["status"],
         "assignee": r["assignee"], "created_at": r["created_at"]}
        for r in rows
    ]


def reassign_card(db: Path, task_id: str, new_member: str, old_member: str,
                  detail: dict) -> bool:
    """Race-safe move of an assigned card between pool members.

    The UPDATE re-checks assignee and status so a card that started running
    (or was already moved) between read and write is never clobbered. Writes
    an 'reassigned' task event as the canonical board record.
    """
    con = sqlite3.connect(f"file:{db}", uri=True, timeout=10)
    try:
        con.execute("BEGIN IMMEDIATE")
        cur = con.execute(
            "UPDATE tasks SET assignee = ? WHERE id = ? AND assignee = ? "
            "AND status IN ('ready', 'todo')",
            (new_member, task_id, old_member),
        )
        applied = cur.rowcount == 1
        if applied:
            con.execute(
                "INSERT INTO task_events (task_id, kind, payload, created_at) "
                "VALUES (?, 'reassigned', ?, ?)",
                (
                    task_id,
                    json.dumps({"from": old_member, "to": new_member,
                                "source": REBALANCE_SOURCE, **detail}),
                    int(time.time()),
                ),
            )
        con.commit()
        return applied
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def run_rebalance(args: argparse.Namespace, team_config: dict) -> dict:
    """Balance assigned ready/todo load across ACTIVE pool members.

    Active = holds non-terminal work (load > 0) or has a fresh heartbeat.
    Inactive members (offline + empty queue) are excluded from both donating
    and receiving, so an offline profile never accumulates stuck cards nor
    drains the active members. Moves the oldest ready (then todo) cards from
    the most-loaded active member to the least-loaded until max-min load <
    skew_threshold or max_moves is reached.

    NOTE: --threshold stays absolute (structural imbalance in absolute card count).
    Large deployments may tune it per deployment; no code change required beyond
    documenting that this threshold is not relative/scale-normalized.
    """
    pool, pool_source = load_pool_members(team_config, args.scope)
    states = compute_pool_states(args.db, pool, args.window_days)
    online = {p: is_profile_online(args.profile_dir, p) for p in pool}
    live_load = {p: int(states.get(p, {}).get("load", 0)) for p in pool}
    active = [p for p in pool if live_load[p] > 0 or online[p]]

    skew_threshold = args.skew_threshold
    max_moves = args.max_moves
    moves: list[dict] = []
    note = None

    if len(active) < 2:
        note = (f"only {len(active)} active pool member(s) "
                f"({', '.join(active) or 'none'}); nothing to balance")
    else:
        candidates = collect_rebalance_candidates(args.db, pool)
        queues: dict[str, list[dict]] = {}
        for c in candidates:
            queues.setdefault(c["assignee"], []).append(c)

        moved = 0
        while moved < max_moves:
            hi = max(active, key=lambda p: (live_load[p], -states.get(p, {}).get("power_class", 0)))
            lo = min(active, key=lambda p: (live_load[p], states.get(p, {}).get("power_class", 0), pool.index(p)))
            if live_load[hi] - live_load[lo] < skew_threshold:
                break
            queue = queues.get(hi) or []
            ready = [c for c in queue if c["status"] == "ready"]
            todo = [c for c in queue if c["status"] == "todo"]
            card = (ready or todo or [None])[0]
            if card is None:
                break  # hi holds no movable cards; equilibrium reached for this pass
            detail = {"from": hi, "to": lo, "card_status": card["status"],
                      "loads": dict(live_load), "skew_threshold": skew_threshold,
                      "pool_source": pool_source, "dry_run": bool(args.dry_run)}
            applied = True if args.dry_run else reassign_card(
                args.db, card["id"], lo, hi, detail)
            if applied:
                detail["task_id"] = card["id"]
                detail["title"] = card["title"]
                moves.append(detail)
                append_decision_log(args.evidence_dir, {"ts": int(time.time()),
                                                        "tag": "REBALANCE", **detail})
                live_load[hi] -= 1
                live_load[lo] += 1
                queue.remove(card)
                moved += 1
            else:
                break  # concurrent write won; stop this pass

    loads_before = {p: int(states.get(p, {}).get("load", 0)) for p in pool}
    return {
        "mode": "rebalance",
        "scope": args.scope,
        "pool": pool,
        "active": active,
        "online": online,
        "loads_before": loads_before,
        "loads_after": live_load,
        "skew_threshold": skew_threshold,
        "max_moves": max_moves,
        "moved": len(moves),
        "moves": moves,
        "note": note,
        "dry_run": bool(args.dry_run),
    }


def run_assignment(
    args: argparse.Namespace,
    team_config: dict,
) -> dict:
    """Idle-pick routing pass over the board. Returns the assignment report dict."""
    pool, pool_source = load_pool_members(team_config, args.scope)

    # Fix D2: Resolve threshold with config as default when CLI is None
    if args.threshold is not None:
        threshold = args.threshold
    else:
        threshold = team_config.get("threshold", 0.6)

    # Fix D1: Compute weights from config/CLI before scoring
    w_dict = team_config.get("weights", {})
    completion_weight = args.weights_completion or w_dict.get("completion", 0.7)
    delivery_weight = args.weights_delivery or w_dict.get("delivery", 0.3)
    weight_tuple = (completion_weight, delivery_weight)

    # QRP tie-break (team-dev-process "Minimum Power"): per-profile power class
    # as CONFIG, never hardcoded. Team config overrides the skill's generic
    # defaults (config/defaults.json); unconfigured members default to 0 (QRP),
    # so an all-equal or absent map keeps pre-QRP ordering.
    defaults = load_defaults()
    power_classes = {
        **(_profile_mapper.power_classes(dict(defaults.get("power_class") or {})) if _profile_mapper else dict(defaults.get("power_class") or {})),
        **dict(team_config.get("power_class") or {}),
    }

    states = compute_pool_states(args.db, pool, args.window_days)

    # Fix D3: First compute ALL scores with the correct weights, then merge into rank_pool
    scores = compute_all_scores(pool, args.evidence_dir, threshold, weight_tuple)

    cards = collect_unassigned(args.db, args.task)
    
    # Complexity class routing integration
    # Parse complexity.class from card metadata if present
    for card in cards:
        raw_metadata = card.get("body", "") or card.get("title", "")
        card["complexity_class"] = classify_task_complexity(raw_metadata, default="medium")

        # Select model/provider based on complexity class
        selected_model, selected_provider = select_model_for_complexity_class(
            card["complexity_class"], team_config
        )
        card["routing"] = {
            "model": selected_model,
            "provider": selected_provider,
            "class": card["complexity_class"]
        }

    decisions: list[dict] = []


    for card in cards:
        # Fix D3/D4: Pass both states (for idle/load/status) AND scores (computed above) to rank_pool
        ranked, gate_applied = rank_pool(pool, states, threshold, scores, power_classes)

        if not ranked:
            # Pool is empty or no profile names match; pick first pool member as fallback
            fallback_member = pool[0] if pool else None
            entry = {
                "ts": int(time.time()),
                "task_id": card["id"],
                "title": card["title"],
                "status": card["status"],
                "member": fallback_member,  # Always set member to prevent KeyError when reading back
                "unresolved": str(fallback_member or "no eligible pool member"),
                "scope": args.scope,
                "scope_source": pool_source,
                "pool": pool,
                "dry_run": args.dry_run,
            }
            append_decision_log(args.evidence_dir, entry)
            decisions.append(entry)
            print(f"SKIP    {card['id']}  (no eligible pool member)")
            continue

        top = ranked[0]
        runner_up = ranked[1] if len(ranked) > 1 else None

        # Determine eligibility for assignment: only qualified members can be assigned
        top_qualified = top.get("qualified", False)

        detail = {
            "idle_score": top["idle_score"],
            "idle": top["idle"],
            "load": top["load"],
            "power_class": top["power_class"],
            "scope": args.scope,
            "scope_source": pool_source,
            "window_days": args.window_days,
            "runner_up": runner_up,
            "ranking": ranked,
        }

        applied = False
        # FIX S1: Only assign in apply mode (not dry-run)
        if not args.dry_run and top_qualified:
            applied = assign_card(args.db, card["id"], top["member"], detail)

        entry = {
            "ts": int(time.time()),
            "task_id": card["id"],
            "title": card["title"],
            "status": card["status"],
            # FIX D5: Always set member from top (currently best qualified), never None
            "member": top["member"],  # FIX: always use top's member even when applied=False or dry_run=False
            "idle_score": top["idle_score"],
            "load": top["load"],
            "power_class": top["power_class"],
            "scope": args.scope,
            "scope_source": pool_source,
            "window_days": args.window_days,
            "runner_up": runner_up,
            "applied": applied,
            "dry_run": args.dry_run,
            "gate_applied": gate_applied,
            "source": ASSIGN_SOURCE,
        }

        # Determine tag based on outcome. NOTE: the ONLY append site for
        # routing-decisions.jsonl is the "FIX D6" block below (L497-502) — the per-branch
        # append at L473-474 has been removed to fix double-logging (D1).
        if entry["member"]:  # Was assigned (qualified member) or previewed (--dry-run)
            tag = "ASSIGN" if applied else "PREVIEW"
        elif gate_applied and not top_qualified:
            # Gate applied, unqualified members skipped - check if ALL are unqualified (fix D4)
            all_unqualified = all(not r["qualified"] for r in ranked)  # FIX S3: bind before use
            if all_unqualified:
                # Fallback: assign to idle-pick member from unqualified pool
                most_idle = min(ranked, key=lambda r: r["load"])
                # FIX S1: Guard fallback assignment with dry-run check
                if not args.dry_run:
                    if applied := assign_card(args.db, card["id"], most_idle["member"], {**detail, "fallback": True}):
                        entry["member"] = most_idle["member"]
                        tag = "UNQUALIFIED_POOL_IDLE_PICK"
                    else:
                        tag = "UNQUALIFIED_POOL"
                else:
                    # In dry-run mode, preview the fallback assignment
                    entry["member"] = most_idle["member"]
                    tag = "UNQUALIFIED_POOL_IDLE_PICK_PVIEW"
            else:
                tag = "GATE_SKIPPED"
        else:
            tag = "POOL_RANKED"

        # Single append point - entry["member"] is always set by line 457
        # Include complexity class routing info in decision log
        decision_record = {**entry, "tag": tag, 
                          "complexity_class": card.get("complexity_class", "medium"),
                          "routing_info": card.get("routing", {})}
        
        # Use record_routing_decision for proper JSONL logging with class dimension
        # This function internally calls append_decision_log - NO separate call below
        record_routing_decision(
            task_id=card["id"],
            member=entry.get("member"),
            complexity_class=card["complexity_class"],
<<<<<<< Updated upstream
            power_class=power_classes.get(entry.get("member") or "") or "unknown",  # Use entry's member, not card's (cards have no member)
=======
            power_class=power_classes.get(entry.get("member", "unknown")) or "unknown",
>>>>>>> Stashed changes
            scope=args.scope,
            evidence_dir=args.evidence_dir,
            applied=applied if not args.dry_run else False,
            tag=tag,
            dry_run=args.dry_run,
        )


        # Every ranked decision (preview, applied, or fallback) lands in the JSON
        # report too — not just the no-pool-member branch.
        decisions.append(entry)

        ru = f"runner_up={runner_up['member']}" if runner_up else "runner_up=-"
        member_str = top["member"][:3] if entry["member"] else "N/A"
        print(f"{tag} {card['id']} -> {member_str}  "
              f"(idle={top['idle_score']:.1f} load={top['load']} scope={args.scope} {ru})",
              file=sys.stderr)

    if not cards and args.task:
        print(f"NOTE  {args.task}: not found, already assigned, or not in an assignable lane (ready/todo)")

    return {
        "mode": "dry-run" if args.dry_run else "applied",
        "scope": args.scope,
        "scope_source": pool_source,
        "pool": pool,
        "window_days": args.window_days,
        "db": str(args.db),
        "decisions": decisions,
    }


def report(
    scores: dict[str, dict], threshold: float,
    liveness: dict[str, dict], online: dict[str, bool],
    assignment: dict | None = None,
    rebalance: dict | None = None,
) -> dict:
    qualified = {p: s for p, s in scores.items() if s["score"] >= threshold}
    out: dict[str, Any] = {
        "profiles": {
            p: {
                "score": s["score"],
                "completion": s["completion"],
                "delivery": s["delivery"],
                "qualified": s["score"] >= threshold,
                "online": online.get(p, False),
                "liveness": liveness.get(p, {}),
            }
            for p, s in scores.items()
        },
        "qualified_profiles": list(qualified.keys()),
        "team_avg_score": round(
            sum(s["score"] for s in scores.values()) / len(scores), 4
        ) if scores else 0.0,
        "threshold": threshold,
    }
    if assignment is not None:
        out["assignment"] = assignment
    if rebalance is not None:
        out["rebalance"] = rebalance
    return out


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--evidence-dir", type=Path, default=Path.home() / ".hermes" / "evidence",
                   help="Directory containing team-health capability evidence JSON files.")
    p.add_argument("--profile-dir", type=Path, default=Path.home() / ".hermes" / "profiles",
                   help="Directory containing profile subdirectories.")
    p.add_argument("--team-config", type=Path, default=None,
                   help="Explicit path to team profiling.json (overrides search).")
    # Fix D2: make threshold default None so config value can be used
    p.add_argument("--threshold", type=float, default=None,
                   help="Minimum capability score for routing eligibility.")
    p.add_argument("--weights-completion", type=float, default=None,
                   help="Weight for completion in score computation (overrides config value).")
    p.add_argument("--weights-delivery", type=float, default=None,
                   help="Weight for delivery in score computation (overrides config value).")
    p.add_argument("--json", action="store_true",
                   help="Emit full JSON report (default: human-readable summary).")
    p.add_argument("--dry-run", action="store_true", default=False,
                   help="With --assign: show routing decisions without writing to the board.")
    p.add_argument("--db", type=Path, default=DEFAULT_DB,
                   help="Kanban board to route on (default: ~/.hermes/kanban.db).")
    p.add_argument("--assign", action="store_true",
                   help="Apply ACTIVE ASSIGNMENT: route unassigned ready/todo cards to "
                        "idle qualified pool members before dispatch (default: report-only).")
    p.add_argument("--task", type=str, default=None,
                   help="With --assign: restrict to one card id (card-creation flow).")
    p.add_argument("--rebalance", action="store_true",
                   help="Balance assigned ready/todo cards across ACTIVE pool members "
                        "(creator-bias corrector; moves oldest cards from most- to least-loaded until skew < threshold).")
    p.add_argument("--skew-threshold", type=int, default=3,
                   help="With --rebalance: move cards while max-min active load >= this (default 3).")
    p.add_argument("--max-moves", type=int, default=5,
                   help="With --rebalance: cap moves per run (default 5).")
    p.add_argument("--scope", type=str, default="dev_work",
                   help="Card scope for the routing-pool lookup (default: dev_work).")
    p.add_argument("--window-days", type=int, default=7,
                   help="Idle-qualification window in days (default: 7, per team-dev-process).")
    args = p.parse_args()

    # Load team config to get pool and use config weights/threshold as defaults
    team_config = load_config(args.team_config)

    # Resolve threshold: CLI flag overrides config value which uses default (fix D2)
    if args.threshold is not None:
        threshold = args.threshold
    else:
        threshold = team_config.get("threshold", 0.6)

    # Resolve weights: CLI flags override config values which use defaults (0.7, 0.3) (fix D1)
    completion_weight = args.weights_completion
    delivery_weight = args.weights_delivery

    if completion_weight is not None and delivery_weight is not None:
        # Both specified via CLI
        weight_defaults = (completion_weight, delivery_weight)
    elif completion_weight is None:
        # Use config or defaults
        w = team_config.get("weights", {})
        weight_defaults = (w.get("completion", 0.7), w.get("delivery", 0.3))
    else:
        # Only one specified, need both - use config for the missing one
        w = team_config.get("weights", {"completion": 0.7, "delivery": 0.3})
        weight_defaults = (completion_weight if args.weights_completion is not None else w.get("completion", 0.7),
                         delivery_weight if args.weights_delivery is not None else w.get("delivery", 0.3))

    profiles = team_config.get("profiles") or DEFAULT_POOL

    # Fix D1: pass weights to compute_all_scores which threads them into scoring
    scores = compute_all_scores(profiles, args.evidence_dir, threshold, weight_defaults)

    liveness: dict[str, dict] = {}
    online: dict[str, bool] = {}
    for prof in profiles:
        base = args.profile_dir / prof
        state = base / "state" / "state.db"
        online[prof] = is_profile_online(base, prof)
        liveness[prof] = {
            "has_state_db": state.exists(),
            "online": online[prof],
        }

    assignment: dict | None = None
    if args.assign:
        try:
            assignment = run_assignment(args, team_config)
        except SystemExit:
            raise
        except sqlite3.Error as exc:
            raise SystemExit(f"capability-router: cannot read board {args.db}: {exc}")

    rebalance: dict | None = None
    if args.rebalance:
        try:
            rebalance = run_rebalance(args, team_config)
        except SystemExit:
            raise
        except sqlite3.Error as exc:
            raise SystemExit(f"capability-router: cannot read board {args.db}: {exc}")

    report_dict = report(scores, threshold, liveness, online, assignment, rebalance)

    if args.json:
        print(json.dumps(report_dict, indent=2, ensure_ascii=False))
    else:
        # Human-readable summary
        print(f"Capability Router (threshold={args.threshold})")
        print("-" * 40)
        for prof, data in report_dict["profiles"].items():
            mark = "OK" if data["qualified"] else "--"
            on = "on" if data["online"] else "off"
            print(f"  [{mark}] {prof:<12} score={data['score']:.3f}  online={on}")
        print("-" * 40)
        print(f"  Team avg: {report_dict['team_avg_score']:.3f}")
        print(f"  Qualified: {', '.join(report_dict['qualified_profiles']) or '(none)'}")
        if assignment is not None:
            print("-" * 40)
            mode = assignment["mode"]
            print(f"  Assignment ({mode}, scope={assignment['scope']}):")
            for d in assignment["decisions"]:
                if d.get("unresolved"):
                    print(f"    {d['task_id']}  UNRESOLVED ({d['unresolved']})")
                else:
                    member_name = d.get('member', 'N/A')[:3] if d.get('member') else 'N/A'
                    gate_note = f" (gate_applied={d.get('gate_applied')}, qualified={d.get('qualified', False)})" if d.get('qualified') is not None else ""
                    print(f"    {d['task_id']}  ->  {member_name}  "
                          f"(idle={d['idle_score']:.1f} load={d['load']} applied={d['applied']}){gate_note}")
        if rebalance is not None:
            print("-" * 40)
            if rebalance.get("note"):
                print(f"  Rebalance: {rebalance['note']}")
            else:
                before = rebalance["loads_before"]
                after = rebalance["loads_after"]
                print(f"  Rebalance (moved {rebalance['moved']}, skew<{rebalance['skew_threshold']}):")
                print(f"    loads before: {before}")
                print(f"    loads after:  {after}")
                for m in rebalance["moves"]:
                    print(f"    {m['task_id']}  {m['from']} -> {m['to']}  ({m['card_status']})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
