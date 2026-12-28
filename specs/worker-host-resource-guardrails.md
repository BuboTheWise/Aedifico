# Spec: Worker Host Resource Guardrails

**Type:** spec
**Issue:** #12
**Related:** [Loop prevention guardrails](spec-loop-prevention-guardrails.md)

## Objective

Keep autonomous worker execution and test runs from starving an interactive orchestrator host. Apply a fixed resource envelope to background worker services and bound every test run and subprocess.

## Observed Failure Mode

On a 16-core / 62 GiB RAM Linux orchestrator host running a 22 GiB local LLM, concurrent worker runs executing `team-health/tests/` accumulated **509 simultaneous `python3 -m pytest` processes**. The load average reached **16.39**. Memory use reached **51 GiB / 62 GiB RAM** plus **17.9 GiB zram swap**, and Linux memory PSI `full` (`avg10`) reached **9.54%**, stalling interactive mouse and keyboard input.

One source of this growth was `test_ac9_1_pytest_runs_via_usrbin_python3` in `team-health/tests/test_open_pr_fetcher.py`: it launched pytest on its own entire test directory, including itself. Each nested run repeated the same test. A timeout on the direct child did not guarantee that descendants were killed.

## Success Criteria

1. Background worker services run under the per-host cgroup limits below.
2. Test runners and subprocesses obey the concurrency, timeout, and cleanup rules below.
3. Guardrails are installed without modifying the live Hermes agent checkout.
4. The two atomic follow-up `FIX` items below are independently verifiable.

## Per-Host systemd / cgroup Resource Envelope

Install [examples/systemd/hermes-gateway-guardrails.conf](../examples/systemd/hermes-gateway-guardrails.conf) as a systemd user drop-in:

```ini
[Service]
Nice=15
IOSchedulingClass=idle
CPUQuota=600%
MemoryHigh=16G
MemoryMax=24G
TasksMax=128
```

| Setting | Reference host (16 cores, 62 GiB) | Rule |
| --- | --- | --- |
| `CPUQuota` | `600%` | 100% equals one logical core. Use at most 50% of host logical cores, leaving at least 50% for interactive use. Never leave less than 40% free. |
| `MemoryHigh` | `16G` | Soft limit: the kernel reclaims memory and throttles the service above this value. |
| `MemoryMax` | `24G` | Hard limit: the kernel invokes OOM handling for the service if it cannot stay below this value. Reserve memory for any co-resident local LLM, the OS, and the desktop before assigning this limit. |
| `TasksMax` | `2048` | Floor rule: >=2048 for hermes-gateway.service on ANY profile — process/thread starvation is host-size-independent; memory/CPUQuota scale with hardware. Values below 2048 (128/256/512) have starved the gateway. |
| `Nice` | `15` | Give interactive applications CPU scheduling priority. |
| `IOSchedulingClass` | `idle` | Run worker disk I/O only when higher-priority I/O is not waiting. |

On the reference host, the 24 GiB worker ceiling plus the 22 GiB local LLM leaves approximately 16 GiB for the OS and desktop. If memory PSI remains elevated or zram usage grows, reduce `MemoryHigh` and `MemoryMax`; do not raise them into the memory reserved for the LLM and desktop.

The drop-in applies only to processes inside `hermes-gateway.service`. Install an equivalent drop-in for every other background worker service, including separately launched desktop or worker services. If several worker services run at once, place them in a common systemd user slice and apply the aggregate limits to that slice, or divide the budget among them so their combined limits do not exceed the host envelope. Keep systemd's default `KillMode=control-group` so stopping the service also stops processes that created separate sessions.



## Hardware-Scaled Reference Profiles

The following reference profiles have been verified on actual hardware:

### 62 GiB orchestrator (primary)
- `TasksMax=2048` — floor for hermes-gateway.service across any profile size
- Memory/CPUQuota scale with available host resources
- Process/thread starvation is independent of host size; only memory and CPU quotas adapt to hardware

