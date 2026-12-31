"""Selection + rendering engine for the exemplar library.

BC-250-class: stdlib only, no I/O beyond the seed directory, no network,
no randomness. Selection is by merit (task-scope match) with a stable
deterministic tie-break, and rendering enforces the card-body budget at
render time — the selector can never emit more than the card body can carry
([D] rule 3: one '### Exemplar Snippet' heading, <4KB per card).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

BUDGET_DEFAULT = 4096  # bytes — [D] rule 3 card-body budget
HEADER = "### Exemplar Snippet\n\n"
SEP = "\n\n---\n\n"

REQUIRED_FIELDS = ("id", "pattern", "context", "applicable_scope", "snippet", "source")

# Signatures of a skill_view / tool-result envelope (the [C] defect class:
# a raw ~76KB skill_view envelope stored as the memory body, so retrieve
# returned a config dump instead of the memory). Two or more of these in the
# retrieved body means it is an artifact, not the exemplar — reject it.
ENVELOPE_SIGNATURES = (
    "skill_dir",
    "readiness_status",
    "usage_hint",
    "related_skills",
    "setup_needed",
)

_STOPWORDS = frozenset(
    """a an and are as at be but by for from has have he her him his if in
    into is it its no not of on or she that the this to was were will with
    you your we our they their when which while what how why where then than
    do does did can could should would may might must""".split()
)
_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_\-]*")


def tokenize(text: str) -> list[str]:
    """Lowercase tokens, len>2, stopwords removed."""
    return [
        t
        for t in _TOKEN_RE.findall((text or "").lower())
        if len(t) > 2 and t not in _STOPWORDS
    ]


def is_internal_artifact(body, *, size_limit: int = 16384) -> bool:
    """True when `body` looks like a tool-result/skill_view envelope.

    Mirrors the [C] consumer-side guard (MemChorus PR #380, GAP097
    _is_internal_artifact): >=2 envelope signatures anywhere in the body, or
    >=1 signature in an over-limit body. Works on dict, list, or raw text.
    """
    text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    hits = sum(1 for sig in ENVELOPE_SIGNATURES if sig in text)
    if hits >= 2:
        return True
    return len(text) > size_limit and hits >= 1


def truncate_bytes(text: str, max_bytes: int, *, suffix: str = " \u2026") -> str:
    """Shorten `text` to <= max_bytes UTF-8 without splitting a codepoint."""
    enc = text.encode("utf-8")
    if len(enc) <= max_bytes:
        return text
    s = suffix.encode("utf-8")
    cut = max(0, max_bytes - len(s))
    while cut > 0 and (enc[cut] >> 6) == 0b11:  # continuation byte -> back off
        cut -= 1
    return enc[:cut].decode("utf-8", errors="ignore") + suffix


def load_entries(seeds_dir, *, log=print):
    """Load exemplar entries from a seed directory.

    Returns (entries, warnings). Malformed files are skipped with a visible
    warning — never a crash, never a silent drop.
    """
    d = Path(seeds_dir)
    if not d.is_dir():
        return None, [f"seeds dir missing: {d}"]
    entries, warnings = [], []
    for p in sorted(d.glob("*.json")):
        try:
            e = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            warnings.append(f"{p.name}: unreadable ({exc}); skipped")
            continue
        if not isinstance(e, dict):
            warnings.append(f"{p.name}: not an object; skipped")
            continue
        missing = [f for f in REQUIRED_FIELDS if f not in e or e[f] in (None, "", [])]
        if missing:
            warnings.append(f"{p.name}: missing fields {missing}; skipped")
            continue
        entries.append(e)
    return entries, warnings


def load_pointers(path, *, log=print):
    """Load the dynamic pointer registry ([B] writes, inject.py reads)."""
    p = Path(path)
    if not p.exists():
        return [], [f"pointers registry missing: {p}"]
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [], [f"pointers registry unreadable: {exc}"]
    pointers = []
    for row in data.get("pointers", []):
        if isinstance(row, dict) and row.get("key"):
            pointers.append(row)
    return pointers, []


def score(entry: dict, task_text: str) -> int:
    """Merit score: scope-tag match (3) > pattern overlap (2) > snippet/context
    overlap (1). Deterministic; zero when the task text tokenizes to nothing.
    """
    toks = set(tokenize(task_text))
    if not toks:
        return 0
    s = 0
    for tag in entry.get("applicable_scope", []):
        tag_toks = set(tokenize(tag))
        if tag_toks & toks:
            s += 3
    for field, weight in (("pattern", 2), ("snippet", 1), ("context", 1)):
        for t in tokenize(entry.get(field, "")):
            if t in toks:
                s += weight
    return s


def select(entries: list[dict], task_text: str, k: int = 3) -> list[dict]:
    """Top-k by merit; deterministic tie-break on id. Drops zero-score entries."""
    scored = [(score(e, task_text), str(e.get("id", "")), e) for e in entries]
    scored = [t for t in scored if t[0] > 0]
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [e for _, _, e in scored[:k]]


def render_block(selected: list[dict], max_bytes: int = BUDGET_DEFAULT):
    """Render the canonical snippet block.

    Guarantees: at most one '### Exemplar Snippet' heading, total rendered
    size <= max_bytes, single-snippet overflow truncated (recorded in stats).
    Returns (block_or_None, stats) — block is None when nothing fit.
    """
    stats = {"emitted": 0, "truncated": [], "dropped": []}
    parts = []
    used = len(HEADER.encode("utf-8"))
    it = list(selected)
    for idx, e in enumerate(it):
        snip = (e.get("snippet") or "").strip()
        eid = str(e.get("id", "?"))
        if not snip:
            stats["dropped"].append(eid)
            continue
        sep_len = len(SEP.encode("utf-8")) if parts else 0
        room = max_bytes - used - sep_len
        if room < 16:  # no meaningful room left -> drop the rest
            stats["dropped"].extend(str(x.get("id", "?")) for x in it[idx:])
            break
        if len(snip.encode("utf-8")) > room:
            snip = truncate_bytes(snip, room)
            stats["truncated"].append(eid)
        parts.append(snip)
        used += sep_len + len(snip.encode("utf-8"))
        stats["emitted"] += 1
    if not parts:
        return None, stats
    return HEADER + SEP.join(parts), stats
