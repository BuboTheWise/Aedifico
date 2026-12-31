"""Tests for the exemplar library + few-shot dispatch injection (A).

BC-250-class: stdlib + pytest only, hermetic (no network; dynamic mode uses
a PATH shim). Run:  python -m pytest tests/test_exemplars.py -q
or:                 python tests/test_exemplars.py   (plain main loop)
"""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from exemplars import selector  # noqa: E402

SEEDS = ROOT / "exemplars" / "seeds"
SCHEMA = ROOT / "exemplars" / "schema.json"
POINTERS = ROOT / "exemplars" / "pointers.json"
BUDGET = 4096


# ---------- seed set ----------

def test_seeds_all_valid():
    files = sorted(SEEDS.glob("*.json"))
    assert len(files) >= 6, f"expected a real seed set, found {len(files)}"
    ids = set()
    for p in files:
        e = json.loads(p.read_text(encoding="utf-8"))
        for f in ("id", "pattern", "context", "applicable_scope", "snippet", "source", "status", "created"):
            assert f in e and e[f] not in (None, "", []), f"{p.name}: missing {f}"
        import re
        assert re.fullmatch(r"[a-z0-9][a-z0-9-]{2,63}", e["id"]), f"{p.name}: bad id {e['id']}"
        assert e["id"] not in ids, f"duplicate id {e['id']}"
        ids.add(e["id"])
        assert e["status"] in ("seed", "curated", "candidate", "dynamic")
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", e["created"])
        n = len(e["snippet"].encode("utf-8"))
        assert n <= BUDGET, f"{p.name}: snippet {n}B exceeds [D] rule-3 budget"


def test_schema_file_valid():
    s = json.loads(SCHEMA.read_text(encoding="utf-8"))
    assert s["type"] == "object"
    for f in ("id", "pattern", "context", "applicable_scope", "snippet", "source", "status", "created"):
        assert f in s["required"]
        assert f in s["properties"]
    assert s["properties"]["status"]["enum"] == ["seed", "curated", "candidate", "dynamic"]


def test_pointers_registry_shape():
    data = json.loads(POINTERS.read_text(encoding="utf-8"))
    assert "pointers" in data
    for row in data["pointers"]:
        assert row.get("key")
        assert isinstance(row.get("applicable_scope", []), list)


# ---------- selector engine ----------

def _entry(i, scope, pattern="alpha beta gamma", snippet="canonical text here"):
    return {
        "id": f"e{i}",
        "pattern": pattern,
        "context": "test context",
        "applicable_scope": scope,
        "snippet": snippet,
        "source": "test",
        "status": "seed",
        "created": "2026-01-01",
    }


def test_selector_merit_order_and_determinism():
    pool = [
        _entry(1, ["qa"], pattern="quantum flux capacitor"),
        _entry(2, ["qa", "review"], pattern="qa gate verdict evidence"),
        _entry(3, ["git"], pattern="merge base branch hygiene"),
    ]
    task = "QA gate verdict for the qa review process"
    once = selector.select(pool, task, k=2)
    twice = selector.select(pool, task, k=2)
    assert [e["id"] for e in once] == [e["id"] for e in twice], "selection must be deterministic"
    assert once[0]["id"] == "e2", f"expected scope+pattern match to rank first, got {once[0]['id']}"


def test_selector_zero_score_dropped():
    pool = [_entry(1, ["memchorus"], pattern="palace drawer pointer")]
    assert selector.select(pool, "zzz quantum foom", k=3) == []


def test_render_budget_single_heading():
    big = _entry(1, ["qa"], snippet="word " * 4000)  # ~20KB
    small = _entry(2, ["qa"], snippet="small canonical snippet")
    block, stats = selector.render_block([big, small], max_bytes=BUDGET)
    assert block is not None
    assert len(block.encode("utf-8")) <= BUDGET
    assert block.count("### Exemplar Snippet") == 1, "exactly one heading ([D] rule 3)"
    assert stats["truncated"], "oversized snippet must be recorded as truncated"
    # top entry took the budget -> second must be dropped, not pushed over
    assert stats["emitted"] == 1 and "e2" in stats["dropped"]


def test_render_two_small_fit():
    a = _entry(1, ["qa"], snippet="first canonical snippet")
    b = _entry(2, ["qa"], snippet="second canonical snippet")
    block, stats = selector.render_block([a, b], max_bytes=BUDGET)
    assert block is not None
    assert len(block.encode("utf-8")) <= BUDGET
    assert stats["emitted"] == 2 and not stats["dropped"]


def test_render_no_fit_returns_none():
    block, stats = selector.render_block([], max_bytes=BUDGET)
    assert block is None and stats["emitted"] == 0


def test_is_internal_artifact():
    envelope = {
        "success": True,
        "name": "team-dev-process",
        "content": "---\nname: team-dev-process\n",
        "skill_dir": "/x/skills",
        "readiness_status": "ready",
        "usage_hint": "load with skill_view",
        "related_skills": ["a"],
        "setup_needed": [],
    }
    assert selector.is_internal_artifact(envelope)
    assert selector.is_internal_artifact('{"skill_dir": "/x", "setup_needed": []}')
    clean = "memchorus-recall retrieve returns the stored memory, not a tool-result envelope"
    assert not selector.is_internal_artifact(clean)
    # one incidental mention, small body -> not an artifact
    assert not selector.is_internal_artifact("note: setup_needed was checked once")


