# Hermes gateway resource guardrails

This drop-in installs **host-level config** living OUTSIDE ~/.hermes/hermes-agent — it survives hermes updates. See [the resource guardrails spec](../../specs/worker-host-resource-guardrails.md) for hardware-scaled profiles and the TasksMax floor rule (>=2048). Restarting the gateway interrupts its active workers, so wait for active work to finish first.

Run from the root of the Aedifico checkout.

## fish

```fish
mkdir -p ~/.config/systemd/user/hermes-gateway.service.d; and cp examples/systemd/hermes-gateway-guardrails.conf ~/.config/systemd/user/hermes-gateway.service.d/99-guardrails.conf; and systemctl --user daemon-reload; and systemctl --user restart hermes-gateway.service
```

## POSIX shell

```sh
mkdir -p ~/.config/systemd/user/hermes-gateway.service.d && cp examples/systemd/hermes-gateway-guardrails.conf ~/.config/systemd/user/hermes-gateway.service.d/99-guardrails.conf && systemctl --user daemon-reload && systemctl --user restart hermes-gateway.service
```

## Recovery note

If you find symptoms of starved processes (hangs, high load average), `systemctl --user daemon-reload` alone is insufficient. You **must** restart the service: `systemctl --user restart hermes-gateway.service`. The drop-in installs as a user unit drop-in; systemd must be reloaded and the service restarted to apply new limits.

## Opt-out / restore to stock

To remove guardrails and restore to stock daemon settings (no resource caps):

```sh
rm ~/.config/systemd/user/hermes-gateway.service.d/99-guardrails.conf
systemctl --user daemon-reload
systemctl --user restart hermes-gateway.service
```

For permanent restoration, ensure the drop-in directory does not exist:

```fish
rm -r ~/.config/systemd/user/hermes-gateway.service.d
```

```sh
rm -rf ~/.config/systemd/user/hermes-gateway.service.d
```

## Verify

```sh
systemctl --user cat hermes-gateway.service
systemctl --user show hermes-gateway.service -p Nice -p IOSchedulingClass -p CPUQuotaPerSecUSec -p MemoryHigh -p MemoryMax -p TasksMax -p KillMode
```

Inspect the effective settings. The shipped config has `TasksMax=2048`; any other value indicates either a custom modification or failure to install the drop-in correctly.

To remove the guardrails, delete only `~/.config/systemd/user/hermes-gateway.service.d/99-guardrails.conf`, then reload and restart the user service. Do not modify `~/.hermes/hermes-agent`.
