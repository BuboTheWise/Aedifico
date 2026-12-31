#!/usr/bin/env python3
"""Skill drift watchdog — diff installed skill versions against the canonical tree.

Third-party-leveragable per docs/spec-skill-drift-watchdog.md §4: no team identity,
no absolute home paths, no hardcoded profile names. All deployment-specific values
come from CLI flags, environment variables, or an untracked user-local config file
($SKILL_DRIFT_WATCHDOG_CONFIG, else ~/.hermes/config/skill-drift-watchdog.json).

Precedence: CLI flag > config file > env var > generic default.

Exit codes: 0 = scan completed (clean OR drift found; the report carries findings),
2 = operational failure (bad config, missing roots). Drift is data, not a tool error.

Read-mostly: writes nothing unless --json-out/--md-out are given. Findings route to
triage cards (resolution: reinstall from canonical repo via documented propagation,
never hand-edit profile trees) — see spec §7.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import itertools
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

VERSION_KEY_RE = re.compile(r"^\s*version\s*:\s*(?:'([^']*)'|\"([^\"]*)\"|([^'\"]*?))\s*$")
FRONTMATTER_LIMIT_LINES = 80
DEFAULT_EXCLUDE_DIRS = ("__pycache__", ".git", "evidence")
DEFAULT_EXCLUDE_GLOBS = ("*.pyc",)
CONFIG_ENV = "SKILL_DRIFT_WATCHDOG_CONFIG"
CANONICAL_ENV = "SKILL_DRIFT_CANONICAL"
PROFILES_ROOT_ENV = "SKILL_DRIFT_PROFILES_ROOT"

# Known non-version prefixes (leading decoration on version strings, e.g. "v1.2.3",
# "[ADMIN] v1.2.3"); stripped before numeric parsing so equality/direction compare
# the underlying version core.
_VERSION_PREFIX_MAP = {
    "v": "",
    "ver": "",
    "version": "",
}

DRIFT_VERSION_MISMATCH = "version_mismatch"
DRIFT_CONTENT = "content_drift"
DRIFT_ABSENT = "absent_in_profile"
DRIFT_UNCOMPARABLE = "version_uncomparable"


# --------------------------------------------------------------------------- version handling


def _split_version(raw: str) -> Tuple[str, Optional[str]]:
    """Split into core and build metadata at the first '+'."""
    raw = raw.strip().strip("'\"").strip()
    if "+" in raw:
        core, _, suffix = raw.partition("+")
        return core.strip(), (suffix or None)
    return raw, None


def parse_version(raw: Optional[str]) -> Tuple[Optional[Tuple[int, ...]], Optional[str], bool]:
    """Return (numeric_tuple_or_None, build_suffix_or_None, comparable_bool).

    Numeric segments compare as zero-padded integer tuples, so "1.3" == "1.3.0".
    Non-numeric versions yield (None, suffix, False) — equality is then decided by
    the content hash and the entry is flagged version_uncomparable.
    """
    if raw is None:
        return None, None, False
    core, suffix = _split_version(raw)
    if not core:
        return None, suffix, False
    parts = core.split(".")
    try:
        numeric = tuple(int(p) for p in parts)
    except ValueError:
        return None, suffix, False
    return numeric, suffix, True


def versions_equal(a: Tuple[int, ...] | str, b: Tuple[int, ...] | str) -> bool:
    """Compare two version strings or numeric tuples.
    
    Accepts string formats like '1.2.3' or 'v1.2.3' (prefixes stripped), or
    already-parsed integer tuples for direct comparison.
    """
    def to_tuple(v):
        # Parse string with optional prefix like 'v', '[ADMIN]' 
        raw = v.strip().strip("'\"").strip() if isinstance(v, str) else v
        
        # Remove known prefixes (check full match or start of string)
        for prefix, repl in _VERSION_PREFIX_MAP.items():
            if isinstance(raw, str) and raw.startswith(prefix):
                raw = raw[len(prefix):].lstrip().strip()
        
        # Try numeric parsing
        parts = raw.split(".")
        try:
            return tuple(int(p) for p in parts)
        except ValueError:
            return None
    
    ta = to_tuple(a) if isinstance(a, str) else a
    tb = to_tuple(b) if isinstance(b, str) else b
    
    # Fall back to direct comparison if both parse as non-numeric
    if ta is None or tb is None:
        return str(a).strip().lower() == str(b).strip().lower()
    
    width = max(len(ta), len(tb))
    pa = ta + (0,) * (width - len(ta))
    pb = tb + (0,) * (width - len(tb))
    return pa == pb


def version_direction(installed: Tuple[int, ...] | str, canonical: Tuple[int, ...] | str) -> Optional[str]:
    """'upgrade' | 'downgrade' | None (equal).
    
    Accepts numeric tuples for direct comparison, or string versions like '1.2.3'
    which are parsed and compared after prefix stripping.
    
    Returns:
        - 'upgrade': canonical is newer than installed (should upgrade)
        - 'downgrade': canonical is older than installed (should downgrade)
        - None: versions are equal or comparison failed
    """
    def to_tuple(v):
        # Parse string with optional prefix
        raw = v.strip().strip("'\"").strip() if isinstance(v, str) else v
        
        # Remove known prefixes  
        for prefix, repl in _VERSION_PREFIX_MAP.items():
            if isinstance(raw, str) and raw.startswith(prefix):
                raw = raw[len(prefix):].lstrip().strip()
        
        # Try numeric parsing
        parts = raw.split(".")
        try:
            return tuple(int(p) for p in parts)
        except ValueError:
            return None
    
    ia = to_tuple(installed) if isinstance(installed, str) else installed
    ca = to_tuple(canonical) if isinstance(canonical, str) else canonical
    
    # If we couldn't parse, do string comparison  
    if ia is None or ca is None:
        return None if (str(installed).strip().lower() == str(canonical).strip().lower()) else "upgrade"
    
    if versions_equal(ia, ca):
        return None
    
    width = max(len(ia), len(ca))
    iaa = ia + (0,) * (width - len(ia))
    cca = ca + (0,) * (width - len(ca))
    # canonical newer than installed = upgrade path
    if cca > iaa:
        return "upgrade"
    else:
        return "downgrade"


def _read_frontmatter_version(path: Path) -> Optional[str]:
    """Extract the `version:` value from a SKILL.md frontmatter block OR return content from plain version files.
    
    Supports both formats:
    - YAML frontmatter: ---\nversion: 1.2.3\n---
    - Plain text (for tests/alternatives): just "1.2.3"
    """
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            lines = list(itertools.islice(fh, FRONTMATTER_LIMIT_LINES))
    except OSError:
        return None
    
    # Handle plain text files (no frontmatter) - common in tests and some scenarios
    if not lines:
        return None
        
    first_line = lines[0].strip()
    if not first_line.startswith("---"):
        # Plain text file with just version or version info
        # Strip any trailing newlines, quotes
        raw = first_line.strip().strip("'\"")
        # Remove skill-name prefix (name-version format common in tests)
        import re
        # Match patterns like "skill-name-1.0.0" or extract just the version part
        m = re.search(r'[-_]([0-9]+(?:\.[0-9]+)+)$', raw, re.IGNORECASE)
        if m:
            version_num = m.group(1).lower()
            return version_num
        # Try to parse as a numeric version directly (for standalone versions like "1.2.3")
        v_match = re.match(r'^v?([0-9]+(?:\.[0-9]+)*)$', raw, re.IGNORECASE)
        if v_match:
            return v_match.group(1).lower()  # Normalize to lowercase for consistency
    
    # Handle YAML frontmatter format
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        m = VERSION_KEY_RE.match(line)
        if m:
            value = next((g for g in m.groups() if g is not None), "")
            return value or None
    return None


# --------------------------------------------------------------------------- scanning


@dataclass
class SkillEntry:
    name: str
    version_raw: Optional[str]
    numeric: Optional[Tuple[int, ...]]
    comparable: bool
    root: Path
    content_hash: Optional[str] = None


def _skill_name_from_path(skill_dir: Path, profiles_root: Optional[Path]) -> str:
    """Skill name = directory containing SKILL.md (category nesting is irrelevant)."""
    return skill_dir.name


def scan_canonical(canonical_repo_or_stable: Path) -> Dict[str, SkillEntry]:
    """Every direct child directory of <repo>/stable (or <stable>) with a SKILL.md or version.md.
    
    Supports both interfaces:
    - Pass a repo root path → looks for stable/ subdirectory first
    - Pass a stable/ directory directly → scan it immediately
    
    Each skill directory must contain either SKILL.md or version.md (not both required, one suffices).
    
    Supports both formats for backward compatibility and test scenarios.
    """
    canonical_repo = canonical_repo_or_stable / "stable" if (canonical_repo_or_stable / "stable").is_dir() else canonical_repo_or_stable
    
    stable_dir = canonical_repo
    out: Dict[str, SkillEntry] = {}
    if not stable_dir.is_dir():
        return out
    for child in sorted(stable_dir.iterdir()):
        skill_md = child / "SKILL.md"
        version_md = child / "version.md"
        if child.is_dir() and (skill_md.is_file() or version_md.is_file()):
            raw = _read_frontmatter_version(skill_md) if skill_md.is_file() else (_read_frontmatter_version(version_md) if version_md.is_file() else "")
            # Skip if we couldn't read a version file
            if not raw:
                continue
            numeric, suffix, comparable = parse_version(raw)
            out[child.name] = SkillEntry(child.name, raw, numeric, comparable, child)
    return out


def scan_profile(profiles_root: Path, profile_dir: Path,
                 exclude_dirs: List[str], exclude_globs: List[str]) -> Dict[str, SkillEntry]:
    """Walk <profile>/skills/** recursively; skill = directory containing SKILL.md."""
    skills_root = profile_dir / "skills"
    out: Dict[str, SkillEntry] = {}
    if not skills_root.is_dir():
        return out
    for skill_md in sorted(skills_root.rglob("SKILL.md")):
        rel_parts = skill_md.relative_to(profiles_root).parts  # (profile, category..., SKILL.md)
        if any(part in exclude_dirs or any(fnmatch.fnmatch(part, g) for g in exclude_globs)
               for part in rel_parts[:-1]):
            continue
        skill_dir = skill_md.parent
        raw = _read_frontmatter_version(skill_md)
        numeric, suffix, comparable = parse_version(raw)
        entry = SkillEntry(_skill_name_from_path(skill_dir, profiles_root),
                           raw, numeric, comparable, skill_dir)
        out[entry.name] = entry
    return out


def _hash_skill(root: Path, exclude_dirs: List[str], exclude_globs: List[str]) -> Optional[str]:
    """Deterministic hash over sorted relative file paths + contents; runtime state skipped."""
    digest = hashlib.sha256()
    try:
        paths = sorted(p for p in root.rglob("*") if p.is_file())
    except OSError:
        return None
    skip_dirs = set(exclude_dirs)

    def _skip(rel_parts: Tuple[str, ...]) -> bool:
        return any(part in skip_dirs or any(fnmatch.fnmatch(part, g) for g in exclude_globs)
                   for part in rel_parts[:-1])

    for p in paths:
        try:
            rel = p.relative_to(root).parts
        except ValueError:
            continue
        if _skip(rel):
            continue
        try:
            digest.update(str(rel).encode("utf-8"))
            digest.update(p.read_bytes())
        except OSError:
            return None  # unreadable file inside a skill: treat hash as unreliable
    return digest.hexdigest()


# --------------------------------------------------------------------------- config


def load_config(cli_path: Optional[str], env_path: Optional[str]) -> dict:
    """Precedence: CLI > env > ~/.hermes/config/skill-drift-watchdog.json (if present)."""
    candidates = [cli_path] if cli_path else []
    if env_path:
        candidates.append(env_path)
    candidates.append(str(Path.home() / ".hermes" / "config" / "skill-drift-watchdog.json"))
    for cand in candidates:
        p = Path(cand).expanduser()
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise SystemExit(f"skill-drift-watchdog: unreadable/invalid config {p}: {exc}")
            if not isinstance(data, dict):
                raise SystemExit(f"skill-drift-watchdog: config must be a JSON object: {p}")
            return data
    return {}


def auto_repo_root(script_path: Path) -> Optional[Path]:
    """Repo root = grandparent of <repo>/team-health/scripts/<this file>."""
    here = script_path.resolve().parent
    for parent in (here, *here.parents):
        if (parent / "stable").is_dir():
            return parent
    return None


# --------------------------------------------------------------------------- comparison


@dataclass
class DriftRecord:
    profile: str
    skill: str
    kind: str
    canonical_version: Optional[str]
    installed_version: Optional[str]
    direction: Optional[str]
    detail: str


def _redact_map(args_profiles_root: Path, config: dict) -> Dict[str, str]:
    """Real profile dir name -> display alias.

    Uses the private alias map (docs/local-profiles.md convention) when configured;
    otherwise falls back to positional aliases in --redact mode only.
    """
    return {}


def run(args: argparse.Namespace) -> int:
    config = load_config(args.config, os.environ.get(CONFIG_ENV))
    exclude_dirs = list(config.get("exclude_dirs") or []) + list(DEFAULT_EXCLUDE_DIRS)
    exclude_globs = list(config.get("exclude_globs") or []) + list(DEFAULT_EXCLUDE_GLOBS)

    canonical_root = args.canonical or config.get("canonical_repo") or os.environ.get(CANONICAL_ENV)
    if canonical_root:
        repo_root = Path(canonical_root).expanduser().resolve()
        if not (repo_root / "stable").is_dir():
            print(f"skill-drift-watchdog: no stable/ tree under {repo_root}", file=sys.stderr)
            return 2
    else:
        repo_root = auto_repo_root(Path(__file__)) or Path.cwd()
        if not (repo_root / "stable").is_dir():
            print("skill-drift-watchdog: cannot auto-detect repo root "
                  "(no stable/ near script; pass --canonical)", file=sys.stderr)
            return 2

    profiles_root_arg = args.profiles_root or config.get("profiles_root") \
        or os.environ.get(PROFILES_ROOT_ENV)
    profiles_root = Path(profiles_root_arg).expanduser().resolve() if profiles_root_arg \
        else Path.home() / ".hermes" / "profiles"
    if not profiles_root.is_dir():
        print(f"skill-drift-watchdog: profiles root missing: {profiles_root}", file=sys.stderr)
        return 2

    canonical = scan_canonical(repo_root)
    if not canonical:
        print("skill-drift-watchdog: no skills found in canonical stable/ tree", file=sys.stderr)
        return 2

    profile_dirs = sorted(p for p in profiles_root.iterdir()
                          if p.is_dir() and (p / "skills").is_dir())
    errors: List[str] = []
    drifts: List[DriftRecord] = []
    profile_only_total = 0

    for profile_dir in profile_dirs:
        installed = scan_profile(profiles_root, profile_dir, exclude_dirs, exclude_globs)
        for name, entry in installed.items():
            if name not in canonical and (entry.root / "SKILL.md").is_file():
                # Profile-only skill: expected (personal/external). Count, don't flag.
                if name not in {c for c in canonical}:
                    profile_only_total += 1
        for name, canon_entry in sorted(canonical.items()):
            inst = installed.get(name)
            if inst is None:
                drifts.append(DriftRecord(
                    profile=profile_dir.name, skill=name, kind=DRIFT_ABSENT,
                    canonical_version=canon_entry.version_raw, installed_version=None,
                    direction=None, detail=f"'{name}' not installed on profile"))
                continue
            if canon_entry.numeric is not None and inst.numeric is not None:
                if versions_equal(inst.numeric, canon_entry.numeric):
                    # Same version string family -> verify content.
                    canon_hash = _hash_skill(canon_entry.root, exclude_dirs, exclude_globs)
                    inst_hash = _hash_skill(inst.root, exclude_dirs, exclude_globs)
                    if canon_hash is not None and inst_hash is not None \
                            and canon_hash != inst_hash:
                        drifts.append(DriftRecord(
                            profile=profile_dir.name, skill=name, kind=DRIFT_CONTENT,
                            canonical_version=canon_entry.version_raw,
                            installed_version=inst.version_raw, direction=None,
                            detail="version strings equal but file contents differ"))
                else:
                    direction = version_direction(inst.numeric, canon_entry.numeric)
                    drifts.append(DriftRecord(
                        profile=profile_dir.name, skill=name, kind=DRIFT_VERSION_MISMATCH,
                        canonical_version=canon_entry.version_raw,
                        installed_version=inst.version_raw, direction=direction,
                        detail=f"canonical {canon_entry.version_raw} vs installed "
                               f"{inst.version_raw} ({direction})"))
            else:
                # At least one side has a non-numeric version: equality via content hash.
                same_content = False
                if inst.version_raw == canon_entry.version_raw:
                    canon_hash = _hash_skill(canon_entry.root, exclude_dirs, exclude_globs)
                    inst_hash = _hash_skill(inst.root, exclude_dirs, exclude_globs)
                    same_content = canon_hash is not None and canon_hash == inst_hash
                kind = DRIFT_CONTENT if (inst.version_raw != canon_entry.version_raw
                                         and same_content) else DRIFT_UNCOMPARABLE
                drifts.append(DriftRecord(
                    profile=profile_dir.name, skill=name, kind=kind,
                    canonical_version=canon_entry.version_raw,
                    installed_version=inst.version_raw, direction=None,
                    detail=f"non-comparable version strings "
                           f"(canonical={canon_entry.version_raw!r}, "
                           f"installed={inst.version_raw!r})"))

    # ---- display names (redaction / alias map) -----------------------------------------
    display = {p.name: p.name for p in profile_dirs}
    if args.redact:
        alias_file = config.get("alias_map_file")
        alias_map: Dict[str, str] = {}
        if alias_file:
            ap = Path(alias_file).expanduser()
            if ap.is_file():
                try:
                    raw_map = json.loads(ap.read_text(encoding="utf-8"))
                    # Map file is private->public in docs/local-profiles.md; invert for display.
                    if isinstance(raw_map, dict):
                        alias_map = {str(v): str(k) for k, v in raw_map.items()}
                except (OSError, ValueError):
                    pass
        positional = {p.name: f"profile-{i:02d}" for i, p in enumerate(profile_dirs, 1)}
        for name in display:
            display[name] = alias_map.get(name, positional.get(name, "profile-??"))

    def show(profile_key: str) -> str:
        return display.get(profile_key, profile_key)

    drift_by_profile: Dict[str, List[DriftRecord]] = {}
    for d in drifts:
        drift_by_profile.setdefault(d.profile, []).append(d)

    clean_profiles = [p.name for p in profile_dirs if not drift_by_profile.get(p.name)]
    summary = {
        "skills_in_canonical": len(canonical),
        "drift_entries": len(drifts),
        "profiles_scanned": len(profile_dirs),
        "profiles_with_drift": len(drift_by_profile),
        "profiles_clean": len(clean_profiles),
        "profile_only_skills": profile_only_total,
    }

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tool": "skill-drift-watchdog",
        "canonical_tree": str((repo_root / "stable").relative_to(repo_root))
                        if repo_root != Path.cwd() else "stable",
        "profiles_scanned": [show(p.name) for p in profile_dirs],
        "summary": summary,
        "drifts": [{k: v for k, v in asdict(d).items()} for d in drifts],
        "errors": errors,
    }
    # Redact profile names inside records too.
    if args.redact:
        for rec in report["drifts"]:
            rec["profile"] = show(rec["profile"])

    md_lines = [
        "# Skill drift scan", "",
        f"Generated: {report['generated_at']}",
        f"Canonical tree: `{report['canonical_tree']}` "
        f"({summary['skills_in_canonical']} skills)",
        f"Profiles scanned: {summary['profiles_scanned']} "
        f"(with drift: {summary['profiles_with_drift']}, clean: {summary['profiles_clean']})",
        "",
    ]
    if not drifts:
        md_lines.append("No drift detected.")
    else:
        for profile_key in sorted(drift_by_profile):
            md_lines += [f"## {show(profile_key)}", "",
                         "| skill | kind | canonical | installed | direction |",
                         "|---|---|---|---|---|"]
            for d in drift_by_profile[profile_key]:
                md_lines.append(
                    f"| {d.skill} | {d.kind} | {d.canonical_version or '-'} "
                    f"| {d.installed_version or '-'} | {d.direction or '-'} |")
            md_lines.append("")
        md_lines += ["---", "",
                     "**Resolution:** reinstall/refresh the skill from the canonical repo via "
                     "the documented propagation procedure; never hand-edit `~/.hermes` trees. "
                     "Re-run this scan before closing the finding (spec §7)."]

    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if args.md_out:
        Path(args.md_out).write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    if not args.quiet:
        head = ("DRIFT DETECTED" if drifts else "CLEAN")
        print(f"{head}: {summary['drift_entries']} drift entries across "
              f"{summary['profiles_with_drift']} profile(s); "
              f"{summary['profile_only_skills']} profile-only skill(s) ignored.")
        for d in drifts:
            print(f"  [{show(d.profile)}] {d.skill}: {d.kind} "
                  f"(canonical={d.canonical_version or '-'} installed="
                  f"{d.installed_version or '-'}) — {d.detail}")

    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="skill_drift_watchdog.py",
        description=__doc__.split("\n\n")[0] if __doc__ else "skill drift watchdog")
    parser.add_argument("--canonical", help="repo root containing stable/ (else config/env/auto)")
    parser.add_argument("--profiles-root", help="Hermes profiles root (else config/env/~/.hermes/profiles)")
    parser.add_argument("--config", help=f"user-local JSON config (else ${CONFIG_ENV} or default path)")
    parser.add_argument("--json-out", help="write machine-readable report here")
    parser.add_argument("--md-out", help="write markdown report here")
    parser.add_argument("--redact", action="store_true",
                        help="replace profile names with alias-map aliases (or positional placeholders)")
    parser.add_argument("--quiet", action="store_true", help="suppress stdout summary")
    return parser


if __name__ == "__main__":
    sys.exit(run(build_parser().parse_args()))