def test_truncate_bytes_multibyte():
    text = "héllo " * 100  # multibyte chars
    out = selector.truncate_bytes(text, 30)
    assert len(out.encode("utf-8")) <= 30
    out.encode("utf-8").decode("utf-8")  # no split codepoints


def test_load_entries_skips_malformed(tmp_path):
    (tmp_path / "good.json").write_text(
        json.dumps(_entry(1, ["qa"])), encoding="utf-8"
    )
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "missing.json").write_text('{"id": "x"}', encoding="utf-8")
    warnings = []
    entries, warns = selector.load_entries(tmp_path, log=warnings.append)
    assert len(entries) == 1
    assert len(warns) == 2


# ---------- inject CLI end-to-end ----------

def _run_inject(*args, env_extra=None):
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "exemplars.inject", *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
    )


def test_inject_cli_static_match():
    r = _run_inject("--title", "Fix memchorus retrieve pointer for the memory system", "--no-dynamic")
    assert r.returncode == 0, r.stderr
    assert r.stdout.count("### Exemplar Snippet") == 1
    assert len(r.stdout.encode("utf-8")) <= BUDGET
    assert "error" not in r.stderr.lower()


def test_inject_cli_no_match():
    r = _run_inject("--title", "zzz-quantum-foom xyrph", "--no-dynamic")
    assert r.returncode == 3, r.stderr
    assert "### Exemplar Snippet" not in r.stdout
    assert "no-exemplar" in r.stderr


def test_inject_cli_json_report():
    r = _run_inject("--title", "qa gate verdict review", "--no-dynamic", "--json")
    assert r.returncode == 0
    rep = json.loads(r.stdout)
    assert rep["block"] is not None
    assert rep["selected"]
    assert rep["stats"]["emitted"] >= 1


def _fake_recall(tmp_path, body: str, name="memchorus-recall"):
    script = tmp_path / name
    script.write_text(
        "#!/usr/bin/env python3\nimport sys\nprint(sys.argv[1])\n",  # placeholder replaced below
        encoding="utf-8",
    )
    # real shim: ignore subcommand, print the canned body
    script.write_text(
        f"#!/bin/sh\necho '{body}'\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


def test_inject_cli_dynamic_rejects_envelope(tmp_path):
    envelope = (
        '{"success": true, "name": "team-dev-process", "content": "---\\nname: team-dev-process", '
        '"skill_dir": "/x/skills", "readiness_status": "ready", "usage_hint": "load with skill_view", '
        '"related_skills": ["a"], "setup_needed": []}'
    )
    _fake_recall(tmp_path, envelope)
    r = _run_inject(
        "--title", "memchorus retrieve memory palace pointer",
        "--pointers", str(POINTERS),
        env_extra={"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
    )
    assert r.returncode == 0, f"static layer must still match: {r.stderr}"
    assert "rejected" in r.stderr, f"rejection must be visible: {r.stderr}"
    # the *envelope JSON* must not leak (the static seed legitimately names the signature words)
    assert '"skill_dir": "/x/skills"' not in r.stdout, "envelope must not leak into the block"
    assert r.stdout.count("### Exemplar Snippet") == 1


def test_inject_cli_dynamic_injects_clean_body(tmp_path):
    body = "canonical live exemplar: verify the palace pointer body before injection"
    _fake_recall(tmp_path, body)
    r = _run_inject(
        "--title", "memchorus retrieve memory palace pointer",
        "--pointers", str(POINTERS),
        env_extra={"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
    )
    assert r.returncode == 0, r.stderr
    assert "canonical live exemplar" in r.stdout
    assert len(r.stdout.encode("utf-8")) <= BUDGET


def test_inject_cli_dynamic_cli_failure_visible(tmp_path):
    script = tmp_path / "memchorus-recall"
    script.write_text("#!/bin/sh\necho 'boom' >&2\nexit 7\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    r = _run_inject(
        "--title", "memchorus retrieve memory palace pointer",
        "--pointers", str(POINTERS),
        env_extra={"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
    )
    assert r.returncode == 0, "static layer survives a dynamic failure"
    assert "exit 7" in r.stderr, f"failure must be visible: {r.stderr}"


if __name__ == "__main__":
    import tempfile
    fns = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in fns:
        sig = getattr(fn, "__code__").co_varnames[: fn.__code__.co_argcount]
        if sig == ("tmp_path",):
            with tempfile.TemporaryDirectory() as td:
                try:
                    fn(Path(td))
                    print(f"PASS {name}")
                except AssertionError as e:
                    failed += 1
                    print(f"FAIL {name}: {e}")
        else:
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as e:
                failed += 1
                print(f"FAIL {name}: {e}")
    sys.exit(1 if failed else 0)
