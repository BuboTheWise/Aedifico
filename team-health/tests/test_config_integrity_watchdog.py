"""Tests for config_integrity_watchdog.py — clobber detection + bounded auto-restore.

Incident under test (anchor t_c7dc7679): a QA fixture overwrote bubo's live
config.yaml with a dead-host stub (base_url -> dead-host.example.com),
undetected for hours. The watchdog must: detect stub-size / dead-host /
model-missing clobbers, auto-restore from last-known-good within budget,
raise one alert card per broken signature (no stacking), and never record a
clobbered config as last-known-good.
"""
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "config_integrity_watchdog.py"


def load_module():
    spec = importlib.util.spec_from_file_location("ciw_test", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


ciw = load_module()


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------
GOOD_CONFIG = """\
# Hermes profile config (test fixture — shaped like the live configs)
model:
  provider: testprov
  base_url: http://{host}:{port}/v1
  api_mode: chat
providers:
  testprov:
    base_url: http://{host}:{port}/v1
    api_mode: chat
    model: {model}
context:
  token_limit: 8192
  max_turns: 50
"""

STUB_CONFIG = """\
model:
  provider: cthugha
  base_url: http://dead-host.example.com:11434/v1
providers:
  cthugha:
    base_url: http://dead-host.example.com:11434/v1
    model: qwen38-uncensored-mtp:latest
"""


def pad(text, minimum=600):
    out = text
    while len(out) < minimum:
        out += "# padding line to keep this config above the stub threshold\n"
    return out


def make_profile(root: Path, name: str, content: str) -> Path:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    p = d / "config.yaml"
    p.write_text(content)
    return p


def make_kanban_db(path: Path):
    con = sqlite3.connect(str(path))
    con.execute(
        "CREATE TABLE tasks ("
        " id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT, assignee TEXT,"
        " status TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 0,"
        " created_by TEXT, created_at INTEGER NOT NULL,"
        " workspace_kind TEXT NOT NULL DEFAULT 'scratch',"
        " idempotency_key TEXT, consecutive_failures INTEGER NOT NULL DEFAULT 0,"
        " goal_mode INTEGER NOT NULL DEFAULT 0, block_recurrences INTEGER NOT NULL DEFAULT 0)"
    )
    con.commit()
    con.close()


class ModelServer:
    def __init__(self, models, bind="127.0.0.2"):
        # 127.0.0.2: reachable loopback that is NOT in the sentinel regex
        # (127.0.0.1 IS a sentinel — the stub pattern must keep flagging it).
        payload = {"data": [{"id": m} for m in models]}

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.endswith("/v1/models") or self.path.endswith("/api/tags"):
                    body = json.dumps(payload if "/v1/" in self.path
                                     else {"models": [{"name": m} for m in models]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer((bind, 0), H)
        self.port = self.httpd.server_address[1]
        self.t = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.t.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def env(tmp_path):
    """profiles root + state dir + kanban db + fake model host."""
    server = ModelServer(["goodmodel:latest"])
    root = tmp_path / "profiles"
    state = tmp_path / "state"
    kdb = tmp_path / "kanban.db"
    make_kanban_db(kdb)
    os.environ["HERMES_KANBAN_DB"] = str(kdb)
    yield {
        "root": root, "state": state, "kdb": kdb,
        "host": "127.0.0.1", "port": server.port, "server": server,
    }
    server.close()
    os.environ.pop("HERMES_KANBAN_DB", None)


def run_watchdog(env, profile="p1", extra=None):
    args = [
        "--profiles-root", str(env["root"]),
        "--state-dir", str(env["state"]),
        "--kanban-db", str(env["kdb"]),
        "--min-size", "512",
        "--max-restores", "3",
        "--timeout", "2",
        "--no-evidence",
    ]
    if extra:
        args += extra
    rc = ciw.main(args)
    return rc


def cards(kdb: Path):
    con = sqlite3.connect(str(kdb))
    rows = con.execute("SELECT id, title, status, assignee, idempotency_key FROM tasks").fetchall()
    con.close()
    return rows


def state_json(env):
    return json.loads((env["state"] / "state.json").read_text())


def cfg_content(env, name="p1"):
    return (env["root"] / name / "config.yaml").read_text()


# ---------------------------------------------------------------------------
# scanner + sentinel
# ---------------------------------------------------------------------------
def test_sentinel_host_detection():
    for url in ("http://dead-host.example.com:11434/v1",
                "http://localhost:11434/v1",
                "http://127.0.0.1:11434",
                "http://0.0.0.0:8080/v1",
                "http://fixture.nous.local:11434/v1",
                "http://stub.example.org/v1"):
        assert ciw.sentinel_hit(url), url
    for url in ("http://cthugha:11434/v1",
                "http://nyacom:11434/v1",
                "http://192.168.1.5:11434/v1",
                "http://box@aletheia.local:11434".replace("@", "")):
        assert not ciw.sentinel_hit(url), url


def test_scan_config_pairs(tmp_path):
    cfg = tmp_path / "c.yaml"
    cfg.write_text(GOOD_CONFIG.format(host="h", port=11434, model="goodmodel:latest"))
    s = ciw.scan_config(cfg)
    assert s["base_urls"] == ["http://h:11434/v1", "http://h:11434/v1"]
    assert s["model_refs"] == ["goodmodel:latest"]
    assert s["pairs"][0] == {"base_url": "http://h:11434/v1", "model": "goodmodel:latest"}
    # /v1 and bare forms collapse to one host group
    groups = ciw.group_pairs_by_host(s["pairs"])
    assert list(groups.keys()) == [("http", "h", 11434)]


# ---------------------------------------------------------------------------
# green path
# ---------------------------------------------------------------------------
def test_green_run_creates_baseline(env):
    make_profile(env["root"], "p1", pad(GOOD_CONFIG.format(
        host=env["host"], port=env["port"], model="goodmodel:latest")))
    rc = run_watchdog(env)
    assert rc == 0, "clean config must be green"
    snap = env["state"] / "snapshots" / "p1.yaml"
    meta = json.loads((env["state"] / "snapshots" / "p1.meta.json").read_text())
    assert snap.read_text() == cfg_content(env)
    assert meta["size"] == len(snap.read_bytes())
    assert meta["model_refs"] == ["goodmodel:latest"]
    assert cards(env["kdb"]) == []


def test_model_present_on_host_passes(env):
    make_profile(env["root"], "p1", pad(GOOD_CONFIG.format(
        host=env["host"], port=env["port"], model="goodmodel:latest")))
    rc = run_watchdog(env)
    assert rc == 0
    meta = json.loads((env["state"] / "snapshots" / "p1.meta.json").read_text())
    assert "goodmodel:latest" in meta["model_refs"]


# ---------------------------------------------------------------------------
# clobber detection + restore
# ---------------------------------------------------------------------------
def test_dead_host_stub_clobber_flags_and_restores(env):
    good = pad(GOOD_CONFIG.format(host=env["host"], port=env["port"], model="goodmodel:latest"))
    make_profile(env["root"], "p1", good)
    assert run_watchdog(env) == 0  # baseline

    # clobber it (incident shape)
    (env["root"] / "p1" / "config.yaml").write_text(STUB_CONFIG)
    rc = run_watchdog(env)
    assert rc == 2, "clobber must be red"
    # restored content == last-known-good
    assert cfg_content(env) == good
    # stashed clobbered file kept
    stashed = list((env["state"] / "stashed").glob("p1-*.yaml"))
    assert len(stashed) == 1 and "dead-host.example.com" in stashed[0].read_text()
    # alert card raised
    rows = cards(env["kdb"])
    assert len(rows) == 1
    assert rows[0][2] == "blocked"
    assert rows[0][3] == "nyarlathotep"
    assert rows[0][4].startswith("config-watchdog:p1:")
    # state records the restore
    st = state_json(env)
    assert st["restores"]["p1"][0]["clobber"] and "stub_size" in st["restores"]["p1"][0]["clobber"]
    assert "dead_host" in st["restores"]["p1"][0]["clobber"]


def test_stub_size_without_snapshot_flags_no_restore(env):
    # first run straight into a stub: no baseline -> flag + card, no restore
    make_profile(env["root"], "p1", STUB_CONFIG)
    rc = run_watchdog(env)
    assert rc == 2
    rows = cards(env["kdb"])
    assert len(rows) == 1
    assert "trusted snapshot" in (rows[0][2] or "")
    # clobbered config NOT recorded as last-known-good
    assert not (env["state"] / "snapshots" / "p1.yaml").exists()
    assert cfg_content(env) == STUB_CONFIG  # untouched (nothing trusted to restore from)


def test_shrunken_detection(env):
    big = pad(GOOD_CONFIG.format(host=env["host"], port=env["port"], model="goodmodel:latest"), 2000)
    make_profile(env["root"], "p1", big)
    assert run_watchdog(env, extra=["--min-size", "100"]) == 0
    # shrink to 40% (but above the 100-byte stub threshold)
    shrunken = big[: int(len(big) * 0.4)]
    (env["root"] / "p1" / "config.yaml").write_text(shrunken)
    rc = run_watchdog(env, extra=["--min-size", "100", "--no-restore"])
    assert rc == 2
    st = state_json(env)
    assert "shrunken" in st["incidents"][-1]["clobber"]
    # stub_size must NOT fire (size >= min-size)
    assert "stub_size" not in st["incidents"][-1]["clobber"]


def test_missing_config_restored_from_snapshot(env):
    good = pad(GOOD_CONFIG.format(host=env["host"], port=env["port"], model="goodmodel:latest"))
    make_profile(env["root"], "p1", good)
    assert run_watchdog(env) == 0
    (env["root"] / "p1" / "config.yaml").unlink()
    rc = run_watchdog(env)
    assert rc == 2
    assert cfg_content(env) == good
    st = state_json(env)
    assert "missing" in st["incidents"][-1]["clobber"]


def test_model_missing_flags_red(env):
    # host serves goodmodel:latest, config references absentmodel:latest
    make_profile(env["root"], "p1", pad(GOOD_CONFIG.format(
        host=env["host"], port=env["port"], model="absentmodel:latest")))
    rc = run_watchdog(env)
    assert rc == 2
    st = state_json(env)
    assert "model_missing" in st["incidents"][-1]["clobber"]
    # no snapshot existed -> no restore, alert raised
    assert st["incidents"][-1]["action"] == "skipped_no_snapshot"
    assert len(cards(env["kdb"])) == 1


def test_model_inconclusive_is_soft_not_clobber(env):
    # 192.0.2.1 (TEST-NET, unroutable) -> endpoint unreachable -> inconclusive
    make_profile(env["root"], "p1", pad(GOOD_CONFIG.format(
        host="192.0.2.1", port=9, model="goodmodel:latest")))
    rc = run_watchdog(env, extra=["--no-dns"])
    assert rc == 1, "unreachable model host is soft (heartbeat owns liveness), not clobber"
    st = state_json(env)
    assert "model_missing" not in st["incidents"][-1].get("clobber", [])
    assert "inconclusive" in st["incidents"][-1].get("soft", [])
    # still baselined (content is plausibly fine)
    assert (env["state"] / "snapshots" / "p1.yaml").exists()


# ---------------------------------------------------------------------------
# budget + dedupe
# ---------------------------------------------------------------------------
def test_restore_budget_enforced(env):
    good = pad(GOOD_CONFIG.format(host=env["host"], port=env["port"], model="goodmodel:latest"))
    make_profile(env["root"], "p1", good)
    assert run_watchdog(env, extra=["--max-restores", "2"]) == 0

    def reclobber():
        (env["root"] / "p1" / "config.yaml").write_text(STUB_CONFIG)

    reclobber(); assert run_watchdog(env, extra=["--max-restores", "2"]) == 2
    reclobber(); assert run_watchdog(env, extra=["--max-restores", "2"]) == 2
    reclobber()
    rc = run_watchdog(env, extra=["--max-restores", "2"])
    assert rc == 2  # still red — clobber detected
    st = state_json(env)
    assert len(st["restores"]["p1"]) == 2
    assert st["incidents"][-1]["action"] == "skipped_budget_exhausted"
    # same broken signature -> ONE card (re-commented, not stacked)
    assert len(cards(env["kdb"])) == 1


def test_dry_run_writes_nothing(env):
    good = pad(GOOD_CONFIG.format(host=env["host"], port=env["port"], model="goodmodel:latest"))
    make_profile(env["root"], "p1", good)
    assert ciw.main(["--profiles-root", str(env["root"]), "--state-dir", str(env["state"]),
                     "--kanban-db", str(env["kdb"]), "--dry-run"]) == 0
    # dry-run: no snapshot written, no state file, no board
    assert not (env["state"] / "snapshots" / "p1.yaml").exists()
    assert not (env["state"] / "state.json").exists()
    assert cards(env["kdb"]) == []


def test_no_board_mode(env):
    make_profile(env["root"], "p1", STUB_CONFIG)
    rc = run_watchdog(env, extra=["--no-board"])
    assert rc == 2
    assert cards(env["kdb"]) == []


# ---------------------------------------------------------------------------
# evidence + misc
# ---------------------------------------------------------------------------
def test_evidence_file_shared_schema(env, tmp_path):
    make_profile(env["root"], "p1", pad(GOOD_CONFIG.format(
        host=env["host"], port=env["port"], model="goodmodel:latest")))
    ev = tmp_path / "ev" / "ci.json"
    rc = ciw.main(["--profiles-root", str(env["root"]), "--state-dir", str(env["state"]),
                   "--kanban-db", str(env["kdb"]), "--evidence-path", str(ev)])
    assert rc == 0
    payload = json.loads(ev.read_text())
    rec = payload["records"][0]
    assert rec["profile"] == "p1"
    assert rec["scope"] == "config-integrity"
    assert rec["check"] == "profile-config-clobber"
    assert rec["result"]["status"] == "green"
    assert "time" in rec and "time" in payload


def test_no_profiles_root_is_failure(env):
    rc = ciw.main(["--profiles-root", "/nonexistent/root/xyz",
                   "--state-dir", str(env["state"]), "--kanban-db", str(env["kdb"]),
                   "--no-evidence"])
    assert rc == 3


def test_explicit_profile_list_and_exclude(env):
    make_profile(env["root"], "a", pad(GOOD_CONFIG.format(
        host=env["host"], port=env["port"], model="goodmodel:latest")))
    make_profile(env["root"], "b", pad(GOOD_CONFIG.format(
        host=env["host"], port=env["port"], model="goodmodel:latest")))
    rc = ciw.main(["--profiles-root", str(env["root"]), "--state-dir", str(env["state"]),
                   "--kanban-db", str(env["kdb"]), "--profiles", "a", "--no-evidence"])
    assert rc == 0
    assert (env["state"] / "snapshots" / "a.yaml").exists()
    assert not (env["state"] / "snapshots" / "b.yaml").exists()
