# Local profile mapping

Public Aedifico files use generic aliases for Hermes profiles and hosts:
node-1, gpu-host, node-2, and orchestrator-host.
Keep the mapping to actual deployment profiles outside the repository.

Create ~/.hermes/config/aedifico-profiles.json on each machine that runs Aedifico:

```json
{
  "node-1": "<first-worker-profile>",
  "gpu-host": "<large-model-worker-profile>",
  "node-2": "<second-worker-profile>",
  "orchestrator-host": "<orchestrator-profile>"
}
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
