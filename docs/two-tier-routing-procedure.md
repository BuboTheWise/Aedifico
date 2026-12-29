# Two-Tier In-Flight Routing Procedure

**Status:** `spec:` — implementation of §2.2 (D2) and §3 item 4 of self-improving-loop-spec.md
**Date:** 2026-12-08
**Related:** D1 capability scorer (`check_capability.py`), G1 heartbeat pillar (`check_heartbeat.py`)

---

## Purpose

Document the coordinator routing procedure that implements the D2 two-tier in-flight policy.
This procedure is consumed at card-creation/assignment time and during reconciliation ticks.
It routes work when a profile disappears — with notice or silently — ensuring the team adjusts
rather than stalls.

---

## 1. Liveness Detection

A profile is "maybe gone" when **any** of the following conditions hold:

### 1.1 Evidence window expiry

No fresh evidence from the profile in the **168h (7-day)** window:

1. Read all evidence files in the profile's evidence directory or `team-health/evidence/`.
2. Check timestamps — if the most recent evidence is older than **168h**,
   the evidence window is expired.
3. If all evidence is older than **336h (14-day)**,
   the profile is treated as stale and excluded from scoring entirely.

### 1.2 Heartbeat probe

The `check_heartbeat.py` CLI emits standard evidence schema:

```json
{
  "profile": "<profile>",
  "scope": "liveness",
  "check": "profile-heartbeat",
  "result": {
    "status": "green|yellow|red",
    "details": "<reason>",
    "metrics": {
      "kanban_freshness": "<boolean>",
      "captured_turns": "<boolean>",
      "evidence_timestamps": ["2026-12-08T00:00:00Z"]
    }
  },
  "time": "2026-12-08T00:00:00Z"
}
```

Verdict rules:
- **green** — at least one of kanban run-history or captured-turns has recent activity.
- **yellow** — evidence exists but >168h old; no recent kanban runs or captured turns.
- **red** — no evidence files; kanban run-history has no recent activity for this profile.

### 1.3 Combined liveness verdict

A profile is considered "maybe gone" when:
- Liveness evidence is red/yellow from `check_heartbeat`, **AND**
- No kanban task runs for this profile within the window, **OR**
- No captured-turns files updated within the window.

---

## 2. Tier 1 — Reassign Within Standing Routing Pool

### 2.1 When to reassign

Tier 1 reassignment applies when **all** of the following hold:

1. The current assignee of an in-flight kanban card is detected as "maybe gone"
   (per §1.3 liveness verdict).
2. The card's workspace/project is still uncompleted (status is not `done`).
3. At least one profile in the **standing routing pool** meets both conditions:
   - Qualifies per D1: `check_capability --dry-run` shows composite ≥ threshold
     (default 0.45, team-specific config).
   - The card's shape/scope matches the alternate profile's demonstrated capabilities
     (completion quality for that scope).

### 2.2 Standing routing pool

The standing routing pool is defined by team-specific configuration. For the Aedifico team:

- **Dev work** → node-1, gpu-host, node-2
- **Specialized work** → grok, doby (only on explicit user request)

Never cross into forbidden assignees. The coordinator must respect these boundaries
at all times.

### 2.3 Reassignment procedure

1. Detect assignee liveness failure (§1.3).
2. Query D1 scores for all profiles in the standing routing pool:
   ```bash
   python3 team-health/scripts/check_capability.py \
     --profiles "node-1,gpu-host,node-2" \
     --dry-run
   ```
3. Filter to qualified profiles (composite ≥ threshold).
4. Match card shape/scope against each qualified profile's component scores:
   - If the card involves work-content issues (blocked, changes_requested shapes),
     prefer profiles with higher `infra_isolation` scores.
   - If the card involves infrastructure work (crashed, reclaimed shapes),
     prefer profiles with higher `completion` scores.
5. Select the highest-scoring qualified profile from the routing pool.
6. Reassign the card using the kanban reassign procedure:
   - Update the card's `assignee` field.
   - Comment: "Reassigned from `<old>` (liveness failure) to `<new>` (qualified per D1; composite <score>)".
7. Notify the new assignee; the card resumes via the normal dispatcher path.

### 2.4 Constraints