### 16 GiB BC-250 (GPU unified memory)
- Uses unified memory shared by CPU and GPU
- Lower resource envelope due to memory constraints
- See "constrained hosts" section for full settings

**Important:** TasksMax=2048 is a floor value, not tied to host RAM size. MemoryHigh/MemoryMax are what scale with hardware; TasksMax floor applies universally to prevent starvation.

### 16 GB BC-250 and other constrained hosts

BC-250 systems use unified memory shared by the CPU and GPU. Do not install the 24 GiB reference limits on these hosts.

| Setting | 16 GB BC-250 / constrained host |
| --- | --- |
| `CPUQuota` | `200%`, or 50% of logical cores if that is lower |
| `MemoryHigh` | `2G` |
| `MemoryMax` | `3G` |
| `TasksMax` | `64` |
| `Nice` | `15` |
| `IOSchedulingClass` | `idle` |
| `AEDIFICIO_MAX_CONCURRENT_PYTEST` | `1` |

On hosts with less than 16 GB, use `MemoryHigh=1G`, `MemoryMax=1536M`, `TasksMax=32`, and one pytest slot. Reduce these values further if the local model needs more memory. Unload local models or defer heavy media and ML work before running tests when memory is insufficient.

To persist the constrained-host concurrency setting, add these lines to the installed drop-in and adjust the other values:

```ini
[Service]
Environment=AEDIFICIO_MAX_CONCURRENT_PYTEST=1
```

### Installation

From the Aedifico checkout, after active workers have finished (restarting the gateway interrupts active work):

fish:

```fish
mkdir -p ~/.config/systemd/user/hermes-gateway.service.d; and cp examples/systemd/hermes-gateway-guardrails.conf ~/.config/systemd/user/hermes-gateway.service.d/99-guardrails.conf; and systemctl --user daemon-reload; and systemctl --user restart hermes-gateway.service
```

POSIX shell:

```sh
mkdir -p ~/.config/systemd/user/hermes-gateway.service.d && cp examples/systemd/hermes-gateway-guardrails.conf ~/.config/systemd/user/hermes-gateway.service.d/99-guardrails.conf && systemctl --user daemon-reload && systemctl --user restart hermes-gateway.service
```

See [examples/systemd/README.md](../examples/systemd/README.md) for verification and removal. If the user manager does not enforce a controller, enable delegation for that controller on the host; do not patch the agent runtime.

## Subprocess and Test-Runner Concurrency

### Parallelism

- Run pytest in a single process by default: `python3 -m pytest team-health/tests/`.
- If pytest-xdist is installed, `-n 0` explicitly selects serial execution. Do not pass `-n 0` when xdist is absent, because pytest will reject the unknown option.
- Do not use `-n auto`, `-n logical`, or unbounded worker pools. `team-health/tests/conftest.py` rejects parallel xdist execution.
- Tests must not recursively launch themselves. A test that needs a nested pytest run must deselect itself and use the bounded subprocess helper.

### Host and workspace limits

| Scope | Limit | Enforcement |
| --- | --- | --- |
| Per host | 2 independent pytest runs by default; 1 on constrained hosts | `AEDIFICIO_MAX_CONCURRENT_PYTEST` and `fcntl.flock` slots in `/tmp/aedifico-pytest-slots/` |
| Per workspace | 1 independent pytest run | A workspace lock derived from the absolute repository path, acquired before the host slot |
| Nested test run | At most 1 sequential nested run at a time | Inherits the parent's verified slot and must not recurse |

