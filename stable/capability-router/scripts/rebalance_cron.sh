#!/usr/bin/env bash
# capability-router workload rebalance — cron wrapper (no-agent job).
# Canonical source: Aedifico repo stable/capability-router/scripts/.
# Silent when the pool is balanced; prints a one-liner only when cards moved
# or the mechanism reports a structural note (e.g. <2 active members).
set -uo pipefail

REPO="${AEDIFICO_REPO:-$HOME/Projects/Aedifico}"
ROUTER="$REPO/stable/capability-router/scripts/capability_router.py"

out="$(python3 "$ROUTER" --rebalance 2>&1)"
rc=$?
if [ $rc -ne 0 ]; then
    echo "REBALANCE ERROR rc=$rc: $out"
    exit $rc
fi

# Emit only lines that indicate actual work or a structural note.
echo "$out" | grep -E "Rebalance \(moved [1-9]|Rebalance: " || true