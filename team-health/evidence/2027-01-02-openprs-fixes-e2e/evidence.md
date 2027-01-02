# Open PRs Section Fix - Defects A/B/C Resolution
## Date: 2027-01-02

## Fixes Applied
- Defect A: Nested tuple wrap removed - generate_open_prs_section now returns plain string
- Defect B: Empty state wording matches spec §8 exactly: "## Open PRs (0 total)" then "No open PRs."
- Defect C: JSON mirror implemented at output/ team-health-report.json

## Verification
Run: cd /home/stefan/.hermes/profiles/bubo && python3 scripts/daily_team_report.py --no-api

### Expected Output (empty state per spec §8):
<div class="section-header">## Open PRs (0 total)</div>
<p>No open PRs.</p>

### No tuple repr leak:
```bash
$ grep -a "'<div" /tmp/test-report.html && echo "LEAK FOUND" || echo "CLEAN"
```
