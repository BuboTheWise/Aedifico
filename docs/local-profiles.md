# Local profile mapping

Public Aedifico files use generic aliases for Hermes profiles and hosts:
node-1, gpu-host, node-2, and orchestrator-host.
Keep the mapping to actual deployment profiles outside the repository.

A copy-ready template lives at `examples/aedifico-profiles.example.json`.
Create your private file from it on each machine that runs Aedifico:

```bash
mkdir -p ~/.hermes/config
cp examples/aedifico-profiles.example.json ~/.hermes/config/aedifico-profiles.json
# then edit ~/.hermes/config/aedifico-profiles.json: replace every
# <placeholder> value with a real profile name that exists under
# ~/.hermes/profiles/
```

The template maps all four generic aliases; values must be non-empty strings.
Keep placeholders out of the saved file — an unedited `<...>` value is not a
real profile and will silently fail to resolve at runtime:

```json
{
  "node-1": "<first-worker-profile>",
  "gpu-host": "<large-model-worker-profile>",
  "node-2": "<second-worker-profile>",
  "orchestrator-host": "<orchestrator-profile>"
}
```

Verify the saved file references profiles that actually exist before relying
on it:

```bash
python3 - <<'PY'
import json, os, sys
path = os.path.expanduser("~/.hermes/config/aedifico-profiles.json")
try:
    mapping = json.load(open(path))
except (OSError, ValueError):
    sys.exit(f"missing or invalid mapping file: {path}")
bad = [a for a, v in mapping.items() if not isinstance(v, str) or "<" in v]
missing = [f"{a}->{v}" for a, v in mapping.items()
           if isinstance(v, str) and "<" not in v
           and not os.path.isdir(os.path.expanduser(f"~/.hermes/profiles/{v}"))]
if bad:
    sys.exit(f"placeholder value(s) left in {path}: {bad}")
if missing:
    sys.exit(f"mapped profile(s) not found under ~/.hermes/profiles: {missing}")
print(f"OK: {len(mapping)} alias mapping(s) valid")
PY
```

Alternatively, set AEDIFICO_PROFILE_MAP to another private JSON file with the
same format, or add the mapping as profile_aliases in
~/.hermes/config/profiling.json. The dedicated file or environment override
takes precedence. Restart long-running processes after changing the mapping.

Existing full clones automatically preserve previous defaults when the old
profiles are still present in ~/.hermes/profiles: the runtime reads the previous
defaults from local Git history. If that history is unavailable, the existing
profiling.json profiles list supplies the three worker defaults. New
installations without either use the generic aliases. Create the private
mapping file to make the configuration independent of Git history.

When committing generated evidence or reports, replace actual profile names,
hostnames, and personal paths with generic aliases in both file contents and
filenames. Keep the public project identity BuboTheWise unchanged.
