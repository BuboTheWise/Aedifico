# E2E Verification — Open PRs Wiring in Daily Team Report

**Task:** t_9a2b1476 (re-cut 2/2 of t_a1942f9a; parent wiring card: t_85ee72b6)
**Verifier:** glaux session, 2027-01-01 ~12:23–12:30 PST
**Scope:** verification only, no code changes

## Step 1 — Parent wiring card status: DONE (with documented deviation)

- Wiring card `t_85ee72b6` is `done`.
- **Deviation:** the card body targeted cron `281c0bc4dc1f`, but that ID does not
  contain the wiring. It belongs to profile **nyarlathotep** (job
  `team-health-report-daily`, agent job, daily 08:00) and its 3193-char prompt has
  **no** mention of `daily_team_report.py`. The wiring card itself recorded that
  `281c0bc4dc1f` did not exist in the schedule at wiring time and created a new job instead.
- Actual wiring: cron job **`4d5ed3ce79f7`** on profile **bubo** —
  name `daily-team-report-openprs`, `no_agent=true`, `script=daily_team_report.py`,
  no args (defaults apply → `no_api=True` demo mode), daily 09:00, `deliver=local`.
- Script copies are in sync: repo `team-health/scripts/daily_team_report.py` and
  `~/.hermes/profiles/bubo/scripts/daily_team_report.py` share md5 `b5d05531…`
  (19,341 bytes).

## Step 2 — Manual trigger: OK

```
HERMES_HOME=~/.hermes/profiles/bubo hermes cron run 4d5ed3ce79f7 --accept-hooks
→ Triggered job: daily-team-report-openprs (4d5ed3ce79f7)
  Next run: 2027-01-02T09:00:00-08:00
  Ran now: succeeded.
```

Durable run record `e940448dd456` — `completed`, 2027-01-01T12:23:07-08:00.
Full stdout captured at `~/.hermes/profiles/bubo/cron/output/4d5ed3ce79f7/2027-01-01_12-23-07.md`
(copied into this evidence dir).

## Step 3 — HTML content: FAIL (two defects)

The generated report contains an "Open PRs" section, but it is **broken**:

### Defect A — tuple repr leaks into HTML (functional defect)

The section renders as a raw Python tuple instead of HTML:

```html
('<div class="section-header">Open PRs</div>\n                    <p>No open PRs detected in the monitored repositories.</p>\n...', 0)
```

**Root cause — double-tuple wrap.** In `daily_team_report.py`:

- `generate_open_prs_section()` (L140) returns `(html, exit_code)` — a tuple.
- `PRFetcher.generate_section_html()` wraps that result again:
  - L332 (API path): `return generate_open_prs_section(all_prs, self.cfg), 0`
  - L344 (demo path — the one this cron run takes): `return generate_open_prs_section(mock_prs, self.cfg), 0`
  → returns nested `((html, status), 0)`.
- `generate_html_report()` unpacks only one layer:
  `if isinstance(pr_section, tuple): html_content, _ = pr_section`
  leaving `html_content` still a tuple `(html, status)`.
- The f-string `{html_content}` therefore interpolates the tuple's `repr()` into the HTML.

Note the inconsistency: the DATA UNAVAILABLE paths (L318/L327/L337) return plain
strings, so only the normal/demo paths are affected.

### Defect B — empty-state wording deviates from spec §8

Spec `specs/open-pr-status-section.md` L349 (§8 Edge Cases, "Empty case"):
when `total == 0`, render exactly `## Open PRs (0 total)` then `No open PRs.`
and nothing else.

Script renders instead: `No open PRs detected in the monitored repositories.`
plus an extra status-count paragraph ("Status counts: Empty"), and uses an HTML
`<div class="section-header">Open PRs</div>` rather than the spec's heading form.
Both wording and structure deviate from §8.

### Defect C — JSON mirror not implemented (acceptance item cannot pass)

No acceptance criterion can be met with the current script: `daily_team_report.py`
contains **no JSON writer**. The only file output is `--output` HTML (L474); with no
args (the cron job's config) the report goes to stdout only. L341 carries a comment
"D10 JSON mirror placeholder" — never implemented. Spec §7.2 (L271) and §9 (L382)
require a JSON representation mirroring the bucket structure; nothing in the run
regenerated one. `grep -l "json.dump"` across `team-health/scripts/` confirms no
daily-report JSON emitter exists.

### Additional context — merge placement not realized

The wiring plan described merging the Open PRs section "between the PR comment
status table and the WIP table". The generated report contains only the (broken)
Open PRs section and a Kanban Horizon section; neither script nor output contains
a PR-comment-status or WIP table. Positioning therefore was never established.

## Verdict

| Acceptance item | Result |
|---|---|
| Manual trigger ran ok | PASS |
| HTML shows Open PRs section / empty-state per §8 | FAIL — Defects A & B |
| JSON mirror regenerated | FAIL — Defect C (feature absent) |

Wiring exists and executes end-to-end, but the delivered report is not spec-conformant.
Follow-up fix card recommended (assigned to bubo): unwrap the nested tuple, align
empty-state with §8, implement or explicitly descope the JSON mirror.

## Reproduction

```
# trigger (as done above)
HERMES_HOME=~/.hermes/profiles/bubo hermes cron run 4d5ed3ce79f7 --accept-hooks

# inspect captured output
cat ~/.hermes/profiles/bubo/cron/output/4d5ed3ce79f7/<run-timestamp>.md

# local repro of the defect (demo mode = cron default)
python3 ~/Projects/Aedifico/team-health/scripts/daily_team_report.py | grep -a "('<div"
```

## Artifacts (this dir)

- `cron-run-output-4d5ed3ce79f7.md` — verbatim cron delivery output (run e940448dd456)
- `generated-report.html` — extracted HTML body showing the tuple-repr defect
- `verification-findings.md` — this report