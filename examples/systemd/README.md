# Hermes gateway resource guardrails

This drop-in is sized for a 16-core, 62 GiB Linux host. Adjust it before installing on a smaller host; see [the resource guardrails spec](../../specs/worker-host-resource-guardrails.md). Restarting the gateway interrupts its active workers, so wait for active work to finish first.

Run from the root of the Aedifico checkout.

## fish

```fish
mkdir -p ~/.config/systemd/user/hermes-gateway.service.d; and cp examples/systemd/hermes-gateway-guardrails.conf ~/.config/systemd/user/hermes-gateway.service.d/99-guardrails.conf; and systemctl --user daemon-reload; and systemctl --user restart hermes-gateway.service
```

## POSIX shell

```sh
mkdir -p ~/.config/systemd/user/hermes-gateway.service.d && cp examples/systemd/hermes-gateway-guardrails.conf ~/.config/systemd/user/hermes-gateway.service.d/99-guardrails.conf && systemctl --user daemon-reload && systemctl --user restart hermes-gateway.service
```

## Verify

```sh
systemctl --user cat hermes-gateway.service
systemctl --user show hermes-gateway.service -p Nice -p IOSchedulingClass -p CPUQuotaPerSecUSec -p MemoryHigh -p MemoryMax -p TasksMax -p KillMode
```

To remove the guardrails, delete only `~/.config/systemd/user/hermes-gateway.service.d/99-guardrails.conf`, then reload and restart the user service. Do not modify `~/.hermes/hermes-agent`.
