# Exemplar Library + Few-Shot Dispatch Injection

Status: spec:
Card: t_2af675af (epic t_9d8e3b86)
Siblings: [C] t_bc380424 (done — MemChorus PR #380 open, QA t_1df21799 pending) · [D] t_21365cc3 (done — rules 1–3) · [B] t_ec6daabb (ready — correction→exemplar pipeline)
Vision anchor: do things → recall live experience (C) → corrections become curated exemplars (B) → few-shot injection at dispatch (this card) → human taste gates high-visibility output (D).

## Problem

Workers on the BC-250 class (qwen3.5:9B) dispatch zero-shot: they read the card
body and nothing else at startup. The fleet's accumulated lessons — context
death anchors, card-body budget, branch hygiene, envelope-artifact rejection —
live in skill files that the worker may never load, so the same defects
recur. "Show, don't tell": the right exemplar, in-context at dispatch time,
is worth more than any additional prose rule.

## Decisions

- **D1 — Two layers, one mechanism.** Static curated layer (`exemplars/seeds/*.json`)
  + dynamic live-recall layer (`exemplars/pointers.json` registry → `memchorus-recall
  retrieve`). No parallel store, no new retrieval framework: the dynamic layer
  rides the existing memchorus-recall CLI.
- **D2 — Schema aligns with [D] rule 2.** Field names (`pattern`, `context`,
  `applicable_scope`) match the convention [D] established, so [B]'s pipeline
  output feeds the library with zero translation (corrections-as-data, card
  acceptance 5). One JSON shape is read by the selector, the curation pipeline,
  and QA.
- **D3 — Injection surface = the card body.** The canonical block is one
  `### Exemplar Snippet` heading, <4096 bytes rendered ([D] rule 3). Card body
  flows into `worker_context` at dispatch — the spawned worker receives the
  exemplar with no new tool, no new step, no network dependency in static mode.
- **D4 — Merit selection, deterministic.** Scope-tag match (3) > pattern
  overlap (2) > snippet/context overlap (1); ties broken on id; budget enforced
  at render time (drop or truncate, recorded in stats). Two identical dispatches
  produce identical blocks — testable on the weak tier.
- **D5 — Consumer-side envelope guard.** Every retrieved body is validated
  before injection (2+ envelope signatures, or 1+ while over budget ⇒ reject,
  log visibly, keep going). This mirrors the [C] fix (MemChorus PR #380,
  GAP097 `_is_internal_artifact`) on the consumer side, so injection is safe
  both before and after that PR merges and reinstalls.
- **D6 — BC-250-class runtime.** stdlib only (json, re, subprocess, argparse,
  pathlib, shutil); no network in static mode; dynamic retrieval is bounded
  (per-pointer timeout) and failure-visible — every degraded path emits a
  stderr line or a JSON `dynamic` report field. Exit codes: 0 = block, 3 = no
  match, 1 = library error.

## Deliverables

| Path | Role |
|---|---|
| `exemplars/schema.json` | Exemplar entry contract (8 required fields) |
| `exemplars/selector.py` | tokenize / score / select / render / envelope guard (pure) |
| `exemplars/inject.py` | Dispatch CLI: `python -m exemplars.inject --title …` |
| `exemplars/seeds/*.json` | 8 exemplars promoted from existing skill lessons/mistakes |
| `exemplars/pointers.json` | Dynamic pointer registry ([B] writes, inject.py reads) |
| `tests/test_exemplars.py` | 17 hermetic tests (shimmed dynamic layer, no network) |
| `stable/development-process/SKILL.md` | [D] rules folded in (were profile-copy only) + dispatch-injection rule |
| `stable/team-dev-process/SKILL.md` | Dispatch-injection rule at card creation |

## Acceptance (card t_2af675af) → verification

1. **Schema + seed set** — `exemplars/schema.json`; 8 seeds, each ≤4KB, each
   traceable (`source` field). Verify: `python -m pytest tests/test_exemplars.py::test_seeds_all_valid -q`.
2. **Dispatch-time top-k injection** — `python -m exemplars.inject --title …`
   emits one `### Exemplar Snippet` block, ≤4096 B, deterministic ordering.
   Verify: `test_inject_cli_static_match`, `test_inject_cli_json_report`.
3. **Dynamic phase (post-[C])** — live run against the current install:
   `learning-182c15a743dc3cef` retrieved (76,181-char skill_view envelope) →
   **rejected with visible warning** → static layer still emits → exit 0.
   Re-verify after PR #380 merges + reinstalls (QA card checklist).
4. **Snippet convention** — one heading, <4KB per card, enforced at render.
   Verify: `test_render_budget_single_heading`, `test_render_two_small_fit`.
5. **Corrections-as-data** — [B]'s write path is palace + registry entry;
   inject.py reads the same registry. Contract documented in
   `exemplars/pointers.json` + `specs/exemplar-few-shot-dispatch.md`; cross-
   referenced on card t_ec6daabb. No second mechanism exists.

## QA handoff (executed-QA gate)

- `python -m pytest tests/test_exemplars.py test_aedifico.py test_aedicto.py test_board_server.py test_dryrun.py test_errors.py -q` — full suite (38 tests, regression-clean)
- `python -m exemplars.inject --title "Fix MemChorus pointer retrieval for the memory palace" --json` — dynamic rejection + static emission, exit 0
- Skill parity: version + sha256 on every profile mirror (cthugha, glaux, bubo, grok, nyarlathotep)
- Post-PR#380: re-run the live dynamic verification with a clean pointer body
