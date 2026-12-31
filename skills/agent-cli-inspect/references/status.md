# Status

Use status for runtime state snapshots.

## CLI

```bash
agent-cli status
agent-cli status list
agent-cli status basic
agent-cli status cellular
```

Behavior from the CLI help:

- No subcommand reads the aggregated status view.
- `status list` returns the available status keys.
- `status <key>` reads one status area such as `basic`, `cellular`, or `wan`.

## MCP

Use the `status` MCP tool with:

```json
{"subcommand":"list"}
```

or:

```json
{"subcommand":"basic"}
```

## Cloud Connection

`status system` returns `cloud_status` and `cloud_server`:

- `connected`: the device has a session with the cloud server. It says nothing about which organization or account the device is bound to; the device does not hold that information.
- `disconnected`: the device cannot reach the cloud, or is not activated there.
- `disabled`: the cloud service is turned off in the configuration, and `cloud_server` is absent. This is not a fault.

When the user cannot find the device in their account while `cloud_status` is `connected`, do not answer that everything is fine:

1. Compare `cloud_server` with the host name of the platform address the user logs in to. If they are different platforms, that is the cause; when only the first part of the name differs, ask the user whether both addresses are the same platform, even if the device note says otherwise.
2. If they match, say that the device side is fine and ask the user to check on the platform which organization or account the device is bound to.

When the platform lists the device but shows it offline while `cloud_status` is `connected`, the account is not the problem. Refresh the platform page and read `cloud_status` again, as either side can lag. If the device keeps appearing and disappearing, check whether `mqtt_keepalive` in `config get system` is set large, and look for reconnects in the `NetworkManager` log. Do not conclude that the device side is fine: it may believe it is connected after the path has dropped the session.

For a device that is `disconnected`, switch to `agent-cli-device-diagnostics`.

## Guardrails

- Do not prepend `status` inside the subcommand. Use `basic`, not `status basic`, for MCP-style subcommands.
- Do not use `status` for config lookups. Use `config get <key>` instead.
