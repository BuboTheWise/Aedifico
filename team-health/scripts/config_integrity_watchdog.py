#!/usr/bin/env python3
"""Config-integrity watchdog — team-health check (detection + bounded auto-restore).

Detects clobbered / stubbed profile ``config.yaml`` files, auto-restores them
from the last-known-good snapshot within a bounded per-profile budget, and
raises an alert card on the kanban board.

Origin — the 2027-01-01 incident (anchor t_c7dc7679): a QA fixture's
``setup_profile_config`` hardcoded the real profiles dir and overwrote bubo's
live ``config.yaml`` with a dead-host stub (``base_url`` ->
``dead-host.example.com``) twice in one day. Detection was manual ("Bubo broke
again") and sat for hours in a crash loop.

User rule (2027-01-01, codified in team-dev-process Pattern 3): **kanban tasks
must never reconfigure local profiles.** This watchdog is the backstop the
rule requires. It is the only team-health component allowed to write a
profile ``config.yaml``, and only as a *restore from last-known-good* — never
a reconfiguration. Kanban workers stay read-only against profiles.

Checks (per live profile = a dir under the profiles root containing
``config.yaml``):

  clobber patterns (red findings):
    missing        profile dir lost its config.yaml (and had a snapshot)
    stub_size      file smaller than --min-size (default 512 bytes)
    shrunken       file < 50% of the last-known-good snapshot size
    dead_host      a base_url host is a sentinel: dead-host, example.*,
                   localhost, 127.0.0.1, 0.0.0.0, fixture, fake, stub,
                   placeholder, changeme, invalid, none, dummy, mock, ...
    model_missing  the target model host is reachable but serves none of
                   the models this config references (per-host: at least one
                   referenced model must be present)
  soft findings (yellow only, never a restore trigger):
    host_unresolvable  DNS lookup for a non-sentinel base_url host failed
    inconclusive       model endpoint unreachable -> model check deferred
    no_config          profile dir without config.yaml on first run

Restore policy (bounded, self_heal-style):
  * only when a clobber pattern fired AND a sane last-known-good snapshot
    exists (content present, size == meta, sha matches, size >= min-size,
    no sentinel host recorded) AND the per-profile 24h restore budget has
    room (default 3) — otherwise the finding is flagged + alerted, not restored;
  * the clobbered file is stashed (state dir, 10 kept per profile) before the
    snapshot content is written back atomically.

State (all OUTSIDE the profiles dir, under team-health/state/ which is
gitignored):

  <state-dir>/snapshots/<profile>.yaml       last-known-good content
  <state-dir>/snapshots/<profile>.meta.json  size, sha256, base_urls, model
                                            refs, last_verified
  <state-dir>/state.json                     restores, incidents, alerts
  <state-dir>/stashed/<profile>-<ts>.yaml    stashed clobbered files

Baseline policy: a snapshot is written/refreshed only when the profile passes
all clobber checks (green or soft-only). A clobbered config is never recorded
as last-known-good. First run: clean profiles get baselines; clobbered
profiles get an alert and no baseline (nothing trusted to restore from).

Board: one alert card per (profile, clobber-signature) — idempotency key
``config-watchdog:<profile>:<digest>`` so repeated hourly runs over the same
broken config do not stack cards; a comment is appended to the open card
instead. Direct SQLite (works from cron/child contexts, like self_heal).

Evidence: ``team-health/evidence/config-integrity-latest.json`` in the shared
schema (``{profile, scope, check, result, time}`` rows) for downstream
consumers.

Exit codes: 0 green (no findings), 1 yellow (soft findings / baselining
notes), 2 red (clobber detected; alert raised; auto-restore attempted),
3 failure (setup/IO error).

Stdlib only (no yaml dep): config fields are extracted with a tolerant
line scanner that pairs each ``model:`` scalar with the most recent
``base_url:`` above it — matches the live config shapes (``model:`` block,
``providers.<name>``, ``provider_chain`` list items).

Run:

  python3 config_integrity_watchdog.py -v
  python3 config_integrity_watchdog.py --profiles bubo cthugha --no-model-check
  python3 config_integrity_watchdog.py --dry-run
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

EXIT_GREEN = 0
EXIT_YELLOW = 1
EXIT_RED = 2
EXIT_FAILURE = 3

CHECK_NAME = "profile-config-clobber"
SCOPE = "config-integrity"
CREATED_BY = "config-integrity-watchdog"

DEFAULT_MIN_SIZE = 512          # bytes; real profile configs are >= ~1.3 KB
DEFAULT_MAX_RESTORES = 3       # per profile per 24 h
RECENT_WINDOW_S = 24 * 3600
KEEP_STASHED = 10
DEFAULT_ESCALATE_ASSIGNEE = "nyarlathotep"   # orchestrator (spec author)
HTTP_TIMEOUT_S = 5.0
HTTP_MAX_RESPONSE = 4 * 1024 * 1024

# Sentinel hosts that mark a stub/clobbered config (incident: dead-host.example.com).
SENTINEL_HOST_RE = re.compile(
    r"(dead-?host|dead-?box|example\.(com|org|net)|localhost|127\.0\.0\.1|"
    r"0\.0\.0\.0|fixture|fake|stub|placeholder|changeme|invalid|test-?host|"
    r"\bnone\b|\bnil\b|dummy|mock)", re.IGNORECASE)

BASE_URL_RE = re.compile(r"^\s*base_url\s*:\s*[\"']?([^\s\"'#]+)")
MODEL_RE = re.compile(r"^\s*model\s*:\s*[\"']?([^\s\"'#]+)")


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------
def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: Optional[datetime]) -> str:
    return (dt or utcnow()).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_json(path: Path) -> Optional[dict]:
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def save_json(path: Path, obj: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n")
    os.replace(tmp, path)


def default_state_dir() -> Path:
    # .../team-health/scripts/config_integrity_watchdog.py -> team-health/state/config-watchdog
    return Path(__file__).resolve().parent.parent / "state" / "config-watchdog"


def default_evidence_path() -> Path:
    return Path(__file__).resolve().parent.parent / "evidence" / "config-integrity-latest.json"


def default_kanban_db() -> str:
    return os.environ.get("HERMES_KANBAN_DB") or str(Path.home() / ".hermes" / "kanban.db")


# ---------------------------------------------------------------------------
# Config scanning (stdlib-only, tolerant of the live config shapes)
# ---------------------------------------------------------------------------
def scan_config(path: Path) -> dict:
    """Extract base_urls, model refs, and (base_url, model) pairs.

    Pairs each ``model:`` scalar with the most recent ``base_url:`` seen above
    it — correct for ``model:`` blocks, ``providers.<name>`` mappings and
    ``provider_chain`` list items (in all live shapes base_url precedes the
    model in its block).
    """
    base_urls: list = []
    pairs: list = []
    current_base: Optional[str] = None
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return {"base_urls": [], "model_refs": [], "pairs": []}
    for line in lines:
        m = BASE_URL_RE.match(line)
        if m:
            current_base = m.group(1)
            base_urls.append(current_base)
            continue
        m = MODEL_RE.match(line)
        if m and current_base:
            pairs.append({"base_url": current_base, "model": m.group(1)})
    return {
        "base_urls": base_urls,
        "model_refs": [p["model"] for p in pairs],
        "pairs": pairs,
    }


def host_key(url: str) -> tuple:
    """(scheme, host, port) identity for a base_url (dedupe /v1 vs bare)."""
    try:
        p = urllib.parse.urlsplit(url)
        host = (p.hostname or "").lower()
        port = p.port
        if port is None:
            port = 443 if p.scheme == "https" else 80
        return ((p.scheme or "http").lower(), host, int(port))
    except ValueError:
        return ("http", url.lower(), 80)


def sentinel_hit(url: str) -> bool:
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        host = url.lower()
    return bool(SENTINEL_HOST_RE.search(host))


def dns_resolvable(host: str) -> Optional[bool]:
    """True/False when the lookup succeeds/fails; None when no host."""
    if not host:
        return None
    try:
        socket.getaddrinfo(host, None)
        return True
    except (socket.gaierror, UnicodeError, OSError):
        return False


def fetch_host_models(base_url: str, timeout: float) -> Optional[set]:
    """Model ids served by an OpenAI-compat/Ollama host. None = unreachable."""
    base = base_url.rstrip("/")
    candidates = []
    if base.endswith("/v1"):
        bare = base[: -len("/v1")]
        candidates = [bare + "/v1/models", bare + "/api/tags"]
    else:
        candidates = [base + "/v1/models", base + "/api/tags"]
    for url in candidates:
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:
                raw = resp.read(HTTP_MAX_RESPONSE)
            data = json.loads(raw.decode(errors="replace"))
        except Exception:
            continue
        models: set = set()
        if isinstance(data, dict):
            for item in data.get("data") or []:
                if isinstance(item, dict) and item.get("id"):
                    models.add(str(item["id"]))
            if not models:
                for item in data.get("models") or []:
                    if isinstance(item, str):
                        models.add(item)
                    elif isinstance(item, dict) and item.get("name"):
                        models.add(str(item["name"]))
        if models:
            return models
    return None


def ref_present(ref: str, host_models: set) -> bool:
    if ref in host_models:
        return True
    base_name = ref.split(":", 1)[0]
    return any(m == base_name or m.startswith(base_name + ":") for m in host_models)


def group_pairs_by_host(pairs: list) -> dict:
    groups: dict = {}
    for p in pairs:
        groups.setdefault(host_key(p["base_url"]), []).append(p["model"])
    return groups


# ---------------------------------------------------------------------------
# Snapshot store (outside the profiles dir)
# ---------------------------------------------------------------------------
class SnapshotStore:
    def __init__(self, state_dir: Path):
        self.state_dir = Path(state_dir)
        self.snap_dir = self.state_dir / "snapshots"

    def content_path(self, profile: str) -> Path:
        return self.snap_dir / f"{profile}.yaml"

    def meta_path(self, profile: str) -> Path:
        return self.snap_dir / f"{profile}.meta.json"

    def load(self, profile: str) -> Optional[dict]:
        meta = load_json(self.meta_path(profile))
        if meta is None:
            return None
        meta["_profile"] = profile
        return meta

    def write(self, profile: str, content: bytes, meta: dict) -> None:
        self.snap_dir.mkdir(parents=True, exist_ok=True)
        cp = self.content_path(profile)
        tmp = cp.with_suffix(".yaml.tmp")
        tmp.write_bytes(content)
        os.replace(tmp, cp)
        save_json(self.meta_path(profile), meta)

    def sane(self, profile: str, min_size: int) -> tuple:
        """(ok, reason) — is this snapshot trusted enough to restore from?"""
        meta = self.load(profile)
        if meta is None:
            return False, "no_snapshot"
        cp = self.content_path(profile)
        try:
            content = cp.read_bytes()
        except OSError:
            return False, "snapshot_content_missing"
        if len(content) != int(meta.get("size", -1)):
            return False, "snapshot_size_mismatch"
        if sha256_bytes(content) != meta.get("sha256"):
            return False, "snapshot_sha_mismatch"
        if len(content) < min_size:
            return False, "snapshot_stub_sized"
        for url in meta.get("base_urls") or []:
            if sentinel_hit(url):
                return False, f"snapshot_records_sentinel_host:{url}"
        return True, "ok"


class StateStore:
    def __init__(self, state_dir: Path):
        self.path = Path(state_dir) / "state.json"
        self.stash_dir = Path(state_dir) / "stashed"

    def load(self) -> dict:
        st = load_json(self.path) or {}
        st.setdefault("restores", {})
        st.setdefault("incidents", [])
        st.setdefault("alerts", {})
        return st

    def save(self, st: dict) -> None:
        save_json(self.path, st)

    def recent_restores(self, st: dict, profile: str, now: datetime, window_s: int) -> list:
        out = []
        for rec in st.get("restores", {}).get(profile, []):
            ts = _parse_iso(rec.get("ts"))
            if ts and (now.timestamp() - ts.timestamp()) <= window_s:
                out.append(rec)
        return out

    def stash(self, profile: str, cfg_path: Path, now: datetime) -> Optional[str]:
        try:
            self.stash_dir.mkdir(parents=True, exist_ok=True)
            ts = now.strftime("%Y%m%dT%H%M%SZ")
            dest = self.stash_dir / f"{profile}-{ts}.yaml"
            data = cfg_path.read_bytes()
            dest.write_bytes(data)
            self.prune_stashed(profile)
            return str(dest)
        except OSError:
            return None

    def prune_stashed(self, profile: str) -> None:
        try:
            files = sorted(self.stash_dir.glob(f"{profile}-*.yaml"))
        except OSError:
            return
        for old in files[:-KEEP_STASHED]:
            try:
                old.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------
def evaluate(profile: str,
             cfg_path: Path,
             snap: SnapshotStore,
             min_size: int,
             do_model_check: bool,
             do_dns: bool,
             timeout: float) -> dict:
    result = {
        "profile": profile,
        "path": str(cfg_path),
        "exists": cfg_path.is_file(),
        "size": None,
        "sha256": None,
        "clobber": [],
        "soft": [],
        "details": {},
        "model_check": "skipped",
        "snapshot": False,
    }
    meta = snap.load(profile)
    result["snapshot"] = meta is not None

    if not result["exists"]:
        if meta is not None:
            result["clobber"].append("missing")
            result["details"]["missing"] = [
                f"config.yaml vanished (last-known-good: {meta.get('size')} bytes, "
                f"verified {meta.get('last_verified')})"]
        else:
            result["soft"].append("no_config")
            result["details"]["no_config"] = [
                "profile dir has no config.yaml; no baseline to compare (first run)"]
        return result

    content = cfg_path.read_bytes()
    size = len(content)
    sha = sha256_bytes(content)
    result["size"] = size
    result["sha256"] = sha
    scanned = scan_config(Path(cfg_path))

    # 1) stub size (absolute)
    if size < min_size:
        result["clobber"].append("stub_size")
        result["details"]["stub_size"] = [
            f"{size} bytes < min-size {min_size} bytes — stub-sized config"]

    # 2) shrinkage vs last-known-good
    if meta is not None:
        snap_size = int(meta.get("size", 0))
        if snap_size and size < 0.5 * snap_size:
            result["clobber"].append("shrunken")
            result["details"]["shrunken"] = [
                f"{size} bytes is <50% of last-known-good {snap_size} bytes "
                f"(verified {meta.get('last_verified')})"]
        if sha != meta.get("sha256"):
            result["soft"].append("changed")
            result["details"]["changed"] = [
                "sha differs from last-known-good "
                f"({(meta.get('sha256') or '')[:12]}...) — "
                "legitimate edit if no clobber pattern fires"]

    # 3) sentinel (dead) hosts in base_urls
    dead = [u for u in scanned["base_urls"] if sentinel_hit(u)]
    if dead:
        result["clobber"].append("dead_host")
        result["details"]["dead_host"] = [f"base_url on sentinel host: {u}" for u in dead]

    # 4) DNS soft check for non-sentinel hosts
    if do_dns and not dead:
        for url in dict.fromkeys(scanned["base_urls"]):
            try:
                host = urllib.parse.urlsplit(url).hostname or ""
            except ValueError:
                host = url
            if not host:
                continue
            if not dns_resolvable(host):
                result["soft"].append("host_unresolvable")
                result["details"].setdefault("host_unresolvable", []).append(
                    f"DNS lookup failed for {host} ({url})")

    # 5) model presence on target hosts (only when no dead_host already fired)
    groups = group_pairs_by_host(scanned["pairs"])
    if do_model_check and not dead:
        missing, inconclusive = [], 0
        for key, refs in groups.items():
            # use any url for this host to probe
            probe = next(u for u in scanned["base_urls"] if host_key(u) == key)
            models = fetch_host_models(probe, timeout)
            if models is None:
                inconclusive += 1
                continue
            if not any(ref_present(r, models) for r in refs):
                missing.append({"host": f"{key[1]}:{key[2]}", "refs": refs})
        if missing:
            result["clobber"].append("model_missing")
            result["details"]["model_missing"] = [
                f"host {m['host']} serves none of the referenced models {m['refs']}"
                for m in missing]
            result["model_check"] = "missing"
        elif inconclusive:
            result["soft"].append("inconclusive")
            result["details"].setdefault("inconclusive", []).append(
                f"{inconclusive} model endpoint(s) unreachable — presence unverified")
            result["model_check"] = "inconclusive"
        elif groups:
            result["model_check"] = "pass"
    return result


# ---------------------------------------------------------------------------
# Alert card (direct SQLite; self_heal pattern)
# ---------------------------------------------------------------------------
def _connect(db_path: str) -> sqlite3.Connection:
    p = Path(db_path).expanduser()
    con = sqlite3.connect(f"file:{p}", uri=True, timeout=20)
    con.row_factory = sqlite3.Row
    return con


def find_open_alert(kanban_db: str, idem: str) -> Optional[str]:
    try:
        con = _connect(kanban_db)
        try:
            row = con.execute(
                "SELECT id FROM tasks WHERE idempotency_key=? "
                "AND status IN ('running','blocked') LIMIT 1", (idem,)).fetchone()
            return row["id"] if row else None
        finally:
            con.close()
    except sqlite3.Error:
        return None


def append_comment(task_id: str, text: str, quiet: bool = True) -> bool:
    try:
        proc = subprocess.run(
            ["hermes", "kanban", "comment", str(task_id), text],
            capture_output=True, text=True, timeout=60)
        if proc.returncode == 0:
            return True
        if not quiet:
            print(f"[alert] comment skipped: {(proc.stderr or proc.stdout or '').strip()[:200]}",
                  file=sys.stderr)
    except (subprocess.SubprocessError, OSError) as exc:
        if not quiet:
            print(f"[alert] comment skipped: {exc}", file=sys.stderr)
    return False


def raise_alert(kanban_db: str, result: dict, restore_info: dict,
                assignee: str, now: datetime,
                dry_run: bool, no_board: bool,
                evidence_file: Optional[str],
                verbose: bool) -> dict:
    """Create (or re-comment) one alert card for this profile's finding.

    Idempotency key embeds the clobber signature + current sha, so repeated
    hourly runs over the same broken config reuse the card instead of
    stacking them. Never raises.
    """
    profile = result["profile"]
    sig = "|".join(result["clobber"]) + "|" + (result["sha256"] or "absent")
    digest = hashlib.sha1(sig.encode("utf-8")).hexdigest()[:10]
    idem = f"config-watchdog:{profile}:{digest}"
    out = {"profile": profile, "idempotency_key": idem, "card": None,
           "new": False, "commented": False, "error": None}

    restored = restore_info.get("action") == "restored"
    pattern_txt = ", ".join(result["clobber"]) or ", ".join(result["soft"])
    action_txt = (
        "Auto-restored from last-known-good snapshot; verify the profile is healthy."
        if restored else
        "NO trusted snapshot to restore from — a known-good config must be "
        "re-applied (restore budget exhausted"
        f" or snapshot invalid: {restore_info.get('action')}) — investigate manually."
    )

    lines = [
        f"Profile: **{profile}**",
        f"Patterns: **{pattern_txt}**",
        f"Action: {action_txt}",
    ]
    for key in result.get("details", {}):
        for msg in result["details"][key]:
            lines.append(f"  - {key}: {msg}")
    if restored:
        lines.append(f"Stashed clobbered file: {restore_info.get('stashed')}")
        lines.append(f"Snapshot used: {restore_info.get('snapshot_meta')}")
    if evidence_file:
        lines.append(f"Evidence: {evidence_file}")
    lines += [
        "",
        "Raised by the config-integrity watchdog (team-health). Backstop for the",
        "2027-01-01 config-clobber incident (anchor t_c7dc7679): kanban tasks must",
        "never reconfigure local profiles; detection + bounded auto-restore is the",
        "enforced backstop (user rule 2027-01-01, team-dev-process Pattern 3).",
        f"Time: {_iso(now)}",
    ]
    body = "\n".join(lines)
    title = (f"[HEALTH] {profile} config clobber ({pattern_txt}) — "
             f"{'auto-restored' if restored else 'needs manual restore'}")

    if no_board:
        out["error"] = "no_board"
        return out

    existing = find_open_alert(kanban_db, idem)
    if existing:
        out["card"] = existing
        out["commented"] = append_comment(existing, body, quiet=not verbose)
        return out

    if dry_run:
        out["card"] = "t_dryrun" + digest[:6]
        out["new"] = True
        return out

    tid = "t_" + hashlib.sha1(idem.encode("utf-8")).hexdigest()[:8]
    try:
        con = _connect(kanban_db)
        try:
            con.execute(
                "INSERT OR IGNORE INTO tasks "
                "(id, title, body, assignee, status, created_by, created_at, "
                " idempotency_key, workspace_kind, priority) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (tid, title, body, assignee, "blocked", CREATED_BY,
                 int(now.timestamp()), idem, "scratch", 10),
            )
            con.commit()
        finally:
            con.close()
        out["card"] = tid
        out["new"] = True
    except sqlite3.Error as exc:
        out["error"] = str(exc)
    return out


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
def discover_profiles(root: Path, only: list, exclude: list) -> list:
    """Live profiles = dirs under the root containing a config.yaml."""
    out = []
    if only:
        for name in only:
            p = Path(name).expanduser()
            cfg = p if (p.name == "config.yaml" and p.is_file()) else (p / "config.yaml")
            if not cfg.is_file():
                cand = root / name / "config.yaml"
                if cand.is_file():
                    cfg = cand
                else:
                    print(f"[watchdog] skip '{name}': no config.yaml", file=sys.stderr)
                    continue
            out.append((Path(cfg).parent.name if Path(cfg).parent != Path(name) else Path(name).name, cfg))
        # de-dupe by name
        seen, deduped = set(), []
        for name, cfg in out:
            if name not in seen:
                seen.add(name)
                deduped.append((name, cfg))
        out = deduped
        return out
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return []
    for d in entries:
        if not d.is_dir() or d.name in exclude:
            continue
        cfg = d / "config.yaml"
        if cfg.is_file():
            out.append((d.name, cfg))
    return out


def run(args: argparse.Namespace) -> int:
    now = utcnow()
    root = Path(args.profiles_root).expanduser()
    state_dir = Path(args.state_dir).expanduser()
    snaps = SnapshotStore(state_dir)
    store = StateStore(state_dir)
    st = store.load()

    profiles = discover_profiles(root, args.profiles or [], args.exclude or [])
    if not root.is_dir():
        print(f"[watchdog] profiles root not found: {root}", file=sys.stderr)
        return EXIT_FAILURE
    if not profiles:
        print(f"[watchdog] no live profiles (dirs with config.yaml) under {root}",
              file=sys.stderr)
        return EXIT_YELLOW

    records = []
    alerts = []
    any_red = False
    any_yellow = False

    for name, cfg in profiles:
        try:
            res = evaluate(name, cfg, snaps, args.min_size,
                           not args.no_model_check, not args.no_dns,
                           args.timeout)
        except Exception as exc:
            res = {"profile": name, "path": str(cfg), "exists": True, "size": None,
                   "sha256": None, "clobber": [], "soft": ["error"],
                   "details": {"error": [f"{type(exc).__name__}: {exc}"]},
                   "model_check": "skipped", "snapshot": False}
            any_yellow = True

        restore_info: dict = {"action": "not_needed"}
        if res["clobber"]:
            any_red = True
            allow = not args.no_restore and not args.dry_run
            ok, reason = snaps.sane(name, args.min_size)
            if not allow:
                restore_info = {"action": "disabled"}
            elif not ok:
                restore_info = {"action": f"skipped_{reason}"}
            else:
                recent = store.recent_restores(st, name, now, RECENT_WINDOW_S)
                if len(recent) >= args.max_restores:
                    restore_info = {"action": "skipped_budget_exhausted",
                                    "recent": len(recent)}
                else:
                    stashed = None
                    if cfg.is_file() and not args.dry_run:
                        stashed = store.stash(name, cfg, now)
                    if not args.dry_run:
                        meta = snaps.load(name)
                        content = snaps.content_path(name).read_bytes()
                        tmp = cfg.with_suffix(".yaml.tmp")
                        tmp.write_bytes(content)
                        os.replace(tmp, cfg)
                        restore_info = {
                            "action": "restored",
                            "stashed": stashed,
                            "snapshot_meta": {
                                "size": meta.get("size"),
                                "sha256": (meta.get("sha256") or "")[:16],
                                "last_verified": meta.get("last_verified"),
                            },
                        }
                    else:
                        restore_info = {"action": "restored (dry-run)", "stashed": stashed}
            # record the incident (restore or not)
            st["incidents"].append({
                "ts": _iso(now), "profile": name,
                "clobber": res["clobber"], "soft": res["soft"],
                "action": restore_info.get("action"),
            })
            st["incidents"] = st["incidents"][-100:]
            if restore_info.get("action") == "restored":
                st.setdefault("restores", {}).setdefault(name, []).append({
                    "ts": _iso(now), "clobber": res["clobber"],
                    "stashed": restore_info.get("stashed"),
                })
            res["restore"] = {k: v for k, v in restore_info.items() if k != "recent"}
        elif res["soft"]:
            any_yellow = True

        # baseline: green/soft-only profiles (never clobbered ones)
        if not res["clobber"] and res["exists"] and not args.dry_run:
            try:
                content = cfg.read_bytes()
                scanned = scan_config(cfg)
                prev_meta = snaps.load(name)
                baseline_note = None
                if prev_meta is None:
                    baseline_note = "baseline_created"
                elif prev_meta.get("sha256") != sha256_bytes(content):
                    baseline_note = "baseline_refreshed"
                if baseline_note:
                    snaps.write(name, content, {
                        "profile": name,
                        "path": str(cfg),
                        "size": len(content),
                        "sha256": sha256_bytes(content),
                        "base_urls": scanned["base_urls"],
                        "model_refs": scanned["model_refs"],
                        "last_verified": _iso(now),
                        "source": "green-run",
                    })
                    res["baseline"] = baseline_note
            except OSError as exc:
                res["baseline_error"] = str(exc)
                any_yellow = True

        records.append(res)
        if res["clobber"]:
            alert = raise_alert(
                args.kanban_db, res, restore_info, args.escalate_assignee, now,
                dry_run=args.dry_run, no_board=args.no_board,
                evidence_file=None, verbose=args.verbose)
            st.setdefault("alerts", {})[name] = {
                "ts": _iso(now), "card": alert.get("card"),
                "idempotency_key": alert["idempotency_key"], "new": alert.get("new"),
            }
            alerts.append(alert)

    store.save(st)

    # evidence file (shared schema rows)
    evidence_file = None
    if not args.no_evidence:
        try:
            ep = Path(args.evidence_path).expanduser() if args.evidence_path \
                else default_evidence_path()
            payload = {
                "check": CHECK_NAME,
                "scope": SCOPE,
                "emitted_by": CREATED_BY,
                "time": _iso(now),
                "exit_hint": EXIT_RED if any_red else (EXIT_YELLOW if any_yellow else EXIT_GREEN),
                "records": [
                    {
                        "profile": r["profile"],
                        "scope": SCOPE,
                        "check": CHECK_NAME,
                        "result": {
                            "status": "red" if r["clobber"] else ("yellow" if r["soft"] else "green"),
                            "details": "; ".join(
                                f"{k}: {m}" for k, msgs in r.get("details", {}).items()
                                for m in msgs),
                            "metrics": {
                                "size": r.get("size"),
                                "clobber": r.get("clobber"),
                                "soft": r.get("soft"),
                                "model_check": r.get("model_check"),
                                "restore": r.get("restore", {}).get("action"),
                                "baseline": r.get("baseline"),
                            },
                        },
                        "time": _iso(now),
                    }
                    for r in records
                ],
                "alerts": alerts,
            }
            save_json(ep, payload)
            evidence_file = str(ep)
            # back-fill evidence path into alert details is optional; skip
        except OSError as exc:
            print(f"[watchdog] evidence write failed: {exc}", file=sys.stderr)

    exit_code = EXIT_RED if any_red else (EXIT_YELLOW if any_yellow else EXIT_GREEN)
    summary = {
        "check": SCOPE,
        "time": _iso(now),
        "exit_code": exit_code,
        "profiles_root": str(root),
        "state_dir": str(state_dir),
        "profiles": [
            {
                "profile": r["profile"],
                "status": "red" if r["clobber"] else ("yellow" if r["soft"] else "green"),
                "clobber": r.get("clobber"),
                "soft": r.get("soft"),
                "size": r.get("size"),
                "model_check": r.get("model_check"),
                "restore": r.get("restore", {}).get("action"),
                "baseline": r.get("baseline"),
            } for r in records
        ],
        "alerts": alerts,
        "evidence_file": evidence_file,
        "dry_run": args.dry_run,
    }

    # human-readable summary (stderr)
    for r in records:
        status = "RED" if r["clobber"] else ("yellow" if r["soft"] else "green")
        extra = []
        if r["clobber"]:
            extra.append(",".join(r["clobber"]))
        if r.get("restore", {}).get("action") and r["clobber"]:
            extra.append(f"restore={r['restore']['action']}")
        if r.get("baseline"):
            extra.append(f"baseline={r['baseline']}")
        line = f"  {r['profile']}: {status}"
        if extra:
            line += "  (" + ", ".join(str(e) for e in extra) + ")"
        if args.verbose:
            for key, msgs in (r.get("details") or {}).items():
                for m in msgs:
                    print(f"      {key}: {m}", file=sys.stderr)
        print(line, file=sys.stderr)
    print(f"config-integrity: {len(records)} profile(s) — "
          f"{sum(1 for r in records if not r['clobber'] and not r['soft'])} green, "
          f"{sum(1 for r in records if not r['clobber'] and r['soft'])} yellow, "
          f"{sum(1 for r in records if r['clobber'])} red", file=sys.stderr)

    print(json.dumps(summary, indent=2, sort_keys=True, default=str))
    return exit_code


def main(argv: Optional[list] = None) -> int:
    p = argparse.ArgumentParser(
        description="team-health config-integrity watchdog: detect clobbered/stub "
                    "profile configs, auto-restore from last-known-good, alert.")
    p.add_argument("--profiles-root", default=str(Path.home() / ".hermes" / "profiles"),
                   help="profiles root (default: ~/.hermes/profiles)")
    p.add_argument("--profiles", nargs="*", default=None,
                   help="explicit profile names/paths (default: auto-discover dirs with config.yaml)")
    p.add_argument("--exclude", nargs="*", default=[],
                   help="profile names to skip")
    p.add_argument("--state-dir", default=str(default_state_dir()),
                   help="snapshot/state dir, OUTSIDE the profiles dir")
    p.add_argument("--min-size", type=int, default=DEFAULT_MIN_SIZE,
                   help=f"stub-size threshold in bytes (default {DEFAULT_MIN_SIZE})")
    p.add_argument("--max-restores", type=int, default=DEFAULT_MAX_RESTORES,
                   help=f"max auto-restores per profile per 24h (default {DEFAULT_MAX_RESTORES})")
    p.add_argument("--no-restore", action="store_true",
                   help="flag + alert only; never write a profile config")
    p.add_argument("--no-model-check", action="store_true",
                   help="skip Ollama model-presence checks (no HTTP)")
    p.add_argument("--no-dns", action="store_true",
                   help="skip DNS resolvability soft-check")
    p.add_argument("--timeout", type=float, default=HTTP_TIMEOUT_S,
                   help=f"model-endpoint timeout seconds (default {HTTP_TIMEOUT_S})")
    p.add_argument("--kanban-db", default=default_kanban_db(),
                   help="kanban DB path (default: $HERMES_KANBAN_DB or ~/.hermes/kanban.db)")
    p.add_argument("--escalate-assignee", default=DEFAULT_ESCALATE_ASSIGNEE,
                   help=f"alert-card assignee (default {DEFAULT_ESCALATE_ASSIGNEE})")
    p.add_argument("--no-board", action="store_true",
                   help="no kanban writes (breaker/evidence only)")
    p.add_argument("--no-evidence", action="store_true",
                   help="skip the evidence file")
    p.add_argument("--evidence-path", default=None,
                   help="evidence file path (default: team-health/evidence/config-integrity-latest.json)")
    p.add_argument("--dry-run", action="store_true",
                   help="read-only: no restore, no board, no state/snapshot writes")
    p.add_argument("-v", "--verbose", action="store_true", help="print per-finding detail")
    args = p.parse_args(argv)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