1. `team-health/tests/conftest.py` acquires its locks during pytest configuration, before collecting tests.
2. Each attempt uses non-blocking `LOCK_EX | LOCK_NB`. If no slot is free, the process sleeps with backoff capped at 0.5 seconds and retries.
3. The total wait is 600 seconds by default, configurable with `AEDIFICIO_PYTEST_LOCK_TIMEOUT`. If the wait expires, pytest exits with an error without running tests.
4. Locks are released when pytest finishes, including on test failure. The kernel releases `flock` locks if the process dies. Lock files are not deleted, because deleting them would allow two processes to lock different files for the same slot.
5. `AEDIFICIO_MAX_CONCURRENT_PYTEST=0` disables the concurrency guard for controlled debugging only. The guard is also skipped on non-POSIX systems. Negative or invalid values fail the run.
6. Use the same limit for every worker on a host. The lock directory is private to the current user and shared across that user's workspaces. Services using separate private `/tmp` directories do not share these locks; keep worker services on the same temporary directory.
7. Other test suites and worker launchers must follow the same limits. Dispatchers must also cap the number of launched workers, because queued pytest processes have already started and still consume some memory. Do not launch duplicate test runs for the same workspace.

### Timeouts and process-tree cleanup

- Every subprocess must have a finite, positive timeout. The default for `run_subprocess_bounded(cmd, *, timeout=60, **kwargs)` is **60 seconds**. `run_report` uses **60 seconds**; the single nested pytest verification uses **120 seconds**. No worker test subprocess may exceed **600 seconds**.
- On POSIX, launch subprocesses with `subprocess.Popen(..., start_new_session=True)` so the child leads a new session and process group.
- On timeout, exception, or cancellation, send `os.killpg(proc.pid, signal.SIGTERM)` to the entire group. Wait up to **1 second**, then send `signal.SIGKILL` to any remaining members and reap the direct child. Re-raise the original exception.
- If the direct child exits normally but leaves processes in its group, clean up those remaining processes the same way.
- On Linux, cleanup also includes descendant processes that created their own sessions, when they are still discoverable through `/proc`.
- On non-POSIX systems, terminate the direct child, wait up to 1 second, and kill it if necessary.
- When pytest receives SIGTERM or SIGHUP and no custom handler is installed, it exits through normal cleanup. Workers must terminate the whole process group on exit and must not leave background test processes behind.
- Never signal the caller's own process group or unrelated processes.

## Non-Interference Rule

Never modify the live `~/.hermes/hermes-agent` checkout. Host-level guardrails must live only in systemd user drop-ins, repository configuration, external wrapper scripts, or repository tests. Use placeholders such as `/home/<user>` in public documentation.

## Atomic Follow-up FIX Issues

Both items are gated by this spec and can be implemented independently. Both are included in the change that introduces this spec; no additional issue is required unless a later change needs to revisit them.

1. **FIX: Add systemd worker resource guardrail drop-in and installation docs.**
   - Scope: `examples/systemd/hermes-gateway-guardrails.conf` and `examples/systemd/README.md`.
   - Done when: the drop-in contains the six reference settings above, and the documentation gives installation, verification, and constrained-host instructions.
2. **FIX: Bound team-health test concurrency and clean up subprocess trees.**
   - Scope: `team-health/tests/conftest.py`, `team-health/tests/test_open_pr_fetcher.py`, and `team-health/tests/test_resource_guardrails.py`.
   - Done when: the host and workspace caps are enforced, recursive pytest execution is prevented, `run_report` uses bounded process-group execution, and tests verify timeout cleanup and slot release.

## Required Testing

```sh
python3 -m pytest team-health/tests/ -q
python3 -m pytest test_aedicto.py test_aedifico.py test_dryrun.py test_errors.py -q
```

The guardrail tests must verify that a timeout kills grandchildren, that the slot pool never exceeds its configured capacity, that slots are released after normal and exceptional exits, and that the systemd template defines all required settings.

## Verification Steps

1. Confirm this spec, the systemd template, and the test guardrails exist, and that all relative Markdown links resolve.
2. Run the required tests and confirm they pass.
3. After installing the drop-in, inspect the effective service settings with `systemctl --user show hermes-gateway.service`.
4. Scan the changed files and commit message for personal names, private paths, private hostnames, private network addresses, and personal email addresses.