- **Never** reassign to a non-pool profile.
- **Never** reassign if the card has already been through ≥ 2 reassignments
  (escalate to Tier 2 instead).
- **Always** document the reassignment reason and D1 scores in the card comment.

---

## 3. Tier 2 — Park with Needs Input

### 3.1 When to park

Tier 2 parking applies when the D1 routing pool has **no qualified alternate**:

1. The current assignee is "maybe gone" (§1.3).
2. Either:
   - No profile in the standing routing pool meets the qualification threshold, **OR**
   - The card shape has no profile in the pool with demonstrated capability, **OR**
   - The card has already been re-assigned ≥ 2 times (§2.4 constraint).

### 3.2 Parking procedure

1. Block the card with `kind: needs_input`:
   - Reason: `"assignee <old> offline; last seen <timestamp>; no qualified alternate in routing pool"`
2. Surface the card to the human operator:
   - List available pool profiles and their D1 composite scores.
   - Suggest: wait for the original assignee, manually assign a pool member,
     or escalate for a non-standard assignment.
3. The card remains blocked until:
   - The original assignee returns and probes turn green (§1.1-§1.2), **OR**
   - The human operator manually reassigns, **OR**
   - The human operator unblocks the card for a new assignee.

### 3.3 Recovery

When a profile returns:

1. `check_heartbeat` turns green — the profile has fresh evidence + recent activity.
2. The card's blocked status is cleared by the operator (manual unblock).
3. The card resumes via the normal dispatcher path under its original assignee.
4. The profile's stale evidence ages out of scoring automatically as newer evidence
   arrives (per §1.1 freshness decay).

---

## 4. Reconciliation Tick Pattern

### 4.1 Cadence

The coordinator runs a reconciliation pass on a scheduled tick (e.g. every 4h or
per the team-specific cadence config):

1. Run `check_heartbeat.py --window <hours>` for all pool profiles.
2. For profiles with red/yellow liveness:
   - Query D1 scores (`check_capability.py --dry-run --profiles <pool>`).
   - Attempt Tier 1 reassignment (§2.3) for their uncompleted cards.
   - Tier 2 park (§3.2) for cards with no qualified alternate.
3. Record reconciliation results as a comment on each affected card.

### 4.2 Idempotency

- Never reassign the same card twice without human review.
- Never park a card that is already blocked.
- Never downgrade a qualified Tier 1 reassignment to Tier 2.

---

## 5. Integration with D1 Scorer

### 5.1 Required inputs

The routing procedure requires two evidence sources:

1. **Liveness evidence** — from `check_heartbeat.py` (scope: `liveness`)
2. **Capability scores** — from `check_capability.py --dry-run` (scope: `capability`)

### 5.2 Output format

The routing decision is recorded as a card comment with this structure:

```markdown
## Routing Decision

- **Tier:** 1 (reassign) or 2 (park)
- **Old assignee:** `<profile>`
- **New assignee:** `<profile>` or **<none>**
- **D1 composite:** `<score>` (threshold: `<threshold>`)
- **Liveness verdict:** `<green|yellow|red>`
- **Decision time:** `<ISO timestamp>`
- **Reason:** `<one-line summary>`
```

### 5.3 No persistent ledger

Per D1, capability scores are **derived on demand** at routing time.
There is no persistent ledger file, no memory entries, and no model names
in any scoring input or output. Capability is measured by outcomes only.

---

## 6. Acceptance Criteria

- [ ] Procedure handles both reassign (§2.3) and park (§3.2) paths.
- [ ] Standing routing pool boundaries are respected.
- [ ] D1 scores drive qualified alternate selection.
- [ ] No model names appear in routing logic or output.
- [ ] Reconciliation tick is idempotent.
- [ ] Recovery path for returning profiles is documented.

---

## 7. References

- Spec: self-improving-loop-spec.md §2.2 (D2), §3 item 4
- D1 scorer: team-health/scripts/check_capability.py
- G1 heartbeat: team-health/scripts/check_heartbeat.py
- G2 rework-split: team-health/scripts/check_completion.py (ece2e35)
- Standing routing rule: dev → node-1/gpu-host/node-2; grok/doby only on explicit request
